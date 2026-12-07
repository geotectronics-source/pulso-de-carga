"""Reproduce el entrenamiento y la evaluación de F2 desde un clon y coteja los MAE de prueba.

Qué hace
  Ejecuta los scripts de entrenamiento de ``entrenamiento/`` sobre ``historico.csv`` (histórico real
  del AMM, versionado) y compara los MAE de prueba obtenidos con:
    1. los resúmenes versionados ``entrenamiento/resultados/comparacion_prueba.json`` (4 decimales);
    2. las cifras de ``docs/F2_modelos.md`` §4–§6 (2 decimales), entre ellas las de los requisitos
       (``protocolo.REFERENCIAS_MAE``: Ridge 29.19, SARIMAX 45.90, LightGBM 41.79, AMM 48.89 MW);
    3. los artefactos desplegados: coeficientes de ``weights.json``/``next_weights.json``,
       ``models/config.json`` (SARIMAX) y ``models/trees.model`` (LightGBM, byte a byte).

  Todo se escribe en una carpeta temporal: NUNCA toca ``entrenamiento/resultados/``,
  ``entrenamiento/candidatos/`` ni ``models/``. Cada paso corre en un subproceso con la red bloqueada
  (``socket.connect`` lanza error) y con límite de tiempo.

Variantes
  (por defecto) completa: ``ridge.py``, ``sarimax.py`` y ``lightgbm_busqueda.py`` completos (base,
      búsqueda con validación, prueba, experimento extendido y candidatos) y luego
      ``comparar_y_registrar.py`` sin MLflow. Unos 10 min en un portátil (149 s + 129 s + 323 s en F2).
      Además coteja los candidatos con ``entrenamiento/candidatos/`` y el Diebold-Mariano con el
      versionado.
  --rapido: solo la configuración base de cada modelo (la que está en producción) y el AMM.
      Omite las búsquedas de hiperparámetros, la validación externa con statsmodels, los
      experimentos extendidos (Ridge v2 incluido), los candidatos y la variante «mejor».

Uso
  .venv/Scripts/python.exe entrenamiento/reproducir.py [--rapido] [--limite-min 15]
        [--salida RUTA] [--conservar CARPETA]
  Código de salida 0 si todo coincide dentro de la tolerancia, 1 si algo no coincide y 2 si un paso
  falla o excede el límite (con la sugerencia de usar --rapido).

Evidencia: ``entrenamiento/auditoria/evidencia_reproduccion_entrenamiento.json`` (modo «real (histórico
AMM, sin red)»). Guarda una entrada por variante en «corridas»: correr una variante no borra la otra.
"""
from __future__ import annotations

import argparse
import hashlib
import importlib
import json
import shutil
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

AQUI = Path(__file__).resolve().parent
RAIZ = AQUI.parent
EVIDENCIA = AQUI / "auditoria" / "evidencia_reproduccion_entrenamiento.json"
VERSIONADO = AQUI / "resultados" / "comparacion_prueba.json"
GT = timezone(timedelta(hours=-6))
MODO = "real (histórico AMM, sin red)"
TOL_JSON = 0.001   # MW: los JSON versionados guardan 4 decimales (y errores en float32)
TOL_DOC = 0.006    # MW: las cifras de la documentación van a 2 decimales (mismo criterio que los scripts)
TOL_DM = 0.001     # diferencia de MAE (MW) y valor p del Diebold-Mariano frente al versionado
TOL_COEF = 1e-9    # coeficientes y parámetros frente a los artefactos desplegados

# Cifras de prueba de docs/F2_modelos.md (§4 reproducción, §5 elegidas, §6 comparación), en MW.
REFERENCIAS_DOC = {
    ("AMM / mediana", "base"): {"siguiente": 48.89, "hoy": 50.14, "manana_programa": 46.91,
                                "manana_preliminar": 50.25},
    ("Ridge", "base"): {"siguiente": 29.19, "hoy": 43.73, "manana_programa": 46.34},
    ("SARIMAX", "base"): {"siguiente": 29.34, "hoy": 45.67, "manana_programa": 47.82,
                          "manana_preliminar": 45.90},
    ("LightGBM", "base"): {"siguiente": 37.56, "hoy": 43.03, "manana_programa": 41.79,
                           "manana_preliminar": 46.48},
    ("Ridge", "mejor"): {"hoy": 44.19, "manana_programa": 46.63},
    ("SARIMAX", "mejor"): {"hoy": 44.38, "manana_programa": 47.25, "manana_preliminar": 45.90},
    ("LightGBM", "mejor"): {"siguiente": 36.51, "manana_programa": 41.65, "manana_preliminar": 46.17},
    ("Ridge v2", "base"): {"siguiente": 28.78, "hoy": 41.63, "manana_programa": 46.00},
}
# Nombre del modelo en protocolo.REFERENCIAS_MAE → fila de la tabla de comparación.
FILA_REQUISITO = {"AMM": "AMM / mediana", "Ridge": "Ridge", "SARIMAX": "SARIMAX", "LightGBM": "LightGBM"}

# Paso → (módulo, {variable global del módulo: subcarpeta temporal}, informe que escribe)
COMPLETOS = {
    "ridge": ("ridge", {"SALIDA": "resultados", "CANDIDATOS": "candidatos/ridge"}, "ridge.json"),
    "sarimax": ("sarimax", {"RESULTADOS": "resultados", "CANDIDATO": "candidatos/sarimax"}, "sarimax.json"),
    "lightgbm": ("lightgbm_busqueda", {"RESULTADOS": "resultados", "CANDIDATO": "candidatos/lightgbm"},
                 "lightgbm.json"),
}
CANDIDATOS = ["ridge/weights.json", "ridge/next_weights.json", "sarimax/seasonal.json",
              "lightgbm/trees.model", "lightgbm/params.json"]
OMITIDO_RAPIDO = [
    "búsqueda de hiperparámetros con validación (Ridge 6,725 configuraciones; SARIMAX ventanas y "
    "multipaso; LightGBM pérdidas, 36 configuraciones aleatorias y parada temprana)",
    "variante «mejor» (candidatos elegidos por validación) y sus Diebold-Mariano",
    "experimentos extendidos (Ridge v2, SARIMAX extendido, LightGBM con desvíos y calendario)",
    "validación externa de SARIMAX con statsmodels",
    "regeneración y cotejo de entrenamiento/candidatos/",
]


# ----------------------------------------------------------------------------- utilidades
def ahora() -> str:
    return datetime.now(GT).isoformat(timespec="seconds")


def commit() -> str | None:
    try:
        return subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=RAIZ, capture_output=True,
                              text=True, timeout=10).stdout.strip() or None
    except (OSError, subprocess.SubprocessError):
        return None


def sin_commit() -> list[str] | None:
    """Archivos con cambios sin commit al generar la evidencia ([] = el árbol coincide con «commit»)."""
    if str(AQUI / "auditoria") not in sys.path:
        sys.path.insert(0, str(AQUI / "auditoria"))
    from metadatos_git import sin_commit as cambios
    return cambios(RAIZ)


def leer(ruta: Path):
    return json.loads(Path(ruta).read_text(encoding="utf-8"))


def escribir(ruta: Path, valor) -> None:
    Path(ruta).write_text(json.dumps(valor, ensure_ascii=False, indent=1, default=float) + "\n",
                          encoding="utf-8")


def sha256(ruta: Path) -> str:
    return hashlib.sha256(Path(ruta).read_bytes()).hexdigest()


def _sin_red() -> None:
    """Bloquea las conexiones de red del proceso: la reproducción solo usa archivos del repositorio."""
    import socket

    def bloqueada(*_a, **_k):
        raise OSError("Red bloqueada a propósito: la reproducción del entrenamiento no usa la red.")
    socket.socket.connect = bloqueada
    socket.socket.connect_ex = bloqueada
    socket.create_connection = bloqueada


def _importar(nombre: str):
    for ruta in (str(RAIZ), str(AQUI)):
        if ruta not in sys.path:
            sys.path.insert(0, ruta)
    return importlib.import_module(nombre)


# ----------------------------------------------------------------------------- pasos (subproceso)
def paso_completo(paso: str, destino: Path) -> dict:
    """Ejecuta main() del script con sus carpetas de salida redirigidas a ``destino``."""
    modulo, carpetas, informe = COMPLETOS[paso]
    mod = _importar(modulo)
    for variable, sub in carpetas.items():
        (destino / sub).mkdir(parents=True, exist_ok=True)
        setattr(mod, variable, destino / sub)
    if hasattr(mod, "_rel"):  # los informes guardan rutas relativas; aquí, relativas a la carpeta temporal
        mod._rel = lambda p: "<temporal>/" + Path(p).resolve().relative_to(destino.resolve()).as_posix()
    mod.main()
    rep = leer(destino / "resultados" / informe)
    if paso == "ridge":
        r = rep["reproduccion"]
        return dict(max_dif_coef_weights_json=r["max_dif_coef_weights_json"],
                    max_dif_coef_next_weights_json=r["max_dif_coef_next_weights_json"],
                    compatible_inferencia_candidato=rep["compatible_inferencia"])
    if paso == "sarimax":
        r = rep["reproduccion"]
        return dict(evaluacion_sarimax_csv=dict(filas=f"{r['n_coincide']}/{r['filas_referencia']}",
                                                max_error_relativo_ae=r["max_error_relativo_ae"],
                                                coincide=r["coincide"]),
                    config_json=r["config_json"],
                    compatible_inferencia_candidato=rep["compatible_inferencia"])
    r = rep["reproduccion"]
    return dict(trees_model_byte_a_byte=r["modelo_byte_a_byte"],
                max_dif_pred_vs_models_trees=r["max_dif_pred_vs_models_trees"],
                configuracion_base=rep["configuracion_base"]["elegida"],
                compatible_inferencia_candidato=rep["compatibilidad"]["compatible_inferencia"])


def paso_comparar_completo(destino: Path) -> dict:
    cmp_ = _importar("comparar_y_registrar")
    cmp_.RES = destino / "resultados"
    argv, sys.argv = sys.argv, ["comparar_y_registrar.py"]  # sin --mlflow: no registra nada
    try:
        cmp_.main()
    finally:
        sys.argv = argv
    return {}


def _guardar_errores(destino: Path, nombre: str, error) -> None:
    import numpy as np
    np.savez(destino / "resultados" / f"{nombre}_errores_base.npz", base=error.astype("float32"))


def paso_rapido(paso: str, destino: Path) -> dict:
    """Solo la configuración base (en producción), con las mismas funciones de cada script."""
    import numpy as np
    (destino / "resultados").mkdir(parents=True, exist_ok=True)
    if paso == "ridge":
        rd = _importar("ridge")
        modelos = {k: rd.Modelo(k) for k in ("hoy", "manana")}
        C = {k: m.coefs(list(range(9)), 2.0) for k, m in modelos.items()}
        e = rd.unir(modelos, C)
        _guardar_errores(destino, "ridge", np.where(rd.BLQ == rd.TEST, e, np.nan))
        w = np.array(json.loads((RAIZ / "weights.json").read_text()))
        nw = json.loads((RAIZ / "next_weights.json").read_text())
        dif_w = float(np.abs(w - C["hoy"][:, rd.TEST, :]).max())
        dif_nw = float(max(np.abs(np.array(nw["weights"][str(l)])
                                  - C["manana"][l - 2, rd.TEST, rd.GRUPOS_INFERENCIA[nw["group"]]]).max()
                           for l in range(2, 49)))
        return dict(max_dif_coef_weights_json=dif_w, max_dif_coef_next_weights_json=dif_nw)
    if paso == "sarimax":
        sx = _importar("sarimax")
        sx.RESULTADOS = destino / "resultados"
        todos = (0, 1, 2, 3)
        e = sx.combinar(sx.evaluar(sx.BASE, "program", todos), sx.evaluar(sx.BASE, "median", todos))
        _, sel = sx.bloque(sx.PR, sx.TEST)
        _guardar_errores(destino, "sarimax", np.where(sel, e, np.nan))
        r = sx.reproducir(e)  # escribe evaluacion_sarimax_reproducida.csv en la carpeta temporal
        return dict(evaluacion_sarimax_csv=dict(filas=f"{r['n_coincide']}/{r['filas_referencia']}",
                                                max_error_relativo_ae=r["max_error_relativo_ae"],
                                                coincide=r["coincide"]),
                    config_json=sx.comparar_config_json())
    lg = _importar("lightgbm_busqueda")
    d = lg.cargar()
    pr = lg.pares(d.n)
    masks = pr.scope_masks()
    x, y, _ = lg.construir(d, pr)
    puntajes = {}
    for depth, rounds in ((4, 64), (6, 128)):  # selección original con validación, muestra de 90,000
        res = lg.evaluar(lg.params_original(depth, rounds), x, y, pr, masks, lg.VALIDATION, muestra=90000)
        puntajes[(depth, rounds)] = lg.puntaje(res["agrupada"])
    base_cfg = min(puntajes, key=puntajes.get)
    prueba = lg.evaluar(lg.params_original(*base_cfg), x, y, pr, masks, (lg.TEST,), muestra=90000,
                        devolver_modelo=True)
    ruta = destino / "resultados" / "trees.model"
    prueba["modelo"].booster_.save_model(str(ruta))
    _guardar_errores(destino, "lightgbm", prueba["error"])
    return dict(trees_model_byte_a_byte=ruta.read_bytes() == (RAIZ / "models" / "trees.model").read_bytes(),
                configuracion_base=f"max_depth={base_cfg[0]}, n_estimators={base_cfg[1]}",
                puntaje_validacion={f"{k[0]}_{k[1]}": round(v, 4) for k, v in puntajes.items()})


def paso_comparar_rapido(destino: Path) -> dict:
    """Tabla y Diebold-Mariano (variante base) con las funciones de comparar_y_registrar.py."""
    import numpy as np
    cmp_ = _importar("comparar_y_registrar")
    P = cmp_.P
    d = P.cargar()
    pr = P.pares(d.n)
    masks = pr.scope_masks()
    _, test = P.bloque(pr, P.TEST)
    referencia = np.where(pr.plan, d.program[pr.target], d.week[pr.target])
    errores = {"AMM / mediana": {"base": referencia - d.actual[pr.target]}}
    for nombre, archivo in (("Ridge", "ridge"), ("SARIMAX", "sarimax"), ("LightGBM", "lightgbm")):
        with np.load(destino / "resultados" / f"{archivo}_errores_base.npz") as z:   # cerrado antes de borrar
            errores[nombre] = {"base": z["base"].astype(float)}
    filas = cmp_.tabla(pr, masks, test, errores)
    pruebas = cmp_.dm(pr, masks, test, errores)
    escribir(destino / "resultados" / "comparacion_prueba.json",
             dict(tabla=[dict(modelo=n, variante=v, metricas=m) for n, v, m in filas],
                  diebold_mariano=pruebas))
    return {}


def ejecutar_paso(paso: str, destino: Path) -> None:
    """Punto de entrada del subproceso: ejecuta un paso y deja su resultado en paso_<nombre>.json."""
    _sin_red()
    t0 = time.time()
    variante, nombre = paso.split(":")
    if nombre == "comparar":
        info = paso_comparar_completo(destino) if variante == "completo" else paso_comparar_rapido(destino)
    elif variante == "completo":
        info = paso_completo(nombre, destino)
    else:
        info = paso_rapido(nombre, destino)
    escribir(destino / f"paso_{nombre}.json", dict(segundos_internos=round(time.time() - t0, 1), **info))


# ----------------------------------------------------------------------------- cotejo (proceso principal)
def _clave(fila: dict) -> tuple:
    return fila["modelo"], fila["variante"]


def cotejar_tabla(obtenida: dict, versionada: dict) -> list:
    """MAE y n por (modelo, variante, escenario) frente al JSON versionado y a la documentación."""
    vers = {_clave(f): f["metricas"] for f in versionada["tabla"]}
    out = []
    for fila in obtenida["tabla"]:
        clave = _clave(fila)
        doc = REFERENCIAS_DOC.get(clave, {})
        for scope, m in fila["metricas"].items():
            if not m["n"]:
                continue
            item = dict(modelo=clave[0], variante=clave[1], escenario=scope, n=m["n"],
                        mae_obtenido=round(m["mae"], 4))
            v = vers.get(clave, {}).get(scope)
            if v and v["n"]:
                dif = abs(m["mae"] - v["mae"])
                item.update(mae_versionado=round(v["mae"], 4), dif_versionado=round(dif, 5),
                            n_versionado=v["n"], ok_versionado=bool(dif <= TOL_JSON and m["n"] == v["n"]))
            if scope in doc:
                dif = abs(m["mae"] - doc[scope])
                item.update(mae_documento=doc[scope], dif_documento=round(dif, 4),
                            ok_documento=bool(dif <= TOL_DOC))
            out.append(item)
    return out


def cotejar_dm(obtenida: dict, versionada: dict) -> dict:
    vers = {(t["scope"], t["a"], t["b"]): t for t in versionada["diebold_mariano"]}
    difs, dp, faltan, n = [], [], [], 0
    for t in obtenida["diebold_mariano"]:
        v = vers.get((t["scope"], t["a"], t["b"]))
        if v is None:
            faltan.append(f"{t['scope']}: {t['a']} vs {t['b']}")
            continue
        n += 1
        difs.append(abs(t["dif_mae_mw"] - v["dif_mae_mw"]))
        dp.append(abs(t["p"] - v["p"]))
    return dict(comparaciones=n, de_versionado=len(versionada["diebold_mariano"]),
                sin_par_en_versionado=faltan, max_dif_mae_mw=max(difs) if difs else None,
                max_dif_p=max(dp) if dp else None,
                ok=bool(n and not faltan and max(difs) <= TOL_DM and max(dp) <= TOL_DM))


def cotejar_candidatos(destino: Path) -> dict:
    out = {}
    for rel in CANDIDATOS:
        nuevo, viejo = destino / "candidatos" / rel, AQUI / "candidatos" / rel
        if not nuevo.exists() or not viejo.exists():
            out[rel] = "falta"
            continue
        if nuevo.read_bytes() == viejo.read_bytes():
            out[rel] = "idéntico byte a byte"
            continue
        try:  # JSON: diferencia numérica máxima (el formato puede cambiar sin cambiar los valores)
            out[rel] = f"distinto; máx. dif. numérica {_max_dif(leer(nuevo), leer(viejo)):.3g}"
        except (ValueError, UnicodeDecodeError):
            out[rel] = "distinto (binario)"
    return out


def _max_dif(a, b) -> float:
    if isinstance(a, dict) and isinstance(b, dict):
        if a.keys() != b.keys():
            return float("inf")
        return max([_max_dif(a[k], b[k]) for k in a] or [0.0])
    if isinstance(a, list) and isinstance(b, list):
        if len(a) != len(b):
            return float("inf")
        return max([_max_dif(x, y) for x, y in zip(a, b)] or [0.0])
    if isinstance(a, (int, float)) and isinstance(b, (int, float)) and not isinstance(a, bool):
        return abs(float(a) - float(b))
    return 0.0 if a == b else float("inf")


def verificaciones_artefactos(pasos: dict) -> dict:
    """Los pesos entregados se reproducen exactamente (no solo sus MAE)."""
    r, s, l = pasos.get("ridge", {}), pasos.get("sarimax", {}), pasos.get("lightgbm", {})
    out = {}
    if r:
        dif = max(r["max_dif_coef_weights_json"], r["max_dif_coef_next_weights_json"])
        out["ridge_coeficientes_vs_weights_json"] = dict(max_dif=dif, ok=bool(dif <= TOL_COEF))
    if s:
        cfg = s["config_json"]
        dif = max(max(abs(v["max_dif_beta"]), abs(v["dif_u"]), abs(v["dif_v"])) for v in cfg.values())
        out["sarimax_parametros_vs_models_config_json"] = dict(max_dif=dif, ok=bool(dif <= TOL_COEF))
        out["sarimax_evaluacion_sarimax_csv"] = dict(s["evaluacion_sarimax_csv"],
                                                     ok=bool(s["evaluacion_sarimax_csv"]["coincide"]))
    if l:
        out["lightgbm_trees_model_byte_a_byte"] = dict(configuracion=l["configuracion_base"],
                                                       ok=bool(l["trees_model_byte_a_byte"]))
    return out


# ----------------------------------------------------------------------------- principal
def correr(rapido: bool, limite_min: float, destino: Path) -> dict:
    variante = "rapido" if rapido else "completo"
    pasos, tiempos, fallas = {}, {}, []
    for nombre in ("ridge", "sarimax", "lightgbm", "comparar"):
        print(f"[{ahora()}] {variante}:{nombre} …", flush=True)
        t0 = time.time()
        try:
            proc = subprocess.run([sys.executable, str(Path(__file__).resolve()), "--_paso",
                                   f"{variante}:{nombre}", "--_destino", str(destino)],
                                  cwd=RAIZ, timeout=limite_min * 60)
            estado = "ok" if proc.returncode == 0 else f"falló (código {proc.returncode})"
        except subprocess.TimeoutExpired:
            estado = f"excedió el límite de {limite_min:g} min"
        tiempos[nombre] = dict(segundos=round(time.time() - t0, 1), estado=estado)
        print(f"[{ahora()}] {variante}:{nombre} {estado} en {tiempos[nombre]['segundos']} s", flush=True)
        if estado != "ok":
            fallas.append(f"{nombre}: {estado}")
            break
        pasos[nombre] = leer(destino / f"paso_{nombre}.json")
        tiempos[nombre]["segundos_internos"] = pasos[nombre].pop("segundos_internos")
    out = dict(variante=variante, generado=ahora(), commit=commit(), sin_commit=sin_commit(), pasos=tiempos)
    if fallas:
        out.update(aprobado=False, fallas=fallas,
                   sugerencia=None if rapido else "Use --rapido para reproducir solo la configuración base.")
        return out
    obtenida = leer(destino / "resultados" / "comparacion_prueba.json")
    versionada = leer(VERSIONADO)
    filas = cotejar_tabla(obtenida, versionada)
    P = _importar("protocolo")
    requisitos = []
    for (modelo, scope), ref in P.REFERENCIAS_MAE.items():
        f = next(x for x in filas if (x["modelo"], x["variante"], x["escenario"])
                 == (FILA_REQUISITO[modelo], "base", scope))
        dif = abs(f["mae_obtenido"] - ref)
        requisitos.append(dict(modelo=modelo, escenario=scope, mae_obtenido=f["mae_obtenido"], referencia=ref,
                               dif=round(dif, 4), ok=bool(dif <= TOL_DOC)))
    dm = cotejar_dm(obtenida, versionada)
    artefactos = verificaciones_artefactos(pasos)
    ok_filas = all(x.get("ok_versionado", True) and x.get("ok_documento", True) for x in filas)
    aprobado = bool(ok_filas and all(x["ok"] for x in requisitos) and dm["ok"]
                    and all(v["ok"] for v in artefactos.values()))
    out.update(
        aprobado=aprobado,
        referencias_requisitos=requisitos,
        mae_prueba=filas,
        diebold_mariano_vs_versionado=dm,
        artefactos_desplegados=artefactos,
        resumen_por_modelo={k: {kk: vv for kk, vv in v.items() if kk != "segundos_internos"}
                            for k, v in pasos.items() if k != "comparar"},
    )
    if rapido:
        out["omitido"] = OMITIDO_RAPIDO
    else:
        out["candidatos_vs_versionados"] = cotejar_candidatos(destino)
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Reproduce el entrenamiento de F2 y coteja los MAE de prueba")
    ap.add_argument("--rapido", action="store_true", help="solo la configuración base de cada modelo")
    ap.add_argument("--limite-min", type=float, default=15.0, help="límite por paso, en minutos (15)")
    ap.add_argument("--salida", type=Path, default=EVIDENCIA, help="JSON de evidencia")
    ap.add_argument("--conservar", type=Path, help="carpeta donde dejar los resultados (por defecto, temporal)")
    ap.add_argument("--_paso", help=argparse.SUPPRESS)
    ap.add_argument("--_destino", type=Path, help=argparse.SUPPRESS)
    a = ap.parse_args(argv)
    if a._paso:
        ejecutar_paso(a._paso, a._destino)
        return 0
    datos = RAIZ / "historico.csv"
    if a.conservar:
        a.conservar.mkdir(parents=True, exist_ok=True)
        destino = a.conservar
    else:
        destino = Path(tempfile.mkdtemp(prefix="pulso_reproduccion_"))
    destino = destino.resolve()
    for protegida in (AQUI / "resultados", AQUI / "candidatos", RAIZ / "models"):
        if destino == protegida.resolve() or protegida.resolve() in destino.parents:
            print(f"La carpeta de trabajo no puede estar dentro de {protegida.relative_to(RAIZ)}.", file=sys.stderr)
            return 2
    t0 = time.time()
    try:
        corrida = correr(a.rapido, a.limite_min, destino)
    finally:
        if not a.conservar:
            shutil.rmtree(destino, ignore_errors=True)
    corrida["segundos_totales"] = round(time.time() - t0, 1)
    corrida["comando"] = "python entrenamiento/reproducir.py" + (" --rapido" if a.rapido else "") + (
        f" --limite-min {a.limite_min:g}" if a.limite_min != 15.0 else "")
    previo = leer(a.salida) if a.salida.exists() else {}
    corridas = dict(previo.get("corridas", {}))
    corridas[corrida["variante"]] = corrida
    evidencia = dict(
        modo=MODO, generado=corrida["generado"], commit=corrida["commit"], sin_commit=corrida.get("sin_commit"),
        comando=corrida["comando"],
        descripcion=("Reproducción del entrenamiento y la evaluación de F2 desde los archivos versionados "
                     "(historico.csv, histórico real del AMM) en una carpeta temporal, con la red bloqueada "
                     "en cada subproceso; no toca entrenamiento/resultados/, entrenamiento/candidatos/ ni "
                     "models/. Cada corrida conserva su propio generado/commit/comando."),
        datos=dict(csv="historico.csv", sha256=sha256(datos),
                   horas=sum(1 for _ in datos.open(encoding="utf-8-sig")) - 1),
        tolerancias_mw=dict(versionado=TOL_JSON, documento=TOL_DOC, diebold_mariano=TOL_DM,
                            coeficientes=TOL_COEF),
        referencias=dict(versionado=VERSIONADO.relative_to(RAIZ).as_posix(),
                         documento="docs/F2_modelos.md §4–§6",
                         requisitos="entrenamiento/protocolo.py REFERENCIAS_MAE"),
        corridas=corridas,
    )
    escribir(a.salida, evidencia)
    print(f"\nVariante {corrida['variante']}: {'APROBADO' if corrida['aprobado'] else 'NO APROBADO'} "
          f"en {corrida['segundos_totales']} s")
    for nombre, t in corrida["pasos"].items():
        print(f"  {nombre:9} {t['estado']:>4}  {t['segundos']:7.1f} s")
    for r in corrida.get("referencias_requisitos", []):
        print(f"  {r['modelo']:9} {r['escenario']:18} obtenido {r['mae_obtenido']:7.4f}  "
              f"referencia {r['referencia']:6.2f}  {'ok' if r['ok'] else 'NO COINCIDE'}")
    malas = [f for f in corrida.get("mae_prueba", [])
             if not (f.get("ok_versionado", True) and f.get("ok_documento", True))]
    for f in malas:
        print(f"  × {f['modelo']} {f['variante']} {f['escenario']}: {f}")
    for k, v in corrida.get("artefactos_desplegados", {}).items():
        print(f"  {k}: {'ok' if v['ok'] else 'NO COINCIDE'}")
    if "diebold_mariano_vs_versionado" in corrida:
        dm = corrida["diebold_mariano_vs_versionado"]
        print(f"  Diebold-Mariano: {dm['comparaciones']} comparaciones, {'ok' if dm['ok'] else 'NO COINCIDE'}")
    try:
        print(f"Evidencia: {a.salida.resolve().relative_to(RAIZ).as_posix()}")
    except ValueError:
        print(f"Evidencia: {a.salida}")
    if corrida.get("fallas"):
        return 2
    return 0 if corrida["aprobado"] else 1


if __name__ == "__main__":
    sys.exit(main())
