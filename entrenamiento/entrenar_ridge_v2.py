"""Ridge v2 (retador en sombra): entrenamiento, verificación y exportación de pesos.

Parte del experimento extendido de ``entrenamiento/ridge.py`` (sección 3), que eligió con la
validación (bloques 0–2) las variables adicionales por selección hacia adelante. Aquí:

1. Reconstruye exactamente esa configuración (variables, ponderación MW², vida media, Huber y
   estrategia de alpha) y comprueba que reproduce sus errores de prueba guardados.
2. Exporta dos juegos de pesos con el mismo formato:
   - ``entrenamiento/candidatos/ridge_v2/ridge_v2_prueba.json``: objetivos < 2026-11-01
     (el modelo que se evaluó en la prueba; sirve para auditar la inferencia).
   - ``models/ridge_v2.json``: objetivos hasta la última hora del histórico (modelo en sombra).
3. Verifica que ``ridge_v2.sombra`` (la inferencia del servicio) reproduce exactamente las
   predicciones de prueba del script en todas las emisiones de la prueba (01/11 a 01/12).
4. Guarda métricas, Diebold-Mariano y la verificación en ``resultados/ridge_v2.json`` y un
   caso de prueba pequeño en ``resultados/ridge_v2_caso.json`` (lo usa ``test_ridge_v2.py``).

Ejecución:  .venv/Scripts/python.exe entrenamiento/entrenar_ridge_v2.py
"""
from __future__ import annotations

import json
import time
from pathlib import Path

import numpy as np

import ridge as R                         # carga el histórico y el protocolo (sin entrenar)
from protocolo import TEST, VALIDATION, diebold_mariano, index

import ridge_v2 as S                      # inferencia del servicio (raíz; ridge.py la añade al path)

AQUI = Path(__file__).resolve().parent
CANDIDATOS = AQUI / "candidatos" / "ridge_v2"
NOMBRES = R.VARIABLES + R.EXTRAS
assert tuple(NOMBRES) == S.VARIABLES, "El orden de variables debe coincidir con ridge_v2.py"


def configuracion():
    """Configuración elegida en ridge.py (sin volver a seleccionar: ya se juzgó en validación)."""
    res = json.loads((AQUI / "resultados" / "ridge.json").read_text(encoding="utf8"))
    out = {}
    for k in ("hoy", "manana"):
        el = res["configuracion_elegida"][k]
        vars_ = res["experimento_extendido"]["detalle"][k]["variables"]
        out[k] = dict(S=[NOMBRES.index(v) for v in vars_],
                      kw=dict(vida=el["vida_media_dias"], mw=el["ponderacion_mw2"], huber=el["huber"]),
                      estrategia=el["estrategia_alpha"])
    return out


def ajustar_hasta(m: R.Modelo, S_: list, alphas: np.ndarray, kw: dict, corte: int) -> np.ndarray:
    """Coeficientes (L, F) con objetivos < corte; misma ponderación y Huber que Modelo.coefs."""
    pen = np.eye(len(S_))
    pen[0, 0] = 0
    C = np.zeros((len(m.leads), m.F))
    for li, (X, y, t) in enumerate(m.tr):
        f = t < corte
        Xs, ys, ts = X[f][:, S_], y[f], t[f]
        w = np.ones(len(ts))
        if kw["vida"]:
            w *= 0.5 ** ((corte - ts) / (24 * kw["vida"]))
        if kw["mw"]:
            w *= (R.P[ts] / 1500.0) ** 2
        w /= w.mean()
        al = max(float(alphas[li]), 1e-6)
        Xw = Xs * w[:, None]
        c = np.linalg.solve(Xw.T @ Xs + al * pen, Xw.T @ ys)
        if kw["huber"]:
            c = R.Modelo._irls(Xs, ys, w, al * pen, c, kw["huber"])
        C[li, S_] = c
    return C


def exportar(path: Path, C: dict, alphas: dict, cfg: dict, entrenado_hasta: str, extra: dict):
    path.parent.mkdir(parents=True, exist_ok=True)
    m = {"hoy": range(1, 25), "manana": range(2, 49)}
    doc = dict(
        modelo=S.NOMBRE, rol="retador en sombra", variables=list(S.VARIABLES),
        objetivo="real/programa − 1 por lead; pronóstico = max(0, programa·(1 + x·coef)), 0.1 MW",
        entrenado_hasta=entrenado_hasta, datos_sha256=R.D.sha256,
        configuracion={k: dict(variables=[NOMBRES[j] for j in v["S"]], estrategia_alpha=v["estrategia"],
                               vida_media_dias=v["kw"]["vida"], ponderacion_mw2=v["kw"]["mw"],
                               huber=v["kw"]["huber"],
                               alphas_por_lead={str(l): float(a) for l, a in zip(m[k], alphas[k])})
                       for k, v in cfg.items()},
        hoy={str(l): [float(x) for x in C["hoy"][l - 1]] for l in m["hoy"]},
        manana={str(l): [float(x) for x in C["manana"][l - 2]] for l in m["manana"]},
        **extra)
    path.write_text(json.dumps(doc, ensure_ascii=False, indent=1), encoding="utf8")
    return doc


def fila(i: int) -> dict:
    return {k: float(v) for k, v in zip(("actual", "program", "temperature", "cloud", "radiation", "wind"),
                                        (R.A[i], R.P[i], R.TEMP[i], R.NUBE[i], R.RAD[i], R.VIENTO[i]))}


def past(i: int):
    return float(R.A[i]), float(R.P[i])


def verificar(modelos: dict, C_prueba: dict, pesos: dict, dias_: dict, desde: str, hasta: str):
    """Recorre cada jornada y corte, como lo haría el servicio, y compara con el script."""
    claves = {}
    for k, m in modelos.items():
        pred = m.prediccion(np.repeat(C_prueba[k][:, None, :], 4, axis=1))   # (L, bloque, F)
        for i, v in zip(m.idx, pred):
            claves[(int(R.PR.origin[i]), int(R.PR.target[i]))] = float(v)
    res = dict(desde=desde, hasta=hasta, comparaciones=0, diferencias=0, max_dif_mw=0.0, faltantes=0)
    caso = None
    d0 = index(desde)
    while d0 < index(hasta):
        dia = str(R.D.dates[d0])
        state = dict(date=dia, previous=fila(d0 - 1), readings=[fila(d0 + h) for h in range(24)],
                     program=[float(x) for x in R.P[d0:d0 + 24]])
        plan = dict(version="V1", program=[float(x) for x in R.P[d0 + 24:d0 + 48]])
        for cut in range(24):
            o = d0 + cut
            curva = S.sombra(dict(state, readings=state["readings"][:cut]), cut, plan, past, pesos, dias_)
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
    t0 = time.time()
    cfg = configuracion()
    modelos, C_bloques, C_prueba, alphas = {}, {}, {}, {}
    for k, v in cfg.items():
        m = R.Modelo(k, extendidas=True)
        al = R.alphas_por_estrategia(m, v["S"], v["kw"], VALIDATION)[v["estrategia"]]
        C_bloques[k] = m.coefs(v["S"], al, **v["kw"])
        C_prueba[k] = ajustar_hasta(m, v["S"], al, v["kw"], R.INICIO[TEST])
        assert np.allclose(C_prueba[k], C_bloques[k][:, TEST], rtol=1e-6, atol=1e-7)  # misma solución; solo cambia el orden de suma
        modelos[k], alphas[k] = m, al
        print(f"[{time.time()-t0:5.1f}s] {k}: {[NOMBRES[j] for j in v['S']]}")

    # 1. Reproducción de los errores de prueba del experimento extendido
    e = R.unir(modelos, C_bloques)
    sel = R.BLQ == TEST
    guardado = np.load(AQUI / "resultados" / "ridge_errores_prueba.npz")
    ref = guardado["extendido"].astype(float)
    ok = np.isfinite(ref)
    repro = dict(pares=int(ok.sum()), max_dif_mw=float(np.nanmax(np.abs(e[ok] - ref[ok]))))
    assert repro["max_dif_mw"] < 1e-3, repro
    met = R.evaluar(e)
    base = guardado["base"].astype(float)
    dm = {}
    for s in ("siguiente", "hoy", "manana_programa"):
        msk = R.MASKS[s] & sel
        dm[s] = dict(zip(("dif_media_mw", "estadistico", "p_valor"),
                         diebold_mariano(e[msk], base[msk], R.PR.origin[msk])))
    print(f"[{time.time()-t0:5.1f}s] prueba", {s: round(v["mae"], 2) for s, v in met["prueba"].items()},
          "DM vs producción", {s: round(v["p_valor"], 4) for s, v in dm.items()})

    # 2. Pesos: prueba (auditable) y sombra (todo el histórico)
    dias_ = S.feriados()
    libre_csv = R.LIBRE
    libre_srv = np.array([S.libre(i, dias_) for i in range(R.N)])
    assert np.array_equal(libre_csv, libre_srv), "feriados.json no reproduce el histórico"
    comun = dict(metricas_prueba=R.redondear(met["prueba"]),
                 diebold_mariano_vs_produccion=R.redondear(dm))
    p_prueba = exportar(CANDIDATOS / "ridge_v2_prueba.json", C_prueba, alphas, cfg, "2026-10-31", comun)
    C_sombra = {k: ajustar_hasta(m, cfg[k]["S"], alphas[k], cfg[k]["kw"], R.N) for k, m in modelos.items()}
    ultimo = str(R.D.dates[-1])
    exportar(R.RAIZ / "models" / "ridge_v2.json", C_sombra, alphas, cfg, ultimo, comun)

    # 3. La inferencia del servicio reproduce la prueba
    verif, caso = verificar(modelos, C_prueba, p_prueba, dias_, "2026-11-01", "2026-12-02")
    print(f"[{time.time()-t0:5.1f}s] verificación inferencia:", verif)
    assert verif["coincide"], verif

    out = dict(modelo=S.NOMBRE, datos=dict(sha256=R.D.sha256, horas=R.N),
               configuracion={k: dict(variables=[NOMBRES[j] for j in v["S"]], **v["kw"],
                                      estrategia_alpha=v["estrategia"]) for k, v in cfg.items()},
               reproduccion_experimento=repro, metricas=R.redondear(met),
               diebold_mariano_vs_produccion_prueba=R.redondear(dm),
               verificacion_inferencia=verif,
               artefactos=dict(prueba=R._rel(CANDIDATOS / "ridge_v2_prueba.json"),
                               sombra=R._rel(R.RAIZ / "models" / "ridge_v2.json"),
                               feriados=R._rel(R.RAIZ / "models" / "feriados.json")),
               segundos=round(time.time() - t0, 1))
    (AQUI / "resultados" / "ridge_v2.json").write_text(json.dumps(out, ensure_ascii=False, indent=1),
                                                     encoding="utf8")
    (AQUI / "resultados" / "ridge_v2_caso.json").write_text(json.dumps(caso), encoding="utf8")
    print(f"[{time.time()-t0:5.1f}s] listo")


if __name__ == "__main__":
    main()
