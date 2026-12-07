"""Persistencia amortiguada: la referencia ingenua de la tabla comparativa.

Responde a «¿y contra una referencia simple?». El pronóstico arrastra el desvío del último cierre y lo
amortigua con el horizonte:

    pronóstico(t) = programa(t) + φ(lead) · (real − programa) del último cierre

con un φ por horizonte (lead 1..48), ajustado por mínimos cuadrados sin intercepto. No usa clima, hora
ni calendario. Sin programa para el objetivo no pronostica («mañana preliminar» queda sin valor, como
la Ridge).

Mismo protocolo que los demás modelos (``protocolo.py``): mismos pares emisión–objetivo, validación en
tres bloques con entrenamiento creciente y una prueba con los φ fijados al 31/10/2026. Cada φ se ajusta
solo con pares cuyo objetivo cerró antes del inicio del bloque.

Con ``--controles`` (por defecto al ejecutar) reproduce además la Ridge, el SARIMAX y el LightGBM de
producción con las funciones rápidas de ``reproducir.py`` en una carpeta temporal y compara con
Diebold-Mariano (valor p del protocolo y con la corrección de muestra pequeña de
Harvey-Leybourne-Newbold, t de Student con T − 1 grados de libertad).

No modifica artefactos de producción ni la evidencia de F2: solo escribe
``entrenamiento/resultados/persistencia.json``.

Uso:
    python entrenamiento/persistencia.py                 # calcula, compara y guarda el resultado
    python entrenamiento/persistencia.py --mlflow URI    # además lo registra en MLflow
URI de ejemplo: ``sqlite:///mlflow.db`` (local) o ``http://localhost:5000`` (Compose).
"""
from __future__ import annotations

import argparse
import json
import math
import sys
import tempfile
from pathlib import Path

import numpy as np

AQUI = Path(__file__).resolve().parent
RAIZ = AQUI.parent
for _p in (str(AQUI), str(RAIZ)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import protocolo as P  # noqa: E402

NOMBRE = "Persistencia amortiguada"
RESULTADO = AQUI / "resultados" / "persistencia.json"
SCOPES = ("siguiente", "hoy", "manana_programa")          # los escenarios con programa
LEADS = range(1, 49)
CONTROLES = {"Ridge": "ridge", "SARIMAX": "sarimax", "LightGBM": "lightgbm"}   # nombre -> paso de reproducir.py
DEFINICION = ("pronóstico = programa(t) + φ(lead) · (real − programa) del último cierre; un φ por horizonte "
              "(lead 1..48), mínimos cuadrados sin intercepto con objetivos anteriores al bloque; sin "
              "programa para el objetivo no pronostica")


def ajustar(d: P.Datos, pr: P.Pares, entrenamiento: np.ndarray) -> np.ndarray:
    """φ por lead (índice 1..48; el 0 no se usa) con los pares de ``entrenamiento`` que tienen programa."""
    desvio = d.actual - d.program
    x, y = desvio[pr.last], desvio[pr.target]
    phi = np.zeros(49)
    for lead in LEADS:
        s = entrenamiento & pr.plan & (pr.lead == lead)
        phi[lead] = float(x[s] @ y[s] / (x[s] @ x[s]))
    return phi


def error(d: P.Datos, pr: P.Pares, phi: np.ndarray) -> np.ndarray:
    """pronóstico − real por par del protocolo; NaN donde no hay programa para el objetivo."""
    desvio = d.actual - d.program
    pred = d.program[pr.target] + phi[pr.lead] * desvio[pr.last]
    return np.where(pr.plan, pred - d.actual[pr.target], np.nan)


def por_bloque(d: P.Datos, pr: P.Pares):
    """([φ de cada bloque], [errores de cada bloque]): cada bloque con su propio ajuste anterior."""
    phis = [ajustar(d, pr, P.bloque(pr, b)[0]) for b in range(4)]
    return phis, [error(d, pr, phi) for phi in phis]


def _red(m: dict) -> dict:
    return {s: dict(n=m[s]["n"], mae=round(m[s]["mae"], 4), bias=round(m[s]["bias"], 4),
                    rmse=round(m[s]["rmse"], 4)) for s in SCOPES}


def evaluar(pr: P.Pares, masks: dict, errores: list) -> dict:
    """{validacion: {bloque_0..2, acumulada}, prueba} a partir de los errores de los 4 bloques."""
    por = {b: P.metricas(errores[b], masks, P.bloque(pr, b)[1]) for b in range(4)}
    return dict(validacion=dict({f"bloque_{b}": _red(por[b]) for b in P.VALIDATION},
                                acumulada=_red(P.agrupar({b: por[b] for b in P.VALIDATION}))),
                prueba=_red(por[P.TEST]))


def dm(pr: P.Pares, masks: dict, sel: np.ndarray, e1: np.ndarray, e2: np.ndarray) -> dict:
    """Diebold-Mariano del protocolo y valor p con la corrección HLN (dos rezagos). Negativo: e1 es mejor."""
    from ridge_v2 import _t_acumulada      # t de Student con la biblioteca estándar (la del servicio)
    out = {}
    for s in SCOPES:
        m = masks[s] & sel & np.isfinite(e1) & np.isfinite(e2)
        dif, est, p = P.diebold_mariano(e1[m], e2[m], pr.origin[m])
        dias = len(np.unique(pr.origin[m] // 24))
        factor = math.sqrt((dias + 1 - 6 + 6 / dias) / dias)
        out[s] = dict(dif_media_mw=round(dif, 4), estadistico=round(est, 4), p_valor=round(p, 6),
                      p_valor_hln=round(2 * (1 - _t_acumulada(abs(est * factor), dias - 1)), 6), jornadas=dias)
    return out


def controles(pr: P.Pares, masks: dict, sel: np.ndarray) -> dict:
    """Errores de prueba de la Ridge, el SARIMAX y el LightGBM de producción, reproducidos con las
    funciones rápidas de ``reproducir.py`` en una carpeta temporal (nada se escribe en el repositorio)."""
    import reproducir
    out = {}
    with tempfile.TemporaryDirectory() as tmp:
        destino = Path(tmp)
        for nombre, paso in CONTROLES.items():
            reproducir.paso_rapido(paso, destino)
            # Cerrar el .npz antes de borrar la carpeta: en Windows un archivo abierto no se puede borrar.
            with np.load(destino / "resultados" / f"{paso}_errores_base.npz") as z:
                out[nombre] = z["base"].astype(float)
    for (nombre, scope), ref in P.REFERENCIAS_MAE.items():
        if nombre in out:
            mae = P.metricas(out[nombre], masks, sel)[scope]["mae"]
            assert abs(mae - ref) < 0.005, f"El control {nombre} no reproduce {ref} en {scope}: {mae:.4f}"
    return out


def calcular(con_controles: bool = True) -> dict:
    d = P.cargar()
    pr = P.pares(d.n)
    masks = pr.scope_masks()
    sel = P.bloque(pr, P.TEST)[1]
    phis, errores = por_bloque(d, pr)
    amm = np.where(pr.plan, d.program[pr.target], d.week[pr.target]) - d.actual[pr.target]
    m_amm = P.metricas(amm, masks, sel)
    assert abs(m_amm["siguiente"]["mae"] - P.REFERENCIAS_MAE[("AMM", "siguiente")]) < 0.005, m_amm["siguiente"]
    metricas = evaluar(pr, masks, errores)
    doc = dict(
        modelo=NOMBRE, rol="línea base", definicion=DEFINICION,
        datos=dict(sha256=d.sha256, horas=d.n),
        phi=dict(entrenado_hasta="2026-10-31", por_lead={str(l): round(float(phis[P.TEST][l]), 6) for l in LEADS}),
        metricas=metricas,
        referencias=dict(prueba={"AMM / mediana": _red(m_amm)}))
    if con_controles:
        otros = controles(pr, masks, sel)
        e = errores[P.TEST]
        for nombre, err in otros.items():
            doc["referencias"]["prueba"][nombre] = _red(P.metricas(err, masks, sel))
        doc["diebold_mariano_prueba"] = dict(
            vs_amm=dm(pr, masks, sel, e, amm),
            **{f"vs_{nombre.lower()}": dm(pr, masks, sel, e, err) for nombre, err in otros.items()})
        ridge = doc["referencias"]["prueba"]["Ridge"]
        doc["aporte_de_ridge_sobre_la_persistencia_mw"] = {
            s: round(ridge[s]["mae"] - metricas["prueba"][s]["mae"], 4) for s in SCOPES}
    doc["nota"] = ("Referencia sin clima, hora ni calendario. La prueba de noviembre ya se había usado para elegir "
                   "los modelos de producción; esta referencia no se eligió con ella (no tiene hiperparámetros).")
    return doc


def registrar(uri: str, doc: dict) -> None:
    """Corrida propia en el MLflow local, junto a las de ``comparar_y_registrar.py``."""
    import subprocess
    import mlflow
    mlflow.set_tracking_uri(uri)
    mlflow.set_experiment("Pulso - Entrenamiento de modelos")
    try:
        commit = subprocess.run(["git", "rev-parse", "--short", "HEAD"], capture_output=True,
                                text=True, cwd=P.ROOT).stdout.strip() or "sin-commit"
    except OSError:
        commit = "sin-git"
    with mlflow.start_run(run_name=NOMBRE):
        mlflow.set_tags({"familia": NOMBRE, "commit": commit, "protocolo": "entrenamiento/protocolo.py",
                         "sha256_csv": doc["datos"]["sha256"], "evidencia": "real (histórico AMM)",
                         "rol": "línea base"})
        mlflow.log_params({"fin_entrenamiento_prueba": "2026-10-31", "bloques": ",".join(P.BLOCKS),
                           **{f"phi.lead_{l}": doc["phi"]["por_lead"][str(l)] for l in (1, 6, 12, 24, 48)}})
        for scope, v in doc["metricas"]["prueba"].items():
            mlflow.log_metric(f"prueba.base.mae_mw.{scope}", v["mae"])
            mlflow.log_metric(f"prueba.base.bias_mw.{scope}", v["bias"])
            mlflow.log_metric(f"prueba.base.n.{scope}", v["n"])
        for scope, v in doc["metricas"]["validacion"]["acumulada"].items():
            mlflow.log_metric(f"validacion.base.mae_mw.{scope}", v["mae"])
        mlflow.log_artifact(str(RESULTADO))
        mlflow.log_artifact(str(Path(__file__).resolve()))


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--mlflow", help="URI de seguimiento de MLflow")
    parser.add_argument("--sin-controles", action="store_true",
                        help="No reproduce Ridge, SARIMAX y LightGBM (sin Diebold-Mariano frente a ellos)")
    parser.add_argument("--no-guardar", action="store_true", help="Solo muestra; no escribe el resultado")
    args = parser.parse_args(argv)
    doc = calcular(not args.sin_controles)
    print("Prueba final · MAE en MW")
    filas = {NOMBRE: doc["metricas"]["prueba"], **doc["referencias"]["prueba"]}
    print(f"{'':26}" + "".join(f"{s:>18}" for s in SCOPES))
    for nombre, m in filas.items():
        print(f"{nombre:26}" + "".join(f"{m[s]['mae']:>18.2f}" for s in SCOPES))
    for clave, prueba in doc.get("diebold_mariano_prueba", {}).items():
        print(clave, {s: (v["dif_media_mw"], v["p_valor_hln"]) for s, v in prueba.items()})
    if not args.no_guardar:
        RESULTADO.write_text(json.dumps(doc, ensure_ascii=False, indent=1) + "\n", encoding="utf8", newline="\n")
        print("Guardado en", RESULTADO.relative_to(RAIZ).as_posix())
    if args.mlflow:
        registrar(args.mlflow, doc)
        print("Registrado en", args.mlflow)
    return 0


if __name__ == "__main__":
    sys.exit(main())
