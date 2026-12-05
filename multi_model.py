"""Shared forecast features and inference. Hours are Guatemala local intervals."""
from datetime import date
from functools import lru_cache
import json
import sys
import numpy as np
from engine import ROOT

EPOCH = date(2025, 12, 1)  # Monday
WEATHER = ("temperature", "cloud", "radiation", "wind")


def calendar(index, holidays):
    index = np.asarray(index)
    columns = [np.ones(len(index))]
    for period, count in [(24, 4), (168, 3)]:
        phase = index[:, None] * (2*np.pi/period) * np.arange(1, count+1)
        columns.extend(np.sin(phase).T)
        columns.extend(np.cos(phase).T)
    return np.column_stack([*columns, holidays])


def tree_features(target, lead, scheduled, baseline, weekly, actual, program, weather, holiday):
    return np.column_stack([lead, scheduled, baseline, weekly - baseline,
                            actual, actual - program, baseline - program,
                            target % 24, (target // 24) % 7, holiday, *weather]).astype("float32")


def seasonal_fit(residual, design):
    u = v = 0.
    for _ in range(120):
        def whiten(x):
            return x[25:] - u*x[24:-1] - v*x[1:-24] + u*v*x[:-25]
        beta = np.linalg.lstsq(whiten(design), whiten(residual), rcond=None)[0]
        error = residual - design @ beta
        old = (u, v)
        for first in [True, False]:
            lag, other, coefficient = (error[24:-1], error[1:-24], v) if first else (error[1:-24], error[24:-1], u)
            x = lag - coefficient*error[:-25]
            ar = np.clip(x @ (error[25:] - coefficient*other) / max(x @ x, 1e-12), -.995, .995)
            if first:
                u = ar
            else:
                v = ar
        if max(abs(u-old[0]), abs(v-old[1])) < 1e-8:
            break
    return dict(beta=beta.tolist(), u=float(u), v=float(v))


@lru_cache
def feriados_dias():
    """{índice de día desde EPOCH: primera hora feriada} de models/feriados.json.

    Se lee siempre del código (ROOT), no de la release: el calendario es un dato del país que se
    mantiene a mano cada año y una release vieja no debe olvidar los feriados que vienen."""
    dias = json.loads((ROOT / "models" / "feriados.json").read_text(encoding="utf8"))["dias"]
    return {(date.fromisoformat(d) - EPOCH).days: int(h) for d, h in dias.items()}


def holiday_hours(spec):
    """Calendario unido {str(día): primera hora feriada} para la inferencia.

    config.json solo trae los feriados de los datos con que se entrenó (hasta el corte); sin la
    unión, el 24, 25 y 31 de diciembre o el 1 de enero siguientes se tratarían como días normales.
    En los días ENTRENADOS (antes de valid_from_hour) manda el spec: es lo que vio el entrenamiento.
    Los días posteriores salen siempre de models/feriados.json, aunque el spec los traiga (una release
    reentrenada copia los feriados futuros del calendario de su momento): así una corrección posterior
    del calendario, como el traslado anual del Día del Ejército, se aplica sin reentrenar.
    Si feriados.json no se puede leer, se usa solo el spec y se avisa: un error de edición del
    calendario no debe impedir la emisión."""
    try:
        externos = feriados_dias()
    except Exception as exc:  # noqa: BLE001 - el calendario es un complemento, no un requisito
        print(f"ADVERTENCIA: models/feriados.json no se pudo leer ({exc!r}); se usan solo los feriados "
              "del modelo.", file=sys.stderr, flush=True)
        return dict(spec["holiday_hours"])
    entrenado = spec["valid_from_hour"] // 24
    union = {str(k): h for k, h in externos.items() if k >= entrenado}
    union.update({k: h for k, h in spec["holiday_hours"].items() if int(k) < entrenado})
    return union


@lru_cache
def bundle(root=ROOT):
    spec = json.loads((root / "models" / "config.json").read_text())
    path = str(root / "models" / "trees.model")
    if spec["winner"] == "LightGBM":
        from lightgbm import Booster
        model = Booster(model_file=path)
    elif spec["winner"] == "XGBoost":
        from xgboost import XGBRegressor
        model = XGBRegressor(n_jobs=2)
        model.load_model(path)
    else:
        from catboost import CatBoostRegressor
        model = CatBoostRegressor()
        model.load_model(path)
    return spec, model


def alternatives(state, cut, plan, past, root=ROOT):
    """past(index) returns (actual, program) for closed intervals, NaNs for gaps."""
    spec, tree = bundle(root)
    start = (date.fromisoformat(state["date"]) - EPOCH).days*24
    if start < spec["valid_from_hour"]:
        return {}
    origin = start + cut
    recent = state["previous"] if not cut else state["readings"][cut-1]
    prior = np.arange(origin-25, origin)
    target = np.arange(origin, start+48)
    calendario = holiday_hours(spec)
    def holidays(idx):
        return np.asarray([calendario.get(str(i//24), 24) <= i%24 for i in idx])
    def lookup(i):
        if i >= origin:
            raise ValueError("Lectura posterior al último cierre")
        if i >= start:
            r = state["readings"][i-start]
            return r["actual"], r["program"]
        if i == start-1:
            return state["previous"]["actual"], state["previous"]["program"]
        return past(int(i))
    def weekly(idx):
        return np.median([[lookup(i-lag)[0] for i in idx] for lag in (168,336,504,672)],axis=0)
    known = np.asarray([lookup(i) for i in prior])
    week = weekly(target)
    scheduled = np.array([i < start+24 or plan is not None for i in target])
    baseline = week.copy()
    baseline[:24-cut] = state["program"][cut:]
    if plan:
        baseline[24-cut:] = plan["program"]
    lead = target-origin+1
    meteo = [np.repeat(recent[k], len(target)) for k in WEATHER]
    x = tree_features(target, lead, scheduled, baseline, week, recent["actual"]*np.ones(len(target)),
                      recent["program"], meteo, holidays(target))
    tree_curve = baseline.copy()
    valid = np.isfinite(baseline)
    if valid.any():
        tree_curve[valid] += tree.predict(x[valid])
    season_curve = np.full(len(target), np.nan)
    for mode in np.unique(scheduled):
        params = spec["seasonal"]["program" if mode else "median"]
        beta = params["beta"]
        past_base = known[:, 1] if mode else weekly(prior)
        errors = list(known[:, 0] - past_base - calendar(prior, holidays(prior)) @ beta)
        fixed = calendar(target, holidays(target)) @ beta
        u, v = params["u"], params["v"]
        for j in range(len(target)):
            errors.append(u*errors[-1] + v*errors[-24] - u*v*errors[-25])
            if scheduled[j] == mode:
                season_curve[j] = baseline[j]+fixed[j]+errors[-1]
    def serialize(curve):
        return [round(max(0.,float(v)),1) if np.isfinite(v) else None for v in curve]
    return {"SARIMAX":serialize(season_curve), spec["winner"]:serialize(tree_curve)}
