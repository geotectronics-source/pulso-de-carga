"""Publish evaluated Pulso models to MLflow, then materialize a pinned release.

«inicializar» también importa la evidencia versionada que de otro modo solo vive en el mlflow.db local
(ignorado por git), para que un clon limpio la vea en el MLflow de Compose:
- las evaluaciones del asistente (entrenamiento/auditoria/evaluacion_llm_*.json) en el experimento
  «Pulso-Asistente», una corrida por modelo y archivo, con tags modo, ronda, conjunto y modelo;
- la línea base AMM / mediana (entrenamiento/resultados/comparacion_prueba.json) como corrida propia
  en «Pulso - Demanda SNI», junto a los tres predictores;
- la evidencia de F2c del comparador ElasticNet (entrenamiento/resultados/elasticnet.json).
Las métricas y parámetros se copian tal como están en esos JSON. Es idempotente (tag «huella»).

Reentrenamiento (F7d): registrar_candidato() registra el candidato del servicio entrenador con alias
«candidato» (experimento «Pulso - Reentrenamiento»); el paso a producción lo decide una persona:

    python registro_mlflow.py candidatos
    python registro_mlflow.py promover --modelos Ridge            (o SARIMAX,LightGBM, o los tres)
    python registro_mlflow.py revertir --modelos Ridge

En Compose: docker compose run --rm modelos python registro_mlflow.py promover --modelos ...
(el servicio modelos tiene el volumen de releases y el FileLock). promover/revertir mueven los alias
y luego activate(); si la activación falla, los alias vuelven a como estaban.

ElasticNet (F2c) es una cuarta familia OPCIONAL, «Pulso-ElasticNet»: se publica si el directorio trae
models/elasticnet.json y entra en la release (models/elasticnet.json) cuando tiene versión «operativo».
Es el comparador a la vista, no la curva oficial: «promover --modelos ElasticNet» cambia los pesos del
comparador. Una release sin él sigue siendo válida (el servicio usa entonces los pesos de su imagen): si su
versión no pasa la verificación, activate() la deja fuera con un aviso y arma la release con las tres. Para
retirarlo, quítele el alias «operativo» en MLflow: publish() marca el modelo registrado con el tag
«alias_puesto» cuando le pone el alias, y a uno marcado que ya no lo tiene no se lo repone. Su sha256 está fijado en models/benchmark_mlflow.json, como el de las
otras familias. El archivo versionado se reajustó con todo el histórico (entrenado_hasta) y ya vio la prueba
de noviembre: sus MAE de prueba son los del mismo método entrenado hasta el 31/10
(entrenamiento/candidatos/elasticnet/elasticnet_prueba.json) y se registran como «metodo.prueba.*».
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
NAMES = ("Ridge", "SARIMAX", "LightGBM")   # obligatorias: sin ellas no hay release
OPCIONALES = ("ElasticNet",)                # comparador a la vista: entra en la release si está registrado
FAMILIAS = NAMES + OPCIONALES
ALIAS = "operativo"
FILES = {"Ridge": ("weights.json","next_weights.json"),
         "SARIMAX": ("seasonal.json",), "LightGBM": ("tree.json","trees.model"),
         "ElasticNet": ("elasticnet.json",)}
USO_ELASTICNET = "Comparador a la vista: corrección del programa AMM (hoy y mañana con programa)"
EXPERIMENTO_MODELOS = "Pulso - Demanda SNI"
EXPERIMENTO_ASISTENTE = "Pulso-Asistente"  # el mismo de entrenamiento/evaluar_llm.py
EVALUACIONES_LLM = Path("entrenamiento") / "auditoria"
COMPARACION = Path("entrenamiento") / "resultados" / "comparacion_prueba.json"
LINEA_BASE = "AMM / mediana"
RETADOR_ELASTICNET = Path("entrenamiento") / "resultados" / "elasticnet.json"
PERSISTENCIA = Path("entrenamiento") / "resultados" / "persistencia.json"
PRUEBA_ELASTICNET = Path("entrenamiento") / "candidatos" / "elasticnet" / "elasticnet_prueba.json"


def read(path):
    return json.loads(path.read_text(encoding="utf8"))


def write(path, value):
    path.write_text(json.dumps(value, sort_keys=True, ensure_ascii=False), encoding="utf8")


def digest(data):
    return hashlib.sha256(data).hexdigest()


def parametros_elasticnet(doc):
    """Parámetros del ElasticNet para MLflow y la ficha, de la cabecera de models/elasticnet.json."""
    out = {"variables": len(doc.get("variables") or []), "entrenado_hasta": doc.get("entrenado_hasta")}
    for k, cfg in (doc.get("configuracion") or {}).items():
        for p in ("l1_ratio", "alpha", "grado"):
            if p in cfg:
                out[f"{p}.{k}"] = cfg[p]
    return {k: v for k, v in out.items() if v is not None}


def catalogo_elasticnet(root, catalog):
    """Entrada de catálogo de Pulso-ElasticNet armada con models/elasticnet.json (uso, parámetros y MAE de la
    prueba de F2c) y el sha256 que fija ``catalog`` (models/benchmark_mlflow.json), no el del propio archivo.

    Los MAE de prueba son del mismo método entrenado hasta el fin de la evaluación (PRUEBA_ELASTICNET), no
    del archivo versionado, que se reajustó hasta ``entrenado_hasta`` y vio la prueba: van como
    «metodo.prueba.*» y ``datos.fin_entrenamiento`` es la fecha real del archivo."""
    doc = read(root/"models"/"elasticnet.json")
    sha256 = (catalog["modelos"].get("ElasticNet") or {}).get("sha256")
    if not sha256:
        raise ValueError("models/benchmark_mlflow.json no fija el sha256 de models/elasticnet.json.")
    metricas = {}
    for escenario, m in (doc.get("metricas_prueba") or {}).items():
        metricas[f"metodo.prueba.mae_mw.{escenario}"] = m["mae"]
        metricas[f"metodo.prueba.n.{escenario}"] = m["n"]
    return dict(metricas=metricas, parametros=parametros_elasticnet(doc), uso=USO_ELASTICNET, sha256=sha256,
                datos=dict(catalog["datos"], fin_entrenamiento=doc["entrenado_hasta"]),
                metricas_de=dict(archivo=PRUEBA_ELASTICNET.as_posix(),
                                 fin_entrenamiento=catalog["datos"]["fin_entrenamiento"]))


def validacion_elasticnet(root, evidencia=None):
    """MAE y pares del ElasticNet en la validación de F2c (cinco bloques acumulados), con las claves
    ``validacion.*`` que ya traen las corridas de Ridge, SARIMAX y LightGBM. ``{}`` sin la evidencia."""
    ruta = root/(evidencia or RETADOR_ELASTICNET)
    if not ruta.exists():
        return {}
    out = {}
    for escenario, m in read(ruta)["metricas"]["validacion"]["acumulada"].items():
        if m["n"]:
            out[f"validacion.mae_mw.{escenario}"] = m["mae"]
            out[f"validacion.n.{escenario}"] = m["n"]
    return out


def completar_metricas(client, version, metricas):
    """Añade a la corrida de origen de una versión las métricas que le falten, sin tocar las que ya tiene
    ni la huella de la versión (también en corridas ya registradas). Como etiquetar_predictor, es
    informativo: si la corrida se borró o falla el registro, solo se avisa."""
    from mlflow.exceptions import MlflowException
    if not version.run_id or not metricas:
        return
    try:
        run = client.get_run(version.run_id)
        if run.info.lifecycle_stage != "active":
            return
        for clave, valor in sorted(metricas.items()):
            if clave not in run.data.metrics:
                client.log_metric(version.run_id, clave, valor)
    except MlflowException as exc:
        print(f"ADVERTENCIA: no se pudieron completar las métricas de {version.name}: {exc}", file=sys.stderr, flush=True)


def stage(name, folder, root):
    if name == "Ridge":
        for filename in FILES[name]:
            shutil.copyfile(root/filename, folder/filename)
    elif name == "ElasticNet":
        shutil.copyfile(root/"models"/"elasticnet.json", folder/"elasticnet.json")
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
    presentes = [n for n in OPCIONALES if (root/"models"/FILES[n][0]).exists()]
    for name in [*NAMES, *presentes]:
        registered = "Pulso-"+name
        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp)
            try:
                item = catalog["modelos"][name] if name in NAMES else catalogo_elasticnet(root,catalog)
                stage(name,folder,root)
                if hashes(name,folder) != item["sha256"]:
                    raise ValueError(f"{name}: los pesos no corresponden a la evaluación del catálogo.")
            except Exception as exc:
                if name in NAMES:
                    raise
                # Un comparador opcional que no pasa la verificación no se publica ni impide arrancar.
                print(f"ADVERTENCIA: no se publica {registered} (opcional): {exc}", file=sys.stderr, flush=True)
                continue
            info = {"datos":catalog["datos"], **item, "modelo":name, "formato":1}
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
                    # Los datos de la ficha dicen hasta cuándo se entrenó el artefacto; los del ElasticNet
                    # (reajustado con todo el histórico) no son los de la evaluación: su prueba es del método.
                    mlflow.log_params({**info["datos"], **item["parametros"]})
                    mlflow.log_metrics(item["metricas"])
                    tags = {"familia":name,"uso":item["uso"],"huella":fingerprint,
                            "origen":"Evaluación histórica reproducida de Pulso"}
                    if "metricas_de" in item:
                        de = item["metricas_de"]
                        tags["metricas_prueba_de"] = (f"{de['archivo']} (mismo método, entrenado hasta "
                                                      f"{de['fin_entrenamiento']}); este artefacto se entrenó "
                                                      f"hasta {info['datos']['fin_entrenamiento']} y vio la prueba")
                    mlflow.set_tags(tags)
                    write(folder/"ficha.json",info)
                    model = Model(run_id=run.info.run_id,artifact_path="modelo")
                    model.add_flavor("pulso",formato=1,familia=name)
                    model.save(str(folder/"MLmodel"))
                    mlflow.log_artifacts(str(folder),"modelo")
                    version = client.create_model_version(registered,mlflow.get_artifact_uri("modelo"),
                                    run_id=run.info.run_id,tags={"huella":fingerprint})
            etiquetar_predictor(client,version,name)
            if name == "ElasticNet":   # su validación está en la evidencia de F2c, no en el catálogo
                completar_metricas(client,version,validacion_elasticnet(root))
            # Una familia opcional que ya tuvo «operativo» (tag alias_puesto) y no lo tiene fue retirada de la
            # release: un nuevo arranque no la repone. Sin el tag (p. ej., un primer arranque que se cortó antes
            # de poner el alias) sí se pone.
            modelo = client.get_registered_model(registered)
            if ALIAS in modelo.aliases:
                if name not in NAMES and "alias_puesto" not in modelo.tags:
                    client.set_registered_model_tag(registered,"alias_puesto","si")
            else:
                if name in NAMES or "alias_puesto" not in modelo.tags:
                    client.set_registered_model_alias(registered,ALIAS,version.version)
                    if name not in NAMES:
                        client.set_registered_model_tag(registered,"alias_puesto","si")
                else:
                    print(f"AVISO: {registered} no tiene «{ALIAS}» (retirado de la release); no se repone. Para "
                          f"volver a usarlo, póngale el alias en MLflow.", file=sys.stderr, flush=True)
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


def importar_persistencia(client, root, evidencia=PERSISTENCIA):
    """La persistencia amortiguada (entrenamiento/persistencia.py) como segunda línea base junto a los
    predictores: programa + φ(lead) · desvío del último cierre. Trae su validación, su prueba y, si la
    evidencia los tiene, su Diebold-Mariano frente a la Ridge de producción. No registra un modelo."""
    ruta = root/evidencia
    if not ruta.exists():
        return None
    r = read(ruta)
    metricas = {}
    for conjunto, m in (("validacion", r["metricas"]["validacion"]["acumulada"]), ("prueba", r["metricas"]["prueba"])):
        for scope, v in m.items():
            if v["n"]:
                metricas[f"{conjunto}.mae_mw.{scope}"] = v["mae"]
                metricas[f"{conjunto}.n.{scope}"] = v["n"]
    for scope, v in ((r.get("diebold_mariano_prueba") or {}).get("vs_ridge") or {}).items():
        metricas[f"prueba.dif_mae_vs_ridge_mw.{scope}"] = v["dif_media_mw"]
        metricas[f"prueba.dm_p_hln_vs_ridge.{scope}"] = v["p_valor_hln"]
    catalogo = root/"models"/"benchmark_mlflow.json"
    datos = read(catalogo)["datos"] if catalogo.exists() else {}
    phi = r["phi"]["por_lead"]
    params = dict(datos, referencia="programa AMM + φ(lead) · desvío del último cierre",
                  **{f"phi.lead_{l}": phi[str(l)] for l in (1, 6, 12, 24, 48)})
    huella = digest(json.dumps(dict(modelo=r["modelo"], metricas=metricas, params=params), sort_keys=True).encode())
    exp_id = _experimento(client, EXPERIMENTO_MODELOS)
    previa = _existente(client, exp_id, huella)
    if previa is not None:
        return previa.info.run_id, False
    tags = {"tipo": "línea base", "modelo": r["modelo"], "modo": "real", "familia": r["modelo"], "huella": huella,
            "evidencia": Path(evidencia).as_posix(), "origen": "importado de la evidencia versionada",
            "mlflow.note.content": "Referencia ingenua: arrastra el desvío del último cierre y lo amortigua con "
                                   "el horizonte (un coeficiente por lead). Sin clima, hora ni calendario. Mide "
                                   "cuánto aportan los modelos sobre tener el dato real a tiempo "
                                   "(entrenamiento/persistencia.py)."}
    from mlflow.utils.time import get_current_time_millis
    return _corrida(client, exp_id, f"{r['modelo']} (línea base)", get_current_time_millis(), tags, params,
                    metricas), True


def importar_retador(client, root, evidencia=RETADOR_ELASTICNET):
    """La evidencia de F2c del ElasticNet de 2.º grado como corrida propia junto a los predictores: sus
    métricas de validación y de prueba y su comparación con la Ridge de producción (Diebold-Mariano, que
    no va en la corrida de Pulso-ElasticNet: esa trae la prueba del método y la validación). No registra un modelo ni toca alias: de
    eso se ocupa publish(). Si la corrida ya existía con el papel anterior («retador en sombra»), solo
    se le actualizan el nombre y los tags."""
    ruta = root/evidencia
    if not ruta.exists():
        return None
    r = read(ruta)
    metricas = {}
    for conjunto, m in (("validacion", r["metricas"]["validacion"]["acumulada"]), ("prueba", r["metricas"]["prueba"])):
        for scope, v in m.items():
            if v["n"]:
                metricas[f"{conjunto}.mae_mw.{scope}"] = v["mae"]
                metricas[f"{conjunto}.n.{scope}"] = v["n"]
    for scope, v in r["diebold_mariano_prueba"]["vs_ridge_produccion"].items():
        metricas[f"prueba.dif_mae_vs_ridge_mw.{scope}"] = v["dif_media_mw"]
        metricas[f"prueba.dm_p_hln_vs_ridge.{scope}"] = v["p_valor_hln"]
    params = {"variables": len(r["variables"]), "grado": 2, "datos_sha256": r["datos"]["sha256"],
              "terminos_conservados_mediana_hoy": r["terminos"]["conservados_mediana"]["hoy"],
              "terminos_conservados_mediana_manana": r["terminos"]["conservados_mediana"]["manana"]}
    for k, v in r["elegido"].items():
        params[f"l1_ratio.{k}"] = v["l1_ratio"]
        params[f"alpha.{k}"] = v["alpha"]
    huella = digest(json.dumps(dict(modelo=r["modelo"], metricas=metricas, params=params), sort_keys=True).encode())
    exp_id = _experimento(client, EXPERIMENTO_MODELOS)
    nombre = f"{r['modelo']} (comparador · evidencia F2c)"
    tags = {"tipo": "comparador", "modelo": r["modelo"], "modo": "real", "familia": r["modelo"],
            "huella": huella, "evidencia": Path(evidencia).as_posix(),
            "origen": "importado de la evidencia versionada",
            "mlflow.note.content": "Comparador a la vista: una regresión ElasticNet por horizonte con 23 variables al "
                                   "corte y sus términos de 2.º grado. Se muestra junto a SARIMAX y LightGBM, no es "
                                   "la curva oficial ni alerta; se mide contra la oficial con "
                                   "GET /api/sombra?modelo=ElasticNet (entrenamiento/entrenar_elasticnet.py)."}
    previa = _existente(client, exp_id, huella)
    if previa is not None:
        for k, v in {**tags, "mlflow.runName": nombre}.items():
            if previa.data.tags.get(k) != v:
                client.set_tag(previa.info.run_id, k, v)
        return previa.info.run_id, False
    from mlflow.utils.time import get_current_time_millis
    return _corrida(client, exp_id, nombre, get_current_time_millis(), tags, params, metricas), True


def importar_evidencia(client, root):
    """Importa la evidencia versionada; un fallo aquí no impide activar los modelos."""
    try:
        base = importar_linea_base(client, root)
        if base:
            print(f"{LINEA_BASE}: {'importada' if base[1] else 'ya estaba'} ({base[0]})", flush=True)
        persistencia = importar_persistencia(client, root)
        if persistencia:
            print(f"Persistencia amortiguada: {'importada' if persistencia[1] else 'ya estaba'} ({persistencia[0]})", flush=True)
        retador = importar_retador(client, root)
        if retador:
            print(f"Evidencia del comparador ElasticNet: {'importada' if retador[1] else 'ya estaba'} ({retador[0]})", flush=True)
        hechas = importar_evaluaciones_llm(client, root)
        nuevas = sum(n for _, _, n in hechas)
        print(f"{EXPERIMENTO_ASISTENTE}: {len(hechas)} corridas de evaluación ({nuevas} nuevas)", flush=True)
    except Exception as exc:  # noqa: BLE001 - la evidencia es informativa; la activación sigue
        print(f"ADVERTENCIA: no se pudo importar la evidencia de evaluación: {exc!r}", file=sys.stderr, flush=True)


def _armar(client, ids, staging, temp, exigir=()):
    """Descarga las versiones ``ids`` ({familia: versión}), verifica su ficha y huella y arma en ``staging``
    la carpeta de una release (weights.json, next_weights.json, models/config.json, models/trees.model).
    ``temp`` es una carpeta de trabajo para las descargas. Una familia OPCIONAL que no pasa la verificación (o
    no se descarga) queda fuera con un aviso, salvo que esté en ``exigir``; las obligatorias siempre lanzan.
    Devuelve {familia: huella} de las familias que entran en la release."""
    import mlflow
    (staging/"models").mkdir(parents=True,exist_ok=True)
    fingerprints={}
    specs={}
    for name,v in ids.items():
        registered="Pulso-"+name
        try:
            mv=client.get_model_version(registered,v)
            dest=Path(temp)/name
            dest.mkdir()
            folder=Path(mlflow.artifacts.download_artifacts(artifact_uri=f"models:/{registered}/{v}",dst_path=str(dest)))
            info=read(folder/"ficha.json")
            fingerprint=digest(json.dumps(info,sort_keys=True).encode())
            if (info["formato"]!=1 or info["modelo"]!=name or hashes(name,folder)!=info["sha256"]
                    or fingerprint!=mv.tags.get("huella")):
                raise ValueError(f"Artefactos incompatibles en {registered} v{v}")
            if name=="ElasticNet":
                shutil.copyfile(folder/"elasticnet.json",staging/"models"/"elasticnet.json")
        except Exception as exc:
            if name in NAMES or name in exigir:
                raise
            (staging/"models"/"elasticnet.json").unlink(missing_ok=True)
            print(f"ADVERTENCIA: {registered} v{v} queda fuera de la release (opcional): {exc}",
                  file=sys.stderr,flush=True)
            continue
        fingerprints[name]=fingerprint
        if name=="Ridge":
            for key in FILES[name]:
                shutil.copyfile(folder/key,staging/key)
        elif name!="ElasticNet":
            specs[name]=read(folder/FILES[name][0])
            if name=="LightGBM":
                shutil.copyfile(folder/"trees.model",staging/"models"/"trees.model")
    sar,tree=specs["SARIMAX"],specs["LightGBM"]
    if any(sar[k]!=tree[k] for k in ("valid_from_hour","holiday_hours")):
        raise ValueError("SARIMAX y LightGBM requieren calendarios y vigencias compatibles.")
    write(staging/"models"/"config.json",{**sar,"winner":tree["winner"]})
    return fingerprints


def versiones_con(client, alias=ALIAS):
    """{familia: versión} con ``alias``: las tres obligatorias (si falta alguna, MLflow lanza el error) y
    las opcionales que lo tengan."""
    ids = {n:str(client.get_model_version_by_alias("Pulso-"+n,alias).version) for n in NAMES}
    for n in OPCIONALES:
        v = _version(client,n,alias)
        if v is not None:
            ids[n] = v
    return ids


def activate(client, releases):
    ids = versiones_con(client)
    releases.mkdir(parents=True,exist_ok=True)
    with tempfile.TemporaryDirectory(dir=releases) as temp:
        staging=Path(temp)/"release"
        fingerprints=_armar(client,ids,staging,temp)
        ids={n:v for n,v in ids.items() if n in fingerprints}   # sin las opcionales que quedaron fuera
        release_id=digest(json.dumps([ids,fingerprints],sort_keys=True).encode())
        manifest=dict(id=release_id,versions=ids)
        if not (releases/release_id).exists():
            staging.rename(releases/release_id)
    # El cambio del puntero es lo ÚLTIMO que puede fallar: la limpieza del temporal y la salida estándar van
    # antes, para que un error o una interrupción nunca dejen activa una release que quien llama cree fallida.
    pointer=releases/".active.json.tmp"
    write(pointer,manifest)
    print(json.dumps(manifest),flush=True)
    pointer.replace(releases/"active.json")


# --------------------------------------------------------------------------- reentrenamiento (F7d)
# Los candidatos que produce el servicio entrenador (entrenador.py) se registran como versiones nuevas
# de Pulso-<familia> con el MISMO formato que publish()/stage(), de modo que activate() las materializa
# sin cambios. Ninguna versión candidata llega a producción sola: la promueve una persona.
CANDIDATO = "candidato"
ANTERIOR = "anterior"
ALIASES = (ALIAS, CANDIDATO, ANTERIOR)
PAR = ("SARIMAX", "LightGBM")   # comparten calendario y vigencia: se registran y promueven juntos
EXPERIMENTO_REENTRENAMIENTO = "Pulso - Reentrenamiento"


def materializar(client, destino, alias=ALIAS):
    """Arma en ``destino`` (carpeta nueva o vacía) los artefactos de las versiones con ``alias`` de las tres
    familias (y del ElasticNet si lo tiene), con el layout de una release (lo que lee
    reentrenamiento.cargar_artefactos). Devuelve {familia: versión}."""
    ids=versiones_con(client,alias)
    with tempfile.TemporaryDirectory() as temp:
        incluidas=_armar(client,ids,Path(destino),temp)
    return {n:v for n,v in ids.items() if n in incluidas}


def _numero(v):
    import math
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


def decisiones_de(informe):
    """{"Ridge","SARIMAX","LightGBM","ElasticNet","par"} -> "apto" | "no_apto", del informe de reentrenamiento.evaluar
    (claves «decisiones» {familia: decisión} y «decision_par»).

    Es conservador: una familia sin decisión (o con otro valor) es «no_apto», y el par SARIMAX+LightGBM es
    «apto» solo si ambas lo son y la decisión del par, si el informe la trae, también lo es."""
    crudo=informe.get("decisiones") or {}
    out={n:("apto" if crudo.get(n)=="apto" else "no_apto") for n in FAMILIAS}
    par=informe.get("decision_par","apto")
    out["par"]="apto" if out["SARIMAX"]==out["LightGBM"]=="apto" and par=="apto" else "no_apto"
    return out


MEDIDAS_EVAL=("mae_candidato","mae_operativo","dm_p","n")


def metricas_eval(informe):
    """Métricas de la evaluación para MLflow: eval.<familia>.<escenario>.<medida> con medida en
    MEDIDAS_EVAL, leídas de informe["familias"][familia]["escenarios"][escenario] (reentrenamiento.evaluar).
    Solo valores finitos: MLflow no admite NaN y el informe trae None donde no hubo pares."""
    out={}
    for familia,datos in (informe.get("familias") or {}).items():
        for escenario,m in ((datos or {}).get("escenarios") or {}).items():
            for medida in MEDIDAS_EVAL:
                if _numero((m or {}).get(medida)):
                    out[f"eval.{familia}.{escenario}.{medida}"]=float(m[medida])
    return out


MEDIDAS_VS_OFICIAL=("mae_elasticnet","mae_ridge","diferencia_mae","dm_p","n")


def metricas_vs_oficial(informe):
    """ElasticNet frente a la Ridge oficial, los dos entrenados con el mismo corte y medidos en los mismos
    pares (informe["elasticnet_vs_oficial"], de reentrenamiento.evaluar), como métricas de MLflow:
    vs_oficial.ElasticNet.<escenario>.<medida> con medida en MEDIDAS_VS_OFICIAL. Diferencia negativa: el
    ElasticNet es mejor. Es la evidencia que se acumula corrida a corrida para decidir si algún día
    reemplaza a la Ridge; el reentrenamiento no decide nada con ella."""
    out={}
    for escenario,m in ((informe.get("elasticnet_vs_oficial") or {}).get("escenarios") or {}).items():
        for medida in MEDIDAS_VS_OFICIAL:
            if _numero((m or {}).get(medida)):
                out[f"vs_oficial.ElasticNet.{escenario}.{medida}"]=float(m[medida])
    return out


def _dato(informe, *claves, defecto=None):
    """Primer valor presente entre ``claves`` en el informe o en su sección «metadatos»."""
    for fuente in (informe, informe.get("metadatos") or {}):
        for k in claves:
            if fuente.get(k) is not None:
                return fuente[k]
    return defecto


def _ventana(informe):
    v=_dato(informe,"ventana","ventana_evaluacion")
    if isinstance(v,dict):
        return v.get("dias",json.dumps(v,sort_keys=True,ensure_ascii=False))
    return v


def datos_corrida(informe):
    """Datos de la corrida que identifican al candidato (van a params de MLflow y a la ficha)."""
    datos=dict(motivo=_dato(informe,"motivo",defecto="manual"), corte=_dato(informe,"corte"),
               ventana=_ventana(informe), horas=_dato(informe,"horas","n_horas"),
               sha256_datos=_dato(informe,"sha256_datos","sha256"),
               fin_entrenamiento=_dato(informe,"fin_entrenamiento"), corrida=_dato(informe,"corrida"))
    return {k:(v if isinstance(v,(int,float,str)) else str(v)) for k,v in datos.items() if v is not None}


def registrar_corrida(client, informe):
    """Crea (sin terminar) la corrida del reentrenamiento en «Pulso - Reentrenamiento»: params de los
    datos, métricas de la evaluación (y del ElasticNet frente a la Ridge oficial), tags decision.<familia> y
    el informe como artefacto. Devuelve el run_id."""
    from mlflow.entities import Metric, Param, RunTag
    from mlflow.utils.time import get_current_time_millis
    datos=datos_corrida(informe)
    exp_id=_experimento(client,EXPERIMENTO_REENTRENAMIENTO)
    dec=decisiones_de(informe)
    tags={"tipo":"reentrenamiento","motivo":str(datos.get("motivo")),"corte":str(datos.get("corte")),
          **{f"decision.{k}":v for k,v in dec.items()}}
    if "corrida" in datos:
        tags["corrida"]=str(datos["corrida"])
    run=client.create_run(exp_id,run_name=f"{datos.get('motivo')} · corte {datos.get('corte')}",tags=tags)
    rid=run.info.run_id
    ahora=get_current_time_millis()
    params={k:v for k,v in datos.items() if k!="corrida"}
    metricas={**metricas_eval(informe),**metricas_vs_oficial(informe)}
    client.log_batch(rid,metrics=[Metric(k,v,ahora,0) for k,v in sorted(metricas.items())],
                     params=[Param(k,str(v)) for k,v in params.items()],
                     tags=[RunTag(k,v) for k,v in tags.items()])
    client.log_dict(rid,informe,"informe.json")
    return rid


def _ficha(name, folder, informe, catalogo):
    item=catalogo.get("modelos",{}).get(name,{})
    metricas={}
    for clave,v in metricas_eval(informe).items():
        _,familia,escenario,medida=clave.split(".")
        if familia==name:
            metricas[f"evaluacion.{medida}.{escenario}"]=v
    # Sin el id de la corrida: la huella identifica el contenido (datos, corte, artefactos y métricas), así
    # que un reintento de la misma corrida reutiliza la versión ya registrada en vez de duplicarla.
    datos={k:v for k,v in datos_corrida(informe).items() if k!="corrida"}
    if name=="ElasticNet":
        item=dict(parametros=parametros_elasticnet(read(folder/"elasticnet.json")),uso=USO_ELASTICNET)
    return dict(metricas=metricas, parametros=item.get("parametros",{}), sha256=hashes(name,folder),
                uso=item.get("uso","Candidato de reentrenamiento"), datos=datos, modelo=name, formato=1)


def registrar_candidato(client, carpeta_artefactos, informe, run_id=None):
    """Registra el candidato de un reentrenamiento.

    ``carpeta_artefactos`` tiene el layout de reentrenamiento.escribir_artefactos (weights.json,
    next_weights.json, models/config.json, models/trees.model y, si lo trae, models/elasticnet.json). Crea
    la corrida del reentrenamiento (o usa ``run_id``) y, solo para las familias aptas —Ridge si su decisión
    es «apto»; SARIMAX y LightGBM juntos si el par es «apto»; ElasticNet si es «apto» y la carpeta trae sus
    pesos—, una versión de Pulso-<familia> con los mismos artefactos que stage()
    (FILES + ficha.json + MLmodel), tag «huella» = sha256 de la ficha (como publish), tags origen, corte y
    corrida, y el alias «candidato». No toca «operativo». Devuelve {run_id, versiones, decisiones}."""
    from mlflow.exceptions import MlflowException
    from mlflow.models import Model
    carpeta=Path(carpeta_artefactos)
    dec=decisiones_de(informe)
    aptos=[n for n in FAMILIAS if dec["par" if n in PAR else n]=="apto"
           and (n in NAMES or (carpeta/"models"/FILES[n][0]).exists())]
    datos=datos_corrida(informe)
    catalogo_ruta=ROOT/"models"/"benchmark_mlflow.json"
    catalogo=read(catalogo_ruta) if catalogo_ruta.exists() else {}
    rid=run_id or registrar_corrida(client,informe)
    versiones={}
    try:
        # «candidato» es el veredicto de la corrida más reciente: una familia que esta corrida declara no
        # apta no conserva el candidato de una corrida anterior (que nadie revisó contra los datos nuevos).
        for name in FAMILIAS:
            if name not in aptos:
                try:
                    if CANDIDATO in client.get_registered_model("Pulso-"+name).aliases:
                        client.delete_registered_model_alias("Pulso-"+name,CANDIDATO)
                except MlflowException as exc:
                    if exc.error_code!="RESOURCE_DOES_NOT_EXIST":
                        raise
        for name in aptos:
            registered="Pulso-"+name
            with tempfile.TemporaryDirectory() as temp:
                folder=Path(temp)
                stage(name,folder,carpeta)
                info=_ficha(name,folder,informe,catalogo)
                fingerprint=digest(json.dumps(info,sort_keys=True).encode())
                try:
                    client.create_registered_model(registered,description=info["uso"])
                except MlflowException as exc:
                    if exc.error_code!="RESOURCE_ALREADY_EXISTS":
                        raise
                previas=client.search_model_versions(f"name = '{registered}' AND tags.huella = '{fingerprint}'")
                if previas:
                    version=previas[0]
                else:
                    ruta=f"candidato/{name}"
                    write(folder/"ficha.json",info)
                    model=Model(run_id=rid,artifact_path=ruta)
                    model.add_flavor("pulso",formato=1,familia=name)
                    model.save(str(folder/"MLmodel"))
                    client.log_artifacts(rid,str(folder),ruta)
                    fuente=client.get_run(rid).info.artifact_uri.rstrip("/")+"/"+ruta
                    tags={"huella":fingerprint,"origen":"reentrenamiento","corte":str(datos.get("corte")),
                          "corrida":str(datos.get("corrida"))}
                    version=client.create_model_version(registered,fuente,run_id=rid,tags=tags)
                client.set_registered_model_alias(registered,CANDIDATO,version.version)
                versiones[name]=str(version.version)
        client.set_tag(rid,"versiones_candidato",json.dumps(versiones,sort_keys=True))
        client.set_terminated(rid)
    except Exception:
        client.set_terminated(rid,"FAILED")
        raise
    return dict(run_id=rid,versiones=versiones,decisiones=dec)


def _version(client, name, alias):
    """Versión (str) con ese alias en Pulso-<name>, o None si el alias (o el modelo registrado) no existe."""
    from mlflow.exceptions import MlflowException
    try:
        aliases=client.get_registered_model("Pulso-"+name).aliases
    except MlflowException as exc:
        if exc.error_code!="RESOURCE_DOES_NOT_EXIST":
            raise
        return None
    return str(aliases[alias]) if alias in aliases else None


def _spec(client, name, version):
    """seasonal.json / tree.json (calendario y vigencia) de una versión de SARIMAX o LightGBM."""
    import mlflow
    with tempfile.TemporaryDirectory() as temp:
        folder=Path(mlflow.artifacts.download_artifacts(artifact_uri=f"models:/Pulso-{name}/{version}",
                                                        dst_path=temp))
        spec=read(folder/FILES[name][0])
    return {k:spec[k] for k in ("valid_from_hour","holiday_hours")}


def _modelos(modelos):
    lista=[m.strip() for m in (modelos.split(",") if isinstance(modelos,str) else modelos) if m.strip()]
    desconocidos=[m for m in lista if m not in FAMILIAS]
    if not lista or desconocidos:
        raise ValueError(f"Modelos inválidos {desconocidos or lista}; use {','.join(FAMILIAS)}.")
    return [n for n in FAMILIAS if n in lista]


def _par_compatible(client, modelos, nuevo, accion):
    """Si se mueve solo uno del par SARIMAX+LightGBM, su versión ``nuevo[name]`` debe tener el mismo
    calendario y vigencia que la versión operativa del otro (activate lo exige)."""
    pedidos=[n for n in PAR if n in modelos]
    if len(pedidos)!=1:
        return
    solo=pedidos[0]
    otro=PAR[1-PAR.index(solo)]
    actual=_version(client,otro,ALIAS)
    if actual is None or _spec(client,solo,nuevo[solo])!=_spec(client,otro,actual):
        raise ValueError(f"No se puede {accion} solo {solo}: SARIMAX y LightGBM comparten calendario y "
                         f"vigencia y la versión {nuevo[solo]} de {solo} no es compatible con la operativa "
                         f"de {otro}. Use --modelos SARIMAX,LightGBM.")


def _mover(client, cambios, releases):
    """Aplica {familia: {alias: versión|None}}, materializa la release y, si algo falla, devuelve los
    alias a como estaban (la release activa no cambia porque activate solo mueve el puntero al final).

    1. Antes de tocar un alias se arma y valida en una carpeta temporal la release de destino (descarga,
       ficha, huella y compatibilidad del par): un destino imposible no mueve nada.
    2. Cada alias se mueve solo si sigue donde estaba al leerlo; un «candidato» que el entrenador registró
       mientras tanto no se borra.
    3. Ante cualquier interrupción (también Ctrl+C o SIGTERM) se deshacen los alias movidos, cada uno solo
       si conserva el valor que puso esta función. Si el propio rollback falla se avisa con el estado
       esperado para repararlo a mano y se relanza el error original."""
    antes={n:{a:_version(client,n,a) for a in ALIASES} for n in cambios}
    destino={n:_version(client,n,ALIAS) for n in NAMES}
    destino.update({n:v for n in OPCIONALES if (v:=_version(client,n,ALIAS)) is not None})
    destino.update({n:al[ALIAS] for n,al in cambios.items() if ALIAS in al})
    if any(v is None for v in destino.values()):
        raise ValueError(f"Falta una versión «{ALIAS}» para armar la release: {destino}")
    releases.mkdir(parents=True,exist_ok=True)
    with tempfile.TemporaryDirectory(dir=releases) as temp:
        # Las familias que se mueven deben pasar la verificación aunque sean opcionales.
        incluidas=_armar(client,destino,Path(temp)/"release",temp,exigir=cambios)

    hechos=[]   # (familia, alias, valor anterior, valor puesto)

    def mover(n,a,v):
        actual=_version(client,n,a)
        if actual!=antes[n][a]:
            raise RuntimeError(f"El alias «{a}» de Pulso-{n} cambió durante la operación "
                               f"({antes[n][a]} -> {actual}); vuelva a intentarlo.")
        if v==actual:
            return
        if a==CANDIDATO and v is None and actual!=cambios[n].get(ALIAS):
            return                    # el candidato ya es otra versión (registrada después): se conserva
        if v is None:
            client.delete_registered_model_alias("Pulso-"+n,a)
        else:
            client.set_registered_model_alias("Pulso-"+n,a,v)
        hechos.append((n,a,actual,v))

    try:
        for n,aliases in cambios.items():
            for a,v in aliases.items():
                mover(n,a,v)
        activate(client,releases)
    except BaseException:
        try:
            activa=read(releases/"active.json").get("versions")
        except Exception:  # noqa: BLE001 - sin puntero legible se deshace como siempre
            activa=None
        if activa=={n:str(destino[n]) for n in incluidas}:
            # La release de destino ya quedó activa (la interrupción llegó después del cambio del puntero):
            # los alias se dejan como están para que coincidan con lo que sirve Pulso.
            print("AVISO: la operación se interrumpió después de activar la release de destino; los alias "
                  "quedan como en la release activa.",file=sys.stderr,flush=True)
            raise
        pendientes=[]
        for n,a,previo,puesto in reversed(hechos):
            try:
                if _version(client,n,a)!=puesto:
                    continue          # otro proceso lo cambió después: no se pisa
                if previo is None:
                    client.delete_registered_model_alias("Pulso-"+n,a)
                else:
                    client.set_registered_model_alias("Pulso-"+n,a,previo)
            except BaseException as exc:  # noqa: BLE001 - se informa y se sigue deshaciendo
                pendientes.append(f"Pulso-{n} «{a}» -> {previo} ({exc!r})")
        if pendientes:
            print("ERROR: no se pudieron restaurar estos alias; corríjalos a mano: "+"; ".join(pendientes),
                  file=sys.stderr,flush=True)
        raise
    return {n:{a:_version(client,n,a) for a in ALIASES} for n in cambios}


def promover(client, modelos, releases):
    """Pone «anterior» = versión operativa actual y «operativo» = versión «candidato» (y quita el alias
    «candidato») para cada modelo pedido; luego activate(). SARIMAX y LightGBM se promueven juntos salvo
    que el candidato de uno sea compatible (calendario y vigencia) con el operativo del otro."""
    modelos=_modelos(modelos)
    nuevo={}
    for n in modelos:
        cand=_version(client,n,CANDIDATO)
        if cand is None:
            raise ValueError(f"Pulso-{n} no tiene versión «{CANDIDATO}».")
        if cand==_version(client,n,ALIAS):
            raise ValueError(f"Pulso-{n} v{cand} ya es la versión operativa.")
        nuevo[n]=cand
    _par_compatible(client,modelos,nuevo,"promover")
    cambios={n:{ANTERIOR:_version(client,n,ALIAS),ALIAS:nuevo[n],CANDIDATO:None} for n in modelos}
    return _mover(client,cambios,releases)


def revertir(client, modelos, releases):
    """Vuelve a la versión «anterior» de cada modelo pedido: «operativo» = anterior y «anterior» = la que
    era operativa (revertir dos veces deshace la reversión); luego activate()."""
    modelos=_modelos(modelos)
    nuevo={}
    for n in modelos:
        ant=_version(client,n,ANTERIOR)
        if ant is None:
            raise ValueError(f"Pulso-{n} no tiene versión «{ANTERIOR}».")
        nuevo[n]=ant
    _par_compatible(client,modelos,nuevo,"revertir")
    cambios={n:{ALIAS:nuevo[n],ANTERIOR:_version(client,n,ALIAS)} for n in modelos}
    return _mover(client,cambios,releases)


def candidatos(client):
    """Versiones candidato/operativo/anterior de cada familia con su corte, origen y métricas."""
    from mlflow.exceptions import MlflowException
    filas=[]
    for n in FAMILIAS:
        try:
            aliases=client.get_registered_model("Pulso-"+n).aliases
        except MlflowException:
            continue
        for a in ALIASES:
            if a not in aliases:
                continue
            mv=client.get_model_version("Pulso-"+n,str(aliases[a]))
            metricas={}
            if mv.run_id:
                try:
                    todas=client.get_run(mv.run_id).data.metrics
                    metricas={k:v for k,v in todas.items()
                              if k.startswith((f"eval.{n}.","prueba.mae_mw.","metodo.prueba.mae_mw."))}
                except MlflowException:
                    pass
            filas.append(dict(modelo=n,alias=a,version=str(mv.version),corte=mv.tags.get("corte"),
                              origen=mv.tags.get("origen","publicación inicial"),corrida=mv.tags.get("corrida"),
                              run_id=mv.run_id,metricas=dict(sorted(metricas.items()))))
    return filas


if __name__=="__main__":
    from filelock import FileLock
    from mlflow.tracking import MlflowClient
    parser=argparse.ArgumentParser(description="Registro MLflow de Pulso: publicar, activar, promover y revertir.")
    parser.add_argument("accion",nargs="?",default="inicializar",
                        choices=["inicializar","activar","promover","revertir","candidatos"])
    parser.add_argument("--directorio",type=Path,default=ROOT)
    parser.add_argument("--modelos",help="familias separadas por coma (promover/revertir), p. ej. Ridge, "
                                         "SARIMAX,LightGBM o ElasticNet (el comparador)")
    args=parser.parse_args()
    if args.accion in ("promover","revertir") and not args.modelos:
        parser.error(f"{args.accion} requiere --modelos")
    if args.accion=="candidatos" and not os.environ.get("PULSO_RELEASES_DIR"):
        print(json.dumps(candidatos(MlflowClient()),ensure_ascii=False,indent=1))
        raise SystemExit(0)
    releases=Path(os.environ["PULSO_RELEASES_DIR"])
    releases.mkdir(parents=True,exist_ok=True)
    with FileLock(str(releases/".registro.lock"),timeout=180):
        client=MlflowClient()
        if args.accion=="candidatos":
            print(json.dumps(candidatos(client),ensure_ascii=False,indent=1))
        elif args.accion in ("promover","revertir"):
            try:
                hecho=(promover if args.accion=="promover" else revertir)(client,args.modelos,releases)
            except ValueError as exc:
                print(f"ERROR: {exc}",file=sys.stderr,flush=True)
                raise SystemExit(1)
            print(json.dumps(hecho,ensure_ascii=False),flush=True)
        else:
            if args.accion=="inicializar":
                publish(client,args.directorio)
            activate(client,releases)
            if args.accion=="inicializar":
                importar_evidencia(client,args.directorio)
