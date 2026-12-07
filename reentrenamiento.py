"""Núcleo del reentrenamiento de Pulso (F7d): datos, ajuste, evaluación y decisión. Sin red.

Política aprobada
-----------------
- Reentrenar una vez al mes (día ``DIA_MENSUAL``; los posdespachos del mes anterior ya son firmes
  porque el AMM los republica hasta D+10) y además cuando el monitor de deriva detecta un problema
  sostenido.
- Reentrenar = reajustar la MISMA especificación (mismas variables, hiperparámetros y semilla) con
  todos los datos firmes. No se buscan hiperparámetros (F2 mostró que esa búsqueda sobreajusta).
- Datos: posdespacho (Demanda SNI de Carga Horaria) + programa vigente + clima Open-Meteo (55 puntos,
  misma agregación que la inferencia) + feriados de ``models/feriados.json``.
- El candidato se compara con el modelo operativo en las 2 semanas más recientes que ninguno de los
  dos vio (ver ``evaluar``). La promoción a «operativo» la decide una persona.
- SARIMAX y LightGBM comparten calendario y vigencia (``registro_mlflow.activate`` lo exige): se
  evalúan, registran y promueven juntos (par «estacional+árboles»).
- El ElasticNet de 2.º grado (comparador a la vista, F2c) es la cuarta familia: se reajusta con la
  especificación fija ``ELASTICNET`` (la elegida con la validación de F2c; aquí tampoco se busca) y
  su candidato se compara con el ElasticNet vigente. Promoverlo actualiza el comparador, no la curva
  oficial. Además, el informe trae ``elasticnet_vs_oficial``: el ElasticNet y la Ridge de evaluación,
  entrenados con los mismos datos, medidos en la misma ventana (evidencia para decidir si algún día
  reemplaza a la Ridge; esa decisión no la toma el reentrenamiento).

Convenciones (idénticas a ``entrenamiento/protocolo.py`` y ``compare_boost.py``)
--------------------------------------------------------------------------------
Índice horario ``i`` desde ``EPOCH`` = 2025-12-01 00:00 (hora de Guatemala). origin ``o`` = primera
hora abierta al emitir (último cierre ``o-1``); target ``t = o + lead - 1`` con lead 1..48.
Escenarios: siguiente (con programa, t == o), hoy (con programa, misma jornada), manana_programa (con
programa, jornada siguiente) y manana_preliminar (sin programa, jornada siguiente).
Error = pronóstico − real.

Reproducción: con corte 2026-11-01 sobre ``historico.csv`` las funciones ``entrenar_*`` devuelven
exactamente los artefactos de producción (weights.json, next_weights.json, models/config.json y
models/trees.model byte a byte); lo verifica ``test_reentrenamiento.py``. ``entrenar_elasticnet`` usa
el mismo código de ajuste que ``entrenamiento/entrenar_elasticnet.py`` y con todo el histórico
devuelve los modelos de ``models/elasticnet.json``.
"""
from __future__ import annotations

import csv
import hashlib
import io
import json
import math
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path
from urllib.parse import urlencode

import numpy as np

from engine import ROOT
from horizon import GROUPS
from multi_model import EPOCH, WEATHER, calendar, seasonal_fit, tree_features

# ----------------------------------------------------------------------------- constantes
DIA_MENSUAL = 11            # día del mes del reentrenamiento ordinario
DIAS_FIRMEZA = 11           # un día D es firme si D <= hoy - 11 (republicación del PD hasta D+10)
VENTANA_EVALUACION = 14     # días de emisión del bloque de evaluación [corte-14, corte)
VENTANA_MINIMA = 8          # días: al menos 7 jornadas de emisión para la prueba DM (2 rezagos)
ALFA_DM = 0.05
ESCENARIOS = ("siguiente", "hoy", "manana_programa", "manana_preliminar")
PRINCIPALES = {"Ridge": ("siguiente", "hoy", "manana_programa"),
               "SARIMAX": ("manana_preliminar",),
               "LightGBM": ("manana_programa",),
               "ElasticNet": ("siguiente", "hoy", "manana_programa")}
EVALUADOS = {"Ridge": ("siguiente", "hoy", "manana_programa"),
             "SARIMAX": ESCENARIOS, "LightGBM": ESCENARIOS,
             "ElasticNet": ("siguiente", "hoy", "manana_programa")}
FAMILIAS = ("Ridge", "SARIMAX", "LightGBM", "ElasticNet")

COLUMNAS = ("date", "hour", "program", "actual", "temperature", "cloud", "radiation", "wind",
            "es_feriado")
WARMUP = 672                # cuatro semanas para la mediana de referencia
LAGS_SEMANA = (168, 336, 504, 672)
ALPHA_RIDGE = 2.0
PARAMS_LIGHTGBM = dict(max_depth=6, num_leaves=64, n_estimators=128, learning_rate=.06, n_jobs=3,
                       random_state=42, verbosity=-1)
MUESTRA_LIGHTGBM = 90000
SEMILLA_MUESTRA = 42
# ElasticNet de 2.º grado (F2c): especificación fija, elegida con la validación del protocolo.
ELASTICNET = {"hoy": dict(l1_ratio=0.5, alpha=3e-4), "manana": dict(l1_ratio=0.5, alpha=1e-3)}
ELASTICNET_ALPHAS = (3e-2, 1e-2, 3e-3, 1e-3, 3e-4, 1e-4, 3e-5)   # camino con arranque en caliente
ELASTICNET_MAX_ITER, ELASTICNET_TOL = 30000, 1e-5
ELASTICNET_MIN_FILAS = 50
ELASTICNET_LEADS = {"hoy": range(1, 25), "manana": range(2, 49)}
ELASTICNET_ESCENARIOS = ("siguiente", "hoy", "manana_programa")

URL_HISTORICO_PRONOSTICO = "https://historical-forecast-api.open-meteo.com/v1/forecast"
URL_ARCHIVO = "https://archive-api.open-meteo.com/v1/archive"
VARIABLES_OPEN_METEO = ("temperature_2m", "cloud_cover", "shortwave_radiation", "wind_speed_10m")


def indice(dia: date) -> int:
    """Índice horario de las 00:00 de ``dia`` desde EPOCH."""
    return (dia - EPOCH).days * 24


def fecha_de(i: int) -> date:
    """Fecha civil de la hora ``i``."""
    return EPOCH + timedelta(days=int(i) // 24)


# ----------------------------------------------------------------------------- 3.1 datos
@dataclass
class Serie:
    """Horas consecutivas desde EPOCH, sin huecos y en días completos."""
    fechas: np.ndarray   # str AAAA-MM-DD por hora
    actual: np.ndarray
    program: np.ndarray
    holiday: np.ndarray
    climate: np.ndarray  # (4, n) en el orden de WEATHER
    week: np.ndarray     # mediana de la misma hora hace 7, 14, 21 y 28 días (NaN en las primeras 672)
    sha256: str          # huella de las 9 columnas en CSV canónico (texto_csv)

    @property
    def n(self) -> int:
        return len(self.actual)


def _fila(r: dict) -> dict:
    """Normaliza una fila a las 9 columnas con sus tipos (fecha ISO, hora int, floats, feriado 0/1)."""
    out = {"date": date.fromisoformat(str(r["date"])).isoformat(), "hour": int(r["hour"])}
    for k in COLUMNAS[2:8]:
        out[k] = float(r[k])
    out["es_feriado"] = int(float(r["es_feriado"]))
    return out


def leer_filas(ruta) -> list[dict]:
    """Lee historico.csv (22 columnas, BOM) o ampliado.csv (9 columnas); toma solo COLUMNAS."""
    with open(ruta, encoding="utf-8-sig", newline="") as f:
        return [_fila(r) for r in csv.DictReader(f)]


def _num(v) -> str:
    return repr(float(v))


def texto_csv(filas) -> str:
    """CSV canónico de las 9 columnas (cabecera + filas, fin de línea LF). Base de la huella sha256
    y formato sugerido para ampliado.csv."""
    out = io.StringIO()
    out.write(",".join(COLUMNAS) + "\n")
    for r in filas:
        r = _fila(r)
        out.write(",".join([r["date"], str(r["hour"]), *(_num(r[k]) for k in COLUMNAS[2:8]),
                            str(r["es_feriado"])]) + "\n")
    return out.getvalue()


def _huella(fechas, program, actual, climate, holiday) -> str:
    h = hashlib.sha256()
    h.update((",".join(COLUMNAS) + "\n").encode())
    lineas = []
    for i in range(len(actual)):
        lineas.append(",".join([str(fechas[i]), str(i % 24), _num(program[i]), _num(actual[i]),
                                *(_num(climate[k][i]) for k in range(4)), str(int(holiday[i]))]))
    if lineas:
        h.update(("\n".join(lineas) + "\n").encode())
    return h.hexdigest()


def _semana(a: np.ndarray) -> np.ndarray:
    n = len(a)
    week = np.full(n, np.nan)
    if n > WARMUP:
        week[WARMUP:] = np.median([a[WARMUP - l:n - l] for l in LAGS_SEMANA], axis=0)
    return week


def serie(filas) -> Serie:
    """Arma la serie y valida: horas consecutivas desde EPOCH, días completos, valores finitos,
    programa > 0, real >= 0 y feriado 0/1."""
    filas = [_fila(r) for r in filas]
    if not filas or len(filas) % 24:
        raise ValueError("La serie requiere días completos (múltiplo de 24 horas).")
    for i, r in enumerate(filas):
        if not 0 <= r["hour"] < 24 or indice(date.fromisoformat(r["date"])) + r["hour"] != i:
            raise ValueError(f"Hueco o desorden en la fila {i} ({r['date']} {r['hour']}); "
                             f"la serie debe empezar el {EPOCH} a las 00 h y no tener huecos.")
        if not all(math.isfinite(r[k]) for k in COLUMNAS[2:8]):
            raise ValueError(f"Valor no finito el {r['date']} a las {r['hour']} h.")
        if r["program"] <= 0 or r["actual"] < 0:
            raise ValueError(f"Programa <= 0 o real negativo el {r['date']} a las {r['hour']} h.")
        if r["es_feriado"] not in (0, 1):
            raise ValueError(f"es_feriado debe ser 0 o 1 ({r['date']} {r['hour']} h).")
    col = lambda k: np.array([r[k] for r in filas], dtype=float)  # noqa: E731
    a, p, hol = col("actual"), col("program"), col("es_feriado")
    clima = np.array([col(k) for k in WEATHER])
    fechas = np.array([r["date"] for r in filas])
    return Serie(fechas, a, p, hol, clima, _semana(a), _huella(fechas, p, a, clima, hol))


def cortar(S: Serie, fin_i: int) -> Serie:
    """Serie con las horas < fin_i (fin_i múltiplo de 24). La mediana semanal no cambia porque
    solo mira hacia atrás; la huella se recalcula."""
    if fin_i % 24 or not 0 < fin_i <= S.n:
        raise ValueError(f"Corte fuera de la serie: {fin_i} (horas disponibles {S.n}).")
    if fin_i == S.n:
        return S
    sl = slice(0, fin_i)
    return Serie(S.fechas[sl], S.actual[sl], S.program[sl], S.holiday[sl], S.climate[:, sl],
                 S.week[sl], _huella(S.fechas[sl], S.program[sl], S.actual[sl], S.climate[:, sl],
                                     S.holiday[sl]))


def recortar(filas, hasta: date) -> list:
    """Filas con fecha < hasta."""
    limite = hasta.isoformat()
    return [r for r in filas if str(r["date"]) < limite]


def unir(base, extra) -> list:
    """base + extra. extra no puede repetir fechas de base y debe empezar el día siguiente al último
    de base (sin huecos)."""
    base, extra = list(base), list(extra)
    if not extra:
        return base
    fechas_base = {str(r["date"]) for r in base}
    repetidas = sorted({str(r["date"]) for r in extra} & fechas_base)
    if repetidas:
        raise ValueError(f"Las filas nuevas repiten fechas de la base: {repetidas[:5]}")
    if base:
        ultimo = max(date.fromisoformat(str(r["date"])) for r in base)
        primero = min(date.fromisoformat(str(r["date"])) for r in extra)
        if primero != ultimo + timedelta(days=1):
            raise ValueError(f"Hueco entre la base (hasta {ultimo}) y las filas nuevas (desde {primero}).")
    return base + extra


# ----------------------------------------------------------------------------- 3.2 entrenamiento
_SENO = [math.sin(2 * math.pi * h / 24) for h in range(24)]
_COSENO = [math.cos(2 * math.pi * h / 24) for h in range(24)]


def _x_ridge_hoy(S: Serie, last: np.ndarray, target: np.ndarray) -> np.ndarray:
    """Matriz de engine.features (mismas operaciones de punto flotante, seno/coseno de math)."""
    a, p = S.actual, S.program
    temp, cloud, rad, wind = S.climate
    hora = target % 24
    return np.column_stack([np.ones(len(last)), (a[last] / p[last] - 1) * 10, (temp[last] - 23) / 8,
                            (cloud[last] - 50) / 40, rad[last] / 800, wind[last] / 6,
                            np.take(_SENO, hora), np.take(_COSENO, hora), p[target] / p[last] - 1])


def _penalizacion(k: int) -> np.ndarray:
    pen = np.eye(k) * ALPHA_RIDGE
    pen[0, 0] = 0
    return pen


def entrenar_ridge_hoy(S: Serie, corte_i: int) -> list[list[float]]:
    """Pesos de weights.json (= train.train con las filas de fecha < corte): por lead 1..24, objetivos
    i < corte_i con i >= lead y hora(i) >= lead-1; x = engine.features(fila i-lead, hora(i),
    program[i]); y = actual/program − 1; ridge alpha 2 sin penalizar el intercepto."""
    a, p = S.actual[:corte_i], S.program[:corte_i]
    y_all = a / p - 1
    weights = []
    for lead in range(1, 25):
        target = np.arange(lead, corte_i)
        target = target[target % 24 >= lead - 1]
        x = _x_ridge_hoy(S, target - lead, target)
        y = y_all[target]
        weights.append(np.linalg.solve(x.T @ x + _penalizacion(x.shape[1]), x.T @ y).tolist())
    return weights


def entrenar_ridge_manana(S: Serie, corte_i: int, grupo: str = "con_clima") -> dict:
    """next_weights.json (= build_historical.compare, tomorrow=True, bloque de prueba, grupo fijo):
    por lead 2..48 objetivos t < corte_i en la jornada siguiente a la emisión t-lead+1."""
    a, p = S.actual[:corte_i], S.program[:corte_i]
    temp, cloud, sun, wind = (c[:corte_i] for c in S.climate)
    h = (np.arange(corte_i) % 24).astype(float)
    err = a / p - 1
    cols = GROUPS[grupo]
    pesos = {}
    for lead in range(1, 49):
        target = np.arange(lead, corte_i)
        issue = target - lead + 1
        target = target[target // 24 - issue // 24 == 1]
        if not len(target):
            continue
        last = target - lead
        phase = h[target] * 2 * np.pi / 24
        x = np.c_[np.ones(len(last)), 10 * err[last], (temp[last] - 23) / 8, (cloud[last] - 50) / 40,
                  sun[last] / 800, wind[last] / 6, np.sin(phase), np.cos(phase), p[target] / p[last] - 1]
        fit = np.ones(len(target), dtype=bool)
        xt = x[fit][:, cols]
        pen = 2 * np.eye(len(cols))
        pen[0, 0] = 0
        pesos[str(lead)] = np.linalg.solve(xt.T @ xt + pen, xt.T @ err[target[fit]]).tolist()
    return {"group": grupo, "weights": pesos, "trained_through": fecha_de(corte_i - 1).isoformat()}


def _calendario_x(S: Serie) -> np.ndarray:
    return calendar(np.arange(S.n), S.holiday)


def entrenar_sarimax(S: Serie, corte_i: int) -> dict:
    """Parámetros «seasonal» de models/config.json (= compare_boost): modo program desde la hora 0 y
    modo median desde la 672, con todas las horas < corte_i."""
    if corte_i <= WARMUP + 25:
        raise ValueError("SARIMAX requiere más de cinco semanas de datos.")
    a, p = S.actual, S.program
    cx = calendar(np.arange(corte_i), S.holiday[:corte_i])
    return {"program": seasonal_fit((a - p)[0:corte_i], cx[0:corte_i]),
            "median": seasonal_fit((a - S.week)[WARMUP:corte_i], cx[WARMUP:corte_i])}


@dataclass
class Pares:
    origin: np.ndarray
    target: np.ndarray
    lead: np.ndarray
    plan: np.ndarray  # True: hay programa para el objetivo

    @property
    def last(self) -> np.ndarray:
        return self.origin - 1

    def scope_masks(self) -> dict:
        next_day = self.target // 24 != self.origin // 24
        return {"siguiente": self.plan & (self.target == self.origin),
                "hoy": self.plan & ~next_day,
                "manana_programa": self.plan & next_day,
                "manana_preliminar": ~self.plan}


def pares(n: int) -> Pares:
    """Todos los pares emisión–objetivo con objetivo < n, en el mismo orden que compare_boost.py."""
    parts = []
    for lead in range(1, 49):
        o = np.arange(WARMUP, n - lead + 1)
        t = o + lead - 1
        tomorrow = t // 24 - o // 24
        for plan in (True, False):
            take = (tomorrow <= 1) if plan else (tomorrow == 1)
            parts.append((o[take], t[take], np.full(take.sum(), lead), np.full(take.sum(), plan)))
    return Pares(*map(np.concatenate, zip(*parts)))


def _base(S: Serie, pr: Pares) -> np.ndarray:
    return np.where(pr.plan, S.program[pr.target], S.week[pr.target])


def matriz_arboles(S: Serie, pr: Pares):
    """(x float32, y) de compare_boost: tree_features(t, t-last, plan, base, week[t], a[last],
    p[last], clima[:, last], holiday[t]) con base = programa si plan, si no la mediana semanal;
    y = a[t] − base."""
    t, last = pr.target, pr.last
    base = _base(S, pr)
    x = tree_features(t, t - last, pr.plan, base, S.week[t], S.actual[last], S.program[last],
                      [m[last] for m in S.climate], S.holiday[t])
    return x, S.actual[t] - base


def entrenar_lightgbm(S: Serie, corte_i: int, pr: Pares | None = None, x=None, y=None):
    """LightGBM de compare_boost (6 niveles, 128 árboles) con una muestra fija de 90 000 pares de
    objetivo < corte_i (semilla 42). El conjunto ordenado de pares de entrenamiento no depende de
    cuántas horas tenga S después del corte, así que el modelo es el mismo con S completa o recortada."""
    from lightgbm import LGBMRegressor
    if pr is None:
        pr = pares(min(S.n, corte_i))
    if x is None or y is None:
        x, y = matriz_arboles(S, pr)
    train = np.flatnonzero(pr.target < corte_i)
    train = np.sort(np.random.default_rng(SEMILLA_MUESTRA).choice(
        train, min(len(train), MUESTRA_LIGHTGBM), replace=False))
    model = LGBMRegressor(**PARAMS_LIGHTGBM)
    model.fit(x[train], y[train])
    return model.booster_


# ----------------------------------------------------------------------------- ElasticNet de 2.º grado
def libre_horas(S: Serie) -> np.ndarray:
    """1.0 en las horas de fin de semana o feriado (= ridge_v2.libre con el calendario de la serie;
    EPOCH es lunes)."""
    dia = (np.arange(S.n) // 24) % 7
    return ((dia >= 5) | (S.holiday > 0)).astype(float)


def matriz_elasticnet(actual, program, climate, week, libre, last, target) -> np.ndarray:
    """Las 23 variables de ``elastic_net.variables`` para los pares (last, target), con las mismas
    operaciones de punto flotante que la inferencia del servicio. ``libre`` es por hora (1.0 = fin de
    semana o feriado). Las filas sin 7 días de desvíos previos quedan con NaN."""
    import elastic_net as EN
    temp, cloud, rad, wind = climate
    desv = actual / program - 1
    dsen = np.array([math.sin(2 * math.pi * d / 7) for d in range(7)])
    dcos = np.array([math.cos(2 * math.pi * d / 7) for d in range(7)])
    luz = np.array([EN.luz(i) for i in range(len(actual))])
    hora, dia = target % 24, (target // 24) % 7
    misma = target - 24 * ((target - last + 23) // 24)

    def desvio(i):
        return np.where(i >= 0, desv[np.clip(i, 0, None)], np.nan)

    siete = [desvio(misma - 24 * j) for j in range(7)]
    suma7 = 0
    for v in siete:                       # mismo orden de suma que sum() en la inferencia
        suma7 = suma7 + v
    claro = luz[target] - 0.5
    cols = [desv[last] * 10, (temp[last] - 23) / 8, (cloud[last] - 50) / 40, rad[last] / 800, wind[last] / 6,
            np.take(_SENO, hora), np.take(_COSENO, hora), program[target] / program[last] - 1,
            siete[0], suma7 / 7, week[target] / program[target] - 1,
            (desvio(last) + desvio(last - 1) + desvio(last - 2)) / 3, libre[target], dsen[dia], dcos[dia]]
    cols += [(hora == h).astype(float) for h in EN.HORAS_LUZ]
    cols += [np.where(hora == h, claro, 0.0) for h in EN.HORAS_LUZ]
    X = np.column_stack(cols)
    if X.shape[1] != len(EN.VARIABLES):
        raise ValueError("La matriz del ElasticNet no coincide con elastic_net.VARIABLES.")
    return X


def _en_estandarizar(tr, ev):
    mu, sd = tr.mean(axis=0), tr.std(axis=0)
    usar = np.flatnonzero(sd > 1e-9)
    return (tr[:, usar] - mu[usar]) / sd[usar], (ev[:, usar] - mu[usar]) / sd[usar], usar, mu, sd


def _en_terminos(ztr, zev, usar, grado):
    """Términos lineales y, con grado 2, cuadrados y productos. Quita los constantes y los duplicados
    (p. ej. el cuadrado de un indicador, que repite al propio indicador)."""
    k = ztr.shape[1]
    cand = [(j, -1) for j in range(k)]
    if grado == 2:
        cand += [(j, m) for j in range(k) for m in range(j, k)]
    ttr, tev, spec, vistos = [], [], [], set()
    for j, m in cand:
        c = ztr[:, j] if m < 0 else ztr[:, j] * ztr[:, m]
        centro, escala = float(c.mean()), float(c.std())
        if escala < 1e-9:
            continue
        cz = (c - centro) / escala
        nz = np.flatnonzero(np.abs(cz) > 1e-6)
        firma = np.round(cz * (1 if cz[nz[0]] > 0 else -1), 5).tobytes()
        if firma in vistos:
            continue
        vistos.add(firma)
        e = zev[:, j] if m < 0 else zev[:, j] * zev[:, m]
        ttr.append(cz)
        tev.append((e - centro) / escala)
        spec.append((int(usar[j]), -1 if m < 0 else int(usar[m]), centro, escala))
    return np.column_stack(ttr), np.column_stack(tev), spec


def ajustar_elasticnet(clave, Xtr, ytr, Xev, pev, configs, grado, exportar):
    """Ajusta un lead para cada (l1_ratio, alpha) de ``configs`` y devuelve (clave, pronósticos en MW de
    ``Xev`` por configuración, modelo, no convergió). Con ``exportar`` = (l1_ratio, alpha) devuelve el
    modelo de esa configuración en el formato de ``elastic_net.ajuste``. Lo usan el reentrenamiento
    (una configuración fija) y ``entrenamiento/entrenar_elasticnet.py`` (la rejilla de F2c)."""
    import warnings
    from sklearn.linear_model import enet_path
    if len(ytr) < ELASTICNET_MIN_FILAS:
        return clave, {}, None, {}
    ztr, zev, usar, mu, sd = _en_estandarizar(Xtr, Xev)
    ttr, tev, spec = _en_terminos(ztr, zev, usar, grado)
    ym = float(ytr.mean())
    yc = ytr - ym
    G, c = ttr.T @ ttr, ttr.T @ yc
    pred, modelo, sin_converger = {}, None, {}
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        for l1 in sorted({cfg[0] for cfg in configs}):
            alphas = sorted({cfg[1] for cfg in configs if cfg[0] == l1}, reverse=True)
            camino = [a for a in ELASTICNET_ALPHAS if a >= alphas[-1]]   # mismo camino que la rejilla
            _, coefs, _, n_iter = enet_path(ttr, yc, l1_ratio=l1, alphas=camino, precompute=G, Xy=c,
                                            max_iter=ELASTICNET_MAX_ITER, tol=ELASTICNET_TOL,
                                            return_n_iter=True)
            for i, al in enumerate(camino):
                if al not in alphas:
                    continue
                w = coefs[:, i]
                pred[(l1, al)] = np.round(np.maximum(0, pev * (1 + tev @ w + ym)), 1)
                sin_converger[(l1, al)] = bool(n_iter[i] >= ELASTICNET_MAX_ITER)
                if exportar == (l1, al):
                    escala = np.zeros(len(mu))
                    escala[usar] = sd[usar]
                    modelo = dict(media=[float(v) for v in mu], escala=[float(v) for v in escala],
                                  intercepto=ym, candidatos=len(spec),
                                  terminos=[[j, k, ce, es, float(v)] for (j, k, ce, es), v in zip(spec, w)
                                            if v != 0.0])
    return clave, pred, modelo, sin_converger


@dataclass
class DatosElasticNet:
    """Pares con programa (los únicos que el ElasticNet pronostica) y su matriz de 23 variables."""
    ip: np.ndarray        # posiciones en Pares
    X: np.ndarray
    manana: np.ndarray    # objetivo en la jornada siguiente a la emisión
    lead: np.ndarray
    target: np.ndarray


def datos_elasticnet(S: Serie, pr: Pares) -> DatosElasticNet:
    ip = np.flatnonzero(pr.plan)
    o, t = pr.origin[ip], pr.target[ip]
    X = matriz_elasticnet(S.actual, S.program, S.climate, S.week, libre_horas(S), o - 1, t)
    if not np.isfinite(X).all():
        raise ValueError("Variables no finitas en la matriz del ElasticNet.")
    return DatosElasticNet(ip, X, t // 24 != o // 24, pr.lead[ip], t)


def entrenar_elasticnet(S: Serie, corte_i: int, pr: Pares | None = None,
                        de: DatosElasticNet | None = None) -> dict:
    """Documento ``models/elasticnet.json`` (formato de ``elastic_net``): una regresión por lead y
    por jornada del objetivo con los pares de objetivo < corte_i y la especificación fija
    ``ELASTICNET`` (2.º grado; sin búsqueda). El ajuste corre con un solo hilo de BLAS: con varios, la
    suma de ttr.T @ ttr cambia de orden y los coeficientes en el decimal 15, y con ellos los bytes y la
    huella del candidato (un reintento con otro límite de CPU registraría otra versión)."""
    import elastic_net as EN
    from threadpoolctl import threadpool_limits
    if de is None:
        if pr is None:
            pr = pares(min(S.n, corte_i))
        de = datos_elasticnet(S, pr)
    y = (S.actual / S.program - 1)[de.target]
    antes = de.target < corte_i
    doc = {}
    with threadpool_limits(1):
        for k, leads in ELASTICNET_LEADS.items():
            cfg = (ELASTICNET[k]["l1_ratio"], ELASTICNET[k]["alpha"])
            doc[k] = {}
            for lead in leads:
                tr = np.flatnonzero(antes & (de.manana == (k == "manana")) & (de.lead == lead))
                modelo = ajustar_elasticnet((k, lead), de.X[tr], y[tr], de.X[:0], np.empty(0), [cfg], 2, cfg)[2]
                if modelo is None:
                    raise ValueError(f"ElasticNet: muy pocas filas para «{k}», lead {lead} ({len(tr)}).")
                doc[k][str(lead)] = {c: v for c, v in modelo.items() if c != "candidatos"}
    return dict(
        modelo=EN.NOMBRE, rol="comparador", variables=list(EN.VARIABLES),
        objetivo="real/programa − 1 por lead; pronóstico = max(0, programa·(1 + ajuste)), 0.1 MW",
        formato="por lead: media y escala de cada variable (escala 0: no se usa), intercepto y "
                "terminos [j, k, centro, escala, coef] con k = -1 para un término lineal",
        entrenado_hasta=fecha_de(corte_i - 1).isoformat(), origen="reentrenamiento",
        configuracion={k: dict(ELASTICNET[k], grado=2, max_iter=ELASTICNET_MAX_ITER, tol=ELASTICNET_TOL)
                       for k in ELASTICNET},
        **doc)


def predecir_elasticnet(doc: dict | None, S: Serie, pr: Pares, sel: np.ndarray,
                        de: DatosElasticNet | None = None) -> np.ndarray:
    """Curva del ElasticNet para los pares ``sel`` con programa (NaN en el resto y si no hay modelo):
    la misma cuenta que ``elastic_net.ajuste``, vectorizada. round(max(0, p(1 + ajuste)), 1)."""
    out = np.full(len(pr.origin), np.nan)
    if not doc:
        return out
    if de is None:
        de = datos_elasticnet(S, pr)
    usar = sel[de.ip]
    for k in ELASTICNET_LEADS:
        for lead, m in doc[k].items():
            g = np.flatnonzero(usar & (de.manana == (k == "manana")) & (de.lead == int(lead)))
            if not len(g):
                continue
            media, escala = np.asarray(m["media"], dtype=float), np.asarray(m["escala"], dtype=float)
            z = np.where(escala != 0, (de.X[g] - media) / np.where(escala != 0, escala, 1.0), 0.0)
            total = np.full(len(g), float(m["intercepto"]))
            for j, j2, centro, esc, coef in m["terminos"]:
                total += coef * ((z[:, j] if j2 < 0 else z[:, j] * z[:, j2]) - centro) / esc
            out[de.ip[g]] = _redondeo(S.program[de.target[g]] * (1 + total))
    return out


def calendario_horas(S: Serie, feriados: dict) -> dict[str, int]:
    """holiday_hours de config.json: {str(día desde EPOCH): primera hora feriada}. Los días dentro de S
    salen de S.holiday (como compare_boost); los posteriores, de models/feriados.json["dias"]
    (fecha -> hora). Una fecha de feriados.json dentro de S que no coincide con S -> ValueError."""
    dias = feriados.get("dias", feriados) if isinstance(feriados, dict) else {}
    propio = {}
    for i in np.flatnonzero(S.holiday):
        propio.setdefault(int(i // 24), int(i % 24))
    ultimo_dia = S.n // 24 - 1
    externos = {}
    for fecha, hora in dias.items():
        d = (date.fromisoformat(fecha) - EPOCH).days
        if d < 0:
            continue
        hora = int(hora)
        if d <= ultimo_dia:
            if propio.get(d, 24) != hora:
                raise ValueError(f"El feriado del {fecha} difiere entre feriados.json (hora {hora}) "
                                 f"y los datos (hora {propio.get(d, 'ninguna')}).")
        else:
            externos[d] = hora
    unido = {**propio, **externos}
    return {str(d): unido[d] for d in sorted(unido)}


def artefactos(S: Serie, corte_i: int, feriados: dict, pr: Pares | None = None, x=None, y=None,
               de: DatosElasticNet | None = None) -> dict:
    """Entrena las cuatro familias con los objetivos < corte_i (la serie se recorta antes) y arma los
    artefactos con el formato de producción."""
    Sc = cortar(S, corte_i)
    ridge = {"weights.json": entrenar_ridge_hoy(Sc, corte_i),
             "next_weights.json": entrenar_ridge_manana(Sc, corte_i)}
    seasonal = entrenar_sarimax(Sc, corte_i)
    if pr is None or x is None or y is None:
        pr = pares(corte_i)
        x, y = matriz_arboles(Sc, pr)
    booster = entrenar_lightgbm(Sc, corte_i, pr, x, y)
    config = {"winner": "LightGBM", "valid_from_hour": int(corte_i), "seasonal": seasonal,
              "holiday_hours": calendario_horas(Sc, feriados)}
    elastic = entrenar_elasticnet(S, corte_i, pr, de)   # S sin recortar: pr puede traer objetivos >= corte_i
    elastic["datos_sha256"] = Sc.sha256
    return {"Ridge": ridge, "SARIMAX": {"seasonal": seasonal}, "LightGBM": {"booster": booster},
            "ElasticNet": elastic, "config": config}


def escribir_artefactos(art: dict, carpeta: Path) -> None:
    """Escribe weights.json, next_weights.json, models/config.json y models/trees.model con el mismo
    formato que build_historical/compare_boost (json.dumps sin sangría) y, si el candidato lo trae,
    models/elasticnet.json."""
    carpeta = Path(carpeta)
    (carpeta / "models").mkdir(parents=True, exist_ok=True)
    (carpeta / "weights.json").write_text(json.dumps(art["Ridge"]["weights.json"]), encoding="utf8")
    (carpeta / "next_weights.json").write_text(json.dumps(art["Ridge"]["next_weights.json"]),
                                               encoding="utf8")
    (carpeta / "models" / "config.json").write_text(json.dumps(art["config"]), encoding="utf8")
    art["LightGBM"]["booster"].save_model(str(carpeta / "models" / "trees.model"))
    if art.get("ElasticNet"):
        (carpeta / "models" / "elasticnet.json").write_text(
            json.dumps(art["ElasticNet"], ensure_ascii=False, separators=(",", ":")), encoding="utf8")


def cargar_artefactos(carpeta: Path) -> dict:
    """Inverso de escribir_artefactos: lee una carpeta con el layout de una release (o la raíz del repo).
    ``ElasticNet`` es None si la carpeta no trae models/elasticnet.json (release anterior a F2c)."""
    from lightgbm import Booster
    carpeta = Path(carpeta)
    leer = lambda ruta: json.loads((carpeta / ruta).read_text(encoding="utf8"))  # noqa: E731
    config = leer("models/config.json")
    if config.get("winner") != "LightGBM":
        raise ValueError("El reentrenamiento solo admite LightGBM como modelo de árboles.")
    elastic = leer("models/elasticnet.json") if (carpeta / "models" / "elasticnet.json").exists() else None
    return {"Ridge": {"weights.json": leer("weights.json"), "next_weights.json": leer("next_weights.json")},
            "SARIMAX": {"seasonal": config["seasonal"]},
            "LightGBM": {"booster": Booster(model_file=str(carpeta / "models" / "trees.model"))},
            "ElasticNet": elastic, "config": config}


# ----------------------------------------------------------------------------- 3.3 predicción
def _redondeo(v: np.ndarray) -> np.ndarray:
    return np.round(np.maximum(0, v), 1)


def predecir_ridge(art_ridge: dict, S: Serie, pr: Pares, sel: np.ndarray) -> np.ndarray:
    """Curva Ridge para los pares ``sel`` (NaN fuera de sel y en manana_preliminar).
    Hoy: weights[lead-1] con engine.features(last, hora(t), p[t]); mañana con programa:
    next_weights["weights"][str(lead)] sobre las columnas GROUPS[group]. round(max(0, p(1+x·w)), 1)."""
    out = np.full(len(pr.origin), np.nan)
    masks = pr.scope_masks()
    hoy = np.flatnonzero(sel & masks["hoy"])
    man = np.flatnonzero(sel & masks["manana_programa"])
    w_hoy = np.asarray(art_ridge["weights.json"], dtype=float)
    nxt = art_ridge["next_weights.json"]
    cols = GROUPS[nxt["group"]]
    for idx, manana in ((hoy, False), (man, True)):
        if not len(idx):
            continue
        t, last, lead = pr.target[idx], pr.last[idx], pr.lead[idx]
        x = _x_ridge_hoy(S, last, t)
        if manana:
            tabla = np.full((49, len(cols)), np.nan)
            for k, coef in nxt["weights"].items():
                tabla[int(k)] = coef
            ajuste = np.einsum("nf,nf->n", x[:, cols], tabla[lead])
        else:
            ajuste = np.einsum("nf,nf->n", x, w_hoy[lead - 1])
        out[idx] = _redondeo(S.program[t] * (1 + ajuste))
    return out


def predecir_sarimax(seasonal: dict, S: Serie, pr: Pares, sel: np.ndarray) -> np.ndarray:
    """Igual que multi_model.alternatives para cada origen: errores previos de las 25 horas [o-25, o)
    e = a − base_prev − calendar(prior)·beta, recursión e_j = u e_{j-1} + v e_{j-24} − u v e_{j-25}
    y pronóstico = base + calendar(t)·beta + e. plan=True: modo program (base = programa);
    plan=False: modo median (base = mediana semanal). Redondeo final round(max(0, v), 1)."""
    out = np.full(len(pr.origin), np.nan)
    idx = np.flatnonzero(sel)
    if not len(idx):
        return out
    origins = np.unique(pr.origin[idx])
    cal = _calendario_x(S)
    previas = origins[:, None] + np.arange(-25, 0)
    for modo, clave, base in ((True, "program", S.program), (False, "median", S.week)):
        elegidos = idx[pr.plan[idx] == modo]
        if not len(elegidos):
            continue
        params = seasonal[clave]
        fijo = cal @ np.asarray(params["beta"], dtype=float)
        u, v = params["u"], params["v"]
        E = np.empty((len(origins), 25 + 48))
        E[:, :25] = S.actual[previas] - base[previas] - fijo[previas]
        for k in range(48):
            E[:, 25 + k] = u * E[:, 24 + k] + v * E[:, 1 + k] - u * v * E[:, k]
        t = pr.target[elegidos]
        fila = np.searchsorted(origins, pr.origin[elegidos])
        out[elegidos] = _redondeo(base[t] + fijo[t] + E[fila, 25 + t - pr.origin[elegidos]])
    return out


def predecir_lightgbm(booster, S: Serie, pr: Pares, sel: np.ndarray, x=None) -> np.ndarray:
    """base + booster.predict(x[sel]) con round(max(0, .), 1); NaN fuera de sel."""
    out = np.full(len(pr.origin), np.nan)
    idx = np.flatnonzero(sel)
    if not len(idx):
        return out
    if x is None:
        sub = Pares(pr.origin[idx], pr.target[idx], pr.lead[idx], pr.plan[idx])
        xs = matriz_arboles(S, sub)[0]
    else:
        xs = x[idx]
    base = np.where(pr.plan[idx], S.program[pr.target[idx]], S.week[pr.target[idx]])
    out[idx] = _redondeo(base + booster.predict(xs))
    return out


def metricas(error: np.ndarray, masks: dict, sel: np.ndarray) -> dict:
    """n, MAE, sesgo y RMSE por escenario (como protocolo.metricas); ignora los NaN."""
    out = {}
    for scope in ESCENARIOS:
        if scope not in masks:
            continue
        e = error[masks[scope] & sel]
        e = e[np.isfinite(e)]
        out[scope] = dict(n=int(len(e)), mae=float(np.abs(e).mean()) if len(e) else float("nan"),
                          bias=float(e.mean()) if len(e) else float("nan"),
                          rmse=float(np.sqrt((e ** 2).mean())) if len(e) else float("nan"))
    return out


def diebold_mariano(e1: np.ndarray, e2: np.ndarray, origin: np.ndarray, lags: int = 2):
    """Prueba DM sobre la pérdida absoluta agregada por jornada de emisión (copia de
    entrenamiento/protocolo.py). Devuelve (diferencia media MW, estadístico, valor p bilateral).
    Negativo: e1 es mejor. Con varianza nula: (0, 0, 1) si la diferencia es nula y p = 0 si no. Con
    T <= 2·lags + 1 jornadas: estadístico y p NaN (sin evidencia)."""
    from math import erf, sqrt
    d = np.abs(e1) - np.abs(e2)
    day = origin // 24
    keys = np.unique(day)
    series = np.array([d[day == k].mean() for k in keys])
    T = len(series)
    mean = series.mean()
    if T <= 2 * lags + 1:
        # Muy pocas jornadas para estimar la varianza HAC: sin evidencia (decidir lo trata como no significativo).
        return float(mean), math.nan, math.nan
    c = series - mean
    var = c @ c / T
    for k in range(1, lags + 1):
        var += 2 * (1 - k / (lags + 1)) * (c[k:] @ c[:-k]) / T
    if not var > 0:
        # Diferencia constante entre jornadas: nula -> sin evidencia; no nula -> evidencia total.
        return (0.0, 0.0, 1.0) if mean == 0 else (float(mean), math.copysign(math.inf, mean), 0.0)
    stat = mean / np.sqrt(var / T)
    p = 2 * (1 - 0.5 * (1 + erf(abs(stat) / sqrt(2))))
    return float(mean), float(stat), float(p)


# ----------------------------------------------------------------------------- 3.4 evaluación
def _limpio(v):
    """Convierte a tipos JSON (NaN/inf -> None, numpy -> Python)."""
    if isinstance(v, dict):
        return {str(k): _limpio(x) for k, x in v.items()}
    if isinstance(v, (list, tuple)):
        return [_limpio(x) for x in v]
    if isinstance(v, (np.bool_, bool)):
        return bool(v)
    if isinstance(v, (np.integer, int)):
        return int(v)
    if isinstance(v, (np.floating, float)):
        return float(v) if math.isfinite(v) else None
    return v


def errores(art: dict, S: Serie, pr: Pares, sel: np.ndarray, x=None, de: DatosElasticNet | None = None) -> dict:
    """Error (pronóstico − real) de cada familia sobre los pares sel. Sin ElasticNet en ``art`` (una
    release anterior a F2c) sus errores son NaN: no hay con qué comparar y la decisión es «no_apto»."""
    real = S.actual[pr.target]
    return {"Ridge": predecir_ridge(art["Ridge"], S, pr, sel) - real,
            "SARIMAX": predecir_sarimax(art["SARIMAX"]["seasonal"], S, pr, sel) - real,
            "LightGBM": predecir_lightgbm(art["LightGBM"]["booster"], S, pr, sel, x) - real,
            "ElasticNet": predecir_elasticnet(art.get("ElasticNet"), S, pr, sel, de) - real}


def decidir(comparacion: dict) -> dict:
    """Regla §3.4. ``comparacion[f][s]`` = {"mae_candidato", "mae_operativo", "dm_diferencia", "dm_p"}.
    Familia «apto» si en todos sus escenarios PRINCIPALES el MAE del candidato <= el del operativo y
    en ningún escenario EVALUADO el candidato es significativamente peor (p < ALFA_DM y diferencia
    media > 0). El par SARIMAX+LightGBM es «apto» solo si ambas lo son."""
    dec = {}
    for f in FAMILIAS:
        esc = comparacion[f]
        mejor = all(esc[s]["mae_candidato"] is not None and esc[s]["mae_operativo"] is not None
                    and esc[s]["mae_candidato"] <= esc[s]["mae_operativo"] for s in PRINCIPALES[f])
        peor = any(esc[s]["dm_p"] is not None and esc[s]["dm_p"] < ALFA_DM
                   and esc[s]["dm_diferencia"] is not None and esc[s]["dm_diferencia"] > 0
                   for s in EVALUADOS[f])
        dec[f] = "apto" if mejor and not peor else "no_apto"
    par = "apto" if dec["SARIMAX"] == dec["LightGBM"] == "apto" else "no_apto"
    return {"decisiones": dec, "decision_par": par}


def comparar_errores(err_c: dict, err_o: dict, origin: np.ndarray, masks: dict, sel: np.ndarray) -> dict:
    """Por familia y escenario EVALUADO: métricas del candidato y del operativo sobre los MISMOS pares
    (sel y ambos errores finitos) y DM del candidato frente al operativo. Lista para ``decidir``."""
    comparacion = {}
    for f in FAMILIAS:
        esc = {}
        for s in EVALUADOS[f]:
            m = masks[s] & sel & np.isfinite(err_c[f]) & np.isfinite(err_o[f])
            mc = metricas(err_c[f], {s: m}, m)[s]
            mo = metricas(err_o[f], {s: m}, m)[s]
            if m.any():
                dif, est, p = diebold_mariano(err_c[f][m], err_o[f][m], origin[m])
            else:
                dif = est = p = float("nan")
            esc[s] = dict(n=mc["n"], mae_candidato=mc["mae"], mae_operativo=mo["mae"],
                          diferencia_mae=mc["mae"] - mo["mae"], sesgo_candidato=mc["bias"],
                          sesgo_operativo=mo["bias"], rmse_candidato=mc["rmse"],
                          rmse_operativo=mo["rmse"], dm_diferencia=dif, dm_estadistico=est, dm_p=p)
        comparacion[f] = _limpio(esc)
    return comparacion


def _fin_operativo(operativo: dict) -> dict:
    """Primera hora que el operativo NO vio, por familia (None si no se puede saber)."""
    cfg = operativo.get("config") or {}
    nxt = (operativo.get("Ridge") or {}).get("next_weights.json") or {}
    ridge = None
    if nxt.get("trained_through"):
        ridge = indice(date.fromisoformat(nxt["trained_through"])) + 24
    vigencia = cfg.get("valid_from_hour")
    elastic = (operativo.get("ElasticNet") or {}).get("entrenado_hasta")
    return {"Ridge": ridge, "SARIMAX": vigencia, "LightGBM": vigencia,
            "ElasticNet": indice(date.fromisoformat(elastic)) + 24 if elastic else None}


def comparador_vs_oficial(err: dict, origin: np.ndarray, masks: dict, sel: np.ndarray) -> dict:
    """ElasticNet frente a Ridge, los dos de evaluación (entrenados con los mismos datos, objetivos < B),
    sobre los mismos pares de la ventana. Diferencia negativa: el ElasticNet es mejor. Es evidencia
    para una eventual promoción a curva oficial; el reentrenamiento no decide nada con ella."""
    out = {}
    for s in ELASTICNET_ESCENARIOS:
        m = masks[s] & sel & np.isfinite(err["ElasticNet"]) & np.isfinite(err["Ridge"])
        me = metricas(err["ElasticNet"], {s: m}, m)[s]
        mr = metricas(err["Ridge"], {s: m}, m)[s]
        dif, est, p = diebold_mariano(err["ElasticNet"][m], err["Ridge"][m], origin[m]) if m.any() \
            else (float("nan"),) * 3
        out[s] = dict(n=me["n"], mae_elasticnet=me["mae"], mae_ridge=mr["mae"],
                      diferencia_mae=me["mae"] - mr["mae"], sesgo_elasticnet=me["bias"], sesgo_ridge=mr["bias"],
                      dm_diferencia=dif, dm_estadistico=est, dm_p=p)
    return _limpio(out)


def evaluar(S: Serie, corte: date, operativo: dict, ventana: int = VENTANA_EVALUACION,
            feriados: dict | None = None) -> dict:
    """Compara el candidato con el operativo en las ``ventana`` jornadas de emisión [corte−ventana, corte).

    B = índice(corte − ventana días), E = índice(corte); S debe cubrir hasta corte−1 (E <= S.n).
    El candidato de evaluación se entrena con objetivos < B (mismo código que el definitivo) y ambos se
    miden sobre los MISMOS pares B <= origin < E−24 (se excluye la última jornada de emisión para que
    existan todos los objetivos, como en F2).

    Por qué 14 días y no 28: con reentrenamiento mensual el operativo se entrenó ~30 días antes del nuevo
    corte. Con una ventana de 28 días el candidato de evaluación (entrenado hasta corte−28) sería casi el
    mismo modelo que el operativo y la comparación no diría nada. Con 14 días el candidato de evaluación
    tiene ~16 días más de datos recientes que el operativo y ambos se miden en dos semanas que ninguno vio.

    Si el operativo se entrenó con objetivos >= B (por ejemplo, tras un reentrenamiento por deriva), el
    aviso ``operativo_en_muestra`` lo indica: la comparación favorece al operativo (es conservadora).
    """
    E = indice(corte)
    B = indice(corte - timedelta(days=ventana))
    if ventana < VENTANA_MINIMA:
        # Con T jornadas de emisión (ventana − 1) la varianza Newey–West con 2 rezagos necesita T > 2·2+1;
        # con 1 o 2 jornadas la prueba DM da p ≈ 0 ante cualquier diferencia (ruido = «peor»).
        raise ValueError(f"La ventana de evaluación debe tener al menos {VENTANA_MINIMA} días.")
    if E > S.n:
        raise ValueError(f"Faltan datos: la serie llega al {fecha_de(S.n - 1)} y el corte {corte} "
                         f"requiere datos hasta el {corte - timedelta(days=1)}.")
    if B <= WARMUP + 48:
        raise ValueError("No hay historia suficiente antes de la ventana de evaluación.")
    SE = cortar(S, E)
    pr = pares(E)
    x, y = matriz_arboles(SE, pr)
    masks = pr.scope_masks()
    sel = (pr.origin >= B) & (pr.origin < E - 24)
    de = datos_elasticnet(SE, pr)
    candidato = artefactos(SE, B, feriados or {}, pr, x, y, de)
    err_c = errores(candidato, SE, pr, sel, x, de)
    err_o = errores(operativo, SE, pr, sel, x, de)
    comparacion = comparar_errores(err_c, err_o, pr.origin, masks, sel)
    familias = {f: {"principales": list(PRINCIPALES[f]), "evaluados": list(EVALUADOS[f]),
                    "escenarios": comparacion[f]} for f in FAMILIAS}
    dec = decidir(comparacion)
    for f in FAMILIAS:
        familias[f]["decision"] = dec["decisiones"][f]
    fin_op = _fin_operativo(operativo)
    en_muestra = {f: (v is not None and v > B) for f, v in fin_op.items()}
    n_esc = {s: int((masks[s] & sel).sum()) for s in ESCENARIOS}
    informe = {
        "ventana": {"dias": int(ventana), "inicio_emision": fecha_de(B).isoformat(),
                    "fin_emision": fecha_de(E - 25).isoformat(), "fin_objetivos": fecha_de(E - 1).isoformat(),
                    "B": int(B), "E": int(E)},
        "n": n_esc,
        "familias": familias,
        "decisiones": dec["decisiones"],
        "decision_par": dec["decision_par"],
        "elasticnet_vs_oficial": {"modelos": "ElasticNet y Ridge de evaluación (objetivos < B)",
                                  "escenarios": comparador_vs_oficial(err_c, pr.origin, masks, sel)},
        "alfa_dm": ALFA_DM,
        "candidato_evaluacion": {"fin_entrenamiento": fecha_de(B - 1).isoformat()},
        "operativo": {"vigencia_desde": {f: (fecha_de(v).isoformat() if v is not None else None)
                                         for f, v in fin_op.items()}},
        "avisos": {"operativo_en_muestra": any(en_muestra.values()),
                   "operativo_en_muestra_por_familia": en_muestra},
    }
    return _limpio(informe)


def reentrenar(S: Serie, corte: date, operativo: dict, feriados: dict):
    """Evalúa (``evaluar``) y entrena el candidato definitivo con todos los datos < corte.
    Devuelve (informe, art_final); art_final es lo que se registraría como «candidato»."""
    E = indice(corte)
    informe = evaluar(S, corte, operativo, VENTANA_EVALUACION, feriados)
    SE = cortar(S, E)
    art_final = artefactos(SE, E, feriados)
    informe.update({"corte": corte.isoformat(), "horas": int(E), "sha256_datos": SE.sha256,
                    "fin_entrenamiento": (corte - timedelta(days=1)).isoformat(),
                    "ventana_dias": VENTANA_EVALUACION})
    return informe, art_final


# ----------------------------------------------------------------------------- 3.5 ampliación
class Pendiente(Exception):
    """Dato aún no disponible o no firme (el servicio responde 409)."""

    def __init__(self, faltan):
        self.faltan = list(faltan)
        super().__init__("Faltan datos: " + "; ".join(self.faltan))


def dias_a_ampliar(ultimo_dia_base: date, corte: date) -> list[date]:
    """Días > ultimo_dia_base y < corte."""
    out, d = [], ultimo_dia_base + timedelta(days=1)
    while d < corte:
        out.append(d)
        d += timedelta(days=1)
    return out


def _veinticuatro(valores, nombre: str, dia: date, positivo: bool) -> list[float] | None:
    """24 floats o None si falta alguno; ValueError si hay valores inválidos."""
    if valores is None:
        return None
    valores = list(valores)
    if len(valores) != 24 or any(v is None for v in valores):
        return None
    out = [float(v) for v in valores]
    if not all(math.isfinite(v) for v in out) or any((v <= 0) if positivo else (v < 0) for v in out):
        raise ValueError(f"{nombre} inválido el {dia}.")
    return out


def _clima_horas(clima, dia: date) -> list[tuple] | None:
    if clima is None:
        return None
    out = []
    for h in range(24):
        if isinstance(clima, dict):
            v = clima.get(h, clima.get(str(h)))
        else:
            v = clima[h] if h < len(clima) else None
        if isinstance(v, dict):
            v = [v.get(k) for k in WEATHER]
        if v is None or len(v) != 4 or any(c is None for c in v):
            return None
        v = tuple(float(c) for c in v)
        if not all(math.isfinite(c) for c in v):
            raise ValueError(f"Clima inválido el {dia} a las {h} h.")
        out.append(v)
    return out


def ampliar(filas_base, corte: date, hoy: date, fuente_pd, fuente_programa, fuente_clima,
            feriados) -> list[dict]:
    """Filas nuevas (9 columnas) para los días después del último de la base y antes del corte.

    Cada día D debe ser firme (D <= hoy − DIAS_FIRMEZA). actual = fuente_pd(D) (24 floats),
    program = fuente_programa(D) (24 floats > 0), clima = fuente_clima(D) (24 tuplas o dict
    hora -> (temperatura, nubosidad, radiación, viento)); es_feriado = 1 desde la primera hora feriada
    de feriados[D]. Un dato faltante -> Pendiente con la lista de todo lo que falta. No escribe nada."""
    dias_fer = feriados.get("dias", feriados) if isinstance(feriados, dict) else {}
    if filas_base:
        ultimo = max(date.fromisoformat(str(r["date"])) for r in filas_base)
    else:
        ultimo = EPOCH - timedelta(days=1)
    limite = hoy - timedelta(days=DIAS_FIRMEZA)
    faltan, nuevas = [], []
    for d in dias_a_ampliar(ultimo, corte):
        if d > limite:
            faltan.append(f"posdespacho firme de {d}")
            continue
        actual = _veinticuatro(fuente_pd(d), "Posdespacho", d, positivo=False)
        program = _veinticuatro(fuente_programa(d), "Programa", d, positivo=True)
        clima = _clima_horas(fuente_clima(d), d)
        if actual is None:
            faltan.append(f"posdespacho de {d}")
        if program is None:
            faltan.append(f"programa de {d}")
        if clima is None:
            faltan.append(f"clima de {d}")
        if actual is None or program is None or clima is None:
            continue
        primera = int(dias_fer.get(d.isoformat(), 24))
        for h in range(24):
            t, c, r, w = clima[h]
            nuevas.append({"date": d.isoformat(), "hour": h, "program": program[h], "actual": actual[h],
                           "temperature": t, "cloud": c, "radiation": r, "wind": w,
                           "es_feriado": int(h >= primera)})
    if faltan:
        raise Pendiente(faltan)
    return nuevas


def _puntos():
    return json.loads((ROOT / "models" / "clima_puntos.json").read_text(encoding="utf8"))


def clima_open_meteo(dia: date, get) -> list[tuple]:
    """24 tuplas (temperature, cloud, radiation, wind) del día con la MISMA agregación que
    pronostico_vivo.weather: 55 puntos ponderados de models/clima_puntos.json; el intervalo h -> h+1
    toma T y R al final (h+1) y el promedio de N y V en h y h+1. Pide start_date=D y end_date=D+1 para
    tener la hora 24. Primero historical-forecast-api y, si falla, archive-api. ``get(url) -> bytes``.
    Se redondea a 3 decimales, como historico.csv. Grilla incompleta o valores None -> Pendiente."""
    puntos = _puntos()
    consulta = dict(latitude=",".join(str(p[0]) for p in puntos),
                    longitude=",".join(str(p[1]) for p in puntos),
                    start_date=str(dia), end_date=str(dia + timedelta(days=1)),
                    hourly=",".join(VARIABLES_OPEN_METEO), timezone="America/Guatemala",
                    wind_speed_unit="ms")
    motivos = []
    for url in (URL_HISTORICO_PRONOSTICO, URL_ARCHIVO):
        try:
            return _agregar(json.loads(get(url + "?" + urlencode(consulta))), puntos, dia)
        except (Pendiente, ValueError, TypeError, KeyError, IndexError, OSError) as exc:
            motivos.append(f"{url.split('/')[2]}: {exc}")
    raise Pendiente([f"clima de {dia} ({' | '.join(motivos)})"])


def _agregar(grids, puntos, dia: date) -> list[tuple]:
    if isinstance(grids, dict):
        grids = [grids]
    if len(grids) != len(puntos):
        raise ValueError("Cobertura meteorológica incompleta")
    times = grids[0]["hourly"]["time"]
    for i, grid in enumerate(grids):
        if grid.get("location_id", 0) != i or grid["hourly"]["time"] != times \
                or grid["utc_offset_seconds"] != -21600:
            raise ValueError("Grilla meteorológica desalineada")
    inicio = f"{dia}T00:00"
    if inicio not in times:
        raise ValueError("La grilla no trae el día pedido")
    j = times.index(inicio)
    if len(times) < j + 25 or times[j + 24] != f"{dia + timedelta(days=1)}T00:00":
        raise Pendiente([f"clima de {dia} (grilla incompleta)"])
    totales = []
    for t in range(j, j + 25):
        fila = []
        for k in VARIABLES_OPEN_METEO:
            valores = [grid["hourly"][k][t] for grid in grids]
            if any(v is None for v in valores):
                raise Pendiente([f"clima de {dia} ({k} sin dato a las {times[t]})"])
            fila.append(sum(p[2] * v for p, v in zip(puntos, valores)))
        totales.append(fila)
    out = []
    for a, b in zip(totales, totales[1:]):
        out.append(tuple(round(v, 3) for v in (b[0], (a[1] + b[1]) / 2, b[2], (a[3] + b[3]) / 2)))
    return out
