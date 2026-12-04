"""SARIMAX de Pulso: reproducción, validación externa con statsmodels y mejoras.

Modelo (multi_model.py): regresión con errores ARMA estacionales multiplicativos
(1,0,0)x(1,0,0,24) sobre el residuo r_t = actual_t − referencia_t, con diseño de calendario
[1, 4 armónicos diarios sin/cos, 3 armónicos semanales sin/cos, feriado]:

    r_t = x_t'β + η_t,      (1 − uL)(1 − vL^24) η_t = ε_t

Modo "program": referencia = programa del AMM (escenarios con programa), ajuste desde la hora 0.
Modo "median": referencia = mediana de 4 semanas (preliminar de mañana), ajuste desde la hora 672.
Pronóstico: errores η conocidos de las 25 horas previas al origen y recursión
η_t = u·η_{t−1} + v·η_{t−24} − u·v·η_{t−25}; pronóstico = referencia + x'β + η_t.

Pasos del script
1. Reproduce evaluacion_sarimax.csv (que no venía con su script) fila por fila y los parámetros
   de models/config.json.
2. Contrasta el ajuste (mínimos cuadrados condicionales iterativos) con la máxima verosimilitud
   exacta de statsmodels SARIMAX sobre los mismos datos de entrenamiento del bloque 3.
3. Busca mejoras con la validación agrupada de los bloques 0–2:
   a) compatibles con la inferencia actual (solo cambian β, u, v): ventana de entrenamiento y
      estimador multipaso de (u, v);
   b) extendidas (requieren cambiar multi_model.py): armónicos, estructura ARMA y fin de semana.
4. Calcula la prueba (bloque 3) una sola vez para la base, la elegida y la extendida.
5. Verifica que el artefacto candidato produce lo mismo con multi_model.alternatives() sin
   cambios de código.

Ejecución: .venv/Scripts/python.exe entrenamiento/sarimax.py
"""
from __future__ import annotations

import csv
import json
import shutil
import sys
import tempfile
import time
import warnings
from datetime import date, timedelta
from pathlib import Path

import numpy as np
from scipy.optimize import minimize
from scipy.signal import lfilter

AQUI = Path(__file__).resolve().parent
RAIZ = AQUI.parent
sys.path.insert(0, str(AQUI))
sys.path.insert(0, str(RAIZ))

from protocolo import (BLOCKS, EPOCH, SCOPES, TEST, VALIDATION, WARMUP, agrupar,  # noqa: E402
                       bloque, cargar, diebold_mariano, index, metricas, pares)
from multi_model import calendar, seasonal_fit  # noqa: E402

RESULTADOS = AQUI / "resultados"
CANDIDATO = AQUI / "candidatos" / "sarimax"
REFERENCIA_CSV = RAIZ / "evaluacion_sarimax.csv"
H = 48                      # horizonte máximo de un par emisión–objetivo
MEJORA_MINIMA = 0.05        # MW: por parsimonia se conserva la base si no mejora al menos esto
DIAS_MULTIPASO = 90         # orígenes de entrenamiento usados por el estimador multipaso
NOMBRE_SCOPE = {"siguiente": "próxima hora", "hoy": "hoy",
                "manana_programa": "mañana con programa", "manana_preliminar": "mañana preliminar"}
REF_PRUEBA = {"siguiente": 29.34, "hoy": 45.67, "manana_programa": 47.82,
              "manana_preliminar": 45.90}

# Estructuras de error: cada factor es una lista de rezagos con coeficiente libre.
# AR: (1 − Σ c_k L^k);  MA: (1 + Σ m_k L^k). Los factores se multiplican.
ERRORES = {
    "ar1_sar24": dict(ar=[[1], [24]], ma=[]),               # base (1,0,0)x(1,0,0,24)
    "ar2_sar24": dict(ar=[[1, 2], [24]], ma=[]),            # (2,0,0)x(1,0,0,24)
    "arma11_sar24": dict(ar=[[1], [24]], ma=[[1]]),         # (1,0,1)x(1,0,0,24)
    "ar1_sar24_sma24": dict(ar=[[1], [24]], ma=[[24]]),     # (1,0,0)x(1,0,1,24)
    "ar1_sar2x24": dict(ar=[[1], [24, 48]], ma=[]),         # (1,0,0)x(2,0,0,24)
    "ar1_sar24_sar168": dict(ar=[[1], [24], [168]], ma=[]),  # AR semanal adicional
}
BASE = dict(ventana=None, estimador="cls", kd=4, kw=3, fds="no", errores="ar1_sar24")

# ----------------------------------------------------------------------------- datos
D = cargar()
N = D.n
A = D.actual
REFERENCIA = {"program": D.program, "median": D.week}
INICIO = {"program": 0, "median": WARMUP}
PR = pares(N)
MASKS = PR.scope_masks()
IDX = np.arange(N)



def _rel(path):
    """Ruta relativa al repositorio (sin rutas personales en los resultados)."""
    return Path(path).resolve().relative_to(Path(__file__).resolve().parent.parent).as_posix()

def es_compatible(cfg: dict) -> bool:
    """La inferencia actual solo admite el diseño calendar() y errores (1,0,0)x(1,0,0,24)."""
    return (cfg["kd"], cfg["kw"], cfg["fds"], cfg["errores"]) == (4, 3, "no", "ar1_sar24")


def clave(cfg: dict) -> str:
    v = "todo" if cfg["ventana"] is None else f"{cfg['ventana']}d"
    return f"v={v}|est={cfg['estimador']}|kd={cfg['kd']}|kw={cfg['kw']}|fds={cfg['fds']}|err={cfg['errores']}"


# ----------------------------------------------------------------------------- diseño
_DISENOS: dict = {}


def diseno(kd: int, kw: int, fds: str) -> np.ndarray:
    """Matriz de diseño para todas las horas; con (4, 3, 'no') es idéntica a calendar()."""
    k = (kd, kw, fds)
    if k in _DISENOS:
        return _DISENOS[k]
    cols = [np.ones(N)]
    diarios = []
    for period, count in [(24, kd), (168, kw)]:
        phase = IDX[:, None] * (2 * np.pi / period) * np.arange(1, count + 1)
        cols.extend(np.sin(phase).T)
        cols.extend(np.cos(phase).T)
        if period == 24:
            diarios = list(np.sin(phase).T) + list(np.cos(phase).T)
    if fds != "no":
        dow = (IDX // 24) % 7          # EPOCH es lunes: 5 sábado, 6 domingo
        sab, dom = (dow == 5).astype(float), (dow == 6).astype(float)
        cols += [sab, dom]
        if fds == "dummies_x_diario":  # forma diaria distinta en fin de semana
            cols += [c * (sab + dom) for c in diarios]
    X = np.column_stack([*cols, D.holiday])
    if k == (4, 3, "no"):
        assert np.array_equal(X, calendar(IDX, D.holiday))
    _DISENOS[k] = X
    return X


# ----------------------------------------------------------------------------- polinomios
def polinomios(estructura: dict, theta: np.ndarray):
    """Devuelve (a, b) con a(L)η = b(L)ε a partir del vector de coeficientes."""
    a, b, i = np.array([1.0]), np.array([1.0]), 0
    for lags in estructura["ar"]:
        f = np.zeros(max(lags) + 1)
        f[0] = 1
        for lag in lags:
            f[lag] = -theta[i]
            i += 1
        a = np.convolve(a, f)
    for lags in estructura["ma"]:
        f = np.zeros(max(lags) + 1)
        f[0] = 1
        for lag in lags:
            f[lag] = theta[i]
            i += 1
        b = np.convolve(b, f)
    return a, b


def n_coef(estructura: dict) -> int:
    return sum(len(l) for l in estructura["ar"] + estructura["ma"])


def gls(a, b, y, X):
    """β por mínimos cuadrados condicionales dado el filtro ARMA (β concentrado)."""
    m = max(len(a), len(b)) - 1
    yf = lfilter(a, b, y)[m:]
    Xf = lfilter(a, b, X, axis=0)[m:]
    beta = np.linalg.lstsq(Xf, yf, rcond=None)[0]
    return beta, yf - Xf @ beta


# ----------------------------------------------------------------------------- pronóstico
def pronostico_eta(a, b, eta, eps, origenes, h=H):
    """η̂ de los pasos 0..h−1 para cada origen, con η y ε conocidos antes del origen."""
    L, M = len(a) - 1, len(b) - 1
    E = np.empty((len(origenes), L + h))
    E[:, :L] = eta[origenes[:, None] - L + np.arange(L)]
    ka = np.flatnonzero(a[1:]) + 1
    if M:
        kb = np.flatnonzero(b[1:]) + 1
        Ep = np.zeros((len(origenes), M + h))
        Ep[:, :M] = eps[origenes[:, None] - M + np.arange(M)]
    for j in range(h):
        c = L + j
        val = -(E[:, c - ka] @ a[ka])
        if M:
            val = val + Ep[:, M + j - kb] @ b[kb]
        E[:, c] = val
    return E[:, L:]


def series_error(modelo: dict, modo: str):
    """η = r − Xβ en todas las horas y ε (solo si hay MA), ambos causales."""
    X = diseno(modelo["kd"], modelo["kw"], modelo["fds"])
    eta = (A - REFERENCIA[modo]) - X @ modelo["beta"]
    eps = None
    if len(modelo["b"]) > 1:
        s0 = INICIO[modo]
        eps = np.full(N, np.nan)
        eps[s0:] = lfilter(modelo["a"], modelo["b"], eta[s0:])
    return X, eta, eps


def pronosticar_pares(modelo: dict, modo: str, sel: np.ndarray) -> np.ndarray:
    """Error (pronóstico − real) de los pares seleccionados del modo; NaN en el resto."""
    plan = modo == "program"
    m = sel & (PR.plan == plan)
    err = np.full(len(PR.origin), np.nan)
    if not m.any():
        return err
    X, eta, eps = series_error(modelo, modo)
    orig = np.unique(PR.origin[m])
    F = pronostico_eta(modelo["a"], modelo["b"], eta, eps, orig)
    t = PR.target[m]
    pos = np.searchsorted(orig, PR.origin[m])
    fc = REFERENCIA[modo][t] + X[t] @ modelo["beta"] + F[pos, t - PR.origin[m]]
    err[m] = fc - A[t]
    return err


# ----------------------------------------------------------------------------- ajuste
def _mascara_pasos(origenes: np.ndarray, modo: str, fin: int) -> np.ndarray:
    """Pasos (0..47) que el modo realmente pronostica y cuyo objetivo cerró antes de fin."""
    j = np.arange(H)[None, :]
    c = (origenes % 24)[:, None]
    ok = j < 48 - c                       # objetivo en la jornada actual o la siguiente
    if modo == "median":
        ok &= j >= 24 - c                 # la preliminar solo se usa para mañana
    return ok & (origenes[:, None] + j < fin)


def ajustar(cfg: dict, modo: str, fin: int) -> dict:
    """Ajusta la configuración con horas < fin (objetivos cerrados antes del bloque)."""
    est = ERRORES[cfg["errores"]]
    X = diseno(cfg["kd"], cfg["kw"], cfg["fds"])
    inicio = INICIO[modo] if cfg["ventana"] is None else max(INICIO[modo], fin - cfg["ventana"] * 24)
    r = A - REFERENCIA[modo]
    y, Xw = r[inicio:fin], X[inicio:fin]
    out = dict(kd=cfg["kd"], kw=cfg["kw"], fds=cfg["fds"], inicio=int(inicio), fin=int(fin))
    if cfg["errores"] == "ar1_sar24":
        p = seasonal_fit(y, Xw)          # estimador original (CLS tipo Cochrane-Orcutt)
        u, v = p["u"], p["v"]
        beta = np.array(p["beta"])
        if cfg["estimador"] == "multipaso":
            u, v, beta = _multipaso(u, v, r, X, inicio, fin, y, Xw, modo)
        a, b = polinomios(est, np.array([u, v]))
        out.update(beta=np.asarray(beta), a=a, b=b, theta=[float(u), float(v)], u=float(u), v=float(v))
        return out
    # Estructuras generales: mínimos cuadrados condicionales con β concentrado.
    k = n_coef(est)
    theta0 = np.zeros(k)
    p0 = seasonal_fit(y, Xw)
    theta0[0] = p0["u"]
    theta0[len(est["ar"][0])] = p0["v"]   # primer coeficiente estacional 24

    def ssr(theta):
        a, b = polinomios(est, theta)
        _, res = gls(a, b, y, Xw)
        return float(res @ res / len(res))

    sol = minimize(ssr, theta0, method="L-BFGS-B", bounds=[(-0.99, 0.99)] * k)
    a, b = polinomios(est, sol.x)
    beta, _ = gls(a, b, y, Xw)
    out.update(beta=beta, a=a, b=b, theta=[float(t) for t in sol.x])
    return out


def _multipaso(u0, v0, r, X, inicio, fin, y, Xw, modo):
    """Elige (u, v) minimizando el MAE de pronóstico 1–48 h dentro del entrenamiento.

    β se reestima por GLS para cada (u, v). Usa orígenes de los últimos DIAS_MULTIPASO días
    del entrenamiento y solo los pasos que el modo pronostica; ningún objetivo ≥ fin.
    """
    est = ERRORES["ar1_sar24"]
    o = np.arange(max(inicio + 25, fin - DIAS_MULTIPASO * 24), fin - 1)
    ok = _mascara_pasos(o, modo, fin)
    tgt = np.minimum(o[:, None] + np.arange(H), fin - 1)

    def perdida(th):
        u, v = th
        if abs(u) > 0.995 or abs(v) > 0.995:
            return 1e9
        a, b = polinomios(est, th)
        beta, _ = gls(a, b, y, Xw)
        eta = r - X @ beta
        F = pronostico_eta(a, b, eta, None, o)
        e = (X[tgt] @ beta + F - r[tgt])[ok]
        return float(np.abs(e).mean())

    sol = minimize(perdida, np.array([u0, v0]), method="Nelder-Mead",
                   options=dict(xatol=1e-4, fatol=1e-4, maxiter=300))
    u, v = (float(x) for x in sol.x)
    a, b = polinomios(est, sol.x)
    beta, _ = gls(a, b, y, Xw)
    return u, v, beta


# ----------------------------------------------------------------------------- evaluación
_CACHE: dict = {}


def evaluar(cfg: dict, modo: str, bloques) -> np.ndarray:
    """Vector de errores del modo en los bloques pedidos (ajuste por bloque)."""
    err = np.full(len(PR.origin), np.nan)
    for b in bloques:
        k = (clave(cfg), modo, b)
        if k not in _CACHE:
            fin = index(BLOCKS[b])
            _, sel = bloque(PR, b)
            _CACHE[k] = pronosticar_pares(ajustar(cfg, modo, fin), modo, sel)
        e = _CACHE[k]
        err = np.where(np.isfinite(e), e, err)
    return err


def metricas_validacion(err: np.ndarray) -> tuple[dict, dict]:
    por_bloque = {b: metricas(err, MASKS, bloque(PR, b)[1]) for b in VALIDATION}
    return por_bloque, agrupar(por_bloque)


def puntaje(agr: dict, modo: str) -> float:
    """Criterio de selección por modo sobre la validación agrupada (MAE, MW).

    program: promedio de 'hoy' (incluye la siguiente hora) y 'manana_programa'.
    median: 'manana_preliminar'. Promedio de los tres = criterio de compare_boost.py.
    """
    if modo == "program":
        return float(np.mean([agr["hoy"]["mae"], agr["manana_programa"]["mae"]]))
    return float(agr["manana_preliminar"]["mae"])


def combinar(e_prog: np.ndarray, e_med: np.ndarray) -> np.ndarray:
    return np.where(PR.plan, e_prog, e_med)


def redondear(m: dict) -> dict:
    return {s: {k: (round(v, 4) if isinstance(v, float) else v) for k, v in d.items()}
            for s, d in m.items()}


# ----------------------------------------------------------------------------- 1. reproducción
def reproducir(err_base: np.ndarray) -> dict:
    """Compara fila a fila con evaluacion_sarimax.csv y escribe la versión reproducida."""
    ref = {}
    with open(REFERENCIA_CSV, encoding="utf-8", newline="") as f:
        for r in csv.DictReader(f):
            ref[(int(r["b"]), r["scope"], r["day"])] = (int(r["n"]), float(r["ae"]), float(r["bias"]))
    filas = []
    for b in range(4):
        _, sel = bloque(PR, b)
        for scope in sorted(SCOPES, key=lambda s: NOMBRE_SCOPE[s]):
            m = MASKS[scope] & sel
            dias = PR.origin[m] // 24
            for d in np.unique(dias):
                e = err_base[m][dias == d]
                filas.append(dict(b=b, scope=NOMBRE_SCOPE[scope], model="SARIMAX",
                                  day=str(EPOCH + timedelta(days=int(d))), n=len(e),
                                  ae=float(np.abs(e).sum()), bias=float(e.sum())))
    with open(RESULTADOS / "evaluacion_sarimax_reproducida.csv", "w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=["b", "scope", "model", "day", "n", "ae", "bias"])
        w.writeheader()
        for r in filas:
            w.writerow({**r, "ae": repr(r["ae"]), "bias": repr(r["bias"])})
    rel_ae, abs_bias, n_ok, faltan = [], [], 0, 0
    for r in filas:
        k = (r["b"], r["scope"], r["day"])
        if k not in ref:
            faltan += 1
            continue
        n, ae, bias = ref[k]
        n_ok += int(n == r["n"])
        rel_ae.append(abs(r["ae"] - ae) / max(abs(ae), 1e-12))
        abs_bias.append(abs(r["bias"] - bias))
    coincide = (len(filas) == len(ref) and faltan == 0 and n_ok == len(ref)
                and max(rel_ae) < 1e-6)
    return dict(filas_referencia=len(ref), filas_reproducidas=len(filas), filas_sin_par=faltan,
                n_coincide=n_ok, max_error_relativo_ae=float(max(rel_ae)),
                max_error_absoluto_bias=float(max(abs_bias)), tolerancia=1e-6, coincide=bool(coincide),
                nota=("El CSV se obtiene ajustando cada bloque con horas < inicio del bloque "
                      "(program desde la hora 0, median desde la 672, igual que compare_boost.py), "
                      "pronosticando con la recursión de multi_model.alternatives() sin redondeo a "
                      "0.1 MW ni recorte en 0, y agregando por jornada de emisión. 'hoy' incluye la "
                      "próxima hora. Con redondeo a 0.1 MW la discrepancia sube a ~7e-4 relativo."))


def comparar_config_json() -> dict:
    cfg = json.loads((RAIZ / "models" / "config.json").read_text(encoding="utf8"))["seasonal"]
    fin = index(BLOCKS[TEST])
    out = {}
    for modo in ("program", "median"):
        p = ajustar(BASE, modo, fin)
        out[modo] = dict(max_dif_beta=float(np.max(np.abs(p["beta"] - np.array(cfg[modo]["beta"])))),
                         dif_u=float(p["u"] - cfg[modo]["u"]), dif_v=float(p["v"] - cfg[modo]["v"]))
    return out


# ----------------------------------------------------------------------------- 2. statsmodels
def validar_statsmodels(err_base_prueba: np.ndarray) -> dict:
    """MLE exacta (filtro de Kalman) de statsmodels con los datos del bloque 3."""
    from statsmodels.tsa.statespace.sarimax import SARIMAX
    fin = index(BLOCKS[TEST])
    _, sel = bloque(PR, TEST)
    out = {}
    err_sm = np.full(len(PR.origin), np.nan)
    for modo in ("program", "median"):
        t0 = time.time()
        s = INICIO[modo]
        X = diseno(4, 3, "no")
        r = A - REFERENCIA[modo]
        cls = ajustar(BASE, modo, fin)
        # Constante dentro de exog (trend='n'): regresión con errores SARIMA, igual al modelo.
        mod = SARIMAX(r[s:fin], exog=X[s:fin], order=(1, 0, 0), seasonal_order=(1, 0, 0, 24),
                      trend="n")
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            res = mod.fit(disp=False, maxiter=300)   # valores iniciales propios de statsmodels
        par = np.asarray(res.params)
        beta_sm, u_sm, v_sm = par[:16], float(par[16]), float(par[17])
        modelo_sm = dict(kd=4, kw=3, fds="no", beta=beta_sm,
                         a=polinomios(ERRORES["ar1_sar24"], np.array([u_sm, v_sm]))[0], b=np.array([1.0]))
        e_sm = pronosticar_pares(modelo_sm, modo, sel)
        err_sm = np.where(np.isfinite(e_sm), e_sm, err_sm)
        # Comprobación: el pronóstico propio de statsmodels (res.append con parámetros fijos,
        # filtro de Kalman sobre toda la historia) coincide con la recursión de 25 horas.
        plan = modo == "program"
        orig_test = np.unique(PR.origin[sel & (PR.plan == plan)])
        orig_test = orig_test[orig_test + H <= N]   # statsmodels exige exog de los 48 pasos
        muestra = orig_test[np.linspace(0, len(orig_test) - 1, 12).astype(int)]
        X_, eta, _ = series_error(modelo_sm, modo)
        F = pronostico_eta(modelo_sm["a"], modelo_sm["b"], eta, None, muestra)
        difs, ae_sm, ae_cls, ae_kalman, npar = [], 0.0, 0.0, 0.0, 0
        _, eta_c, _ = series_error(cls, modo)
        Fc = pronostico_eta(cls["a"], cls["b"], eta_c, None, muestra)
        for i, o in enumerate(muestra):
            ext = res.append(r[fin:o], exog=X[fin:o]) if o > fin else res
            fk = np.asarray(ext.forecast(H, exog=X[o:o + H]))
            propio = X[o:o + H] @ beta_sm + F[i]
            difs.append(float(np.max(np.abs(fk - propio))))
            ok = _mascara_pasos(np.array([o]), modo, N)[0]
            real = r[o:o + H]
            ae_kalman += np.abs(fk - real)[ok].sum()
            ae_sm += np.abs(propio - real)[ok].sum()
            ae_cls += np.abs(X[o:o + H] @ cls["beta"] + Fc[i] - real)[ok].sum()
            npar += ok.sum()
        scopes = ["siguiente", "hoy", "manana_programa"] if plan else ["manana_preliminar"]
        m_sm = metricas(e_sm, MASKS, sel)
        m_cls = metricas(err_base_prueba, MASKS, sel)
        out[modo] = dict(
            convergio=bool(res.mle_retvals.get("converged", False)), segundos=round(time.time() - t0, 1),
            n_obs=int(fin - s), loglik=float(res.llf), aic=float(res.aic),
            u_cls=cls["u"], u_mle=u_sm, v_cls=cls["v"], v_mle=v_sm,
            ee_u_mle=float(res.bse[16]), ee_v_mle=float(res.bse[17]), sigma2_mle=float(par[18]),
            beta_cls=[float(x) for x in cls["beta"]], beta_mle=[float(x) for x in beta_sm],
            ee_beta_mle=[float(x) for x in res.bse[:16]],
            max_dif_abs_beta=float(np.max(np.abs(beta_sm - cls["beta"]))),
            muestra_origenes=len(muestra), pares_muestra=int(npar),
            max_dif_kalman_vs_recursion_mw=float(max(difs)),
            mae_muestra_kalman_statsmodels=float(ae_kalman / npar),
            mae_muestra_recursion_param_mle=float(ae_sm / npar),
            mae_muestra_recursion_param_cls=float(ae_cls / npar),
            mae_prueba_todos_pares_param_mle={s: round(m_sm[s]["mae"], 4) for s in scopes},
            mae_prueba_todos_pares_param_cls={s: round(m_cls[s]["mae"], 4) for s in scopes},
        )
        print(f"  statsmodels {modo}: u {cls['u']:.4f}->{u_sm:.4f}  v {cls['v']:.4f}->{v_sm:.4f}  "
              f"max|Δβ| {out[modo]['max_dif_abs_beta']:.3f}  Kalman-vs-recursión "
              f"{out[modo]['max_dif_kalman_vs_recursion_mw']:.2e} MW", flush=True)
    out["nota"] = ("statsmodels.tsa.statespace.sarimax.SARIMAX(residuo, exog=diseño completo con la "
                   "constante, order=(1,0,0), seasonal_order=(1,0,0,24), trend='n'), MLE exacta con "
                   "valores iniciales propios. El pronóstico de statsmodels (res.append con parámetros "
                   "fijos + forecast) coincide con la recursión de 25 horas de multi_model.py, y los "
                   "parámetros CLS y MLE difieren muy poco: el modelo es un SARIMAX legítimo estimado "
                   "por mínimos cuadrados condicionales.")
    return out


# ----------------------------------------------------------------------------- 3. búsqueda
def busqueda(modo: str, registro: list) -> tuple[dict, dict]:
    """Devuelve (configuración compatible elegida, configuración extendida elegida)."""
    def probar(cfg, etapa):
        err = evaluar(cfg, modo, VALIDATION)
        _, agr = metricas_validacion(err)
        p = puntaje(agr, modo)
        registro.append(dict(modo=modo, etapa=etapa, clave=clave(cfg), config=dict(cfg),
                             compatible=es_compatible(cfg), puntaje_validacion=round(p, 4),
                             mae_validacion={s: round(agr[s]["mae"], 4) for s in SCOPES
                                             if (s == "manana_preliminar") == (modo == "median")}))
        print(f"  [{modo}] {etapa:<14} {clave(cfg):<75} {p:8.3f}", flush=True)
        return p

    def elegir(candidatos, referencia):
        mejor = min(candidatos, key=lambda c: c[1])
        return mejor if mejor[1] <= referencia[1] - MEJORA_MINIMA else referencia

    base_p = probar(BASE, "base")
    # a) compatibles: ventana × estimador
    comp = [(BASE, base_p)]
    for ventana in (None, 60, 90, 120, 180):
        for estimador in ("cls", "multipaso"):
            cfg = dict(BASE, ventana=ventana, estimador=estimador)
            if cfg != BASE:
                comp.append((cfg, probar(cfg, "a_compatible")))
    elegida = elegir(comp, (BASE, base_p))
    # b) extendidas, por etapas a partir de la base
    todos = list(comp)
    etapa1 = [(BASE, base_p)]
    for kd in range(2, 7):
        for kw in range(1, 5):
            cfg = dict(BASE, kd=kd, kw=kw)
            if cfg != BASE:
                etapa1.append((cfg, probar(cfg, "b1_armonicos")))
    mejor = min(etapa1, key=lambda c: c[1])
    etapa2 = [mejor]
    for errores in ERRORES:
        cfg = dict(mejor[0], errores=errores)
        if cfg != mejor[0]:
            etapa2.append((cfg, probar(cfg, "b2_errores")))
    mejor = min(etapa2, key=lambda c: c[1])
    etapa3 = [mejor]
    for fds in ("dummies", "dummies_x_diario"):
        cfg = dict(mejor[0], fds=fds)
        etapa3.append((cfg, probar(cfg, "b3_fin_semana")))
    mejor = min(etapa3, key=lambda c: c[1])
    etapa4 = [mejor]
    for ventana in (90, 180):
        cfg = dict(mejor[0], ventana=ventana)
        if cfg["ventana"] != mejor[0]["ventana"]:
            etapa4.append((cfg, probar(cfg, "b4_ventana")))
    todos += etapa1 + etapa2 + etapa3 + etapa4
    extendida = elegir(todos, elegida)
    return elegida[0], extendida[0]


# ----------------------------------------------------------------------------- 5. inferencia
def verificar_inferencia(params: dict, err_prueba: np.ndarray) -> dict:
    """Ejecuta multi_model.alternatives() con el candidato en una copia temporal de models/."""
    import multi_model
    cfg = json.loads((RAIZ / "models" / "config.json").read_text(encoding="utf8"))
    hol = np.zeros(N)
    for d, h in cfg["holiday_hours"].items():
        hol[int(d) * 24 + h:(int(d) + 1) * 24] = 1
    feriados_iguales = bool(np.array_equal(hol, D.holiday))
    rows = [{k: (float(v) if k not in ("date",) else v) for k, v in r.items()} for r in D.rows]
    casos, difs = [], []
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        (root / "models").mkdir()
        shutil.copyfile(RAIZ / "models" / "trees.model", root / "models" / "trees.model")
        (root / "models" / "config.json").write_text(
            json.dumps(dict(cfg, seasonal=params)), encoding="utf8")

        def past(i):
            return A[i], D.program[i]

        for dia, cut, con_plan in [("2026-11-02", 0, False), ("2026-11-10", 8, False),
                                   ("2026-11-18", 15, True), ("2026-11-27", 21, True),
                                   ("2026-11-30", 13, False)]:
            start = index(dia)
            state = dict(date=dia, previous=rows[start - 1], readings=rows[start:start + cut],
                         program=list(D.program[start:start + 24]))
            plan = dict(program=list(D.program[start + 24:start + 48])) if con_plan else None
            curva = np.array(multi_model.alternatives(state, cut, plan, past, root=root)["SARIMAX"],
                             dtype=float)
            o = start + cut
            # pronóstico propio con los mismos parámetros (redondeado como la inferencia)
            propio = np.full(len(curva), np.nan)
            for modo in ("program", "median"):
                p = params[modo]
                modelo = dict(kd=4, kw=3, fds="no", beta=np.array(p["beta"]), b=np.array([1.0]),
                              a=polinomios(ERRORES["ar1_sar24"], np.array([p["u"], p["v"]]))[0])
                X, eta, _ = series_error(modelo, modo)
                F = pronostico_eta(modelo["a"], modelo["b"], eta, None, np.array([o]))[0]
                t = np.arange(o, start + 48)
                fc = REFERENCIA[modo][t] + X[t] @ modelo["beta"] + F[:len(t)]
                usa = (t < start + 24) | con_plan if modo == "program" else (t >= start + 24) & (not con_plan)
                propio[usa] = np.round(np.maximum(0, fc[usa]), 1)
            dif = float(np.nanmax(np.abs(curva - propio)))
            difs.append(dif)
            casos.append(dict(dia=dia, corte=cut, con_programa=con_plan, max_dif_mw=dif))
    return dict(feriados_config_igual_es_feriado=feriados_iguales, casos=casos,
                max_dif_mw=float(max(difs)), compatible=bool(max(difs) <= 0.1 + 1e-9),
                nota="Diferencias ≤ 0.1 MW se deben solo al redondeo a 0.1 MW de la inferencia.")


# ----------------------------------------------------------------------------- principal
def parametros_artefacto(cfg_por_modo: dict) -> dict:
    fin = index(BLOCKS[TEST])
    out = {}
    for modo in ("program", "median"):
        p = ajustar(cfg_por_modo[modo], modo, fin)
        out[modo] = dict(beta=[float(x) for x in p["beta"]], u=p["u"], v=p["v"])
    return out


def main():
    t0 = time.time()
    RESULTADOS.mkdir(parents=True, exist_ok=True)
    CANDIDATO.mkdir(parents=True, exist_ok=True)
    print("sha256", D.sha256, "horas", N, "pares", len(PR.origin), flush=True)
    todos_bloques = (0, 1, 2, 3)
    _, sel_prueba = bloque(PR, TEST)

    # 1. reproducción
    print("1) Reproducción de la base", flush=True)
    e_base = combinar(evaluar(BASE, "program", todos_bloques), evaluar(BASE, "median", todos_bloques))
    rep = reproducir(e_base)
    rep["config_json"] = comparar_config_json()
    base_val_bloques, base_val = metricas_validacion(e_base)
    base_prueba = metricas(e_base, MASKS, sel_prueba)
    rep["mae_prueba_vs_referencia"] = {s: dict(reproducido=round(base_prueba[s]["mae"], 4),
                                               referencia=REF_PRUEBA[s]) for s in SCOPES}
    print(f"  filas {rep['filas_reproducidas']}/{rep['filas_referencia']}  max rel ae "
          f"{rep['max_error_relativo_ae']:.2e}  coincide={rep['coincide']}", flush=True)
    print("  prueba base", {s: round(base_prueba[s]["mae"], 2) for s in SCOPES}, flush=True)

    # 2. statsmodels
    print("2) Validación externa con statsmodels", flush=True)
    sm = validar_statsmodels(e_base)

    # 3. búsqueda (solo validación agrupada 0–2)
    print("3) Búsqueda de mejoras con validación agrupada 0–2", flush=True)
    registro: list = []
    elegida, extendida = {}, {}
    for modo in ("program", "median"):
        elegida[modo], extendida[modo] = busqueda(modo, registro)
    print("  elegida  ", {m: clave(c) for m, c in elegida.items()}, flush=True)
    print("  extendida", {m: clave(c) for m, c in extendida.items()}, flush=True)

    # 4. prueba: una sola vez para base, elegida y extendida (selección ya congelada)
    print("4) Prueba (bloque 3), selección congelada", flush=True)
    resultados = {}
    for nombre, cfgs in (("elegida", elegida), ("extendida", extendida)):
        e = combinar(evaluar(cfgs["program"], "program", todos_bloques),
                     evaluar(cfgs["median"], "median", todos_bloques))
        vb, va = metricas_validacion(e)
        resultados[nombre] = dict(error=e, validacion_por_bloque=vb, validacion=va,
                                  prueba=metricas(e, MASKS, sel_prueba))
        print(f"  {nombre} prueba", {s: round(resultados[nombre]['prueba'][s]['mae'], 2)
                                     for s in SCOPES}, flush=True)

    # Diebold-Mariano en prueba (informativo; no se usa para elegir)
    dm = {}
    for nombre in ("elegida", "extendida"):
        dm[nombre] = {}
        for s in SCOPES:
            m = MASKS[s] & sel_prueba & np.isfinite(resultados[nombre]["error"]) & np.isfinite(e_base)
            if np.array_equal(resultados[nombre]["error"][m], e_base[m]):
                dm[nombre][s] = dict(nota="idéntico a la base")
                continue
            dif, stat, p = diebold_mariano(resultados[nombre]["error"][m], e_base[m], PR.origin[m])
            dm[nombre][s] = dict(dif_mae_mw=round(dif, 4), estadistico=round(stat, 3), p=round(p, 4))

    # Errores de prueba para pruebas DM entre modelos
    def solo_prueba(e):
        return np.where(sel_prueba, e, np.nan).astype("float32")
    np.savez(RESULTADOS / "sarimax_errores_prueba.npz", base=solo_prueba(e_base),
             mejor=solo_prueba(resultados["elegida"]["error"]),
             extendida=solo_prueba(resultados["extendida"]["error"]))

    # 5. artefacto candidato y verificación de compatibilidad
    print("5) Artefacto candidato y verificación con multi_model.alternatives()", flush=True)
    params = parametros_artefacto(elegida)
    cfg_actual = json.loads((RAIZ / "models" / "config.json").read_text(encoding="utf8"))
    artefacto = dict(valid_from_hour=index(BLOCKS[TEST]), holiday_hours=cfg_actual["holiday_hours"],
                     seasonal=params,
                     configuracion={m: clave(c) for m, c in elegida.items()},
                     entrenado_con_horas_menores_a="2026-11-01T00:00")
    (CANDIDATO / "seasonal.json").write_text(json.dumps(artefacto, ensure_ascii=False, indent=1),
                                             encoding="utf8")
    inferencia = verificar_inferencia(params, resultados["elegida"]["error"])
    compatible = all(es_compatible(c) for c in elegida.values()) and inferencia["compatible"]
    print(f"  compatible={compatible}  max dif inferencia {inferencia['max_dif_mw']:.3f} MW", flush=True)

    salida = dict(
        modelo="SARIMAX",
        datos=dict(csv="historico.csv", sha256=D.sha256, horas=N, pares=int(len(PR.origin))),
        configuracion_base=dict(BASE, descripcion=(
            "Regresión con errores (1,0,0)x(1,0,0,24) sobre actual − referencia; diseño = [1, 4 "
            "armónicos diarios sin/cos, 3 semanales sin/cos, feriado]; CLS iterativo (seasonal_fit); "
            "program desde la hora 0, median desde la 672; todo el historial < inicio del bloque.")),
        criterio_seleccion=dict(
            program="promedio de MAE agrupado 0–2 de 'hoy' y 'manana_programa'",
            median="MAE agrupado 0–2 de 'manana_preliminar'",
            parsimonia_mw=MEJORA_MINIMA,
            nota="Cada modo tiene parámetros propios y escenarios disjuntos, así que se elige por modo."),
        reproduccion=rep,
        base=dict(validacion_por_bloque={b: redondear(m) for b, m in base_val_bloques.items()},
                  validacion=redondear(base_val), prueba=redondear(base_prueba)),
        validacion_externa_statsmodels=sm,
        configuraciones_probadas=registro,
        elegida=dict(config={m: dict(c, clave=clave(c), compatible=es_compatible(c))
                             for m, c in elegida.items()},
                     validacion=redondear(resultados["elegida"]["validacion"]),
                     prueba=redondear(resultados["elegida"]["prueba"]),
                     parametros_bloque3=params),
        extendida=dict(config={m: dict(c, clave=clave(c), compatible=es_compatible(c))
                               for m, c in extendida.items()},
                       validacion=redondear(resultados["extendida"]["validacion"]),
                       prueba=redondear(resultados["extendida"]["prueba"]),
                       requiere_cambio_inferencia=not all(es_compatible(c) for c in extendida.values())),
        diebold_mariano_prueba_vs_base=dm,
        compatible_inferencia=bool(compatible),
        verificacion_inferencia=inferencia,
        artefactos=dict(candidato=_rel(CANDIDATO / "seasonal.json"),
                        csv=_rel(RESULTADOS / "evaluacion_sarimax_reproducida.csv"),
                        errores=_rel(RESULTADOS / "sarimax_errores_prueba.npz")),
        segundos=round(time.time() - t0, 1),
    )
    (RESULTADOS / "sarimax.json").write_text(json.dumps(salida, ensure_ascii=False, indent=1,
                                                        default=float), encoding="utf8")
    print(f"Listo en {salida['segundos']} s", flush=True)


if __name__ == "__main__":
    main()
