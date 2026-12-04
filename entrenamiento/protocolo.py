"""Protocolo único de evaluación temporal para Ridge, SARIMAX y LightGBM.

Convenciones (hora de Guatemala, índice horario desde EPOCH = 2025-12-01 00:00):
- origin ``o``: primera hora aún abierta al emitir; el último cierre conocido es ``o-1``.
  El corte del tablero es ``o % 24`` (a las 07:05 se emite con o = 07:00, último cierre 06:00-07:00).
- target ``t = o + lead - 1`` con lead 1..48 (siguiente hora = lead 1).
- Escenarios (mismos pares para todos los modelos):
    siguiente          con programa, t == o
    hoy                con programa, t en la misma jornada que o (incluye la siguiente hora)
    manana_programa    con programa de mañana ya recibido, t en la jornada siguiente
    manana_preliminar  sin programa de mañana, t en la jornada siguiente
- Bloques por fecha de emisión. Validación con entrenamiento creciente: jun–jul, ago–sep y oct 2026.
  Prueba: modelos fijados al 31/10/2026, emisiones 01/11–01/12/2026, objetivos hasta 02/12/2026.
  En cada bloque se excluye la última jornada de emisión para que todos los objetivos existan.
- Entrenamiento de un bloque: solo pares cuyo objetivo cerró antes del inicio del bloque.
"""
from __future__ import annotations

import csv
import hashlib
from dataclasses import dataclass
from datetime import date
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
CSV = ROOT / "historico.csv"
EPOCH = date(2025, 12, 1)  # lunes
WEATHER = ("temperature", "cloud", "radiation", "wind")
BLOCKS = ["2026-06-01", "2026-08-01", "2026-10-01", "2026-11-01", "2026-12-03"]
VALIDATION = (0, 1, 2)
TEST = 3
SCOPES = ("siguiente", "hoy", "manana_programa", "manana_preliminar")
WARMUP = 672  # cuatro semanas para la mediana de referencia
REFERENCIAS_MAE = {  # valores de los requisitos (MW, prueba)
    ("AMM", "siguiente"): 48.89, ("Ridge", "siguiente"): 29.19,
    ("SARIMAX", "manana_preliminar"): 45.90, ("LightGBM", "manana_programa"): 41.79,
}


def index(day: str) -> int:
    return (date.fromisoformat(day) - EPOCH).days * 24


@dataclass
class Datos:
    rows: list
    dates: np.ndarray
    actual: np.ndarray
    program: np.ndarray
    holiday: np.ndarray
    climate: np.ndarray  # (4, n) en el orden de WEATHER
    week: np.ndarray     # mediana de la misma hora hace 7, 14, 21 y 28 días
    sha256: str

    @property
    def n(self) -> int:
        return len(self.actual)


def cargar(path: Path = CSV) -> Datos:
    raw = Path(path).read_bytes()
    with open(path, encoding="utf-8-sig", newline="") as f:
        rows = list(csv.DictReader(f))
    for i, r in enumerate(rows):
        if index(r["date"]) + int(r["hour"]) != i:
            raise ValueError(f"Hueco o desorden en la fila {i}")
    col = lambda k: np.array([float(r[k]) for r in rows])
    a, p = col("actual"), col("program")
    n = len(a)
    week = np.full(n, np.nan)
    week[WARMUP:] = np.median([a[WARMUP - l:n - l] for l in (168, 336, 504, 672)], axis=0)
    return Datos(rows, np.array([r["date"] for r in rows]), a, p, col("es_feriado"),
                 np.array([col(k) for k in WEATHER]), week, hashlib.sha256(raw).hexdigest())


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
    """Todos los pares emisión–objetivo, en el mismo orden que compare_boost.py."""
    parts = []
    for lead in range(1, 49):
        o = np.arange(WARMUP, n - lead + 1)
        t = o + lead - 1
        tomorrow = t // 24 - o // 24
        for plan in (True, False):
            take = (tomorrow <= 1) if plan else (tomorrow == 1)
            parts.append((o[take], t[take], np.full(take.sum(), lead), np.full(take.sum(), plan)))
    return Pares(*map(np.concatenate, zip(*parts)))


def bloque(pr: Pares, b: int):
    """(máscara de entrenamiento, máscara de evaluación) del bloque b."""
    begin, end = index(BLOCKS[b]), index(BLOCKS[b + 1])
    return pr.target < begin, (pr.origin >= begin) & (pr.origin < end - 24)


def metricas(error: np.ndarray, masks: dict, sel: np.ndarray) -> dict:
    """MAE, sesgo, RMSE y n por escenario para los pares ``sel``; error = pronóstico − real."""
    out = {}
    for scope in SCOPES:
        e = error[masks[scope] & sel]
        e = e[np.isfinite(e)]
        out[scope] = dict(n=int(len(e)), mae=float(np.abs(e).mean()) if len(e) else float("nan"),
                          bias=float(e.mean()) if len(e) else float("nan"),
                          rmse=float(np.sqrt((e ** 2).mean())) if len(e) else float("nan"))
    return out


def agrupar(por_bloque: dict) -> dict:
    """Agrega métricas de varios bloques ponderando por n (validación acumulada)."""
    out = {}
    for scope in SCOPES:
        items = [m[scope] for m in por_bloque.values() if m[scope]["n"]]
        n = sum(i["n"] for i in items)
        if not n:
            out[scope] = dict(n=0, mae=float("nan"), bias=float("nan"), rmse=float("nan"))
            continue
        out[scope] = dict(n=n, mae=sum(i["mae"] * i["n"] for i in items) / n,
                          bias=sum(i["bias"] * i["n"] for i in items) / n,
                          rmse=float(np.sqrt(sum(i["rmse"] ** 2 * i["n"] for i in items) / n)))
    return out


def diebold_mariano(e1: np.ndarray, e2: np.ndarray, origin: np.ndarray, lags: int = 2):
    """Prueba DM sobre la pérdida absoluta agregada por jornada de emisión.

    Los pares de una misma jornada se solapan (mismos objetivos en distintos cortes), por eso
    se promedia la diferencia de pérdidas por jornada y se usa varianza Newey-West.
    Devuelve (diferencia media MW, estadístico, valor p bilateral). Negativo: e1 es mejor.
    """
    from math import erf, sqrt
    d = np.abs(e1) - np.abs(e2)
    day = origin // 24
    keys = np.unique(day)
    series = np.array([d[day == k].mean() for k in keys])
    T = len(series)
    mean = series.mean()
    c = series - mean
    var = c @ c / T
    for k in range(1, lags + 1):
        var += 2 * (1 - k / (lags + 1)) * (c[k:] @ c[:-k]) / T
    stat = mean / np.sqrt(var / T)
    p = 2 * (1 - 0.5 * (1 + erf(abs(stat) / sqrt(2))))
    return float(mean), float(stat), float(p)


if __name__ == "__main__":
    d = cargar()
    pr = pares(d.n)
    masks = pr.scope_masks()
    print("sha256", d.sha256, "horas", d.n, "pares", len(pr.origin))
    base = np.where(pr.plan, d.program[pr.target], d.week[pr.target])
    err = base - d.actual[pr.target]
    for b in range(4):
        _, sel = bloque(pr, b)
        m = metricas(err, masks, sel)
        print(b, {k: (v["n"], round(v["mae"], 2)) for k, v in m.items()})
