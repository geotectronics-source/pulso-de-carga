"""Compara Ridge, SARIMAX y LightGBM en la prueba final y registra los experimentos en MLflow.

Lee los errores por par (pronóstico − real) que guarda cada script de entrenamiento en
``entrenamiento/resultados/<modelo>_errores_prueba.npz`` (arreglos ``base`` y ``mejor`` alineados
con ``protocolo.pares``) y los resúmenes ``<modelo>.json``.

Uso:
    python entrenamiento/comparar_y_registrar.py                 # tabla + Diebold-Mariano
    python entrenamiento/comparar_y_registrar.py --mlflow URI    # además registra en MLflow
URI de ejemplo: ``sqlite:///mlflow.db`` (local) o ``http://localhost:5000`` (Compose).
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from itertools import combinations
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
import protocolo as P  # noqa: E402

RES = Path(__file__).resolve().parent / "resultados"
MODELOS = {"Ridge": "ridge", "SARIMAX": "sarimax", "LightGBM": "lightgbm", "Ridge v2": "ridge_v2"}
SCRIPTS = {"ridge": "ridge.py", "sarimax": "sarimax.py", "lightgbm": "lightgbm_busqueda.py",
           "ridge_v2": "entrenar_ridge_v2.py"}
ROL = {"Ridge v2": "retador en sombra"}


def cargar_errores():
    d = P.cargar()
    pr = P.pares(d.n)
    masks = pr.scope_masks()
    _, test = P.bloque(pr, P.TEST)
    base = np.where(pr.plan, d.program[pr.target], d.week[pr.target])
    errores = {"AMM / mediana": {"base": base - d.actual[pr.target]}}
    for nombre, archivo in MODELOS.items():
        path = RES / f"{archivo}_errores_prueba.npz"
        if path.exists():
            z = np.load(path)
            errores[nombre] = {k: z[k].astype(float) for k in ("base", "mejor")}
            if "extendido" in z:      # Ridge v2: experimento extendido de ridge.py (retador en sombra)
                errores["Ridge v2"] = {"base": z["extendido"].astype(float)}
    return d, pr, masks, test, errores


def tabla(pr, masks, test, errores):
    filas = []
    for nombre, variantes in errores.items():
        for variante, e in variantes.items():
            m = P.metricas(e, masks, test)
            filas.append((nombre, variante, {s: m[s] for s in P.SCOPES}))
    return filas


def dm(pr, masks, test, errores, variante="base"):
    """Diebold-Mariano por escenario entre cada par de modelos (mismos pares evaluados).

    ``variante="base"`` compara los pesos en producción (y Ridge v2 tal como corre en sombra);
    ``"mejor"`` compara los candidatos compatibles elegidos en validación."""
    out = []
    nombres = [n for n in errores if n != "AMM / mediana"]
    candidatos = {n: errores[n].get(variante, errores[n]["base"]) for n in nombres}
    candidatos["AMM / mediana"] = errores["AMM / mediana"]["base"]
    for scope in P.SCOPES:
        sel = masks[scope] & test
        for a, b in combinations(candidatos, 2):
            ea, eb = candidatos[a][sel], candidatos[b][sel]
            ok = np.isfinite(ea) & np.isfinite(eb)
            if ok.sum() < 100:
                continue
            diff, stat, p = P.diebold_mariano(ea[ok], eb[ok], pr.origin[sel][ok])
            out.append(dict(scope=scope, a=a, b=b, n=int(ok.sum()), dif_mae_mw=diff, dm=stat, p=p))
    return out


def registrar(uri, filas, pruebas, d):
    import mlflow
    mlflow.set_tracking_uri(uri)
    mlflow.set_experiment("Pulso - Entrenamiento de modelos")
    try:
        commit = subprocess.run(["git", "rev-parse", "--short", "HEAD"], capture_output=True,
                                text=True, cwd=P.ROOT).stdout.strip() or "sin-commit"
    except OSError:
        commit = "sin-git"
    for nombre, archivo in MODELOS.items():
        path = RES / f"{archivo}.json"
        if not path.exists():
            continue
        resumen = json.loads(path.read_text(encoding="utf8"))
        with mlflow.start_run(run_name=nombre):
            mlflow.set_tags({"familia": nombre, "commit": commit, "protocolo": "entrenamiento/protocolo.py",
                             "sha256_csv": d.sha256, "evidencia": "real (histórico AMM)",
                             "rol": ROL.get(nombre, "producción + candidato")})
            mlflow.log_params({"fin_entrenamiento_prueba": "2026-10-31",
                               "bloques": ",".join(P.BLOCKS)})
            for fila_nombre, variante, met in filas:
                if fila_nombre != nombre:
                    continue
                for scope, v in met.items():
                    if v["n"]:
                        mlflow.log_metric(f"prueba.{variante}.mae_mw.{scope}", v["mae"])
                        mlflow.log_metric(f"prueba.{variante}.bias_mw.{scope}", v["bias"])
                        mlflow.log_metric(f"prueba.{variante}.n.{scope}", v["n"])
            mlflow.log_artifact(str(path))
            script = P.ROOT / "entrenamiento" / SCRIPTS[archivo]
            if script.exists():
                mlflow.log_artifact(str(script))
            candidatos = P.ROOT / "entrenamiento" / "candidatos" / archivo
            if candidatos.exists():
                mlflow.log_artifacts(str(candidatos), "candidato")
            if nombre == "Ridge v2":
                registrar_sombra(mlflow, resumen)
    with mlflow.start_run(run_name="Diebold-Mariano"):
        mlflow.set_tags({"tipo": "comparación", "commit": commit, "variante": "pesos en producción"})
        path = RES / "diebold_mariano.json"
        path.write_text(json.dumps(pruebas, ensure_ascii=False, indent=2), encoding="utf8")
        mlflow.log_artifact(str(path))


def registrar_sombra(mlflow, resumen):
    """Registra los pesos en sombra como ``Pulso-Ridge-v2`` con alias ``sombra`` (idempotente:
    una versión por huella SHA-256 de los pesos). El alias ``operativo`` de producción no cambia."""
    import hashlib
    import shutil
    import tempfile
    from mlflow.exceptions import MlflowException
    from mlflow.models import Model
    client = mlflow.MlflowClient()
    nombre = "Pulso-Ridge-v2"
    pesos = P.ROOT / "models" / "ridge_v2.json"
    huella = hashlib.sha256(pesos.read_bytes()).hexdigest()
    try:
        client.create_registered_model(nombre, description="Retador en sombra de la curva corregida "
                                       "(Ridge + 7 variables al corte). No se muestra ni alerta.")
    except MlflowException as exc:
        if exc.error_code != "RESOURCE_ALREADY_EXISTS":
            raise
    versiones = client.search_model_versions(f"name = '{nombre}' AND tags.huella = '{huella}'")
    if versiones:
        version = versiones[0]
    else:
        run = mlflow.active_run()
        with tempfile.TemporaryDirectory() as tmp:
            carpeta = Path(tmp)
            for f in ("ridge_v2.json", "feriados.json"):
                shutil.copyfile(P.ROOT / "models" / f, carpeta / f)
            modelo = Model(run_id=run.info.run_id, artifact_path="modelo")
            modelo.add_flavor("pulso", formato=1, familia="Ridge v2")
            modelo.save(str(carpeta / "MLmodel"))
            mlflow.log_artifacts(str(carpeta), "modelo")
        version = client.create_model_version(nombre, mlflow.get_artifact_uri("modelo"),
                                              run_id=run.info.run_id, tags={"huella": huella})
    client.set_registered_model_alias(nombre, "sombra", version.version)
    print(f"{nombre} v{version.version} → alias sombra")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--mlflow", help="URI de seguimiento de MLflow")
    args = parser.parse_args()
    d, pr, masks, test, errores = cargar_errores()
    filas = tabla(pr, masks, test, errores)
    print("Prueba final · MAE en MW (n)")
    print(f"{'modelo':16}{'variante':9}" + "".join(f"{s:>22}" for s in P.SCOPES))
    for nombre, variante, met in filas:
        celdas = "".join(f"{met[s]['mae']:>14.2f} ({met[s]['n']:>5})" if met[s]["n"] else f"{'—':>22}"
                         for s in P.SCOPES)
        print(f"{nombre:16}{variante:9}{celdas}")
    pruebas = dm(pr, masks, test, errores)
    print("\nDiebold-Mariano (pérdida absoluta por jornada de emisión; dif < 0 ⇒ el primero es mejor)")
    for t in pruebas:
        print(f"{t['scope']:18} {t['a']:>14} vs {t['b']:<14} dif={t['dif_mae_mw']:7.2f} MW  "
              f"DM={t['dm']:6.2f}  p={t['p']:.4f}")
    (RES / "comparacion_prueba.json").write_text(json.dumps(
        dict(tabla=[dict(modelo=n, variante=v, metricas=m) for n, v, m in filas], diebold_mariano=pruebas),
        ensure_ascii=False, indent=2), encoding="utf8")
    if args.mlflow:
        registrar(args.mlflow, filas, pruebas, d)
        print("Registrado en", args.mlflow)


if __name__ == "__main__":
    main()
