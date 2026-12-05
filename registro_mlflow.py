"""Publish evaluated Pulso models to MLflow, then materialize a pinned release.

«inicializar» también importa la evidencia versionada que de otro modo solo vive en el mlflow.db local
(ignorado por git), para que un clon limpio la vea en el MLflow de Compose:
- las evaluaciones del asistente (entrenamiento/auditoria/evaluacion_llm_*.json) en el experimento
  «Pulso-Asistente», una corrida por modelo y archivo, con tags modo, ronda, conjunto y modelo;
- la línea base AMM / mediana (entrenamiento/resultados/comparacion_prueba.json) como corrida propia
  en «Pulso - Demanda SNI», junto a los tres predictores.
Las métricas y parámetros se copian tal como están en esos JSON. Es idempotente (tag «huella»).
"""
import argparse
import hashlib
import json
import os
import shutil
import sys
import tempfile
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent
NAMES = ("Ridge", "SARIMAX", "LightGBM")
ALIAS = "operativo"
FILES = {"Ridge": ("weights.json","next_weights.json"),
         "SARIMAX": ("seasonal.json",), "LightGBM": ("tree.json","trees.model")}
EXPERIMENTO_MODELOS = "Pulso - Demanda SNI"
EXPERIMENTO_ASISTENTE = "Pulso-Asistente"  # el mismo de entrenamiento/evaluar_llm.py
EVALUACIONES_LLM = Path("entrenamiento") / "auditoria"
COMPARACION = Path("entrenamiento") / "resultados" / "comparacion_prueba.json"
LINEA_BASE = "AMM / mediana"


def read(path):
    return json.loads(path.read_text(encoding="utf8"))


def write(path, value):
    path.write_text(json.dumps(value, sort_keys=True, ensure_ascii=False), encoding="utf8")


def digest(data):
    return hashlib.sha256(data).hexdigest()


def stage(name, folder, root):
    if name == "Ridge":
        for filename in FILES[name]:
            shutil.copyfile(root/filename, folder/filename)
    else:
        config = read(root/"models"/"config.json")
        common = {k:config[k] for k in ("valid_from_hour","holiday_hours")}
        if name == "SARIMAX":
            write(folder/"seasonal.json", dict(common, seasonal=config["seasonal"]))
        else:
            if config["winner"] != name:
                raise ValueError("El modelo de árboles y el catálogo de evaluación difieren.")
            write(folder/"tree.json",dict(common,winner=name))
            shutil.copyfile(root/"models"/"trees.model", folder/"trees.model")


def hashes(name, folder):
    return {key:digest((folder/key).read_bytes()) for key in FILES[name]}


def etiquetar_predictor(client, version, name):
    """Etiqueta la corrida de origen de cada predictor para verlo por separado (también en corridas ya
    registradas). Es cosmético: si la corrida se borró en la interfaz de MLflow (MLflow rechaza etiquetar una
    corrida que no está «active») o falla el registro, solo se avisa; «inicializar» sigue y pulso arranca."""
    from mlflow.exceptions import MlflowException
    if not version.run_id:
        return
    try:
        run = client.get_run(version.run_id)
        if run.info.lifecycle_stage != "active":
            print(f"ADVERTENCIA: la corrida de Pulso-{name} v{version.version} está «{run.info.lifecycle_stage}»; "
                  "no se etiqueta", file=sys.stderr, flush=True)
            return
        for key,value in {"tipo":"evaluación del predictor","modelo":name,"modo":"real"}.items():
            if run.data.tags.get(key) != value:
                client.set_tag(version.run_id,key,value)
    except MlflowException as exc:
        print(f"ADVERTENCIA: no se pudo etiquetar la corrida de Pulso-{name}: {exc}", file=sys.stderr, flush=True)


def publish(client, root):
    import mlflow
    from mlflow.exceptions import MlflowException
    from mlflow.models import Model
    catalog = read(root/"models"/"benchmark_mlflow.json")
    exp = mlflow.set_experiment(EXPERIMENTO_MODELOS)
    for name in NAMES:
        registered = "Pulso-"+name
        item = catalog["modelos"][name]
        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp)
            stage(name,folder,root)
            if hashes(name,folder) != item["sha256"]:
                raise ValueError(f"{name}: los pesos no corresponden a la evaluación del catálogo.")
            info = dict(item,datos=catalog["datos"], modelo=name, formato=1)
            fingerprint = digest(json.dumps(info,sort_keys=True).encode())
            try:
                client.create_registered_model(registered,description=item["uso"])
            except MlflowException as exc:
                if exc.error_code != "RESOURCE_ALREADY_EXISTS":
                    raise
            versions = client.search_model_versions(f"name = '{registered}' AND tags.huella = '{fingerprint}'")
            if versions:
                version = versions[0]
            else:
                with mlflow.start_run(experiment_id=exp.experiment_id,run_name=name) as run:
                    mlflow.log_params(dict(item["parametros"], **catalog["datos"]))
                    mlflow.log_metrics(item["metricas"])
                    mlflow.set_tags({"familia":name,"uso":item["uso"],"huella":fingerprint,
                                     "origen":"Evaluación histórica reproducida de Pulso"})
                    write(folder/"ficha.json",info)
                    model = Model(run_id=run.info.run_id,artifact_path="modelo")
                    model.add_flavor("pulso",formato=1,familia=name)
                    model.save(str(folder/"MLmodel"))
                    mlflow.log_artifacts(str(folder),"modelo")
                    version = client.create_model_version(registered,mlflow.get_artifact_uri("modelo"),
                                    run_id=run.info.run_id,tags={"huella":fingerprint})
            etiquetar_predictor(client,version,name)
            if ALIAS not in client.get_registered_model(registered).aliases:
                client.set_registered_model_alias(registered,ALIAS,version.version)
            print(f"{registered} v{version.version}",flush=True)


def _ms(iso):
    return int(datetime.fromisoformat(iso).timestamp()*1000)


def _experimento(client, nombre, tags=None):
    exp = client.get_experiment_by_name(nombre)
    return exp.experiment_id if exp else client.create_experiment(nombre, tags=tags)


def _existente(client, exp_id, huella):
    runs = client.search_runs([exp_id], filter_string=f"tags.huella = '{huella}'", max_results=1)
    return runs[0] if runs else None


def _corrida(client, exp_id, nombre, inicio, tags, params, metricas, detalle=None):
    """Crea una corrida terminada con fecha de inicio = cuando se generó la evidencia."""
    from mlflow.entities import Metric, Param, RunTag
    run = client.create_run(exp_id, start_time=inicio, tags=tags, run_name=nombre)
    rid = run.info.run_id
    client.log_batch(rid, metrics=[Metric(k, float(v), inicio, 0) for k, v in metricas.items()],
                     params=[Param(k, str(v)) for k, v in params.items()])
    if detalle is not None:
        client.log_dict(rid, detalle, "evaluacion_detalle.json")
    client.set_terminated(rid, end_time=inicio)
    return rid


def ronda_de(archivo, modo, conjunto):
    """Ronda a partir del nombre del archivo de evidencia de entrenamiento/evaluar_llm.py:
    evaluacion_llm_<modo|simulada>[_<conjunto>][_<ronda>].json; sin sufijo es la ronda vigente
    («final» en modo real, «unica» en simulado)."""
    resto = Path(archivo).stem.removeprefix("evaluacion_llm_")
    for prefijo in ("simulada", modo):
        if resto == prefijo or resto.startswith(prefijo+"_"):
            resto = resto[len(prefijo):].lstrip("_")
            break
    if conjunto != "principal" and (resto == conjunto or resto.startswith(conjunto+"_")):
        resto = resto[len(conjunto):].lstrip("_")
    return resto or ("final" if modo == "real" else "unica")


def importar_evaluaciones_llm(client, root):
    """Importa cada entrenamiento/auditoria/evaluacion_llm_*.json al experimento «Pulso-Asistente».

    Una corrida por (archivo, modelo), con los mismos parámetros, métricas y artefacto que registra
    evaluar_llm.py y los tags modo, ronda, conjunto, modelo, rol, commit y evidencia. No duplica: se
    salta la corrida si ya existe una con la misma huella o, en el mlflow.db donde se evaluó, la
    corrida original (su run_id está en el JSON). Devuelve [(nombre, run_id, nueva)]."""
    archivos = sorted((root/EVALUACIONES_LLM).glob("evaluacion_llm_*.json"))
    if not archivos:
        return []
    exp_id = _experimento(client, EXPERIMENTO_ASISTENTE, {"proyecto": "Pulso de Carga", "fase": "F5"})
    hechas = []
    for ruta in archivos:
        out = read(ruta)
        modo, conjunto = out["modo"], out.get("conjunto") or "principal"
        ronda = ronda_de(ruta.name, modo, conjunto)
        evidencia = (EVALUACIONES_LLM/ruta.name).as_posix()
        originales = (out.get("mlflow") or {}).get("corridas") or []
        for i, c in enumerate(out["corridas"]):
            nombre = f"{modo} · {c['modelo']}" + ("" if conjunto == "principal" else f" · {conjunto}")
            huella = digest(json.dumps(dict(evidencia=evidencia, generado=out["generado"], modelo=c["modelo"],
                                            rol=c["rol"], metricas=c["metricas"]), sort_keys=True).encode())
            previa = _existente(client, exp_id, huella) or _original(client, exp_id, originales, i, nombre)
            marcas = {"ronda": ronda, "evidencia": evidencia, "huella": huella}
            if previa is not None:
                for k, v in marcas.items():
                    if previa.data.tags.get(k) != v:
                        client.set_tag(previa.info.run_id, k, v)
                hechas.append((nombre, previa.info.run_id, False))
                continue
            tags = {"modo": modo, "ronda": ronda, "conjunto": conjunto, "modelo": c["modelo"], "rol": c["rol"],
                    "tipo": "evaluación del asistente", "commit": out.get("commit") or "desconocido",
                    "origen": "importado de la evidencia versionada", **marcas,
                    "mlflow.note.content": f"{out.get('aviso', '')} Importado de {evidencia} "
                                           f"(generado {out['generado']})."}
            params = {"modelo": c["modelo"], "modo": modo, "preguntas_sha256": out["preguntas_sha256"],
                      "n": c["n"], "jornada": out["estado"]["jornada"], "rol": c["rol"], "conjunto": conjunto}
            metricas = {k: v for k, v in c["metricas"].items()
                        if isinstance(v, (int, float)) and not isinstance(v, bool)}
            detalle = dict(modo=modo, conjunto=conjunto, modelo=c["modelo"], rol=c["rol"],
                           metricas=c["metricas"], detalle=c["detalle"])
            rid = _corrida(client, exp_id, f"{nombre} · {ronda}", _ms(out["generado"]), tags, params,
                           metricas, detalle)
            hechas.append((nombre, rid, True))
    return hechas


def _original(client, exp_id, originales, i, nombre):
    """La corrida que evaluar_llm.py registró, si este servidor es el mlflow.db donde se evaluó."""
    from mlflow.exceptions import MlflowException
    if i >= len(originales) or originales[i].get("nombre") != nombre:
        return None
    try:
        run = client.get_run(originales[i]["run_id"])
    except MlflowException:
        return None
    if run.info.experiment_id != exp_id or run.info.lifecycle_stage != "active":
        return None
    return run


def importar_linea_base(client, root):
    """La línea base AMM / mediana de la prueba final, como corrida propia junto a los predictores."""
    ruta = root/COMPARACION
    if not ruta.exists():
        return None
    fila = next((f for f in read(ruta)["tabla"] if f["modelo"] == LINEA_BASE and f["variante"] == "base"), None)
    if fila is None:
        return None
    metricas = {}
    for scope, m in fila["metricas"].items():
        if m["n"]:
            metricas[f"prueba.mae_mw.{scope}"] = m["mae"]
            metricas[f"prueba.n.{scope}"] = m["n"]
    catalogo = root/"models"/"benchmark_mlflow.json"
    datos = read(catalogo)["datos"] if catalogo.exists() else {}
    huella = digest(json.dumps(dict(modelo=LINEA_BASE, metricas=metricas, datos=datos), sort_keys=True).encode())
    exp_id = _experimento(client, EXPERIMENTO_MODELOS)
    previa = _existente(client, exp_id, huella)
    if previa is not None:
        return previa.info.run_id, False
    tags = {"tipo": "línea base", "modelo": LINEA_BASE, "modo": "real", "familia": LINEA_BASE, "huella": huella,
            "evidencia": COMPARACION.as_posix(), "origen": "importado de la evidencia versionada",
            "mlflow.note.content": "Referencia sin modelo: programa del AMM con programa y mediana de la misma "
                                   "hora de hace 7, 14, 21 y 28 días sin programa (entrenamiento/protocolo.py)."}
    params = dict(datos, referencia="programa AMM | mediana 4 semanas")
    from mlflow.utils.time import get_current_time_millis
    return _corrida(client, exp_id, "AMM / mediana (línea base)", get_current_time_millis(), tags, params,
                    metricas), True


def importar_evidencia(client, root):
    """Importa la evidencia versionada; un fallo aquí no impide activar los modelos."""
    try:
        base = importar_linea_base(client, root)
        if base:
            print(f"{LINEA_BASE}: {'importada' if base[1] else 'ya estaba'} ({base[0]})", flush=True)
        hechas = importar_evaluaciones_llm(client, root)
        nuevas = sum(n for _, _, n in hechas)
        print(f"{EXPERIMENTO_ASISTENTE}: {len(hechas)} corridas de evaluación ({nuevas} nuevas)", flush=True)
    except Exception as exc:  # noqa: BLE001 - la evidencia es informativa; la activación sigue
        print(f"ADVERTENCIA: no se pudo importar la evidencia de evaluación: {exc!r}", file=sys.stderr, flush=True)


def activate(client, releases):
    import mlflow
    ids = {n:str(client.get_model_version_by_alias("Pulso-"+n,ALIAS).version) for n in NAMES}
    releases.mkdir(parents=True,exist_ok=True)
    with tempfile.TemporaryDirectory(dir=releases) as temp:
        staging=Path(temp)/"release"
        (staging/"models").mkdir(parents=True)
        fingerprints={}
        specs={}
        for name,v in ids.items():
            registered="Pulso-"+name
            mv=client.get_model_version(registered,v)
            dest=Path(temp)/name
            dest.mkdir()
            folder=Path(mlflow.artifacts.download_artifacts(artifact_uri=f"models:/{registered}/{v}",dst_path=str(dest)))
            info=read(folder/"ficha.json")
            fingerprint=digest(json.dumps(info,sort_keys=True).encode())
            if (info["formato"]!=1 or info["modelo"]!=name or hashes(name,folder)!=info["sha256"]
                    or fingerprint!=mv.tags.get("huella")):
                raise ValueError(f"Artefactos incompatibles en {registered} v{v}")
            fingerprints[name]=fingerprint
            if name=="Ridge":
                for key in FILES[name]:
                    shutil.copyfile(folder/key,staging/key)
            else:
                specs[name]=read(folder/FILES[name][0])
                if name=="LightGBM":
                    shutil.copyfile(folder/"trees.model",staging/"models"/"trees.model")
        sar,tree=specs["SARIMAX"],specs["LightGBM"]
        if any(sar[k]!=tree[k] for k in ("valid_from_hour","holiday_hours")):
            raise ValueError("SARIMAX y LightGBM requieren calendarios y vigencias compatibles.")
        write(staging/"models"/"config.json",{**sar,"winner":tree["winner"]})
        release_id=digest(json.dumps([ids,fingerprints],sort_keys=True).encode())
        manifest=dict(id=release_id,versions=ids)
        if not (releases/release_id).exists():
            staging.rename(releases/release_id)
        pointer=Path(temp)/"active.json"
        write(pointer,manifest)
        pointer.replace(releases/"active.json")
    print(json.dumps(manifest),flush=True)


if __name__=="__main__":
    from filelock import FileLock
    from mlflow.tracking import MlflowClient
    parser=argparse.ArgumentParser()
    parser.add_argument("accion",choices=["inicializar","activar"],nargs="?",default="inicializar")
    parser.add_argument("--directorio",type=Path,default=ROOT)
    args=parser.parse_args()
    releases=Path(os.environ["PULSO_RELEASES_DIR"])
    releases.mkdir(parents=True,exist_ok=True)
    with FileLock(str(releases/".registro.lock"),timeout=180):
        client=MlflowClient()
        if args.accion=="inicializar":
            publish(client,args.directorio)
        activate(client,releases)
        if args.accion=="inicializar":
            importar_evidencia(client,args.directorio)
