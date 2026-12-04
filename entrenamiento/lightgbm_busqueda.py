"""Reproducción y mejora del comparador LightGBM bajo el protocolo único (entrenamiento/protocolo.py).

Qué hace, en orden:
  0. Construye las 14 variables de ``multi_model.tree_features`` para todos los pares emisión–objetivo
     (mismo orden que compare_boost.py) y el objetivo y = real − referencia, con referencia =
     programa[t] si hay programa o mediana de 4 semanas si no.
  1. REPRODUCCIÓN: configuraciones originales (max_depth, n_estimators) = (4,64) y (6,128), muestra
     aleatoria de 90,000 pares por bloque (semilla 42), n_jobs=3. Selección con la media simple del MAE
     de validación agrupada (bloques 0–2) de hoy, manana_programa y manana_preliminar. El modelo del
     bloque 3 se compara byte a byte con models/trees.model.
  2. MEJORAS, todas puntuadas SOLO con la validación agrupada 0–2 y el mismo puntaje:
       A) todos los pares de entrenamiento en lugar de 90,000;
       B) pérdida l2 / l1 / huber;
       C) búsqueda aleatoria reproducible (semilla fija) de 36 configuraciones;
       D) parada temprana con las 4 semanas de emisiones ANTES del inicio de cada bloque y reajuste
          con todos los pares con el número de árboles encontrado.
  3. PRUEBA (bloque 3) calculada una única vez para la base reproducida y para la configuración elegida.
  4. EXPERIMENTO EXTENDIDO (requiere cambiar tree_features, se reporta aparte): desvíos recientes y
     de la misma hora del último día cerrado, pendiente de la última hora y calendario estacional.
  5. Guarda el candidato compatible (14 columnas, booster_.save_model) entrenado con objetivos
     < 2026-11-01 y verifica que lightgbm.Booster(model_file=...).predict reproduce la prueba.

Ejecución:  .venv/Scripts/python.exe entrenamiento/lightgbm_busqueda.py
"""
from __future__ import annotations

import json
import sys
import tempfile
import time
import warnings
from pathlib import Path

import numpy as np

AQUI = Path(__file__).resolve().parent
RAIZ = AQUI.parent
sys.path.insert(0, str(RAIZ))
sys.path.insert(0, str(AQUI))

import lightgbm  # noqa: E402
from lightgbm import LGBMRegressor  # noqa: E402

from multi_model import tree_features  # noqa: E402
from protocolo import (BLOCKS, SCOPES, TEST, VALIDATION, agrupar, bloque, cargar,  # noqa: E402
                       diebold_mariano, index, metricas, pares)

# aviso inocuo de sklearn 1.6 + lightgbm 4.6 al predecir con arreglos numpy
warnings.filterwarnings("ignore", message="X does not have valid feature names")

RESULTADOS = AQUI / "resultados"
CANDIDATO = AQUI / "candidatos" / "lightgbm"
MODELO_ORIGINAL = RAIZ / "models" / "trees.model"
SEMILLA = 42            # semilla de los modelos (la misma del original)
SEMILLA_BUSQUEDA = 2026  # semilla de la búsqueda aleatoria
N_CONFIGS = 36
N_JOBS = 6
SELECCION = ("hoy", "manana_programa", "manana_preliminar")  # puntaje original
NOMBRES_14 = ["lead", "scheduled", "baseline", "weekly_minus_baseline", "actual_last",
              "actual_minus_program_last", "baseline_minus_program_last", "hour_of_day",
              "day_of_week", "holiday", "temperature_last", "cloud_last", "radiation_last",
              "wind_last"]
CUATRO_SEMANAS = 672


# ----------------------------------------------------------------------------------------------
# Datos y variables
# ----------------------------------------------------------------------------------------------
def construir(d, pr):
    """Matriz de 14 variables (idéntica a compare_boost.py) y objetivo y = real − referencia."""
    last = pr.last
    base = np.where(pr.plan, d.program[pr.target], d.week[pr.target])
    x = tree_features(pr.target, pr.target - last, pr.plan, base, d.week[pr.target],
                      d.actual[last], d.program[last], [c[last] for c in d.climate],
                      d.holiday[pr.target])
    return x, d.actual[pr.target] - base, base


def variables_extendidas(d, pr, con_calendario: bool):
    """Variables extra disponibles al corte (solo lecturas con índice <= last = origin − 1).

    - desvío real−programa de la misma hora del último día cerrado (t−24 si lead<=24, si no t−48);
    - desvío de la misma hora de ayer respecto al corte (last−23);
    - media del desvío de las últimas 3 y 24 horas;
    - pendiente de la demanda en la última hora (a[last] − a[last−1]);
    - opcional: mes y estación lluviosa del objetivo (calendario, conocido de antemano).
    """
    a, p = d.actual, d.program
    last = pr.last
    dev = a - p
    misma_hora = np.where(pr.lead <= 24, pr.target - 24, pr.target - 48)
    assert (misma_hora <= last).all() and (last - 23 >= 0).all(), "fuga en variables extendidas"
    acum = np.concatenate([[0.0], np.cumsum(dev)])
    cols = [dev[misma_hora], dev[last - 23], (dev[last] + dev[last - 1] + dev[last - 2]) / 3,
            (acum[last + 1] - acum[last - 23]) / 24, a[last] - a[last - 1]]
    nombres = ["dev_misma_hora_ultimo_dia", "dev_ayer_last_m23", "dev_media_3h", "dev_media_24h",
               "pendiente_1h"]
    if con_calendario:
        mes = np.array([int(r["date"][5:7]) for r in d.rows], dtype=float)
        lluviosa = np.array([float(r["estacion_lluviosa"]) for r in d.rows])
        cols += [mes[pr.target], lluviosa[pr.target]]
        nombres += ["mes_objetivo", "estacion_lluviosa_objetivo"]
    return np.column_stack(cols).astype("float32"), nombres


# ----------------------------------------------------------------------------------------------
# Entrenamiento y evaluación por bloques
# ----------------------------------------------------------------------------------------------
def params_original(depth: int, rounds: int) -> dict:
    """Hiperparámetros exactos de compare_boost.make('LightGBM', depth, rounds)."""
    return dict(max_depth=depth, num_leaves=2 ** depth, n_estimators=rounds, learning_rate=.06,
                n_jobs=3, random_state=SEMILLA, verbosity=-1)


def indices_entrenamiento(entrena: np.ndarray, muestra: int | None,
                          semilla: int = SEMILLA) -> np.ndarray:
    idx = np.flatnonzero(entrena)
    if muestra:
        idx = np.sort(np.random.default_rng(semilla).choice(idx, min(len(idx), muestra),
                                                            replace=False))
    return idx


def ajustar(params: dict, x, y, idx, pr, inicio: int, parada: bool):
    """Ajusta un modelo; con ``parada`` elige el número de árboles con las 4 semanas de emisiones
    previas al bloque (nunca el bloque) y reajusta con todos los pares ``idx``."""
    mejor_iter = None
    if parada:
        corte = inicio - CUATRO_SEMANAS
        ajuste = idx[pr.target[idx] < corte]
        alto = idx[pr.origin[idx] >= corte]  # objetivos < inicio por construcción de idx
        m = LGBMRegressor(**{**params, "metric": "l1"})  # se detiene por MAE, la métrica del reto
        m.fit(x[ajuste], y[ajuste], eval_set=[(x[alto], y[alto])],
              callbacks=[lightgbm.early_stopping(100, verbose=False)])
        curva = m.evals_result_["valid_0"]["l1"]
        mejor_iter = int(np.argmin(curva)) + 1
        params = {**params, "n_estimators": mejor_iter}
    modelo = LGBMRegressor(**params).fit(x[idx], y[idx])
    return modelo, mejor_iter


def evaluar(params, x, y, pr, masks, bloques, muestra=None, parada=False, devolver_modelo=False,
            semilla_muestra=SEMILLA):
    """Errores (pronóstico − real = predicción − y) en los pares de evaluación de ``bloques``."""
    pred = np.full(len(y), np.nan)
    por_bloque, iters, modelo = {}, {}, None
    for b in bloques:
        entrena, evalua = bloque(pr, b)
        idx = indices_entrenamiento(entrena, muestra, semilla_muestra)
        modelo, it = ajustar(params, x, y, idx, pr, index(BLOCKS[b]), parada)
        pred[evalua] = modelo.predict(x[evalua])
        err = pred - y
        por_bloque[b] = metricas(err, masks, evalua)
        iters[b] = it
    err = pred - y
    salida = dict(error=err, por_bloque=por_bloque, iteraciones=iters,
                  agrupada=agrupar(por_bloque) if len(bloques) > 1 else por_bloque[bloques[0]])
    if devolver_modelo:
        salida["modelo"] = modelo
    return salida


def puntaje(agr: dict) -> float:
    return float(np.mean([agr[s]["mae"] for s in SELECCION]))


def resumen(m: dict) -> dict:
    return {s: {k: (round(v, 4) if isinstance(v, float) else v) for k, v in m[s].items()}
            for s in SCOPES}


# ----------------------------------------------------------------------------------------------
# Espacio de búsqueda
# ----------------------------------------------------------------------------------------------
def muestrear_configs(n: int, semilla: int) -> list[dict]:
    rng = np.random.default_rng(semilla)
    out = []
    for _ in range(n):
        objetivo = str(rng.choice(["regression", "regression_l1", "huber"]))
        hojas = int(rng.choice([15, 31, 63, 127, 255]))
        prof = int(rng.choice([-1, 6, 8, 10]))
        if prof > 0:
            hojas = min(hojas, 2 ** prof)
        bag = float(np.round(rng.uniform(0.6, 1.0), 2))
        p = dict(objective=objetivo, num_leaves=hojas, max_depth=prof,
                 n_estimators=int(rng.choice([150, 300, 500, 800])),
                 learning_rate=float(np.round(np.exp(rng.uniform(np.log(.02), np.log(.15))), 4)),
                 min_child_samples=int(rng.choice([20, 50, 100, 200, 500])),
                 colsample_bytree=float(np.round(rng.uniform(0.6, 1.0), 2)),
                 subsample=bag, subsample_freq=1 if bag < 1 else 0,
                 reg_lambda=float(rng.choice([0.0, 1.0, 5.0, 20.0])))
        alfa = float(rng.choice([15.0, 30.0, 60.0]))
        if objetivo == "huber":
            p["alpha"] = alfa
        out.append(p)
    return out


def completar(p: dict) -> dict:
    return {**p, "n_jobs": N_JOBS, "random_state": SEMILLA, "verbosity": -1}


# ----------------------------------------------------------------------------------------------
# Principal
# ----------------------------------------------------------------------------------------------
def main():
    t0 = time.time()
    RESULTADOS.mkdir(parents=True, exist_ok=True)
    CANDIDATO.mkdir(parents=True, exist_ok=True)
    d = cargar()
    pr = pares(d.n)
    masks = pr.scope_masks()
    x, y, _ = construir(d, pr)
    assert np.isfinite(x).all() and np.isfinite(y).all()
    print(f"Datos sha256={d.sha256[:12]} horas={d.n} pares={len(y)} variables={x.shape[1]}",
          flush=True)
    _, prueba = bloque(pr, TEST)

    tabla = []  # todas las configuraciones probadas

    def registrar(etapa, nombre, params, muestra, parada, res, segundos, xs="14"):
        fila = dict(id=len(tabla), etapa=etapa, nombre=nombre, variables=xs,
                    params={k: v for k, v in params.items() if k not in ("verbosity",)},
                    muestra=muestra or "todos", parada_temprana=parada,
                    iteraciones_por_bloque=res["iteraciones"] if parada else None,
                    puntaje_validacion=round(puntaje(res["agrupada"]), 4),
                    mae_validacion={s: round(res["agrupada"][s]["mae"], 4) for s in SCOPES},
                    segundos=round(segundos, 1))
        tabla.append(fila)
        print(f"[{etapa}] {nombre}: puntaje={fila['puntaje_validacion']:.3f} "
              f"{fila['mae_validacion']} ({segundos:.0f}s)", flush=True)
        return fila

    # ------------------------------------------------------------------ 1. reproducción
    originales = [(4, 64), (6, 128)]
    val_orig = {}
    for depth, rounds in originales:
        t = time.time()
        res = evaluar(params_original(depth, rounds), x, y, pr, masks, VALIDATION, muestra=90000)
        val_orig[(depth, rounds)] = res
        registrar("original", f"depth{depth}_n{rounds}_90k", params_original(depth, rounds),
                  90000, False, res, time.time() - t)
    puntajes_orig = {k: puntaje(v["agrupada"]) for k, v in val_orig.items()}
    base_cfg = min(puntajes_orig, key=puntajes_orig.get)
    print("Configuración base reproducida:", base_cfg, round(puntajes_orig[base_cfg], 4), flush=True)

    base_prueba = evaluar(params_original(*base_cfg), x, y, pr, masks, (TEST,), muestra=90000,
                          devolver_modelo=True)
    # se compara el archivo que produce save_model (model_to_string difiere en el fin de archivo)
    with tempfile.TemporaryDirectory() as tmp:
        ruta_tmp = Path(tmp) / "trees.model"
        base_prueba["modelo"].booster_.save_model(str(ruta_tmp))
        byte_a_byte = ruta_tmp.read_bytes() == MODELO_ORIGINAL.read_bytes()
    pred_orig = lightgbm.Booster(model_file=str(MODELO_ORIGINAL)).predict(x[prueba])
    dif_pred = float(np.max(np.abs(pred_orig - (base_prueba["error"][prueba] + y[prueba]))))
    referencias = {"siguiente": 37.56, "hoy": 43.03, "manana_programa": 41.79,
                   "manana_preliminar": 46.48}
    m_base = base_prueba["agrupada"]
    coincide_ref = all(abs(round(m_base[s]["mae"], 2) - referencias[s]) < 0.006 for s in SCOPES)
    print(f"Reproducción: byte_a_byte={byte_a_byte} max|Δpred|={dif_pred:.2e} "
          f"MAE prueba={ {s: round(m_base[s]['mae'], 2) for s in SCOPES} } "
          f"coincide_referencias={coincide_ref}", flush=True)
    del base_prueba["modelo"]

    # ------------------------------------------------------------------ 2A. todos los pares
    candidatos = []  # (fila, params, parada)
    for depth, rounds in originales:
        p = {**params_original(depth, rounds), "n_jobs": N_JOBS}
        t = time.time()
        res = evaluar(p, x, y, pr, masks, VALIDATION)
        candidatos.append((registrar("A_todos_los_pares", f"depth{depth}_n{rounds}_todos", p,
                                     None, False, res, time.time() - t), p, False))

    # ------------------------------------------------------------------ 2B. pérdidas
    perdidas = [("l1", dict(objective="regression_l1")),
                ("huber_a15", dict(objective="huber", alpha=15.0)),
                ("huber_a30", dict(objective="huber", alpha=30.0)),
                ("huber_a60", dict(objective="huber", alpha=60.0))]
    for nombre, extra in perdidas:
        p = {**params_original(6, 128), "n_jobs": N_JOBS, **extra}
        t = time.time()
        res = evaluar(p, x, y, pr, masks, VALIDATION)
        candidatos.append((registrar("B_perdida", f"depth6_n128_todos_{nombre}", p, None, False,
                                     res, time.time() - t), p, False))

    # ------------------------------------------------------------------ 2C. búsqueda aleatoria
    for i, cfg in enumerate(muestrear_configs(N_CONFIGS, SEMILLA_BUSQUEDA)):
        p = completar(cfg)
        t = time.time()
        res = evaluar(p, x, y, pr, masks, VALIDATION)
        candidatos.append((registrar("C_aleatoria", f"aleatoria_{i:02d}", p, None, False, res,
                                     time.time() - t), p, False))

    # ------------------------------------------------------------------ 2D. parada temprana
    top = sorted(candidatos, key=lambda c: c[0]["puntaje_validacion"])[:3]
    for fila, p, _ in top:
        q = {**p, "n_estimators": 3000}
        t = time.time()
        res = evaluar(q, x, y, pr, masks, VALIDATION, parada=True)
        candidatos.append((registrar("D_parada_temprana", f"{fila['nombre']}_parada", q, None,
                                     True, res, time.time() - t), q, True))

    # ------------------------------------------------------------------ selección (solo validación)
    fila_mejor, p_mejor, parada_mejor = min(candidatos, key=lambda c: c[0]["puntaje_validacion"])
    print("Elegida por validación:", fila_mejor["nombre"], fila_mejor["puntaje_validacion"],
          flush=True)
    val_mejor = evaluar(p_mejor, x, y, pr, masks, VALIDATION, parada=parada_mejor)

    # robustez (solo validación): ¿la ventaja sobrevive a cambiar la semilla?
    robustez = {"base_6_128_90k_semilla_muestra": [], "elegida_semilla_modelo": []}
    for sem in range(5):
        r1 = evaluar(params_original(*base_cfg), x, y, pr, masks, VALIDATION, muestra=90000,
                     semilla_muestra=sem)
        r2 = evaluar({**p_mejor, "random_state": sem}, x, y, pr, masks, VALIDATION,
                     parada=parada_mejor)
        robustez["base_6_128_90k_semilla_muestra"].append(round(puntaje(r1["agrupada"]), 4))
        robustez["elegida_semilla_modelo"].append(round(puntaje(r2["agrupada"]), 4))
    for k, v in list(robustez.items()):
        robustez[k + "_media_desv"] = [round(float(np.mean(v)), 4), round(float(np.std(v)), 4)]
    print("Robustez de semillas (puntaje de validación):", robustez, flush=True)

    # ------------------------------------------------------------------ 3. prueba (una vez)
    mejor_prueba = evaluar(p_mejor, x, y, pr, masks, (TEST,), parada=parada_mejor,
                           devolver_modelo=True)
    modelo_final = mejor_prueba.pop("modelo")
    params_finales = dict(p_mejor)
    if parada_mejor:
        params_finales["n_estimators"] = mejor_prueba["iteraciones"][TEST]

    e_base = base_prueba["error"].astype("float32")
    e_mejor = mejor_prueba["error"].astype("float32")
    np.savez_compressed(RESULTADOS / "lightgbm_errores_prueba.npz", base=e_base, mejor=e_mejor)
    dm = {}
    for s in SCOPES:
        sel = masks[s] & prueba
        dif, est, pval = diebold_mariano(e_mejor[sel].astype(float), e_base[sel].astype(float),
                                         pr.origin[sel])
        dm[s] = dict(diferencia_mae_mw=round(dif, 4), estadistico=round(est, 3),
                     p_valor=round(pval, 4))

    # ------------------------------------------------------------------ 5. candidato
    destino = CANDIDATO / "trees.model"
    modelo_final.booster_.save_model(str(destino))
    recargado = lightgbm.Booster(model_file=str(destino))
    pred_recarga = recargado.predict(x[prueba])
    dif_recarga = float(np.max(np.abs(pred_recarga - (e_mejor[prueba].astype(float) + y[prueba]))))
    # el error se guardó en float32; se compara también con la predicción en float64
    dif_recarga64 = float(np.max(np.abs(pred_recarga - modelo_final.predict(x[prueba]))))
    compatible = bool(recargado.num_feature() == 14 and dif_recarga64 < 1e-9)
    n_entrena_final = int(bloque(pr, TEST)[0].sum())
    params_json = dict(
        modelo="LightGBM", lightgbm=lightgbm.__version__, archivo="trees.model",
        variables=NOMBRES_14, funcion_variables="multi_model.tree_features (14 columnas, mismo orden)",
        objetivo_y="actual[t] - referencia; referencia = program[t] con programa o mediana 4 semanas",
        entrenado_con="pares con objetivo < 2026-11-01", valid_from_hour=index(BLOCKS[TEST]),
        pares_entrenamiento=n_entrena_final, parametros=params_finales,
        parada_temprana=parada_mejor, configuracion=fila_mejor["nombre"],
        puntaje_validacion=fila_mejor["puntaje_validacion"],
        uso="Reemplaza models/trees.model; models/config.json conserva winner=LightGBM.")
    (CANDIDATO / "params.json").write_text(json.dumps(params_json, ensure_ascii=False, indent=2),
                                           encoding="utf-8")
    print(f"Candidato guardado; max|Δ| recarga={dif_recarga64:.2e} compatible={compatible}",
          flush=True)

    # ------------------------------------------------------------------ 4. experimento extendido
    extendido = []
    for con_cal in (False, True):
        xe, nombres_e = variables_extendidas(d, pr, con_cal)
        xx = np.hstack([x, xe])
        etiqueta = "14+desvios" + ("+calendario" if con_cal else "")
        for nombre, p, par in [("base_6_128_todos", {**params_original(6, 128), "n_jobs": N_JOBS},
                                False), (fila_mejor["nombre"], p_mejor, parada_mejor)]:
            t = time.time()
            res = evaluar(p, xx, y, pr, masks, VALIDATION, parada=par)
            fila = registrar("E_extendido", f"{nombre}+{etiqueta}", p, None, par, res,
                             time.time() - t, xs=etiqueta)
            extendido.append((fila, p, par, xx, nombres_e))
    fila_ext, p_ext, par_ext, xx_ext, nombres_ext = min(
        extendido, key=lambda c: c[0]["puntaje_validacion"])
    ext_prueba = evaluar(p_ext, xx_ext, y, pr, masks, (TEST,), parada=par_ext)
    # diagnóstico posterior (NO se usa para escoger): misma configuración sin las variables de
    # calendario, para separar el efecto de los desvíos del de mes/estación
    diagnostico = None
    if xx_ext.shape[1] > x.shape[1] + 5:
        xs_sin_cal = xx_ext[:, :x.shape[1] + 5]
        diag = evaluar(p_ext, xs_sin_cal, y, pr, masks, (TEST,), parada=par_ext)
        diagnostico = dict(variante="misma configuración, 14+desvios sin calendario",
                           prueba=resumen(diag["agrupada"]),
                           nota="Calculado después de fijar la selección; solo explica la caída.")
        print("Diagnóstico sin calendario (prueba):",
              {s: round(diag["agrupada"][s]["mae"], 2) for s in SCOPES}, flush=True)
    e_ext = ext_prueba["error"]
    dm_ext = {}
    for s in SCOPES:
        sel = masks[s] & prueba
        dif, est, pval = diebold_mariano(e_ext[sel], e_mejor[sel].astype(float), pr.origin[sel])
        dm_ext[s] = dict(diferencia_mae_mw=round(dif, 4), estadistico=round(est, 3),
                         p_valor=round(pval, 4))

    # ------------------------------------------------------------------ informe
    informe = dict(
        modelo="LightGBM", script="entrenamiento/lightgbm_busqueda.py",
        datos=dict(sha256=d.sha256, horas=d.n, pares=len(y)),
        puntaje_seleccion="media simple del MAE de validación agrupada (bloques 0-2) de "
                          + ", ".join(SELECCION),
        configuracion_base=dict(
            params=params_original(*base_cfg), muestra=90000, semilla_muestra=SEMILLA,
            seleccion_original={f"{k[0]}_{k[1]}": round(v, 4) for k, v in puntajes_orig.items()},
            elegida=f"max_depth={base_cfg[0]}, n_estimators={base_cfg[1]}"),
        reproduccion=dict(
            modelo_byte_a_byte=byte_a_byte, max_dif_pred_vs_models_trees=dif_pred,
            mae_prueba_referencia=referencias, coincide_referencias=coincide_ref),
        base=dict(validacion=resumen(val_orig[base_cfg]["agrupada"]),
                  puntaje_validacion=round(puntajes_orig[base_cfg], 4),
                  prueba=resumen(base_prueba["agrupada"])),
        mejor=dict(nombre=fila_mejor["nombre"], etapa=fila_mejor["etapa"],
                   parametros=params_finales, parada_temprana=parada_mejor,
                   iteraciones_parada=mejor_prueba["iteraciones"] if parada_mejor else None,
                   validacion=resumen(val_mejor["agrupada"]),
                   validacion_por_bloque={str(b): resumen(m) for b, m in
                                          val_mejor["por_bloque"].items()},
                   puntaje_validacion=round(puntaje(val_mejor["agrupada"]), 4),
                   prueba=resumen(mejor_prueba["agrupada"])),
        diebold_mariano_mejor_vs_base_prueba=dm,
        configuraciones=tabla,
        configuracion_elegida=fila_mejor,
        experimento_extendido=dict(
            nota="Requiere modificar multi_model.tree_features/alternatives; NO compatible sin "
                 "cambios de código. Prueba calculada una vez para la variante elegida por "
                 "validación; no se usa para escoger el candidato.",
            variables_extra=nombres_ext, elegida=fila_ext["nombre"],
            puntaje_validacion=fila_ext["puntaje_validacion"],
            validacion=fila_ext["mae_validacion"], prueba=resumen(ext_prueba["agrupada"]),
            diebold_mariano_vs_mejor_prueba=dm_ext, diagnostico_post_hoc=diagnostico),
        robustez_semillas_validacion=robustez,
        compatibilidad=dict(
            compatible_inferencia=compatible, num_features=recargado.num_feature(),
            max_dif_recarga_vs_prediccion=dif_recarga64,
            max_dif_recarga_vs_error_float32=dif_recarga,
            artefactos=["entrenamiento/candidatos/lightgbm/trees.model",
                        "entrenamiento/candidatos/lightgbm/params.json"],
            detalle="Guardado con booster_.save_model, 14 columnas de tree_features en el mismo "
                    "orden; multi_model.alternatives lo carga con lightgbm.Booster(model_file) y "
                    "predict() sin cambios."),
        segundos_totales=round(time.time() - t0, 1))
    (RESULTADOS / "lightgbm.json").write_text(json.dumps(informe, ensure_ascii=False, indent=2),
                                              encoding="utf-8")

    print("\n=== Resumen (MAE MW) ===", flush=True)
    for s in SCOPES:
        print(f"{s:18s} base val {val_orig[base_cfg]['agrupada'][s]['mae']:6.2f} "
              f"prueba {base_prueba['agrupada'][s]['mae']:6.2f} | mejor val "
              f"{val_mejor['agrupada'][s]['mae']:6.2f} prueba {mejor_prueba['agrupada'][s]['mae']:6.2f}"
              f" | ext prueba {ext_prueba['agrupada'][s]['mae']:6.2f}")
    print(f"Total {time.time() - t0:.0f}s", flush=True)


if __name__ == "__main__":
    main()
