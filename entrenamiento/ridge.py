"""Ridge operativo (curva corregida sobre el programa del AMM): reproducción y mejora.

Qué hace este script (todo bajo ``entrenamiento/protocolo.py``):

1. REPRODUCE la implementación desplegada (``build_historical.compare`` + ``train.train``):
   objetivo ``actual[t]/program[t] − 1``, 9 variables al corte, una ridge por horizonte
   (lead 1..48) y por escenario (hoy / mañana), alpha = 2 sin penalizar el intercepto,
   predicción ``max(0, p[t]·(1 + x·coef))`` redondeada a 0.1 MW.
2. BUSCA MEJORAS compatibles con la inferencia actual (coeficientes lineales sobre las mismas
   9 variables, por lead y por escenario), seleccionando SOLO con la validación agrupada
   de los bloques 0–2:
     E1  alpha global en rejilla logarítmica;
     E2  subconjunto de variables (256 subconjuntos × rejilla de alpha);
     E3  ponderación de muestras (recencia con vida media, pérdida en MW², Huber por IRLS);
     E4  re-búsqueda del subconjunto con la ponderación elegida;
     E5  alpha global vs por grupo de horizontes vs por lead, con verificación anidada
         (se elige en bloques 0–1 y se juzga en el bloque 2) para no sobreajustar la rejilla.
3. EXPERIMENTO EXTENDIDO (no desplegable sin tocar engine.py): variables adicionales
   disponibles al corte (rezagos del desvío, media de 3 horas, misma hora del último día
   cerrado, fin de semana/feriado, mediana de 4 semanas relativa al programa).
4. Calcula la PRUEBA (bloque 3) una sola vez para la base reproducida, la elegida y el extendido.
5. Exporta pesos candidatos compatibles (``weights.json`` / ``next_weights.json``) ajustados con
   objetivos < 2026-11-01 y verifica que ``engine.predict`` y ``horizon.issue_next`` reproducen
   exactamente las predicciones de prueba.

Ejecución:  .venv/Scripts/python.exe entrenamiento/ridge.py
"""
from __future__ import annotations

import itertools
import json
import sys
import time
from pathlib import Path

import numpy as np

AQUI = Path(__file__).resolve().parent
RAIZ = AQUI.parent
sys.path.insert(0, str(AQUI))
sys.path.insert(0, str(RAIZ))

from protocolo import (BLOCKS, SCOPES, TEST, VALIDATION, agrupar, bloque, cargar,  # noqa: E402
                       diebold_mariano, index, metricas, pares)

SALIDA = AQUI / "resultados"
CANDIDATOS = AQUI / "candidatos" / "ridge"
VARIABLES = ["intercepto", "desvio_last", "temperatura", "nubosidad", "radiacion", "viento",
             "hora_sin", "hora_cos", "programa_rel"]
EXTRAS = ["desvio_last-1", "desvio_last-23", "desvio_media3", "desvio_misma_hora",
          "libre_objetivo", "libre_last", "mediana4s_rel"]
GRUPOS_INFERENCIA = {"hora": [0, 6, 7], "operativa": [0, 1, 6, 7, 8], "con_clima": list(range(9))}
ALPHAS = [0.0, 0.1, 0.3, 1.0, 2.0, 5.0, 10.0, 30.0, 100.0, 300.0, 1000.0]
VIDAS_MEDIAS = [None, 60, 120, 240]          # días; None = sin decaimiento
HUBER = [None, 1.345]                        # constante de Huber sobre la escala MAD
GRUPOS_LEAD = {"hoy": [[1], [2, 3], [4, 5, 6], list(range(7, 13)), list(range(13, 25))],
               "manana": [list(range(2, 13)), list(range(13, 25)), list(range(25, 37)),
                          list(range(37, 49))]}
FIT_BLOQUES = (0, 1, 2, 3)

# ----------------------------------------------------------------------------- datos
D = cargar()
N = D.n
A, P = D.actual, D.program
TEMP, NUBE, RAD, VIENTO = D.climate
DESVIO = A / P - 1
HORA = np.arange(N) % 24
LIBRE = np.maximum(np.array([float(r["es_fin_semana"]) for r in D.rows]), D.holiday)
PR = pares(N)
MASKS = PR.scope_masks()
BLQ = np.full(len(PR.origin), -1)
for _b in range(4):
    BLQ[bloque(PR, _b)[1]] = _b
INICIO = [index(BLOCKS[b]) for b in range(4)]



def _rel(path):
    """Ruta relativa al repositorio (sin rutas personales en los resultados)."""
    return Path(path).resolve().relative_to(Path(__file__).resolve().parent.parent).as_posix()

def _toma(v: np.ndarray, i: np.ndarray) -> np.ndarray:
    """v[i] con NaN cuando el índice es negativo (antes del inicio del histórico)."""
    out = np.full(len(i), np.nan)
    ok = i >= 0
    out[ok] = v[i[ok]]
    return out


def variables(origin: np.ndarray, target: np.ndarray, extendidas: bool) -> np.ndarray:
    """Matriz de variables al corte. Solo usa horas < origin, salvo program[target]
    (programa recibido) y la mediana de 4 semanas de target (horas target−168k < origin)."""
    last = origin - 1
    ang = 2 * np.pi * HORA[target] / 24
    cols = [np.ones(len(last)), 10 * DESVIO[last], (TEMP[last] - 23) / 8, (NUBE[last] - 50) / 40,
            RAD[last] / 800, VIENTO[last] / 6, np.sin(ang), np.cos(ang), P[target] / P[last] - 1]
    if extendidas:
        lead = target - last
        misma = target - 24 * ((lead + 23) // 24)          # misma hora del último día cerrado
        assert np.all(misma <= last)
        media3 = np.stack([_toma(DESVIO, last - k) for k in range(3)]).mean(axis=0)
        cols += [10 * _toma(DESVIO, last - 1), 10 * _toma(DESVIO, last - 23), 10 * media3,
                 10 * _toma(DESVIO, misma), LIBRE[target], LIBRE[last],
                 10 * (D.week[target] / P[target] - 1)]
    return np.column_stack(cols)


class Modelo:
    """Un escenario de la ridge: 'hoy' (objetivo en la jornada de emisión, cubre 'siguiente')
    o 'manana' (objetivo en la jornada siguiente con programa recibido)."""

    def __init__(self, nombre: str, extendidas: bool = False):
        self.nombre, self.ext = nombre, extendidas
        man = nombre == "manana"
        self.leads = list(range(2, 49)) if man else list(range(1, 25))
        self.F = 9 + (len(EXTRAS) if extendidas else 0)
        # Pares de entrenamiento: igual que build_historical.compare (origen desde la hora 1).
        self.tr = []
        for lead in self.leads:
            t = np.arange(lead, N)
            o = t - lead + 1
            keep = (t // 24 - o // 24) == int(man)
            t, o = t[keep], o[keep]
            X = variables(o, t, extendidas)
            ok = np.isfinite(X).all(1)
            self.tr.append((X[ok], DESVIO[t[ok]], t[ok]))
        # Pares de evaluación del protocolo (bloques 0..3).
        nd = PR.target // 24 != PR.origin // 24
        sel = PR.plan & (nd if man else ~nd) & (BLQ >= 0)
        self.idx = np.flatnonzero(sel)
        self.li = PR.lead[self.idx] - self.leads[0]
        self.bi = BLQ[self.idx]
        self.X = variables(PR.origin[self.idx], PR.target[self.idx], extendidas)
        assert np.isfinite(self.X).all()
        self.pt, self.at = P[PR.target[self.idx]], A[PR.target[self.idx]]
        self.val = np.isin(self.bi, VALIDATION)
        self._gram = {}

    # --------------------------------------------------------------- ajuste
    def pesos(self, t: np.ndarray, b: int, vida, mw: bool) -> np.ndarray:
        w = np.ones(len(t))
        if vida:
            w *= 0.5 ** ((INICIO[b] - t) / (24 * vida))
        if mw:
            w *= (P[t] / 1500.0) ** 2
        return w / w.mean()

    def gram(self, vida, mw):
        clave = (vida, mw)
        if clave not in self._gram:
            L, F = len(self.leads), self.F
            G, g = np.zeros((L, 4, F, F)), np.zeros((L, 4, F))
            for li, (X, y, t) in enumerate(self.tr):
                for b in FIT_BLOQUES:
                    f = t < INICIO[b]                       # regla anti-fuga (2)
                    w = self.pesos(t[f], b, vida, mw)
                    Xw = X[f] * w[:, None]
                    G[li, b], g[li, b] = Xw.T @ X[f], Xw.T @ y[f]
            self._gram[clave] = (G, g)
        return self._gram[clave]

    def coefs(self, S, alphas, vida=None, mw=False, huber=None, bloques=FIT_BLOQUES):
        """Coeficientes (L, 4, F) con ceros fuera del subconjunto S (S incluye el intercepto)."""
        S = list(S)
        assert S[0] == 0
        # alpha = 0 se resuelve con 1e-6: en leads largos de 'hoy' (p. ej. lead 24 solo ve la
        # hora 23) seno/coseno son constantes y colineales con el intercepto.
        alphas = np.maximum(np.broadcast_to(np.asarray(alphas, float), (len(self.leads),)), 1e-6)
        G, g = self.gram(vida, mw)
        pen = np.eye(len(S))
        pen[0, 0] = 0
        A_ = G[:, :, S][:, :, :, S] + alphas[:, None, None, None] * pen
        sol = np.linalg.solve(A_, g[:, :, S][..., None])[..., 0]
        C = np.zeros((len(self.leads), 4, self.F))
        C[:, :, S] = sol
        if huber:
            for li, (X, y, t) in enumerate(self.tr):
                for b in bloques:
                    f = t < INICIO[b]
                    C[li, b, S] = self._irls(X[f][:, S], y[f], self.pesos(t[f], b, vida, mw),
                                             alphas[li] * pen, sol[li, b], huber)
        return C

    @staticmethod
    def _irls(X, y, w0, pen, c, k, iters=10):
        """Ridge con pérdida de Huber por mínimos cuadrados reponderados."""
        for _ in range(iters):
            r = y - X @ c
            s = 1.4826 * np.median(np.abs(r - np.median(r))) + 1e-12
            w = w0 * np.minimum(1.0, k * s / np.maximum(np.abs(r), 1e-12))
            w /= w.mean()
            Xw = X * w[:, None]
            c = np.linalg.solve(Xw.T @ X + pen, Xw.T @ y)
        return c

    # --------------------------------------------------------------- predicción
    def prediccion(self, C):
        c = C[self.li, self.bi]
        return np.round(np.maximum(0, self.pt * (1 + np.einsum("nf,nf->n", self.X, c))), 1)

    def error(self, C):
        return self.prediccion(C) - self.at

    def puntaje(self, C) -> float:
        """MAE de validación agrupada (bloques 0–2) del escenario del modelo."""
        return float(np.abs(self.error(C)[self.val]).mean())

    def sumas_por_lead(self, C, bloques):
        e = np.abs(self.error(C))
        m = np.isin(self.bi, bloques)
        L = len(self.leads)
        return (np.bincount(self.li[m], e[m], minlength=L), np.bincount(self.li[m], minlength=L))


# ----------------------------------------------------------------------------- utilidades
def unir(modelos: dict, C: dict) -> np.ndarray:
    """Error de todos los pares del protocolo (NaN donde la ridge no aplica)."""
    e = np.full(len(PR.origin), np.nan)
    for k, m in modelos.items():
        e[m.idx] = m.error(C[k])
    return e


def evaluar(err_full: np.ndarray) -> dict:
    """Métricas por escenario: validación agrupada (0–2), por bloque y prueba (3)."""
    por = {b: metricas(err_full, MASKS, BLQ == b) for b in range(4)}
    val = agrupar({b: por[b] for b in VALIDATION})
    limpiar = lambda m: {s: m[s] for s in SCOPES if m[s]["n"]}
    return {"validacion": limpiar(val), "prueba": limpiar(por[TEST]),
            "por_bloque": {str(b): limpiar(por[b]) for b in VALIDATION}}


def redondear(obj, nd=4):
    if isinstance(obj, float):
        return round(obj, nd) if np.isfinite(obj) else None
    if isinstance(obj, dict):
        return {k: redondear(v, nd) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [redondear(v, nd) for v in obj]
    return obj


def nombre_subset(S):
    return [VARIABLES[j] if j < 9 else EXTRAS[j - 9] for j in S]


def todos_subconjuntos():
    return [[0] + list(c) for r in range(9) for c in itertools.combinations(range(1, 9), r)]


def mejor_alpha(m: Modelo, S, tabla, etapa, **kw):
    """Barre la rejilla de alpha (global) y devuelve (alpha, puntaje)."""
    res = []
    for al in ALPHAS:
        sc = m.puntaje(m.coefs(S, al, bloques=VALIDATION, **kw))
        tabla.append(dict(etapa=etapa, modelo=m.nombre, variables=nombre_subset(S), alpha=al,
                          vida_media=kw.get("vida"), mw=kw.get("mw", False),
                          huber=kw.get("huber"), mae_validacion=round(sc, 4)))
        res.append((sc, al))
    sc, al = min(res)
    return al, sc


def alphas_por_estrategia(m: Modelo, S, kw, bloques_sel):
    """Alpha por lead según tres estrategias, eligiendo con los bloques ``bloques_sel``."""
    sumas = np.array([m.sumas_por_lead(m.coefs(S, al, bloques=VALIDATION, **kw), bloques_sel)[0]
                      for al in ALPHAS])                       # (n_alpha, L)
    global_ = np.full(len(m.leads), ALPHAS[int(np.argmin(sumas.sum(1)))])
    grupos = np.zeros(len(m.leads))
    for grp in GRUPOS_LEAD[m.nombre]:
        cols = [l - m.leads[0] for l in grp]
        grupos[cols] = ALPHAS[int(np.argmin(sumas[:, cols].sum(1)))]
    por_lead = np.array([ALPHAS[i] for i in np.argmin(sumas, axis=0)])
    return {"global": global_, "grupos": grupos, "por_lead": por_lead}


# ----------------------------------------------------------------------------- flujo
def main():
    t0 = time.time()
    SALIDA.mkdir(parents=True, exist_ok=True)
    CANDIDATOS.mkdir(parents=True, exist_ok=True)
    modelos = {k: Modelo(k) for k in ("hoy", "manana")}
    tabla = []
    base_cfg = dict(variables=VARIABLES, grupo="con_clima", alpha=2.0, vida_media=None,
                    mw=False, huber=None, entrenamiento="objetivo < inicio del bloque, "
                    "origen desde la hora 1 del histórico (como build_historical.compare)")

    # ---------- E0: reproducción de la base
    C_base = {k: m.coefs(list(range(9)), 2.0) for k, m in modelos.items()}
    e_base = unir(modelos, C_base)
    met_base = evaluar(e_base)
    for k, m in modelos.items():
        tabla.append(dict(etapa="E0_base", modelo=k, variables=VARIABLES, alpha=2.0, vida_media=None,
                          mw=False, huber=None, mae_validacion=round(m.puntaje(C_base[k]), 4)))
    referencia = {"prueba": {"siguiente": 29.19, "hoy": 43.73, "manana_programa": 46.34},
                  "validacion": {"siguiente": 32.09, "hoy": 45.25, "manana_programa": 45.03}}
    repro = {per: {s: dict(referencia=v, obtenido=round(met_base[per][s]["mae"], 4),
                           coincide=abs(met_base[per][s]["mae"] - v) < 0.006)
                   for s, v in refs.items()} for per, refs in referencia.items()}
    # Contraste con los pesos desplegados (weights.json = hoy, next_weights.json = mañana).
    w_dep = np.array(json.loads((RAIZ / "weights.json").read_text()))
    nw_dep = json.loads((RAIZ / "next_weights.json").read_text())
    dif_w = float(np.abs(w_dep - C_base["hoy"][:, 3, :]).max())
    dif_nw = float(max(np.abs(np.array(nw_dep["weights"][str(l)])
                              - C_base["manana"][l - 2, 3, GRUPOS_INFERENCIA[nw_dep["group"]]]).max()
                       for l in range(2, 49)))
    repro["max_dif_coef_weights_json"] = dif_w
    repro["max_dif_coef_next_weights_json"] = dif_nw
    print(f"[{time.time()-t0:5.1f}s] base:", {p: {s: v["obtenido"] for s, v in r.items()}
                                               for p, r in repro.items() if isinstance(r, dict)},
          f"dif coef {dif_w:.2e}/{dif_nw:.2e}")

    elegido, detalle = {}, {}
    for k, m in modelos.items():
        S9 = list(range(9))
        # ---------- E1: alpha global con las 9 variables
        a1, s1 = mejor_alpha(m, S9, tabla, "E1_alpha")
        # ---------- E2: subconjunto × alpha (pérdida cuadrática sin ponderar)
        mejores = []
        for S in todos_subconjuntos():
            al, sc = mejor_alpha(m, S, tabla, "E2_subconjunto")
            mejores.append((sc, al, S))
        s2, a2, S2 = min(mejores, key=lambda x: x[0])
        print(f"[{time.time()-t0:5.1f}s] {k} E1 alpha={a1} {s1:.3f} | E2 {nombre_subset(S2)} "
              f"alpha={a2} {s2:.3f}")
        # ---------- E3: ponderación (recencia, MW², Huber)
        res3 = []
        for vida, mw, hub in itertools.product(VIDAS_MEDIAS, (False, True), HUBER):
            kw = dict(vida=vida, mw=mw, huber=hub)
            al, sc = mejor_alpha(m, S2, tabla, "E3_ponderacion", **kw)
            res3.append((sc, al, kw))
        s3, a3, kw3 = min(res3, key=lambda x: x[0])
        print(f"[{time.time()-t0:5.1f}s] {k} E3 {kw3} alpha={a3} {s3:.3f}")
        # ---------- E4: re-búsqueda del subconjunto con la ponderación elegida
        S4, s4, a4 = S2, s3, a3
        if kw3 != dict(vida=None, mw=False, huber=None):
            if kw3["huber"]:   # Huber es costoso: eliminación hacia atrás en lugar de 256 subconjuntos
                actual, mejora = list(S2), True
                cand_full = list(range(9))
                for j in cand_full[1:]:            # también prueba volver a añadir variables
                    if j not in actual:
                        prueba = sorted(actual + [j])
                        al, sc = mejor_alpha(m, prueba, tabla, "E4_subconjunto", **kw3)
                        if sc < s4 - 1e-9:
                            S4, s4, a4 = prueba, sc, al
                actual = list(S4)
                while mejora and len(actual) > 1:
                    mejora = False
                    for j in actual[1:]:
                        prueba = [x for x in actual if x != j]
                        al, sc = mejor_alpha(m, prueba, tabla, "E4_subconjunto", **kw3)
                        if sc < s4 - 1e-9:
                            S4, s4, a4, mejora = prueba, sc, al, True
                    actual = list(S4)
            else:
                for S in todos_subconjuntos():
                    al, sc = mejor_alpha(m, S, tabla, "E4_subconjunto", **kw3)
                    if sc < s4 - 1e-9:
                        S4, s4, a4 = S, sc, al
        print(f"[{time.time()-t0:5.1f}s] {k} E4 {nombre_subset(S4)} alpha={a4} {s4:.3f}")
        # ---------- E5: estrategia de alpha con verificación anidada (elige en 0–1, juzga en 2)
        anid = {}
        estr01 = alphas_por_estrategia(m, S4, kw3, (0, 1))
        for nombre, alps in estr01.items():
            e2 = m.sumas_por_lead(m.coefs(S4, alps, bloques=VALIDATION, **kw3), (2,))
            anid[nombre] = float(e2[0].sum() / e2[1].sum())
        estrategia = min(anid, key=anid.get)
        alps_fin = alphas_por_estrategia(m, S4, kw3, VALIDATION)[estrategia]
        s5 = m.puntaje(m.coefs(S4, alps_fin, bloques=VALIDATION, **kw3))
        tabla.append(dict(etapa="E5_estrategia_alpha", modelo=k, variables=nombre_subset(S4),
                          alpha=f"{estrategia}", vida_media=kw3["vida"], mw=kw3["mw"],
                          huber=kw3["huber"], mae_validacion=round(s5, 4)))
        print(f"[{time.time()-t0:5.1f}s] {k} E5 anidado {anid} -> {estrategia} {s5:.3f}")
        elegido[k] = dict(S=S4, alphas=alps_fin, kw=kw3)
        detalle[k] = dict(
            E1=dict(alpha=a1, mae_validacion=s1),
            E2=dict(variables=nombre_subset(S2), alpha=a2, mae_validacion=s2,
                    top10=[dict(variables=nombre_subset(S), alpha=al, mae_validacion=round(sc, 4))
                           for sc, al, S in sorted(mejores, key=lambda x: x[0])[:10]]),
            E3=dict(ponderacion=kw3, alpha=a3, mae_validacion=s3),
            E4=dict(variables=nombre_subset(S4), alpha=a4, mae_validacion=s4),
            E5=dict(verificacion_anidada_mae_bloque2=anid, estrategia=estrategia,
                    alphas_por_lead={str(l): float(x) for l, x in zip(m.leads, alps_fin)},
                    mae_validacion=s5))

    # ---------- Prueba (una sola vez) de la configuración elegida
    C_mej = {k: m.coefs(elegido[k]["S"], elegido[k]["alphas"], **elegido[k]["kw"])
             for k, m in modelos.items()}
    e_mej = unir(modelos, C_mej)
    met_mej = evaluar(e_mej)
    sel_test = BLQ == TEST
    dm = {}
    for s in ("siguiente", "hoy", "manana_programa"):
        msk = MASKS[s] & sel_test
        dm[s] = dict(zip(("dif_media_mw", "estadistico", "p_valor"),
                         diebold_mariano(e_mej[msk], e_base[msk], PR.origin[msk])))
    print(f"[{time.time()-t0:5.1f}s] prueba base",
          {s: round(v["mae"], 2) for s, v in met_base["prueba"].items()},
          "mejor", {s: round(v["mae"], 2) for s, v in met_mej["prueba"].items()})

    # ---------- Experimento extendido (no compatible con engine.py)
    ext = {}
    e_ext = np.full(len(PR.origin), np.nan)
    for k in ("hoy", "manana"):
        m = Modelo(k, extendidas=True)
        kw = elegido[k]["kw"]
        S = list(elegido[k]["S"])
        al, sc = mejor_alpha(m, S, tabla, "X_extendido", **kw)
        ref_sc = sc       # mismo subconjunto, filas con extras disponibles
        pasos = [dict(variables=nombre_subset(S), alpha=al, mae_validacion=round(sc, 4))]
        restantes = list(range(9, 9 + len(EXTRAS)))
        while restantes:
            cand = []
            for j in restantes:
                al_j, sc_j = mejor_alpha(m, sorted(S + [j]), tabla, "X_extendido", **kw)
                cand.append((sc_j, al_j, j))
            sc_j, al_j, j = min(cand)
            if sc_j > sc - 0.02:            # ganancia mínima de 0.02 MW para añadir variable
                break
            S, sc, al = sorted(S + [j]), sc_j, al_j
            restantes.remove(j)
            pasos.append(dict(variables=nombre_subset(S), alpha=al, mae_validacion=round(sc, 4)))
        alps = alphas_por_estrategia(m, S, kw, VALIDATION)[detalle[k]["E5"]["estrategia"]]
        C = m.coefs(S, alps, **kw)
        e_ext[m.idx] = m.error(C)
        ext[k] = dict(seleccion_hacia_adelante=pasos, variables=nombre_subset(S),
                      mae_validacion=m.puntaje(C), mae_validacion_mismo_subset_base=ref_sc)
        print(f"[{time.time()-t0:5.1f}s] extendido {k}: {nombre_subset(S)} {m.puntaje(C):.3f}")
    met_ext = evaluar(e_ext)
    dm_ext = {}
    for s in ("siguiente", "hoy", "manana_programa"):
        msk = MASKS[s] & sel_test
        dm_ext[s] = dict(zip(("dif_media_mw", "estadistico", "p_valor"),
                             diebold_mariano(e_ext[msk], e_mej[msk], PR.origin[msk])))
    print(f"[{time.time()-t0:5.1f}s] extendido prueba",
          {s: round(v["mae"], 2) for s, v in met_ext["prueba"].items()})

    # ---------- Pesos candidatos compatibles (bloque 3: objetivos < 2026-11-01)
    w_hoy = [C_mej["hoy"][l - 1, TEST, :9].tolist() for l in range(1, 25)]
    w_man = {"group": "con_clima",
             "weights": {str(l): C_mej["manana"][l - 2, TEST, :9].tolist() for l in range(2, 49)},
             "trained_through": "2026-10-31"}
    (CANDIDATOS / "weights.json").write_text(json.dumps(w_hoy))
    (CANDIDATOS / "next_weights.json").write_text(json.dumps(w_man))
    verif = verificar_inferencia(modelos, C_mej)
    print(f"[{time.time()-t0:5.1f}s] verificación inferencia:", verif)

    # ---------- Guardar resultados
    np.savez_compressed(SALIDA / "ridge_errores_prueba.npz",
             base=np.where(sel_test, e_base, np.nan).astype(np.float32),
             mejor=np.where(sel_test, e_mej, np.nan).astype(np.float32),
             extendido=np.where(sel_test, e_ext, np.nan).astype(np.float32))
    cfg_elegida = {k: dict(variables=nombre_subset(v["S"]),
                           coeficientes_cero_en=[x for x in VARIABLES if x not in nombre_subset(v["S"])],
                           estrategia_alpha=detalle[k]["E5"]["estrategia"],
                           alphas_por_lead={str(l): float(x) for l, x in
                                            zip(modelos[k].leads, v["alphas"])},
                           vida_media_dias=v["kw"]["vida"], ponderacion_mw2=v["kw"]["mw"],
                           huber=v["kw"]["huber"]) for k, v in elegido.items()}
    out = dict(
        modelo="Ridge (curva operativa con programa)",
        datos=dict(sha256=D.sha256, horas=N, pares=int(len(PR.origin))),
        configuracion_base=base_cfg,
        reproduccion=repro,
        metricas_base=met_base,
        metricas_mejor=met_mej,
        diebold_mariano_mejor_vs_base_prueba=dm,
        configuracion_elegida=cfg_elegida,
        seleccion_por_etapas=detalle,
        experimento_extendido=dict(nota="No desplegable sin cambiar engine.py/horizon.py: usa "
                                   "variables que la inferencia actual no calcula.",
                                   detalle=ext, metricas=met_ext,
                                   diebold_mariano_extendido_vs_mejor_prueba=dm_ext),
        compatible_inferencia=bool(verif["hoy_coincide"] and verif["manana_coincide"]),
        verificacion_inferencia=verif,
        artefactos=dict(weights=_rel(CANDIDATOS / "weights.json"),
                        next_weights=_rel(CANDIDATOS / "next_weights.json"),
                        errores=_rel(SALIDA / "ridge_errores_prueba.npz")),
        configuraciones_probadas=tabla,
        segundos=round(time.time() - t0, 1),
    )
    (SALIDA / "ridge.json").write_text(json.dumps(redondear(out), ensure_ascii=False, indent=1),
                                       encoding="utf-8")
    print(f"[{time.time()-t0:5.1f}s] listo: {SALIDA / 'ridge.json'}")


def verificar_inferencia(modelos, C_mej, dias=("2026-11-10", "2026-11-25")):
    """Comprueba que engine.predict / horizon.issue_next con los pesos candidatos reproducen
    las predicciones de prueba del script (escenarios hoy y mañana con programa)."""
    import engine
    import horizon
    w_hoy = json.loads((CANDIDATOS / "weights.json").read_text())
    w_man = json.loads((CANDIDATOS / "next_weights.json").read_text())
    fila = lambda i: {k: float(v) for k, v in zip(
        ("actual", "program", "temperature", "cloud", "radiation", "wind"),
        (A[i], P[i], TEMP[i], NUBE[i], RAD[i], VIENTO[i]))}
    mh, mm = modelos["hoy"], modelos["manana"]
    ph, pm = mh.prediccion(C_mej["hoy"]), mm.prediccion(C_mej["manana"])
    clave_h = {(int(PR.origin[i]), int(PR.target[i])): v for i, v in zip(mh.idx, ph)}
    clave_m = {(int(PR.origin[i]), int(PR.target[i])): v for i, v in zip(mm.idx, pm)}
    res = dict(dias=list(dias), comparaciones_hoy=0, difs_hoy=0, max_dif_hoy=0.0,
               comparaciones_manana=0, difs_manana=0, max_dif_manana=0.0)
    for dia in dias:
        d0 = index(dia)
        prog = [float(x) for x in P[d0:d0 + 24]]
        prog_man = [float(x) for x in P[d0 + 24:d0 + 48]]
        state = dict(date=dia, previous=fila(d0 - 1), readings=[fila(d0 + h) for h in range(24)],
                     next_issues=[])
        for cut in range(24):
            o = d0 + cut
            for off, v in enumerate(engine.predict(w_hoy, fila(o - 1), prog, cut)):
                ref = clave_h[(o, o + off)]
                res["comparaciones_hoy"] += 1
                res["difs_hoy"] += int(abs(v - ref) > 1e-9)
                res["max_dif_hoy"] = max(res["max_dif_hoy"], abs(v - ref))
            horizon.issue_next(state, cut, w_man, dict(version="V1", program=prog_man))
            for h, v in enumerate(state["next_issues"][-1]["corrected"]):
                ref = clave_m[(o, d0 + 24 + h)]
                res["comparaciones_manana"] += 1
                res["difs_manana"] += int(abs(v - ref) > 1e-9)
                res["max_dif_manana"] = max(res["max_dif_manana"], abs(v - ref))
    res["hoy_coincide"] = res["difs_hoy"] == 0
    res["manana_coincide"] = res["difs_manana"] == 0
    return res


if __name__ == "__main__":
    main()
