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


def _curva(issue: dict, nombre: str):
    """Curva de ``nombre`` en una emisión: retador en sombra (``sombra``) o comparador (``models``)."""
    curva = (issue.get("sombra") or {}).get(nombre)
    if not isinstance(curva, list):
        curva = (issue.get("models") or {}).get(nombre)
    return curva if isinstance(curva, list) else None


def evaluar(state: dict, siguiente: dict | None = None, nombre: str = NOMBRE) -> dict:
    """Compara, en las horas ya cerradas, la sombra ``nombre`` con la curva oficial de cada emisión.

    Oficial: ``forecasts[cut]`` para hoy (Ridge en producción) y ``corrected`` para mañana.
    Usa la última emisión de cada corte (la llegada de un programa crea otra en el mismo corte).
    ``siguiente`` es el estado de la jornada siguiente (para las lecturas reales de mañana)."""
    real_hoy = [r["actual"] for r in state.get("readings", [])]
    real_man = [r["actual"] for r in (siguiente or {}).get("readings", [])]
    ultima = {}
    for issue in state.get("next_issues", []):
        if _curva(issue, nombre) is not None:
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
        if not 0 <= cut < 24:
            continue
        curva = _curva(issue, nombre)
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


# Criterio de promoción a curva oficial propuesto en docs/F2b_ridge_v2.md §4 (lo decide una persona).
# Una jornada cuenta si al menos MIN_CORTES_JORNADA de sus cortes tienen cerrada la hora siguiente (la
# misma regla que deriva.MIN_HORAS_DIA). No se exigen los 24: en vivo el corte 00:00 no se emite, porque
# el real de las 23:00–24:00 de la víspera llega pasada la 01:00, y un cierre horario perdido no debe
# anular el día. Las dos curvas se miden en los mismos pares, así que un hueco no favorece a ninguna.
MIN_CORTES_JORNADA = 18
MIN_JORNADAS, ALFA_PROMOCION, MARGEN_MW = 14, 0.05, 1.0


def _t_acumulada(x: float, gl: int) -> float:
    """P(T <= x) de la t de Student con ``gl`` grados de libertad (regla de Simpson; sin scipy)."""
    c = math.exp(math.lgamma((gl + 1) / 2) - math.lgamma(gl / 2)) / math.sqrt(gl * math.pi)
    a, n = min(abs(x), 60.0), 2000
    h = a / n
    f = lambda t: (1 + t * t / gl) ** (-(gl + 1) / 2)  # noqa: E731
    area = c * h / 3 * (f(0) + f(a) + sum((4 if i % 2 else 2) * f(i * h) for i in range(1, n)))
    return 0.5 + math.copysign(min(area, 0.5), x)


def criterio(sumas_por_dia: dict) -> dict:
    """¿La evidencia prospectiva alcanza para proponer la promoción? ``sumas_por_dia`` = {día: evaluar()}.

    1. Al menos ``MIN_JORNADAS`` jornadas completas (``MIN_CORTES_JORNADA`` cortes o más con su hora
       siguiente ya cerrada).
    2. En esas jornadas, MAE de «resto de hoy» menor que el oficial con Diebold-Mariano unilateral
       (pérdida absoluta por jornada, varianza Newey-West con 2 rezagos, corrección de muestra pequeña de
       Harvey-Leybourne-Newbold y t de Student con T − 1 grados de libertad), p < ``ALFA_PROMOCION``.
    3. Ningún escenario peor que el oficial por más de ``MARGEN_MW``.
    Es informativo: nada se promueve solo."""
    completas = {d: s for d, s in sorted(sumas_por_dia.items()) if s["siguiente"]["n"] >= MIN_CORTES_JORNADA}
    serie = [(s["hoy"]["sombra"] - s["hoy"]["oficial"]) / s["hoy"]["n"] for s in completas.values()]
    T, rezagos = len(serie), 2
    diferencias = {}
    for scope in ("siguiente", "hoy", "manana_programa"):
        n = sum(s[scope]["n"] for s in completas.values())
        diferencias[scope] = round(sum(s[scope]["sombra"] - s[scope]["oficial"] for s in completas.values()) / n, 2) \
            if n else None
    estadistico = p = None
    if T > 2 * rezagos + 1:
        media = sum(serie) / T
        c = [v - media for v in serie]
        var = sum(v * v for v in c) / T
        for k in range(1, rezagos + 1):
            var += 2 * (1 - k / (rezagos + 1)) * sum(c[i] * c[i - k] for i in range(k, T)) / T
        if var > 0:
            hln = math.sqrt((T + 1 - 2 * (rezagos + 1) + (rezagos + 1) * rezagos / T) / T)
            estadistico = media / math.sqrt(var / T) * hln
            p = _t_acumulada(estadistico, T - 1)        # unilateral: H1 = el retador tiene menor error
    peores = [s for s, d in diferencias.items() if d is not None and d > MARGEN_MW]
    return dict(jornadas_completas=T, minimo_jornadas=MIN_JORNADAS, minimo_cortes_por_jornada=MIN_CORTES_JORNADA,
                jornadas=list(completas),
                diferencia_mw=diferencias, dm_estadistico=None if estadistico is None else round(estadistico, 4),
                dm_p_unilateral_hoy=None if p is None else round(p, 6), alfa=ALFA_PROMOCION,
                escenarios_peores_por_mas_de_1_mw=peores,
                cumple=bool(T >= MIN_JORNADAS and p is not None and p < ALFA_PROMOCION
                            and (diferencias["hoy"] or 0) < 0 and not peores))


def resumen(sumas: dict) -> dict:
    out = {}
    for scope, s in sumas.items():
        n = s["n"]
        out[scope] = dict(n=n, mae_oficial_mw=round(s["oficial"] / n, 2) if n else None,
                          mae_sombra_mw=round(s["sombra"] / n, 2) if n else None,
                          diferencia_mw=round((s["sombra"] - s["oficial"]) / n, 2) if n else None)
    return out
