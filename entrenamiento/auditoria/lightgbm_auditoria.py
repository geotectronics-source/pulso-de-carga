"""Auditoría adversarial e independiente del experimento LightGBM (entrenamiento/lightgbm_busqueda.py).

No importa nada de entrenamiento/lightgbm_busqueda.py. Usa protocolo.py, los artefactos
(models/trees.model = base, entrenamiento/candidatos/lightgbm/{trees.model, params.json} = elegido)
y, solo como referencia de comparación, multi_model (código de producción).

Comprobaciones
A. Variables propias construidas origen por origen con datos TRUNCADOS: para cada origen o se
   ponen en NaN demanda, programa y clima de horas >= o (excepto program[target] en pares con
   programa, que se supone recibido). Si alguna variable leyera el futuro saldría NaN. Se compara
   además con multi_model.tree_features sobre los datos completos (debe ser idéntico).
B. MAE de prueba (bloque 3) de la base (models/trees.model) y del candidato a partir de los
   archivos guardados y las variables truncadas; comparación con lo reportado y con el npz.
C. Reentrenamiento propio: base (6,128, muestra 90k semilla 42, n_jobs=3) byte a byte contra
   models/trees.model, y candidato (params.json, todos los pares con objetivo < 2026-11-01)
   contra entrenamiento/candidatos/lightgbm/trees.model.
D. Validación agrupada 0–2 propia de base y candidato (puntaje = media MAE de hoy,
   manana_programa y manana_preliminar) y comprobación de que la tabla de configuraciones del
   informe solo contiene puntajes de validación y que la elegida es su mínimo (sin el extendido).
E. Compatibilidad: multi_model.alternatives() con raíz temporal (config.json original +
   trees.model del candidato) en la jornada 2026-11-15, cortes 0/7/13/20, con y sin programa de
   mañana, frente al pronóstico propio (tolerancia 0.1 MW).
F. Diebold-Mariano recalculado con los errores propios.

Ejecución: .venv/Scripts/python.exe entrenamiento/auditoria/lightgbm_auditoria.py
"""
from __future__ import annotations

import json
import shutil
import sys
import tempfile
import time
import warnings
from datetime import date
from pathlib import Path

import numpy as np

AQUI = Path(__file__).resolve().parent
RAIZ = AQUI.parent.parent
sys.path.insert(0, str(AQUI.parent))
sys.path.insert(0, str(RAIZ))

import lightgbm  # noqa: E402
from lightgbm import LGBMRegressor  # noqa: E402

from protocolo import (BLOCKS, SCOPES, TEST, VALIDATION, WARMUP, agrupar, bloque,  # noqa: E402
                       cargar, diebold_mariano, index, metricas, pares)
import multi_model  # noqa: E402


def metadatos():
    """generado (hora GT), commit y sin_commit (metadatos de la evidencia de F7; ver metadatos_git.py)."""
    from datetime import datetime, timedelta, timezone
    from metadatos_git import commit_corto, sin_commit   # misma carpeta que este script
    return dict(generado=datetime.now(timezone(timedelta(hours=-6))).isoformat(timespec="seconds"),
                commit=commit_corto(RAIZ), sin_commit=sin_commit(RAIZ))

warnings.filterwarnings("ignore", message="X does not have valid feature names")

CAND_DIR = AQUI.parent / "candidatos" / "lightgbm"
PARAMS = json.loads((CAND_DIR / "params.json").read_text(encoding="utf8"))
INFORME = json.loads((AQUI.parent / "resultados" / "lightgbm.json").read_text(encoding="utf8"))
NPZ = np.load(AQUI.parent / "resultados" / "lightgbm_errores_prueba.npz")
RETRASOS = (168, 336, 504, 672)
SELECCION = ("hoy", "manana_programa", "manana_preliminar")


def variables_truncadas(d, pr):
    """Matriz de 14 variables construida origen por origen con el futuro borrado (NaN)."""
    n = d.n
    a, p, clima = d.actual, d.program, d.climate
    hora = np.array([int(r["hour"]) for r in d.rows])
    dia_sem = np.array([date.fromisoformat(s).weekday() for s in d.dates])  # 0 = lunes
    feriado = d.holiday
    x = np.full((len(pr.origin), 14), np.nan)
    base = np.full(len(pr.origin), np.nan)
    orden = np.argsort(pr.origin, kind="stable")
    cortes = np.flatnonzero(np.diff(pr.origin[orden])) + 1
    pos = np.arange(n)
    for grupo in np.split(orden, cortes):
        o = int(pr.origin[grupo[0]])
        futuro = pos >= o
        a_t = np.where(futuro, np.nan, a)
        p_t = np.where(futuro, np.nan, p)
        c_t = [np.where(futuro, np.nan, c) for c in clima]
        t = pr.target[grupo]
        con_prog = pr.plan[grupo]
        semana = np.median(np.stack([a_t[t - r] for r in RETRASOS]), axis=0)
        ref = np.where(con_prog, p[t], semana)  # program[target] solo con programa recibido
        u = o - 1
        x[grupo] = np.column_stack([
            t - o + 1, con_prog.astype(float), ref, semana - ref, np.full(len(t), a_t[u]),
            np.full(len(t), a_t[u] - p_t[u]), ref - p_t[u], hora[t], dia_sem[t], feriado[t],
            *[np.full(len(t), c[u]) for c in c_t]])
        base[grupo] = ref
    return x.astype("float32"), base


def mae_por_escenario(err, masks, sel):
    return {s: round(m["mae"], 4) for s, m in metricas(err, masks, sel).items()}


def puntaje(agr):
    return float(np.mean([agr[s]["mae"] for s in SELECCION]))


def validacion(params, x, y, pr, masks, muestra=None):
    por_bloque = {}
    for b in VALIDATION:
        ent, ev = bloque(pr, b)
        idx = np.flatnonzero(ent)
        if muestra:
            idx = np.sort(np.random.default_rng(42).choice(idx, min(len(idx), muestra),
                                                           replace=False))
        m = LGBMRegressor(**params).fit(x[idx], y[idx])
        err = np.full(len(y), np.nan)
        err[ev] = m.predict(x[ev]) - y[ev]
        por_bloque[b] = metricas(err, masks, ev)
    agr = agrupar(por_bloque)
    return agr, {b: round(puntaje(m), 4) for b, m in por_bloque.items()}


def main():
    t0 = time.time()
    # «modo» separa esta evidencia (datos reales del histórico del AMM, sin red) de la simulada (F7).
    out = {"modo": "real (histórico AMM, sin red)"}
    out.update(metadatos(), comando=".venv/Scripts/python.exe entrenamiento/auditoria/lightgbm_auditoria.py")
    d = cargar()
    pr = pares(d.n)
    masks = pr.scope_masks()
    _, prueba = bloque(pr, TEST)

    # ---------------------------------------------------------------- A. fugas
    x, ref = variables_truncadas(d, pr)
    finito = bool(np.isfinite(x).all())
    last = pr.last
    x_prod = multi_model.tree_features(
        pr.target, pr.target - last, pr.plan, ref, d.week[pr.target], d.actual[last],
        d.program[last], [c[last] for c in d.climate], d.holiday[pr.target])
    out["A_fugas"] = dict(
        variables_finitas_con_futuro_borrado=finito,
        max_dif_vs_tree_features=float(np.nanmax(np.abs(x - x_prod))),
        lead_igual_t_menos_last=bool((x[:, 0] == pr.target - last).all()))
    print("A", out["A_fugas"], f"{time.time() - t0:.0f}s", flush=True)
    y = d.actual[pr.target] - ref  # real − referencia

    # ---------------------------------------------------------------- B. MAE de prueba
    b_base = lightgbm.Booster(model_file=str(RAIZ / "models" / "trees.model"))
    b_cand = lightgbm.Booster(model_file=str(CAND_DIR / "trees.model"))
    err_base = np.full(len(y), np.nan)
    err_cand = np.full(len(y), np.nan)
    err_base[prueba] = b_base.predict(x[prueba]) - y[prueba]
    err_cand[prueba] = b_cand.predict(x[prueba]) - y[prueba]
    rep_base = {s: INFORME["base"]["prueba"][s]["mae"] for s in SCOPES}
    rep_cand = {s: INFORME["mejor"]["prueba"][s]["mae"] for s in SCOPES}
    mb, mc = mae_por_escenario(err_base, masks, prueba), mae_por_escenario(err_cand, masks, prueba)
    out["B_prueba"] = dict(
        base_propio=mb, base_reportado=rep_base,
        candidato_propio=mc, candidato_reportado=rep_cand,
        max_dif_mae=max(max(abs(mb[s] - rep_base[s]), abs(mc[s] - rep_cand[s])) for s in SCOPES),
        npz_max_dif_base=float(np.nanmax(np.abs(NPZ["base"] - err_base))),
        npz_max_dif_mejor=float(np.nanmax(np.abs(NPZ["mejor"] - err_cand))),
        npz_nan_coinciden=bool((np.isfinite(NPZ["base"]) == prueba).all()
                               and (np.isfinite(NPZ["mejor"]) == prueba).all()),
        candidato_num_features=b_cand.num_feature())
    print("B", out["B_prueba"], flush=True)

    # ---------------------------------------------------------------- C. reentrenamiento propio
    ent3, _ = bloque(pr, TEST)
    idx_all = np.flatnonzero(ent3)
    assert pr.target[idx_all].max() < index(BLOCKS[TEST])
    idx90 = np.sort(np.random.default_rng(42).choice(idx_all, 90000, replace=False))
    p_base = dict(max_depth=6, num_leaves=64, n_estimators=128, learning_rate=.06, n_jobs=3,
                  random_state=42, verbosity=-1)
    m_base = LGBMRegressor(**p_base).fit(x[idx90], y[idx90])
    p_cand = dict(PARAMS["parametros"])
    m_cand = LGBMRegressor(**p_cand).fit(x[idx_all], y[idx_all])
    with tempfile.TemporaryDirectory() as tmp:
        f1, f2 = Path(tmp) / "b.model", Path(tmp) / "c.model"
        m_base.booster_.save_model(str(f1))
        m_cand.booster_.save_model(str(f2))
        base_byte = f1.read_bytes() == (RAIZ / "models" / "trees.model").read_bytes()
        cand_byte = f2.read_bytes() == (CAND_DIR / "trees.model").read_bytes()
    out["C_reentrenamiento"] = dict(
        pares_entrenamiento=len(idx_all), pares_reportados=PARAMS["pares_entrenamiento"],
        base_byte_a_byte=base_byte, candidato_byte_a_byte=cand_byte,
        candidato_max_dif_pred=float(np.max(np.abs(m_cand.predict(x[prueba])
                                                   - b_cand.predict(x[prueba])))))
    print("C", out["C_reentrenamiento"], f"{time.time() - t0:.0f}s", flush=True)

    # ---------------------------------------------------------------- D. validación y selección
    agr_b, blq_b = validacion(p_base, x, y, pr, masks, muestra=90000)
    agr_c, blq_c = validacion(p_cand, x, y, pr, masks)
    tabla = INFORME["configuraciones"]
    compatibles = [f for f in tabla if f["variables"] == "14"]
    minimo = min(compatibles, key=lambda f: f["puntaje_validacion"])
    claves_tabla = sorted({k for f in tabla for k in f})
    out["D_validacion"] = dict(
        base={s: round(agr_b[s]["mae"], 4) for s in SCOPES}, base_puntaje=round(puntaje(agr_b), 4),
        base_puntaje_por_bloque=blq_b,
        candidato={s: round(agr_c[s]["mae"], 4) for s in SCOPES},
        candidato_puntaje=round(puntaje(agr_c), 4), candidato_puntaje_por_bloque=blq_c,
        reportado_base=INFORME["base"]["puntaje_validacion"],
        reportado_candidato=INFORME["mejor"]["puntaje_validacion"],
        n_configuraciones=len(tabla), n_compatibles_14=len(compatibles),
        minimo_tabla_14=minimo["nombre"], minimo_es_elegida=minimo["nombre"] == PARAMS["configuracion"],
        claves_de_la_tabla=claves_tabla)
    print("D", out["D_validacion"], f"{time.time() - t0:.0f}s", flush=True)

    # ---------------------------------------------------------------- E. compatibilidad
    filas = [{k: (v if k == "date" else float(v)) for k, v in r.items()} for r in d.rows]
    config = json.loads((RAIZ / "models" / "config.json").read_text(encoding="utf8"))
    casos = []
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        (root / "models").mkdir()
        shutil.copyfile(RAIZ / "models" / "config.json", root / "models" / "config.json")
        shutil.copyfile(CAND_DIR / "trees.model", root / "models" / "trees.model")
        dia = "2026-11-15"
        inicio = index(dia)
        for corte in (0, 7, 13, 20):
            for con_plan in (False, True):
                estado = dict(date=dia, previous=filas[inicio - 1],
                              readings=filas[inicio:inicio + corte],
                              program=[float(v) for v in d.program[inicio:inicio + 24]])
                plan = (dict(program=[float(v) for v in d.program[inicio + 24:inicio + 48]])
                        if con_plan else None)
                curva = np.array(multi_model.alternatives(
                    estado, corte, plan, lambda i: (d.actual[i], d.program[i]),
                    root=root)[config["winner"]], dtype=float)
                o = inicio + corte
                t = np.arange(o, inicio + 48)
                con_prog = (t < inicio + 24) | con_plan
                propio = np.empty(len(t))
                for j, (tt, cp) in enumerate(zip(t, con_prog)):
                    k = np.flatnonzero((pr.origin == o) & (pr.target == tt) & (pr.plan == cp))
                    assert len(k) == 1
                    propio[j] = ref[k[0]] + b_cand.predict(x[k])[0]
                casos.append(dict(corte=corte, con_programa=con_plan, n=len(t),
                                  max_dif_mw=round(float(np.max(np.abs(curva - propio))), 4)))
    maxdif = max(c["max_dif_mw"] for c in casos)
    out["E_inferencia_2026_11_15"] = dict(ganador_config=config["winner"], casos=casos,
                                          max_dif_mw=maxdif, compatible=maxdif <= 0.1)
    print("E", out["E_inferencia_2026_11_15"], flush=True)

    # ---------------------------------------------------------------- F. Diebold-Mariano
    dm = {}
    for s in SCOPES:
        sel = masks[s] & prueba
        dif, est, pv = diebold_mariano(err_cand[sel], err_base[sel], pr.origin[sel])
        dm[s] = dict(propio=[round(dif, 4), round(est, 3), round(pv, 4)],
                     reportado=INFORME["diebold_mariano_mejor_vs_base_prueba"][s])
    out["F_diebold_mariano"] = dm
    out["segundos"] = round(time.time() - t0, 1)
    (AQUI / "lightgbm_auditoria.json").write_text(json.dumps(out, indent=1, ensure_ascii=False),
                                                  encoding="utf8")
    print(json.dumps(out, indent=1, ensure_ascii=False))


if __name__ == "__main__":
    main()
