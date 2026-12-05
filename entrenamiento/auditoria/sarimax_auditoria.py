"""Auditoría independiente del experimento SARIMAX (entrenamiento/sarimax.py).

No importa nada de entrenamiento/sarimax.py. Usa solo protocolo.py, los artefactos
(models/config.json = base, entrenamiento/candidatos/sarimax/seasonal.json = elegida) y, para el
ajuste CLS de la base, multi_model.seasonal_fit (código de producción, no el script auditado).

Comprobaciones
A. Pronóstico de prueba (bloque 3) por origen con datos TRUNCADOS: para cada origen o se borran
   (NaN) actual y programa de horas >= o, salvo program[target] en modo programa. Si el
   pronóstico usara información futura, saldría NaN. MAE por escenario de base y elegida.
B. Reajuste propio de la base con horas < 2026-11-01 y comparación con models/config.json.
C. β del candidato = GLS dado (u, v) con horas < 2026-11-01 (sin datos de prueba).
D. Validación agrupada 0–2 de la base (CLS por bloque) y de la elegida con una implementación
   propia del estimador multipaso (Nelder-Mead sobre MAE 1–48 h en los últimos 90 días previos).
E. Compatibilidad: multi_model.alternatives() con raíz temporal (config.json original con
   'seasonal' reemplazado por el candidato) en la jornada 2026-11-15, varios cortes, con y sin
   programa, frente al pronóstico propio (tolerancia 0.1 MW).
F. Coherencia del npz de errores de prueba con el cálculo propio.

Ejecución: .venv/Scripts/python.exe entrenamiento/auditoria/sarimax_auditoria.py
"""
from __future__ import annotations

import json
import shutil
import sys
import tempfile
from pathlib import Path

import numpy as np
from scipy.optimize import minimize

AQUI = Path(__file__).resolve().parent
RAIZ = AQUI.parent.parent
sys.path.insert(0, str(AQUI.parent))
sys.path.insert(0, str(RAIZ))

from protocolo import (BLOCKS, SCOPES, TEST, VALIDATION, WARMUP, agrupar, bloque,  # noqa: E402
                       cargar, index, metricas, pares)
import multi_model  # noqa: E402


def metadatos():
    """generado (hora GT), commit y sin_commit (metadatos de la evidencia de F7; ver metadatos_git.py)."""
    from datetime import datetime, timedelta, timezone
    from metadatos_git import commit_corto, sin_commit   # misma carpeta que este script
    return dict(generado=datetime.now(timezone(timedelta(hours=-6))).isoformat(timespec="seconds"),
                commit=commit_corto(RAIZ), sin_commit=sin_commit(RAIZ))

D = cargar()
N = D.n
PR = pares(N)
MASKS = PR.scope_masks()
CONFIG = json.loads((RAIZ / "models" / "config.json").read_text(encoding="utf8"))
CAND = json.loads((AQUI.parent / "candidatos" / "sarimax" / "seasonal.json").read_text(encoding="utf8"))
NPZ = np.load(AQUI.parent / "resultados" / "sarimax_errores_prueba.npz")


def mi_calendario(idx: np.ndarray, feriado: np.ndarray) -> np.ndarray:
    """Diseño propio: [1, sin/cos 4 armónicos diarios, sin/cos 3 semanales, feriado]."""
    cols = [np.ones(len(idx))]
    for periodo, k in ((24, 4), (168, 3)):
        ang = np.outer(idx, np.arange(1, k + 1)) * 2 * np.pi / periodo
        cols += list(np.sin(ang).T) + list(np.cos(ang).T)
    return np.column_stack(cols + [feriado])


X = mi_calendario(np.arange(N), D.holiday)
assert np.allclose(X, multi_model.calendar(np.arange(N), D.holiday))


def mediana_4sem(a: np.ndarray, t: np.ndarray) -> np.ndarray:
    return np.median(np.stack([a[t - l] for l in (168, 336, 504, 672)]), axis=0)


def pronostico_origen(o: int, params: dict, modo: str) -> tuple[np.ndarray, np.ndarray]:
    """Objetivos o..o+47 (recortados a N) con información truncada en o."""
    a = D.actual.copy()
    a[o:] = np.nan                                   # demanda futura desconocida
    p_pasado = D.program.copy()
    p_pasado[o:] = np.nan                            # programa futuro solo vía program[target]
    beta, u, v = np.asarray(params["beta"]), params["u"], params["v"]
    prev = np.arange(o - 25, o)
    ref_prev = p_pasado[prev] if modo == "program" else mediana_4sem(a, prev)
    eta = list(a[prev] - ref_prev - X[prev] @ beta)
    t = np.arange(o, min(o + 48, N))
    for _ in t:
        eta.append(u * eta[-1] + v * eta[-24] - u * v * eta[-25])
    ref_t = D.program[t] if modo == "program" else mediana_4sem(a, t)
    return t, ref_t + X[t] @ beta + np.array(eta[25:])


def errores_prueba(seasonal: dict) -> np.ndarray:
    _, sel = bloque(PR, TEST)
    err = np.full(len(PR.origin), np.nan)
    for modo, plan in (("program", True), ("median", False)):
        m = sel & (PR.plan == plan)
        idx = np.flatnonzero(m)
        for o in np.unique(PR.origin[m]):
            t, fc = pronostico_origen(int(o), seasonal[modo], modo)
            assert np.all(np.isfinite(fc)), f"NaN: el pronóstico usa datos >= origen {o}"
            k = idx[PR.origin[idx] == o]
            err[k] = fc[PR.target[k] - o] - D.actual[PR.target[k]]
    return err


# ---------------------------------------------------------------- ajustes propios
def whiten(x, u, v):
    return x[25:] - u * x[24:-1] - v * x[1:-24] + u * v * x[:-25]


def gls(y, Xw, u, v):
    return np.linalg.lstsq(whiten(Xw, u, v), whiten(y, u, v), rcond=None)[0]


def residuo(modo):
    return D.actual - (D.program if modo == "program" else D.week)


INICIO = {"program": 0, "median": WARMUP}


def ajuste_cls(modo, fin):
    s = INICIO[modo]
    return multi_model.seasonal_fit(residuo(modo)[s:fin], X[s:fin])


def ajuste_multipaso(modo, fin, dias=90):
    """Implementación propia: (u, v) minimizan el MAE 1–48 h en orígenes de los últimos días."""
    s = INICIO[modo]
    r = residuo(modo)
    y, Xw = r[s:fin], X[s:fin]
    p0 = multi_model.seasonal_fit(y, Xw)
    o = np.arange(max(s + 25, fin - dias * 24), fin - 1)
    j = np.arange(48)
    c = (o % 24)[:, None]
    ok = (j[None] < 48 - c) & (o[:, None] + j[None] < fin)
    if modo == "median":
        ok &= j[None] >= 24 - c
    tgt = np.minimum(o[:, None] + j[None], fin - 1)

    def perdida(th):
        u, v = th
        if abs(u) > 0.995 or abs(v) > 0.995:
            return 1e9
        beta = gls(y, Xw, u, v)
        eta = r - X @ beta
        E = np.zeros((len(o), 25 + 48))
        E[:, :25] = eta[o[:, None] - 25 + np.arange(25)]
        for h in range(48):
            q = 25 + h
            E[:, q] = u * E[:, q - 1] + v * E[:, q - 24] - u * v * E[:, q - 25]
        e = (X[tgt] @ beta + E[:, 25:] - r[tgt])[ok]
        return float(np.abs(e).mean())

    sol = minimize(perdida, np.array([p0["u"], p0["v"]]), method="Nelder-Mead",
                   options=dict(xatol=1e-4, fatol=1e-4, maxiter=300))
    u, v = map(float, sol.x)
    return dict(beta=gls(y, Xw, u, v).tolist(), u=u, v=v)


def errores_bloque(seasonal: dict, b: int) -> np.ndarray:
    """Versión vectorizada (ya verificada contra la truncada en prueba) para validación."""
    _, sel = bloque(PR, b)
    err = np.full(len(PR.origin), np.nan)
    for modo, plan in (("program", True), ("median", False)):
        P = seasonal[modo]
        beta, u, v = np.asarray(P["beta"]), P["u"], P["v"]
        r = residuo(modo)
        eta = r - X @ beta
        m = sel & (PR.plan == plan)
        o = np.unique(PR.origin[m])
        E = np.zeros((len(o), 73))
        E[:, :25] = eta[o[:, None] - 25 + np.arange(25)]
        for h in range(48):
            q = 25 + h
            E[:, q] = u * E[:, q - 1] + v * E[:, q - 24] - u * v * E[:, q - 25]
        pos = np.searchsorted(o, PR.origin[m])
        t = PR.target[m]
        ref = D.program if modo == "program" else D.week
        err[m] = ref[t] + X[t] @ beta + E[pos, 25 + t - PR.origin[m]] - D.actual[t]
    return err


def main():
    # «modo» separa esta evidencia (datos reales del histórico del AMM, sin red) de la simulada (F7).
    out = {"modo": "real (histórico AMM, sin red)"}
    out.update(metadatos(), comando=".venv/Scripts/python.exe entrenamiento/auditoria/sarimax_auditoria.py")
    _, sel3 = bloque(PR, TEST)
    fin3 = index(BLOCKS[TEST])

    # B. base reajustada vs config.json
    base3 = {m: ajuste_cls(m, fin3) for m in ("program", "median")}
    out["B_base_vs_config"] = {m: dict(
        max_dif_beta=float(np.max(np.abs(np.array(base3[m]["beta"]) - CONFIG["seasonal"][m]["beta"]))),
        dif_u=base3[m]["u"] - CONFIG["seasonal"][m]["u"], dif_v=base3[m]["v"] - CONFIG["seasonal"][m]["v"])
        for m in base3}

    # C. β del candidato = GLS(u, v) con horas < fin3; median igual a la base
    cp = CAND["seasonal"]["program"]
    beta_gls = gls(residuo("program")[:fin3], X[:fin3], cp["u"], cp["v"])
    out["C_candidato"] = dict(
        u=cp["u"], v=cp["v"], max_dif_beta_gls=float(np.max(np.abs(beta_gls - cp["beta"]))),
        median_igual_config=bool(np.allclose(CAND["seasonal"]["median"]["beta"],
                                             CONFIG["seasonal"]["median"]["beta"])
                                 and abs(CAND["seasonal"]["median"]["u"] - CONFIG["seasonal"]["median"]["u"]) < 1e-12),
        valid_from_hour=CAND["valid_from_hour"])
    mp3 = ajuste_multipaso("program", fin3)
    out["C_multipaso_propio_bloque3"] = dict(u=mp3["u"], v=mp3["v"],
                                            dif_u=mp3["u"] - cp["u"], dif_v=mp3["v"] - cp["v"])

    # A. prueba con datos truncados
    e_base = errores_prueba(CONFIG["seasonal"])
    e_mejor = errores_prueba(CAND["seasonal"])
    mb, mm = metricas(e_base, MASKS, sel3), metricas(e_mejor, MASKS, sel3)
    out["A_prueba_base"] = {s: dict(n=mb[s]["n"], mae=round(mb[s]["mae"], 3)) for s in SCOPES}
    out["A_prueba_elegida"] = {s: dict(n=mm[s]["n"], mae=round(mm[s]["mae"], 3)) for s in SCOPES}

    # F. npz
    vec = errores_bloque(CAND["seasonal"], TEST)
    out["F_npz"] = dict(
        max_dif_truncado_vs_vectorizado=float(np.nanmax(np.abs(vec - e_mejor))),
        max_dif_npz_base=float(np.nanmax(np.abs(NPZ["base"] - e_base))),
        max_dif_npz_mejor=float(np.nanmax(np.abs(NPZ["mejor"] - e_mejor))),
        nan_iguales=bool(np.array_equal(np.isfinite(NPZ["mejor"]), np.isfinite(e_mejor))),
        finitos=int(np.isfinite(NPZ["mejor"]).sum()), longitud=int(len(NPZ["mejor"])))

    # D. validación agrupada 0–2
    vb, vm, uv = {}, {}, {}
    for b in VALIDATION:
        fin = index(BLOCKS[b])
        _, sel = bloque(PR, b)
        sb = {m: ajuste_cls(m, fin) for m in ("program", "median")}
        sm = dict(sb, program=ajuste_multipaso("program", fin))
        uv[b] = dict(u_cls=sb["program"]["u"], v_cls=sb["program"]["v"],
                     u_mp=sm["program"]["u"], v_mp=sm["program"]["v"])
        vb[b] = metricas(errores_bloque(sb, b), MASKS, sel)
        vm[b] = metricas(errores_bloque(sm, b), MASKS, sel)
    gb, gm = agrupar(vb), agrupar(vm)
    out["D_validacion_base"] = {s: round(gb[s]["mae"], 3) for s in SCOPES}
    out["D_validacion_elegida"] = {s: round(gm[s]["mae"], 3) for s in SCOPES}
    out["D_puntaje_program"] = dict(base=round((gb["hoy"]["mae"] + gb["manana_programa"]["mae"]) / 2, 4),
                                    elegida=round((gm["hoy"]["mae"] + gm["manana_programa"]["mae"]) / 2, 4))
    out["D_uv_por_bloque"] = uv

    # E. compatibilidad con multi_model.alternatives
    rows = []
    for r in D.rows:
        rows.append({k: (val if k == "date" else float(val)) for k, val in r.items()})
    casos = []
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        (root / "models").mkdir()
        shutil.copyfile(RAIZ / "models" / "trees.model", root / "models" / "trees.model")
        cfg = dict(CONFIG, seasonal=CAND["seasonal"])   # solo se reemplaza 'seasonal'
        (root / "models" / "config.json").write_text(json.dumps(cfg), encoding="utf8")
        dia = "2026-11-15"
        start = index(dia)
        for cut in (0, 7, 13, 20):
            for con_plan in (False, True):
                state = dict(date=dia, previous=rows[start - 1], readings=rows[start:start + cut],
                             program=[float(x) for x in D.program[start:start + 24]])
                plan = dict(program=[float(x) for x in D.program[start + 24:start + 48]]) if con_plan else None
                curva = np.array(multi_model.alternatives(
                    state, cut, plan, lambda i: (D.actual[i], D.program[i]), root=root)["SARIMAX"], dtype=float)
                o = start + cut
                _, fp = pronostico_origen(o, CAND["seasonal"]["program"], "program")
                _, fm = pronostico_origen(o, CAND["seasonal"]["median"], "median")
                t = np.arange(o, start + 48)
                usa_prog = (t < start + 24) | con_plan
                propio = np.where(usa_prog, fp[:len(t)], fm[:len(t)])
                casos.append(dict(corte=cut, con_programa=con_plan,
                                  max_dif_mw=round(float(np.max(np.abs(curva - propio))), 4)))
    out["E_inferencia_2026_11_15"] = dict(casos=casos, max_dif_mw=max(c["max_dif_mw"] for c in casos),
                                          compatible=max(c["max_dif_mw"] for c in casos) <= 0.1)
    (AQUI / "sarimax_auditoria.json").write_text(json.dumps(out, indent=1, ensure_ascii=False),
                                                 encoding="utf8")
    print(json.dumps(out, indent=1, ensure_ascii=False))


if __name__ == "__main__":
    main()
