"""Auditoría adversarial del experimento Ridge (entrenamiento/ridge.py).

Verificación independiente (no reutiliza el ajuste ni las variables del script auditado):
  A. Base: ridge alpha=2 con intercepto sin penalizar ajustada con scikit-learn por lead y por
     escenario (objetivos < 2026-11-01, origen desde la hora 1) -> MAE de prueba y contraste con
     weights.json / next_weights.json desplegados.
  B. Candidatos: predicción de la prueba con los pesos de entrenamiento/candidatos/ridge usando
     una implementación vectorizada propia -> MAE de prueba y contraste con el npz 'mejor'.
  C. Re-ajuste propio (IRLS de Huber + ponderación MW² + vida media) con objetivos < 2026-11-01
     para comprobar que los candidatos no vieron datos de la prueba.
  D. Inferencia real: engine.predict y horizon.issue_next con los candidatos en TODAS las
     jornadas de prueba (incluida 2026-11-15), tolerancia 0.1 MW.
  E. Sonda de fuga: se reemplazan por NaN/ruido los datos de horas >= origin y se comprueba que
     las variables del script auditado (ridge.variables) no cambian.

Ejecución:  .venv/Scripts/python.exe entrenamiento/auditoria/ridge_auditoria.py
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np
from sklearn.linear_model import Ridge

AQUI = Path(__file__).resolve().parent
ENT = AQUI.parent
RAIZ = ENT.parent
sys.path[:0] = [str(ENT), str(RAIZ)]

from protocolo import bloque, cargar, diebold_mariano, index, metricas, pares  # noqa: E402

D = cargar()
N = D.n
A, P = D.actual, D.program
T_, C_, R_, V_ = D.climate
PR = pares(N)
MK = PR.scope_masks()
_, TEST = bloque(PR, 3)
CORTE = index("2026-11-01")
CAND = ENT / "candidatos" / "ridge"
NPZ = np.load(ENT / "resultados" / "ridge_errores_prueba.npz")


def x9(o, t):
    """Nueve variables de engine.features, escritas de nuevo a partir del CSV."""
    u = o - 1
    h = t % 24
    return np.column_stack([
        np.ones(len(o)), (A[u] / P[u] - 1) * 10, (T_[u] - 23) / 8, (C_[u] - 50) / 40,
        R_[u] / 800, V_[u] / 6, np.sin(2 * np.pi * h / 24), np.cos(2 * np.pi * h / 24),
        P[t] / P[u] - 1])


def pares_entreno(lead, manana):
    t = np.arange(lead, N)
    o = t - lead + 1
    k = (t // 24 - o // 24) == int(manana)
    t, o = t[k], o[k]
    f = t < CORTE
    return o[f], t[f]


def pred(o, t, coef):
    return np.round(np.maximum(0, P[t] * (1 + (x9(o, t) * coef).sum(1))), 1)


def mae(e):
    return float(np.abs(e).mean())


# ------------------------------------------------------------------ A. base independiente
def base_sklearn():
    coef_h, coef_m = {}, {}
    for manana, leads, dst in ((False, range(1, 25), coef_h), (True, range(2, 49), coef_m)):
        for lead in leads:
            o, t = pares_entreno(lead, manana)
            X = x9(o, t)
            y = A[t] / P[t] - 1
            r = Ridge(alpha=2.0, fit_intercept=True, solver="cholesky").fit(X[:, 1:], y)
            dst[lead] = np.r_[r.intercept_, r.coef_]
    return coef_h, coef_m


def errores(coef_h, coef_m):
    e = np.full(len(PR.origin), np.nan)
    nd = PR.target // 24 != PR.origin // 24
    for manana, dst in ((False, coef_h), (True, coef_m)):
        sel = TEST & PR.plan & (nd if manana else ~nd)
        i = np.flatnonzero(sel)
        W = np.array([dst[int(l)] for l in PR.lead[i]])
        e[i] = pred(PR.origin[i], PR.target[i], W) - A[PR.target[i]]
    return e


# ------------------------------------------------------------------ C. IRLS propio
def irls_propio(cfg, manana, corte=CORTE):
    S = [["intercepto", "desvio_last", "temperatura", "nubosidad", "radiacion", "viento",
          "hora_sin", "hora_cos", "programa_rel"].index(v) for v in cfg["variables"]]
    out = {}
    for lead_s, al in cfg["alphas_por_lead"].items():
        lead = int(lead_s)
        t = np.arange(lead, N)
        o = t - lead + 1
        k = (t // 24 - o // 24) == int(manana)
        t, o = t[k], o[k]
        f = t < corte
        o, t = o[f], t[f]
        X = x9(o, t)[:, S]
        y = A[t] / P[t] - 1
        w0 = np.ones(len(t))
        if cfg["vida_media_dias"]:
            w0 = w0 * 0.5 ** ((corte - t) / (24 * cfg["vida_media_dias"]))
        if cfg["ponderacion_mw2"]:
            w0 = w0 * (P[t] / 1500.0) ** 2
        w0 = w0 / w0.mean()
        pen = max(al, 1e-6) * np.diag([0.0] + [1.0] * (len(S) - 1))
        c = np.linalg.solve((X * w0[:, None]).T @ X + pen, (X * w0[:, None]).T @ y)
        for _ in range(10):
            r = y - X @ c
            s = 1.4826 * np.median(np.abs(r - np.median(r))) + 1e-12
            w = w0 * np.minimum(1.0, cfg["huber"] * s / np.maximum(np.abs(r), 1e-12))
            w = w / w.mean()
            c = np.linalg.solve((X * w[:, None]).T @ X + pen, (X * w[:, None]).T @ y)
        full = np.zeros(9)
        full[S] = c
        out[lead] = full
    return out


# ------------------------------------------------------------------ D. inferencia real
def inferencia(w_hoy, w_man, e_ref, dias):
    import engine
    import horizon
    # solo pares con programa (los de mañana se repiten sin programa con la misma (o, t))
    llave = {(int(o), int(t)): i for i, (o, t, pl) in enumerate(zip(PR.origin, PR.target, PR.plan)) if pl}
    fila = lambda i: dict(actual=float(A[i]), program=float(P[i]), temperature=float(T_[i]),
                          cloud=float(C_[i]), radiation=float(R_[i]), wind=float(V_[i]))
    r = dict(n_hoy=0, max_hoy=0.0, n_man=0, max_man=0.0, n_npz_hoy=0, max_npz_hoy=0.0,
             n_npz_man=0, max_npz_man=0.0)
    for dia in dias:
        d0 = index(dia)
        prog = [float(v) for v in P[d0:d0 + 24]]
        prog_m = [float(v) for v in P[d0 + 24:d0 + 48]]
        st = dict(date=dia, previous=fila(d0 - 1), readings=[fila(d0 + h) for h in range(24)],
                  next_issues=[])
        for cut in range(24):
            o = d0 + cut
            for off, v in enumerate(engine.predict(w_hoy, fila(o - 1), prog, cut)):
                t = o + off
                mine = pred(np.array([o]), np.array([t]), w_hoy[off])[0]
                r["n_hoy"] += 1
                r["max_hoy"] = max(r["max_hoy"], abs(v - mine))
                i = llave[(o, t)]
                if np.isfinite(e_ref[i]):
                    r["n_npz_hoy"] += 1
                    r["max_npz_hoy"] = max(r["max_npz_hoy"], abs(v - (e_ref[i] + A[t])))
            horizon.issue_next(st, cut, w_man, dict(version="V1", program=prog_m))
            for h, v in enumerate(st["next_issues"][-1]["corrected"]):
                t = d0 + 24 + h
                lead = t - o + 1
                mine = pred(np.array([o]), np.array([t]), np.array(w_man["weights"][str(lead)]))[0]
                r["n_man"] += 1
                r["max_man"] = max(r["max_man"], abs(v - mine))
                i = llave[(o, t)]
                if np.isfinite(e_ref[i]):
                    r["n_npz_man"] += 1
                    r["max_npz_man"] = max(r["max_npz_man"], abs(v - (e_ref[i] + A[t])))
    return {k: (round(v, 4) if isinstance(v, float) else v) for k, v in r.items()}


# ------------------------------------------------------------------ E. sonda de fuga
def sonda_fuga():
    import ridge as R  # solo para sondear su función de variables
    rng = np.random.default_rng(0)
    originales = {k: getattr(R, k).copy() for k in ("DESVIO", "TEMP", "NUBE", "RAD", "VIENTO",
                                                     "LIBRE", "P")}
    week0 = R.D.week.copy()
    peor = 0.0
    casos = 0
    for o in rng.integers(index("2026-06-01"), N - 48, 40):
        for lead in (1, 2, 12, 24, 25, 36, 48):
            t = o + lead - 1
            if t >= N:
                continue
            ref = {ext: R.variables(np.array([o]), np.array([t]), ext) for ext in (False, True)}
            # Corrompe todo lo de horas >= o (salvo program[t] y la mediana de t, permitidas).
            for k, v in originales.items():
                z = v.copy()
                z[o:] = rng.normal(size=N - o) * 1e3
                if k == "P":
                    z[t] = v[t]
                if k == "LIBRE":
                    z[t] = v[t]      # calendario del objetivo: conocido de antemano
                setattr(R, k, z)
            # la mediana de 4 semanas se recalcula con actual corrompido
            a = A.copy()
            a[o:] = rng.normal(size=N - o) * 1e3
            w = np.full(N, np.nan)
            w[672:] = np.median([a[672 - l:N - l] for l in (168, 336, 504, 672)], axis=0)
            R.D.week = w
            for ext in (False, True):
                nuevo = R.variables(np.array([o]), np.array([t]), ext)
                peor = max(peor, float(np.nanmax(np.abs(nuevo - ref[ext]))))
                casos += 1
            for k, v in originales.items():
                setattr(R, k, v)
            R.D.week = week0
    return dict(casos=casos, max_cambio_variables=peor)


def main():
    out = {}
    # A
    bh, bm = base_sklearn()
    dep_h = np.array(json.loads((RAIZ / "weights.json").read_text()))
    dep_m = json.loads((RAIZ / "next_weights.json").read_text())
    out["A_dif_coef_vs_weights_json"] = float(max(np.abs(dep_h[l - 1] - bh[l]).max() for l in bh))
    out["A_dif_coef_vs_next_weights_json"] = float(
        max(np.abs(np.array(dep_m["weights"][str(l)]) - bm[l]).max() for l in bm))
    e_base = errores(bh, bm)
    m = metricas(e_base, MK, TEST)
    out["A_base_prueba"] = {s: (m[s]["n"], round(m[s]["mae"], 4), round(m[s]["bias"], 4))
                            for s in ("siguiente", "hoy", "manana_programa")}
    fin = np.isfinite(NPZ["base"])
    out["A_max_dif_vs_npz_base"] = float(np.nanmax(np.abs(e_base[fin] - NPZ["base"][fin])))
    # B
    w_hoy = json.loads((CAND / "weights.json").read_text())
    w_man = json.loads((CAND / "next_weights.json").read_text())
    ch = {l: np.array(w_hoy[l - 1]) for l in range(1, 25)}
    cm = {l: np.array(w_man["weights"][str(l)]) for l in range(2, 49)}
    e_mej = errores(ch, cm)
    m = metricas(e_mej, MK, TEST)
    out["B_mejor_prueba"] = {s: (m[s]["n"], round(m[s]["mae"], 4), round(m[s]["bias"], 4))
                             for s in ("siguiente", "hoy", "manana_programa")}
    fin = np.isfinite(NPZ["mejor"])
    out["B_max_dif_vs_npz_mejor"] = float(np.nanmax(np.abs(e_mej[fin] - NPZ["mejor"][fin])))
    out["B_mismos_pares_npz"] = bool((np.isfinite(e_mej) == fin).all())
    dm = {}
    for s in ("siguiente", "hoy", "manana_programa"):
        k = MK[s] & TEST
        dm[s] = tuple(round(v, 4) for v in diebold_mariano(e_mej[k], e_base[k], PR.origin[k]))
    out["B_dm_mejor_vs_base"] = dm
    # C
    cfg = json.loads((ENT / "resultados" / "ridge.json").read_text(encoding="utf-8"))
    ce = cfg["configuracion_elegida"]
    rh, rm = irls_propio(ce["hoy"], False), irls_propio(ce["manana"], True)
    out["C_dif_coef_refit_hoy"] = float(max(np.abs(rh[l] - ch[l]).max() for l in ch))
    out["C_dif_coef_refit_manana"] = float(max(np.abs(rm[l] - cm[l]).max() for l in cm))
    rh2 = irls_propio(ce["hoy"], False, corte=N)  # control: si incluyera la prueba, cambiaría
    out["C_control_con_prueba_dif"] = float(max(np.abs(rh2[l] - ch[l]).max() for l in ch))
    # D
    dias = [str(np.datetime64("2026-11-01") + i) for i in range(31)]
    out["D_inferencia_todas_jornadas"] = inferencia(w_hoy, w_man, NPZ["mejor"], dias)
    out["D_inferencia_2026_11_15"] = inferencia(w_hoy, w_man, NPZ["mejor"], ["2026-11-15"])
    # E
    out["E_sonda_fuga"] = sonda_fuga()
    print(json.dumps(out, indent=1, ensure_ascii=False))


if __name__ == "__main__":
    main()
