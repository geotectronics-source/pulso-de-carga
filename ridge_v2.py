"""Ridge v2: retador en modo sombra de la curva corregida sobre el programa del AMM.

Añade a las 9 variables de ``engine.features`` siete lecturas disponibles al corte (ver
``VARIABLES``). Cada coeficiente es por horizonte (lead) y por escenario:

* ``hoy``    objetivo en la jornada de emisión (lead 1..24; cubre "siguiente hora");
* ``manana`` objetivo en la jornada siguiente cuando ya se recibió su programa (lead 2..48).

Modo sombra: la curva se calcula en cada emisión y se archiva en ``next_issues[*].sombra``,
fuera de ``models``. El tablero, el Excel, el reporte y las alertas no la leen; solo sirve para
evaluarla de forma prospectiva frente a la curva oficial antes de decidir su promoción.

Entrenamiento y verificación: ``entrenamiento/entrenar_ridge_v2.py``.
"""
from __future__ import annotations

import json
import math
from datetime import date, timedelta
from pathlib import Path

from engine import ROOT

EPOCH = date(2025, 12, 1)       # índice horario 0 (igual que multi_model y el histórico)
NOMBRE = "Ridge v2"
VARIABLES = (
    # Las 9 de engine.features (misma escala)
    "intercepto", "desvio_last", "temperatura", "nubosidad", "radiacion", "viento",
    "hora_sin", "hora_cos", "programa_rel",
    # Siete adicionales; el entrenamiento elige cuáles usa cada escenario (coeficiente 0 si no)
    "desvio_last-1",       # desvío real/programa de la hora anterior al último cierre
    "desvio_last-23",      # desvío de hace 23 h respecto del último cierre
    "desvio_media3",       # media del desvío de las 3 últimas horas cerradas
    "desvio_misma_hora",   # desvío de la misma hora en el último día cerrado
    "libre_objetivo",      # 1 si la hora objetivo es fin de semana o feriado
    "libre_last",          # 1 si la última hora cerrada es fin de semana o feriado
    "mediana4s_rel",       # mediana de la misma hora hace 1–4 semanas, relativa al programa
)


def load(root: Path = ROOT, nombre: str = "ridge_v2.json"):
    path = Path(root) / "models" / nombre
    return json.loads(path.read_text(encoding="utf8")) if path.exists() else None


def feriados(root: Path = ROOT) -> dict:
    """{fecha ISO: primera hora feriada} (24 de diciembre y 31 de diciembre desde las 12 h)."""
    return json.loads((Path(root) / "models" / "feriados.json").read_text(encoding="utf8"))["dias"]


def libre(index: int, dias: dict) -> float:
    dia = EPOCH + timedelta(days=index // 24)
    return float(dia.weekday() >= 5 or dias.get(dia.isoformat(), 24) <= index % 24)


def variables(recent: dict, dev, week_t: float, libre_t: float, libre_last: float,
              hora_t: int, programa_t: float, last: int, target: int) -> list[float]:
    """Vector de 16 variables al corte. ``dev(i)`` devuelve el desvío real/programa − 1 de una
    hora cerrada (NaN si falta); ``recent`` es la última lectura cerrada (índice ``last``)."""
    angle = 2 * math.pi * hora_t / 24
    lead = target - last
    misma = target - 24 * ((lead + 23) // 24)          # misma hora del último día cerrado
    media3 = sum(dev(last - k) for k in range(3)) / 3
    return [1.0, (recent["actual"] / recent["program"] - 1) * 10,
            (recent["temperature"] - 23) / 8, (recent["cloud"] - 50) / 40,
            recent["radiation"] / 800, recent["wind"] / 6,
            math.sin(angle), math.cos(angle), programa_t / recent["program"] - 1,
            10 * dev(last - 1), 10 * dev(last - 23), 10 * media3, 10 * dev(misma),
            libre_t, libre_last, 10 * (week_t / programa_t - 1)]


def sombra(state: dict, cut: int, plan, past, pesos: dict, dias: dict) -> list:
    """Curva de 48 − cut horas alineada con ``alternatives``: de la hora ``cut`` de hoy a las
    23 h de mañana. Mañana solo se corrige con programa recibido (``plan``); si no, ``None``.
    ``past(i)`` devuelve (real, programa) de horas cerradas anteriores a la jornada."""
    start = (date.fromisoformat(state["date"]) - EPOCH).days * 24
    origin = start + cut
    last = origin - 1
    recent = state["previous"] if not cut else state["readings"][cut - 1]

    def lookup(i):
        if i > last:
            raise ValueError("Lectura posterior al último cierre")
        if i >= start:
            r = state["readings"][i - start]
            return r["actual"], r["program"]
        if i == start - 1:
            return state["previous"]["actual"], state["previous"]["program"]
        return past(int(i))

    def dev(i):
        a, p = lookup(i)
        return a / p - 1 if p and math.isfinite(a) and math.isfinite(p) else float("nan")

    def week(i):
        vals = [lookup(i - lag)[0] for lag in (168, 336, 504, 672)]
        if not all(math.isfinite(v) for v in vals):
            return float("nan")
        vals.sort()
        return (vals[1] + vals[2]) / 2

    libre_last = libre(last, dias)
    curva = []
    for target in range(origin, start + 48):
        hoy = target < start + 24
        if hoy:
            programa = state["program"][target - start]
        elif plan:
            programa = plan["program"][target - start - 24]
        else:
            curva.append(None)
            continue
        lead = target - last
        coef = pesos["hoy" if hoy else "manana"][str(lead)]
        x = variables(recent, dev, week(target), libre(target, dias), libre_last,
                      target % 24, programa, last, target)
        ajuste = sum(c * v for c, v in zip(coef, x, strict=True) if c)
        curva.append(round(max(0.0, programa * (1 + ajuste)), 1) if math.isfinite(ajuste) else None)
    return curva


def evaluar(state: dict, siguiente: dict | None = None) -> dict:
    """Compara, en las horas ya cerradas, la sombra con la curva oficial de cada emisión.

    Oficial: ``forecasts[cut]`` para hoy (Ridge en producción) y ``corrected`` para mañana.
    Usa la última emisión de cada corte (la llegada de un programa crea otra en el mismo corte).
    ``siguiente`` es el estado de la jornada siguiente (para las lecturas reales de mañana)."""
    real_hoy = [r["actual"] for r in state.get("readings", [])]
    real_man = [r["actual"] for r in (siguiente or {}).get("readings", [])]
    ultima = {}
    for issue in state.get("next_issues", []):
        if NOMBRE in issue.get("sombra", {}):
            ultima[issue["cut"]] = issue
    sumas = {s: dict(n=0, oficial=0.0, sombra=0.0) for s in ("siguiente", "hoy", "manana_programa")}

    def suma(scope, real, oficial, sombra_):
        if real is None or oficial is None or sombra_ is None:
            return
        s = sumas[scope]
        s["n"] += 1
        s["oficial"] += abs(oficial - real)
        s["sombra"] += abs(sombra_ - real)

    for cut, issue in ultima.items():
        curva = issue["sombra"][NOMBRE]
        oficial_hoy = state["forecasts"][cut] if cut < len(state.get("forecasts", [])) else []
        for off, h in enumerate(range(cut, 24)):
            if h < len(real_hoy) and off < len(oficial_hoy):
                suma("hoy", real_hoy[h], oficial_hoy[off], curva[off])
                if off == 0:
                    suma("siguiente", real_hoy[h], oficial_hoy[off], curva[off])
        corregida = issue.get("corrected") or []
        for h, v in enumerate(corregida):
            if h < len(real_man):
                suma("manana_programa", real_man[h], v, curva[24 - cut + h])
    return sumas


def resumen(sumas: dict) -> dict:
    out = {}
    for scope, s in sumas.items():
        n = s["n"]
        out[scope] = dict(n=n, mae_oficial_mw=round(s["oficial"] / n, 2) if n else None,
                          mae_sombra_mw=round(s["sombra"] / n, 2) if n else None,
                          diferencia_mw=round((s["sombra"] - s["oficial"]) / n, 2) if n else None)
    return out
