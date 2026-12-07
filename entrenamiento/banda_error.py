"""Banda de incertidumbre del pronóstico oficial (Ridge): percentiles del error por horizonte.

El tablero dibuja una sola curva por emisión. Este script mide cuánto se equivoca esa curva según lo
lejos que está la hora objetivo, para acompañarla con una banda:

    real esperado ∈ [pronóstico − p90, pronóstico − p10]      (error = pronóstico − real, en MW)

Protocolo (``protocolo.py``, mismos pares que los demás modelos):

* **Calibración** con los errores fuera de muestra de los tres bloques de validación (junio a
  octubre de 2026): cada par se pronostica con los coeficientes ajustados solo con objetivos
  anteriores a su bloque. Un juego de percentiles por escenario (``hoy`` y ``manana`` con programa)
  y por horizonte (lead).
* **Verificación** en la prueba (noviembre de 2026), que no participa en la calibración: qué parte
  de los reales cayó dentro de la banda. Se guarda tal como sale, sin ajustar.

La Ridge es la de producción (9 variables, α = 2.0), reconstruida con las mismas funciones de
``ridge.py``; antes de medir se comprueba que reproduce los MAE de referencia de la prueba.

No modifica artefactos de los modelos ni la evidencia de F2: solo escribe ``models/banda_error.json``,
que el servicio entrega en ``GET /api/modelos/banda``.

Uso:
    python entrenamiento/banda_error.py                # calcula, verifica y guarda
    python entrenamiento/banda_error.py --no-guardar   # solo muestra
"""
from __future__ import annotations

import argparse
import importlib
import json
import sys
from pathlib import Path

import numpy as np

AQUI = Path(__file__).resolve().parent
RAIZ = AQUI.parent
for _p in (str(AQUI), str(RAIZ)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import protocolo as P  # noqa: E402

RESULTADO = RAIZ / "models" / "banda_error.json"
NIVEL = 0.80
PERCENTILES = (10, 50, 90)
MIN_PARES = 60                      # con menos pares de calibración, ese horizonte queda sin banda
ESCENARIOS = {"hoy": "hoy", "manana": "manana_programa"}     # clave del archivo -> escenario del protocolo
DEFINICION = ("error = pronóstico − real, en MW; banda del 80 %: real esperado entre pronóstico − p90 y "
              "pronóstico − p10; un juego de percentiles por escenario y por horizonte (lead = horas "
              "desde el último cierre hasta el final de la hora objetivo)")


def errores_ridge():
    """(error por par, bloque por par, pares, máscaras) de la Ridge de producción en todos los bloques."""
    rd = importlib.import_module("ridge")
    modelos = {k: rd.Modelo(k) for k in ("hoy", "manana")}
    coefs = {k: m.coefs(list(range(9)), 2.0) for k, m in modelos.items()}
    e = rd.unir(modelos, coefs)
    prueba = P.metricas(e, rd.MASKS, rd.BLQ == P.TEST)
    for (nombre, scope), ref in P.REFERENCIAS_MAE.items():
        if nombre == "Ridge":
            assert abs(prueba[scope]["mae"] - ref) < 0.005, f"No reproduce {ref} en {scope}: {prueba[scope]['mae']:.4f}"
    return e, rd.BLQ, rd.PR, rd.MASKS


def percentiles(e: np.ndarray, lead: np.ndarray, sel: np.ndarray) -> dict:
    """{lead: {p10, p50, p90, n}} con los pares de ``sel``; sin los horizontes con menos de MIN_PARES."""
    out = {}
    for l in range(1, 49):
        v = e[sel & (lead == l)]
        v = v[np.isfinite(v)]
        if len(v) >= MIN_PARES:
            q = np.percentile(v, PERCENTILES)
            out[str(l)] = dict({f"p{p}": round(float(x), 1) for p, x in zip(PERCENTILES, q)}, n=int(len(v)))
    return out


def cobertura(e: np.ndarray, lead: np.ndarray, sel: np.ndarray, banda: dict) -> dict:
    """Parte de los pares de ``sel`` cuyo error cae entre p10 y p90 de su horizonte."""
    dentro = total = 0
    for l, q in banda.items():
        v = e[sel & (lead == int(l))]
        v = v[np.isfinite(v)]
        total += len(v)
        dentro += int(((v >= q["p10"]) & (v <= q["p90"])).sum())
    return dict(n=total, dentro=dentro, cobertura=round(dentro / total, 4) if total else None)


def calcular() -> dict:
    e, blq, pr, masks = errores_ridge()
    validacion, prueba = np.isin(blq, P.VALIDATION), blq == P.TEST
    doc = dict(
        modelo="Ridge", nivel=NIVEL, definicion=DEFINICION,
        calibracion=dict(bloques="validación (0–2)", desde=P.BLOCKS[0], hasta_exclusivo=P.BLOCKS[3]),
        verificacion=dict(bloque="prueba (3)", desde=P.BLOCKS[3], hasta_exclusivo=P.BLOCKS[4]),
        minimo_pares=MIN_PARES, cobertura_prueba={})
    for clave, scope in ESCENARIOS.items():
        banda = percentiles(e, pr.lead, validacion & masks[scope])
        doc[clave] = banda
        doc["cobertura_prueba"][clave] = cobertura(e, pr.lead, prueba & masks[scope], banda)
    doc["cobertura_prueba"]["siguiente_hora"] = cobertura(e, pr.lead, prueba & masks["siguiente"],
                                                         {"1": doc["hoy"]["1"]})
    doc["nota"] = ("La banda describe el error histórico de la Ridge por horizonte; no es un intervalo garantizado. "
                   "La cobertura de la prueba se informa tal como salió.")
    return doc


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--no-guardar", action="store_true", help="Solo muestra; no escribe el resultado")
    args = parser.parse_args(argv)
    doc = calcular()
    for clave in ESCENARIOS:
        b = doc[clave]
        leads = sorted(map(int, b))
        print(f"{clave}: leads {leads[0]}..{leads[-1]} ({len(leads)}) · cobertura en prueba "
              f"{doc['cobertura_prueba'][clave]['cobertura']:.1%} de {doc['cobertura_prueba'][clave]['n']} pares")
        for l in (leads[0], leads[len(leads) // 2], leads[-1]):
            print(f"   lead {l:>2}: p10 {b[str(l)]['p10']:>7.1f}  p50 {b[str(l)]['p50']:>6.1f}  p90 {b[str(l)]['p90']:>6.1f}"
                  f"  n={b[str(l)]['n']}")
    if not args.no_guardar:
        RESULTADO.write_text(json.dumps(doc, ensure_ascii=False, indent=1) + "\n", encoding="utf8", newline="\n")
        print("Guardado en", RESULTADO.relative_to(RAIZ).as_posix())
    return 0


if __name__ == "__main__":
    sys.exit(main())
