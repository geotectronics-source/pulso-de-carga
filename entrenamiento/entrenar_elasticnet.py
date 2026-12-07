"""ElasticNet de 2.º grado (comparador a la vista): selección, entrenamiento, verificación y exportación.

Misma estructura que la Ridge de producción y que Ridge v2: una regresión por horizonte (lead) y por
jornada del objetivo, con objetivo ``real/programa − 1``. Cambian las variables (23, ver
``elastic_net.VARIABLES``), los términos de 2.º grado (cuadrados y productos de las variables
estandarizadas) y la penalización (ElasticNet: L1 + L2), que descarta los términos que no aportan.

1. Elige ``l1_ratio`` y ``alpha`` SOLO con la validación (bloques 0–2 del protocolo), por separado para
   «hoy» y «mañana con programa». La prueba (bloque 3) se calcula después con lo elegido.
2. Como control reproduce la Ridge y el LightGBM de producción con los mismos pares y los compara con
   Diebold-Mariano (valor p del protocolo y con la corrección de muestra pequeña de
   Harvey-Leybourne-Newbold, t de Student con T − 1 grados de libertad).
   El ajuste de cada lead y la matriz de variables son los de ``reentrenamiento.py`` (el
   reentrenamiento mensual reajusta lo aquí elegido: ``reentrenamiento.ELASTICNET``).
3. Exporta dos juegos de pesos con el mismo formato:
   - ``entrenamiento/candidatos/elasticnet/elasticnet_prueba.json``: objetivos < 2026-11-01
     (el modelo que se evaluó en la prueba; sirve para auditar la inferencia).
   - ``models/elasticnet.json``: objetivos hasta la última hora del histórico (el que usa el servicio).
4. Verifica que ``elastic_net.curva`` (la inferencia del servicio, sin scikit-learn) reproduce las
   predicciones de prueba en todas las emisiones de la prueba (01/11 a 01/12).
5. Guarda métricas, Diebold-Mariano y la verificación en ``resultados/elasticnet.json`` y un caso de
   prueba pequeño en ``resultados/elasticnet_caso.json`` (lo usa ``test_elasticnet.py``).

No modifica ningún artefacto de producción ni la evidencia de F2: solo escribe los archivos nuevos
citados arriba (y ``resultados/elasticnet_errores_prueba.npz``, que no se versiona).

Ejecución:  .venv/Scripts/python.exe entrenamiento/entrenar_elasticnet.py
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import sys
import time
from pathlib import Path

for _k in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "VECLIB_MAXIMUM_THREADS", "MKL_NUM_THREADS"):
    os.environ.setdefault(_k, "1")       # un hilo por proceso: el paralelismo va por tareas (joblib)

import numpy as np

AQUI = Path(__file__).resolve().parent
RAIZ = AQUI.parent
for _p in (str(AQUI), str(RAIZ)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import protocolo as P
import elastic_net as S                   # inferencia del servicio (raíz)
import reentrenamiento as R               # mismo ajuste y misma matriz que el reentrenamiento mensual

CANDIDATOS = AQUI / "candidatos" / "elasticnet"
ALPHAS = R.ELASTICNET_ALPHAS
L1 = (0.1, 0.5, 0.9)
MAX_ITER, TOL = R.ELASTICNET_MAX_ITER, R.ELASTICNET_TOL
ESCENARIOS = {"hoy": "hoy", "manana": "manana_programa"}     # modelo -> escenario del protocolo
SCOPES = ("siguiente", "hoy", "manana_programa")
PARAMS_LIGHTGBM = R.PARAMS_LIGHTGBM
ajustar = R.ajustar_elasticnet


# ------------------------------------------------------------------ datos y pares
D = P.cargar()
A, PG, N = D.actual, D.program, D.n
PR = P.pares(N)
MASKS = PR.scope_masks()
CON_PLAN = np.flatnonzero(PR.plan)
DESVIO = A / PG - 1


def _pares():
    """Pares con programa desde la primera hora (la Ridge de producción entrena también con las
    cuatro primeras semanas); los evaluables (emisión >= WARMUP) coinciden con los del protocolo."""
    partes = []
    for lead in range(1, 49):
        o = np.arange(1, N - lead + 1)
        t = o + lead - 1
        k = t // 24 - o // 24 <= 1
        partes.append((o[k], t[k], np.full(k.sum(), lead)))
    return map(np.concatenate, zip(*partes))


O, T, LEAD = _pares()
LAST = O - 1
MANANA = T // 24 != O // 24
VALIDO = O >= P.WARMUP                     # hay 7 días de desvíos y 4 semanas de mediana
assert np.array_equal(O[VALIDO], PR.origin[CON_PLAN]) and np.array_equal(T[VALIDO], PR.target[CON_PLAN])
Y = DESVIO[T]


def al_protocolo(valores):
    """Vector por par propio -> vector alineado con los pares del protocolo (NaN sin programa)."""
    out = np.full(len(PR.origin), np.nan)
    out[CON_PLAN] = valores[VALIDO]
    return out


def matriz(dias: dict) -> np.ndarray:
    """Las 23 variables de ``elastic_net.variables`` para todos los pares (mismas operaciones)."""
    libre = np.array([S.libre(i, dias) for i in range(N)])
    libre_csv = np.array([float(r["es_fin_semana"] == "1" or r["es_feriado"] == "1") for r in D.rows])
    assert np.array_equal(libre, libre_csv), "feriados.json no reproduce el histórico"
    X = R.matriz_elasticnet(A, PG, D.climate, D.week, libre, LAST, T)
    assert np.isfinite(X[VALIDO]).all()
    return X


def grupos():
    return {(k, l): np.flatnonzero((MANANA == (k == "manana")) & (LEAD == l))
            for k, leads in (("hoy", range(1, 25)), ("manana", range(2, 49))) for l in leads}


def corte(b):
    return P.index(P.BLOCKS[b]), P.index(P.BLOCKS[b + 1])


# ------------------------------------------------------------------ controles: producción
def ridge_produccion(X):
    """Ridge de producción (9 variables, alpha 2, sin penalizar el intercepto) en los 4 bloques."""
    B = np.column_stack([np.ones(len(O)), X[:, :8]])
    pen = 2 * np.eye(9)
    pen[0, 0] = 0
    pred = [np.full(len(O), np.nan) for _ in range(4)]
    for b in range(4):
        ini, fin = corte(b)
        for i in grupos().values():
            tr = i[T[i] < ini]
            ev = i[(O[i] >= ini) & (O[i] < fin - 24) & VALIDO[i]]
            if not len(tr) or not len(ev):
                continue
            w = np.linalg.solve(B[tr].T @ B[tr] + pen, B[tr].T @ Y[tr])
            pred[b][ev] = np.round(np.maximum(0, PG[T[ev]] * (1 + B[ev] @ w)), 1)
    return [al_protocolo(p - A[T]) for p in pred]


def lightgbm_produccion():
    """LightGBM de producción (compare_boost.py) en la prueba, alineado con los pares del protocolo."""
    from lightgbm import LGBMRegressor
    from multi_model import tree_features
    o, t = PR.origin, PR.target
    last = o - 1
    base = np.where(PR.plan, PG[t], D.week[t])
    x = tree_features(t, t - last, PR.plan, base, D.week[t], A[last], PG[last],
                      [m[last] for m in D.climate], D.holiday[t])
    y = A[t] - base
    ini, fin = corte(P.TEST)
    tr = np.flatnonzero(t < ini)
    tr = np.sort(np.random.default_rng(42).choice(tr, min(len(tr), 90000), replace=False))
    ev = np.flatnonzero((o >= ini) & (o < fin - 24))
    modelo = LGBMRegressor(**PARAMS_LIGHTGBM).fit(x[tr], y[tr])
    err = np.full(len(o), np.nan)
    err[ev] = modelo.predict(x[ev]) - y[ev]
    return err


# ------------------------------------------------------------------ métricas
def mae_por_escenario(err, sel):
    m = P.metricas(err, MASKS, sel)
    return {s: dict(n=m[s]["n"], mae=round(m[s]["mae"], 4), bias=round(m[s]["bias"], 4),
                    rmse=round(m[s]["rmse"], 4)) for s in SCOPES}


def evaluar(err_bloques):
    """{validacion: {bloque_0..2, acumulada}, prueba} a partir de los errores de los 4 bloques."""
    por = {b: P.metricas(err_bloques[b], MASKS, P.bloque(PR, b)[1]) for b in range(4)}
    acum = P.agrupar({b: por[b] for b in P.VALIDATION})
    red = lambda m: {s: dict(n=m[s]["n"], mae=round(m[s]["mae"], 4), bias=round(m[s]["bias"], 4),
                             rmse=round(m[s]["rmse"], 4)) for s in SCOPES}
    return dict(validacion=dict({f"bloque_{b}": red(por[b]) for b in P.VALIDATION}, acumulada=red(acum)),
                prueba=red(por[P.TEST]))


def dm(e1, e2, sel):
    """Diebold-Mariano del protocolo + valor p con la corrección HLN (h = 3: dos rezagos)."""
    from scipy import stats
    out = {}
    for s in SCOPES:
        msk = MASKS[s] & sel & np.isfinite(e1) & np.isfinite(e2)
        dif, est, p = P.diebold_mariano(e1[msk], e2[msk], PR.origin[msk])
        dias = len(np.unique(PR.origin[msk] // 24))
        factor = math.sqrt((dias + 1 - 6 + 6 / dias) / dias)
        out[s] = dict(dif_media_mw=round(dif, 4), estadistico=round(est, 4), p_valor=round(p, 6),
                      p_valor_hln=round(float(2 * stats.t.sf(abs(est * factor), dias - 1)), 6), jornadas=dias)
    return out


# ------------------------------------------------------------------ rejilla, selección y exportación
def tareas(X, G, b, configs_por_k, grado, exportar_por_k=None, hasta=None):
    """Tareas (una por lead) del bloque ``b``; con ``hasta`` entrena con objetivos < hasta y no evalúa."""
    from joblib import delayed
    out, evs = [], {}
    ini, fin = (hasta, hasta) if hasta is not None else corte(b)
    for (k, l), i in G.items():
        tr = i[(T[i] < ini) & VALIDO[i]]
        ev = i[:0] if hasta is not None else i[(O[i] >= ini) & (O[i] < fin - 24) & VALIDO[i]]
        if hasta is None and not len(ev):
            continue
        evs[(k, l)] = ev
        out.append(delayed(ajustar)((k, l), X[tr], Y[tr], X[ev], PG[T[ev]], configs_por_k[k], grado,
                                    (exportar_por_k or {}).get(k)))
    return out, evs


def elegir(pred_val, grado_nombre):
    """Configuración con menor MAE de validación acumulada, por modelo (hoy / mañana)."""
    elegido, tabla = {}, {}
    for k, scope in ESCENARIOS.items():
        sel = np.zeros(len(PR.origin), bool)
        for b in P.VALIDATION:
            sel |= P.bloque(PR, b)[1]
        puntajes = {}
        for cfg, pred in pred_val.items():
            e = al_protocolo(pred - A[T])
            msk = MASKS[scope] & sel & np.isfinite(e)
            puntajes[cfg] = float(np.abs(e[msk]).mean())
        mejor = min(puntajes, key=puntajes.get)
        elegido[k] = mejor
        tabla[k] = [dict(l1_ratio=c[0], alpha=c[1], mae_validacion=round(v, 4)) for c, v in sorted(puntajes.items())]
        print(f"   {grado_nombre} · {k}: l1_ratio {mejor[0]}, alpha {mejor[1]} (MAE validación {puntajes[mejor]:.2f})")
    return elegido, tabla


def volcar(path: Path, doc: dict):
    """JSON con sangría para la cabecera y un lead por línea (los modelos son listas largas)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    cabecera = {k: v for k, v in doc.items() if k not in ESCENARIOS}
    texto = json.dumps(cabecera, ensure_ascii=False, indent=1)
    assert texto.endswith("\n}")
    texto = texto[:-2]                    # se reabre el objeto para añadir los modelos
    for k in ESCENARIOS:
        filas = ",\n".join(f'  {json.dumps(l)}: {json.dumps(m, separators=(",", ":"))}' for l, m in doc[k].items())
        texto += f',\n "{k}": {{\n{filas}\n }}'
    path.write_text(texto + "\n}\n", encoding="utf8")
    assert json.loads(path.read_text(encoding="utf8")) == doc


def fila(i: int) -> dict:
    temp, cloud, rad, wind = D.climate
    return {k: float(v) for k, v in zip(("actual", "program", "temperature", "cloud", "radiation", "wind"),
                                        (A[i], PG[i], temp[i], cloud[i], rad[i], wind[i]))}


def past(i: int):
    return float(A[i]), float(PG[i])


def verificar(pred_prueba, pesos, dias_, desde, hasta):
    """Recorre cada jornada y corte, como lo haría el servicio, y compara con el script."""
    ok = np.isfinite(pred_prueba)
    claves = {(int(o), int(t)): float(v) for o, t, v in zip(O[ok], T[ok], pred_prueba[ok])}
    res = dict(desde=desde, hasta=hasta, comparaciones=0, diferencias=0, max_dif_mw=0.0, faltantes=0)
    caso = None
    d0 = P.index(desde)
    while d0 < P.index(hasta):
        dia = str(D.dates[d0])
        state = dict(date=dia, previous=fila(d0 - 1), readings=[fila(d0 + h) for h in range(24)],
                     program=[float(x) for x in PG[d0:d0 + 24]])
        plan = dict(version="V1", program=[float(x) for x in PG[d0 + 24:d0 + 48]])
        for cut in range(24):
            o = d0 + cut
            curva = S.curva(dict(state, readings=state["readings"][:cut]), cut, plan, past, pesos, dias_)
            for j, v in enumerate(curva):
                ref = claves.get((o, o + j))
                if ref is None:
                    continue
                if v is None:
                    res["faltantes"] += 1
                    continue
                res["comparaciones"] += 1
                res["diferencias"] += int(abs(v - ref) > 1e-9)
                res["max_dif_mw"] = max(res["max_dif_mw"], abs(v - ref))
            if caso is None and cut == 9:
                caso = dict(date=dia, cut=cut, previous=state["previous"], readings=state["readings"][:cut],
                            program=state["program"], plan=plan,
                            past={str(i): past(i) for i in range(d0 - 700, d0 - 1)}, esperado=curva)
        d0 += 24
    res["coincide"] = res["diferencias"] == 0 and res["faltantes"] == 0
    return res, caso


def main():
    from joblib import Parallel
    t0 = time.time()
    hilos = int(os.environ.get("PULSO_HILOS", max(1, min(8, (os.cpu_count() or 2) - 1))))
    correr = lambda lista: Parallel(n_jobs=hilos)(lista)
    dias_ = S.feriados()
    X = matriz(dias_)
    G = grupos()
    rejilla = [(l1, al) for l1 in L1 for al in ALPHAS]
    todas = {k: rejilla for k in ESCENARIOS}
    print(f"[{time.time()-t0:5.1f}s] {len(O)} pares, {X.shape[1]} variables, {hilos} procesos")

    resultado, errores, elegidos = {}, {}, {}
    for grado, nombre in ((2, "grado_2"), (1, "grado_1")):
        # 1. Rejilla completa solo en validación
        pred_val = {cfg: np.full(len(O), np.nan) for cfg in rejilla}
        for b in P.VALIDATION:
            lista, evs = tareas(X, G, b, todas, grado)
            for clave, pred, _, _ in correr(lista):
                for cfg, v in pred.items():
                    pred_val[cfg][evs[clave]] = v
        elegido, tabla = elegir(pred_val, nombre)
        # 2. Prueba con lo elegido (objetivos < 01/11)
        solo = {k: [elegido[k]] for k in ESCENARIOS}
        pred_bloques = [np.full(len(O), np.nan) for _ in range(4)]
        for b in P.VALIDATION:
            for k, l in G:
                ev = (MANANA == (k == "manana")) & (LEAD == l)
                pred_bloques[b][ev] = pred_val[elegido[k]][ev]
            _, fuera = P.bloque(PR, b)
            dentro = np.zeros(len(O), bool)
            dentro[VALIDO] = fuera[CON_PLAN]
            pred_bloques[b][~dentro] = np.nan
        lista, evs = tareas(X, G, P.TEST, solo, grado, elegido)
        modelos_prueba, sin_conv = {}, 0
        for clave, pred, modelo, nc in correr(lista):
            pred_bloques[P.TEST][evs[clave]] = pred[elegido[clave[0]]]
            modelos_prueba[clave] = modelo
            sin_conv += int(nc[elegido[clave[0]]])
        err = [al_protocolo(p - A[T]) for p in pred_bloques]
        resultado[nombre] = dict(elegido={k: dict(l1_ratio=v[0], alpha=v[1]) for k, v in elegido.items()},
                                 rejilla_validacion=tabla, ajustes_sin_converger_prueba=sin_conv,
                                 metricas=evaluar(err))
        errores[nombre], elegidos[nombre] = err, (elegido, modelos_prueba, pred_bloques[P.TEST])
        print(f"[{time.time()-t0:5.1f}s] {nombre}: prueba",
              {s: v["mae"] for s, v in resultado[nombre]["metricas"]["prueba"].items()})

    # 3. Controles de producción y Diebold-Mariano en la prueba
    ridge = ridge_produccion(X)
    met_ridge = evaluar(ridge)
    assert abs(met_ridge["prueba"]["siguiente"]["mae"] - P.REFERENCIAS_MAE[("Ridge", "siguiente")]) < 0.005, met_ridge
    lgbm = lightgbm_produccion()
    sel = P.bloque(PR, P.TEST)[1]
    met_lgbm = mae_por_escenario(lgbm, sel)
    assert abs(met_lgbm["manana_programa"]["mae"] - P.REFERENCIAS_MAE[("LightGBM", "manana_programa")]) < 0.005, met_lgbm
    e2 = errores["grado_2"][P.TEST]
    pruebas = dict(vs_ridge_produccion=dm(e2, ridge[P.TEST], sel), vs_lightgbm_produccion=dm(e2, lgbm, sel),
                   vs_elasticnet_sin_interacciones=dm(e2, errores["grado_1"][P.TEST], sel))
    print(f"[{time.time()-t0:5.1f}s] DM vs Ridge producción",
          {s: (v["dif_media_mw"], v["p_valor_hln"]) for s, v in pruebas["vs_ridge_produccion"].items()})

    # 4. Pesos: prueba (auditable) y servicio (todo el histórico), con el modelo de 2.º grado
    elegido, modelos_prueba, pred_prueba = elegidos["grado_2"]
    solo = {k: [elegido[k]] for k in ESCENARIOS}
    lista, _ = tareas(X, G, None, solo, 2, elegido, hasta=N)
    modelos_sombra = {clave: modelo for clave, _, modelo, _ in correr(lista)}
    leads = {"hoy": range(1, 25), "manana": range(2, 49)}
    conservados = {k: [len(modelos_prueba[(k, l)]["terminos"]) for l in leads[k]] for k in ESCENARIOS}
    candidatos = {k: [modelos_prueba[(k, l)]["candidatos"] for l in leads[k]] for k in ESCENARIOS}

    def documento(modelos, entrenado_hasta):
        return dict(
            modelo=S.NOMBRE, rol="comparador", variables=list(S.VARIABLES),
            objetivo="real/programa − 1 por lead; pronóstico = max(0, programa·(1 + ajuste)), 0.1 MW",
            formato="por lead: media y escala de cada variable (escala 0: no se usa), intercepto y "
                    "terminos [j, k, centro, escala, coef] con k = -1 para un término lineal",
            entrenado_hasta=entrenado_hasta, datos_sha256=D.sha256,
            configuracion={k: dict(l1_ratio=elegido[k][0], alpha=elegido[k][1], grado=2,
                                   max_iter=MAX_ITER, tol=TOL) for k in ESCENARIOS},
            metricas_prueba=resultado["grado_2"]["metricas"]["prueba"],
            diebold_mariano_vs_produccion=pruebas["vs_ridge_produccion"],
            **{k: {str(l): {c: v for c, v in modelos[(k, l)].items() if c != "candidatos"} for l in leads[k]}
               for k in ESCENARIOS})

    p_prueba = documento(modelos_prueba, "2026-10-31")
    volcar(CANDIDATOS / "elasticnet_prueba.json", p_prueba)
    volcar(RAIZ / "models" / "elasticnet.json", documento(modelos_sombra, str(D.dates[-1])))
    # registro_mlflow publica el comparador solo si su sha256 coincide con el fijado en el catálogo.
    catalogo = RAIZ / "models" / "benchmark_mlflow.json"
    cat = json.loads(catalogo.read_text(encoding="utf8"))
    cat["modelos"]["ElasticNet"] = {"sha256": {"elasticnet.json": hashlib.sha256(
        (RAIZ / "models" / "elasticnet.json").read_bytes()).hexdigest()}}
    catalogo.write_text(json.dumps(cat, sort_keys=True, ensure_ascii=False), encoding="utf8")

    # 5. La inferencia del servicio reproduce la prueba
    verif, caso = verificar(pred_prueba, p_prueba, dias_, "2026-11-01", "2026-12-02")
    print(f"[{time.time()-t0:5.1f}s] verificación inferencia:", verif)
    assert verif["coincide"], verif
    fija = {k: dict(l1_ratio=v[0], alpha=v[1]) for k, v in elegido.items()}
    assert fija == R.ELASTICNET, ("reentrenamiento.ELASTICNET ya no coincide con lo elegido", fija)

    rel = lambda p: p.relative_to(RAIZ).as_posix()
    out = dict(
        modelo=S.NOMBRE, rol="comparador", datos=dict(sha256=D.sha256, horas=N),
        variables=list(S.VARIABLES),
        rejilla=dict(l1_ratio=list(L1), alpha=list(ALPHAS), max_iter=MAX_ITER, tol=TOL,
                     criterio="menor MAE de validación acumulada (bloques 0–2), por separado para hoy y mañana"),
        elegido=resultado["grado_2"]["elegido"],
        metricas=resultado["grado_2"]["metricas"],
        terminos=dict(candidatos_mediana={k: int(np.median(v)) for k, v in candidatos.items()},
                      conservados_mediana={k: int(np.median(v)) for k, v in conservados.items()},
                      conservados_min={k: int(min(v)) for k, v in conservados.items()},
                      conservados_max={k: int(max(v)) for k, v in conservados.items()}),
        ajustes_sin_converger_prueba=resultado["grado_2"]["ajustes_sin_converger_prueba"],
        referencias=dict(ridge_produccion=met_ridge, lightgbm_produccion=dict(prueba=met_lgbm),
                         elasticnet_sin_interacciones=dict(elegido=resultado["grado_1"]["elegido"],
                                                           metricas=resultado["grado_1"]["metricas"])),
        diebold_mariano_prueba=pruebas,
        rejilla_validacion=resultado["grado_2"]["rejilla_validacion"],
        verificacion_inferencia=verif,
        artefactos=dict(prueba=rel(CANDIDATOS / "elasticnet_prueba.json"),
                        sombra=rel(RAIZ / "models" / "elasticnet.json"),
                        feriados=rel(RAIZ / "models" / "feriados.json")),
        nota="La prueba de noviembre ya se había usado para elegir los modelos de producción y Ridge v2: "
             "los valores p son optimistas. La evidencia más limpia es la validación por bloque y la "
             "evaluación prospectiva frente a la curva oficial (GET /api/sombra?modelo=ElasticNet).",
        segundos=round(time.time() - t0, 1))
    (AQUI / "resultados" / "elasticnet.json").write_text(json.dumps(out, ensure_ascii=False, indent=1) + "\n",
                                                        encoding="utf8")
    (AQUI / "resultados" / "elasticnet_caso.json").write_text(json.dumps(caso), encoding="utf8")
    np.savez_compressed(AQUI / "resultados" / "elasticnet_errores_prueba.npz",
                        base=e2.astype("float32"), sin_interacciones=errores["grado_1"][P.TEST].astype("float32"))
    print(f"[{time.time()-t0:5.1f}s] listo")


if __name__ == "__main__":
    main()
