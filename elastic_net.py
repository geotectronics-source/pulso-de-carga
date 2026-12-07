"""ElasticNet de 2.º grado: comparador a la vista de la curva corregida sobre el programa del AMM.

Usa 23 variables disponibles al corte (ver ``VARIABLES``): las 8 de ``engine.features`` (sin el
intercepto) y 15 más: desvíos recientes, calendario, mediana de cuatro semanas y luz del día en las
horas de amanecer y atardecer. Cada regresión es por horizonte (lead) y por escenario, como Ridge v2:

* ``hoy``    objetivo en la jornada de emisión (lead 1..24; cubre "siguiente hora");
* ``manana`` objetivo en la jornada siguiente cuando ya se recibió su programa (lead 2..48).

El modelo de cada lead estandariza las variables, forma los términos de 2.º grado (cuadrados y
productos) y suma los que el ElasticNet conservó:

    z_j     = (x_j − media_j) / escala_j
    término = z_j            (lineal)        o   z_j · z_k   (2.º grado)
    ajuste  = intercepto + Σ coef · (término − centro) / escala_término
    pronóstico = max(0, programa · (1 + ajuste)), redondeado a 0.1 MW

Papel: comparador, como SARIMAX y LightGBM. La curva se archiva en ``next_issues[*].models`` de cada
emisión (jornadas por API y jornada en vivo del AMM), así que el tablero y el Excel la muestran junto
a los otros modelos. No es la curva oficial: no alerta ni entra en los reportes. ``GET /api/sombra``
la compara con la oficial en las horas ya cerradas, que es la evidencia que se exige para promoverla.
Solo usa la biblioteca estándar (el servicio no instala scikit-learn). Entrenamiento y verificación:
``entrenamiento/entrenar_elasticnet.py``.
"""
from __future__ import annotations

import json
import logging
import math
from datetime import date, timedelta
from functools import lru_cache
from pathlib import Path

from engine import ROOT
from ridge_v2 import EPOCH, feriados, libre  # mismo índice horario y mismo calendario de días libres

NOMBRE = "ElasticNet"
HORAS_LUZ = (5, 6, 17, 18)      # horas (inicio del intervalo) en que amanece o atardece según la época
VARIABLES = (
    # Las 8 de engine.features después del intercepto (misma escala)
    "desvio_last", "temperatura", "nubosidad", "radiacion", "viento",
    "hora_sin", "hora_cos", "programa_rel",
    # Quince adicionales
    "desvio_misma_hora",   # desvío real/programa − 1 de la misma hora en el último día cerrado
    "sesgo_7d",            # media de ese desvío en los 7 últimos días cerrados (misma hora)
    "mediana4s_rel",       # mediana de la misma hora hace 1–4 semanas, relativa al programa
    "desvio_media3",       # media del desvío de las 3 últimas horas cerradas
    "libre_objetivo",      # 1 si la hora objetivo es fin de semana o feriado
    "dia_sin", "dia_cos",  # ciclo semanal de la hora objetivo (lunes = 0)
    "es_05h", "es_06h", "es_17h", "es_18h",       # indicadores de las horas de transición
    "luz_05h", "luz_06h", "luz_17h", "luz_18h",   # fracción del intervalo con sol − 0.5, solo en su hora
)
# Ciudad de Guatemala; hora fija UTC−6. Entre el oriente y el occidente del país hay ~16 min.
LATITUD, LONGITUD, UTC = 14.6349, -90.5069, -6
MIN_DIAS_SESGO = 4              # con menos días de desvío conocidos (de 7) no hay pronóstico


def load(root: Path = ROOT, nombre: str = "elasticnet.json"):
    path = Path(root) / "models" / nombre
    return json.loads(path.read_text(encoding="utf8")) if path.exists() else None


@lru_cache(maxsize=8)
def _leer(path: str, cambio: int):
    return json.loads(Path(path).read_text(encoding="utf8"))


def pesos_de(root: Path = ROOT):
    """Pesos de la versión seleccionada (``root`` es la carpeta de la entrega activa) o, si esa
    entrega no los trae, los del repositorio. ``None`` si no hay ninguno."""
    for base in dict.fromkeys((Path(root), ROOT)):
        path = base / "models" / "elasticnet.json"
        if path.exists():
            return _leer(str(path), path.stat().st_mtime_ns)
    return None


@lru_cache(maxsize=1)
def _dias_libres():
    return feriados()


@lru_cache(maxsize=4096)
def sol(dia: date) -> tuple[float, float]:
    """(salida, puesta) del sol en horas decimales de Guatemala; fórmula de NOAA, cenit 90.833°."""
    g = 2 * math.pi / 365 * (dia.timetuple().tm_yday - 1)
    ecuacion = 229.18 * (0.000075 + 0.001868 * math.cos(g) - 0.032077 * math.sin(g)
                         - 0.014615 * math.cos(2 * g) - 0.040849 * math.sin(2 * g))
    declinacion = (0.006918 - 0.399912 * math.cos(g) + 0.070257 * math.sin(g)
                   - 0.006758 * math.cos(2 * g) + 0.000907 * math.sin(2 * g)
                   - 0.002697 * math.cos(3 * g) + 0.00148 * math.sin(3 * g))
    lat = math.radians(LATITUD)
    angulo = math.degrees(math.acos(math.cos(math.radians(90.833)) / (math.cos(lat) * math.cos(declinacion))
                                    - math.tan(lat) * math.tan(declinacion)))
    return ((720 - 4 * (LONGITUD + angulo) - ecuacion) / 60 + UTC,
            (720 - 4 * (LONGITUD - angulo) - ecuacion) / 60 + UTC)


def luz(index: int) -> float:
    """Fracción (0..1) del intervalo horario ``index`` con el sol sobre el horizonte."""
    salida, puesta = sol(EPOCH + timedelta(days=index // 24))
    h = index % 24
    return min(1.0, max(0.0, min(h + 1, puesta) - max(h, salida)))


def variables(recent: dict, dev, week_t: float, libre_t: float, programa_t: float,
              last: int, target: int) -> list[float]:
    """Vector de 23 variables al corte, en el orden de ``VARIABLES``. ``dev(i)`` devuelve el desvío
    real/programa − 1 de una hora cerrada (NaN si falta); ``recent`` es la última lectura cerrada.

    Con la historia completa hace las mismas operaciones que el entrenamiento. Si faltan desvíos
    (en vivo, un día sin programa o sin real recuperado) no se apaga: el sesgo de 7 días se promedia
    con los días conocidos (al menos ``MIN_DIAS_SESGO``), el desvío de la misma hora de ayer se
    sustituye por ese sesgo y la media de las 3 últimas horas usa las que haya."""
    hora = target % 24
    angulo = 2 * math.pi * hora / 24
    semana = 2 * math.pi * ((target // 24) % 7) / 7
    lead = target - last
    misma = target - 24 * ((lead + 23) // 24)          # misma hora del último día cerrado
    siete = [dev(misma - 24 * j) for j in range(7)]
    conocidos = [v for v in siete if math.isfinite(v)]
    if len(conocidos) == 7:
        sesgo = sum(siete) / 7
    else:
        sesgo = sum(conocidos) / len(conocidos) if len(conocidos) >= MIN_DIAS_SESGO else float("nan")
    ayer = siete[0] if math.isfinite(siete[0]) else sesgo
    tres = [dev(last), dev(last - 1), dev(last - 2)]
    if all(math.isfinite(v) for v in tres):
        media3 = (tres[0] + tres[1] + tres[2]) / 3
    else:
        tres = [v for v in tres if math.isfinite(v)]
        media3 = sum(tres) / len(tres) if tres else float("nan")
    claro = luz(target) - 0.5
    return [(recent["actual"] / recent["program"] - 1) * 10,
            (recent["temperature"] - 23) / 8, (recent["cloud"] - 50) / 40,
            recent["radiation"] / 800, recent["wind"] / 6,
            math.sin(angulo), math.cos(angulo), programa_t / recent["program"] - 1,
            ayer, sesgo, week_t / programa_t - 1,
            media3, libre_t,
            math.sin(semana), math.cos(semana),
            *(float(hora == h) for h in HORAS_LUZ),
            *(claro if hora == h else 0.0 for h in HORAS_LUZ)]


def ajuste(modelo: dict, x: list[float]) -> float:
    """Corrección relativa del programa para un lead: suma de los términos conservados."""
    z = [(v - m) / s if s else 0.0 for v, m, s in zip(x, modelo["media"], modelo["escala"], strict=True)]
    total = modelo["intercepto"]
    for j, k, centro, escala, coef in modelo["terminos"]:
        total += coef * ((z[j] if k < 0 else z[j] * z[k]) - centro) / escala
    return total


def comparador(state: dict, cut: int, plan, past, root: Path = ROOT) -> dict:
    """``{NOMBRE: curva}`` para añadir a ``models`` de una emisión, o ``{}`` si no hay pesos. Un fallo
    se registra y también devuelve ``{}``: el comparador nunca impide la emisión oficial."""
    try:
        pesos = pesos_de(root)
        return {NOMBRE: curva(state, cut, plan, past, pesos, _dias_libres())} if pesos else {}
    except Exception:
        logging.getLogger("pulso.elasticnet").exception("ElasticNet: no se pudo calcular el comparador")
        return {}


def curva(state: dict, cut: int, plan, past, pesos: dict, dias: dict) -> list:
    """Curva de 48 − cut horas alineada con ``alternatives`` y ``ridge_v2.sombra``: de la hora ``cut``
    de hoy a las 23 h de mañana. Mañana solo se corrige con programa recibido (``plan``); si no,
    ``None``. ``past(i)`` devuelve (real, programa) de horas cerradas anteriores a la jornada."""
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

    valores = []
    for target in range(origin, start + 48):
        hoy = target < start + 24
        if hoy:
            programa = state["program"][target - start]
        elif plan:
            programa = plan["program"][target - start - 24]
        else:
            valores.append(None)
            continue
        modelo = pesos["hoy" if hoy else "manana"][str(target - last)]
        valor = ajuste(modelo, variables(recent, dev, week(target), libre(target, dias), programa, last, target))
        valores.append(round(max(0.0, programa * (1 + valor)), 1) if math.isfinite(valor) else None)
    return valores
