"""Verificación de procedencia de historico.csv contra los libros crudos del AMM.

Para cada jornada del 01/12/2025 al 02/12/2026 (hora de Guatemala):

1. Programa de despacho diario (``WEBddmmyyyy[Vn][_PUBLICADO].xlsx``): se elige el original o la
   mayor versión V publicada del día; los redespachos ``R`` se identifican aparte. Se lee la hoja
   PROGRAMA, columna DEM/Local, y los intervalos menores de una hora se ponderan por duración.
   Se comparan las 24 horas con ``historico.csv:program`` (tolerancia 0.01 MW). Si la versión
   elegida discrepa, se prueba el resto de versiones del mismo día para saber cuál usó el CSV.
2. Posdespacho (``dd <mes> yyyy.xlsx``): hoja «Carga Horaria», columna «Demanda SNI». Las filas
   son finales de intervalo (1 … 24, con cuartos de hora 10.15, 10.3, …); cada hora es el promedio
   ponderado por duración de los intervalos que contiene. Se compara con ``historico.csv:actual``.
   Las copias comprimidas ``PDyyyymmdd.zip`` se cotejan contra el libro suelto.

Además se ejecuta el lector de producción ``operacion.parse_plan`` sobre cada programa para
comprobar que la inferencia acepta los libros y produce los mismos valores DEM/Local.

Entregables (solo archivos nuevos):
- entrenamiento/resultados/verificacion_datos_amm.json  (resumen + detalle)
- entrenamiento/resultados/manifiesto_amm.csv           (fecha, tipo, archivo, versión, sha256, coincide)

Uso: .venv/Scripts/python.exe entrenamiento/verificar_datos_amm.py
Los archivos crudos se abren en modo solo lectura; nunca se modifican.
"""
from __future__ import annotations

import csv
import hashlib
import io
import json
import math
import re
import sys
import time
import unicodedata
import warnings
import zipfile
from collections import Counter, defaultdict
from concurrent.futures import ProcessPoolExecutor
from datetime import date, datetime, timedelta
from datetime import time as dtime
from pathlib import Path

import numpy as np

AQUI = Path(__file__).resolve().parent
ROOT = AQUI.parent
sys.path.insert(0, str(AQUI))
sys.path.insert(0, str(ROOT))
from protocolo import EPOCH, cargar  # noqa: E402

CRUDOS = ROOT.parent / "Datos Programados y Datos Reales"
DIR_PROG = CRUDOS / "Datos Programados"
DIR_REAL = CRUDOS / "Datos Reales"
SALIDA = AQUI / "resultados"
INICIO, FIN = date(2025, 12, 1), date(2026, 12, 2)
TOL = 0.01  # MW
N_PROCESOS = 6

MESES = {m: i + 1 for i, m in enumerate(
    "enero febrero marzo abril mayo junio julio agosto septiembre octubre noviembre diciembre".split())}
RE_PROG = re.compile(r"^WEB(\d{2})(\d{2})(\d{4})(?:V(\d+))?(?:R(\d+)(?:_(\d+))?)?(_PUBLICADO)?\.xlsx$", re.I)
RE_REAL = re.compile(r"^(\d{2}) ([a-z]+) (\d{4})\.xlsx$", re.I)
RE_ZIP = re.compile(r"^PD(\d{4})(\d{2})(\d{2})\.zip$", re.I)
RE_FECHA_TXT = re.compile(r"(\d{1,2})\s+de\s+([a-záéíóú]+)\s+del?\s+(\d{4})", re.I)

warnings.filterwarnings("ignore", category=UserWarning, module="openpyxl")


# --------------------------------------------------------------------------- utilidades
def norm(valor) -> str:
    """Mayúsculas sin acentos ni espacios extremos."""
    return "".join(c for c in unicodedata.normalize("NFD", str(valor).upper().strip())
                   if not unicodedata.combining(c))


def sha256(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def numero(x) -> float:
    if isinstance(x, bool) or x is None:
        raise ValueError(f"valor no numérico: {x!r}")
    v = float(x)
    if not math.isfinite(v):
        raise ValueError("valor no finito")
    return v


def minuto_programa(t) -> int:
    """'  00:01' -> 1; datetime.time -> minutos."""
    if isinstance(t, (dtime, datetime)):
        return t.hour * 60 + t.minute
    h, m = map(int, str(t).strip().split(":")[:2])
    return h * 60 + m


def minuto_carga(etiqueta) -> int:
    """Etiqueta de fin de intervalo de Carga Horaria: 1, 10.15, 10.3, '10:45', time -> minutos."""
    if isinstance(etiqueta, (dtime, datetime)):
        m = etiqueta.hour * 60 + etiqueta.minute
        return m or 1440
    if isinstance(etiqueta, str):
        s = etiqueta.strip()
        if ":" in s:
            h, m = map(int, s.split(":")[:2])
            return h * 60 + m
        etiqueta = float(s)
    x = float(etiqueta)
    h = int(x)
    mm = int(round((x - h) * 100))
    if not (0 <= mm < 60) or not (0 <= h <= 24):
        raise ValueError(f"etiqueta horaria inválida: {etiqueta!r}")
    return h * 60 + mm


def ponderar(intervalos):
    """Lista [(inicio, fin, valor)] en minutos -> 24 promedios ponderados por duración.

    Las horas que no quedan cubiertas por completo devuelven NaN."""
    suma, cubierto = np.zeros(24), np.zeros(24)
    for lo, hi, v in intervalos:
        for h in range(lo // 60, (hi - 1) // 60 + 1):
            d = min(hi, (h + 1) * 60) - max(lo, h * 60)
            suma[h] += v * d / 60
            cubierto[h] += d
    out = np.where(np.isclose(cubierto, 60), suma, np.nan)
    return out


# --------------------------------------------------------------------------- lectores (procesos)
def leer_programa(ruta: str) -> dict:
    """Lee PROGRAMA → DEM/Local de un libro de programa diario. Devuelve dict serializable."""
    from openpyxl import load_workbook
    r = {"ruta": ruta, "archivo": Path(ruta).name}
    try:
        raw = Path(ruta).read_bytes()
        r["sha256"], r["bytes"] = sha256(raw), len(raw)
        book = load_workbook(io.BytesIO(raw), read_only=True, data_only=True)
        try:
            if "PROGRAMA" not in book.sheetnames:
                raise ValueError("sin hoja PROGRAMA")
            filas = iter(book["PROGRAMA"].values)
            cab = []
            for fila in filas:
                cab.append(fila)
                if fila and norm(fila[0]) == "DESDE":
                    break
                if len(cab) > 40:
                    raise ValueError("no se encontró la fila DESDE/HASTA")
            # Fecha y título (fila con datetime y fila con 'PROGRAMA DE DESPACHO')
            for f in cab[:8]:
                for c in f or ():
                    if isinstance(c, datetime) and "fecha_libro" not in r:
                        r["fecha_libro"] = c.date().isoformat()
                    if isinstance(c, str) and "PROGRAMA DE" in norm(c) and "titulo" not in r:
                        r["titulo"] = c.strip()
            # Columna DEM/Local: celda 'LOCAL' con 'DEM' en la fila superior
            col = None
            for i in range(1, len(cab)):
                for j, c in enumerate(cab[i] or ()):
                    arriba = cab[i - 1][j] if j < len(cab[i - 1] or ()) else None
                    if c is not None and norm(c) == "LOCAL" and arriba is not None and norm(arriba) == "DEM":
                        col = j
                        break
                if col is not None:
                    break
            if col is None:
                raise ValueError("no se identificó la columna DEM/Local")
            r["columna_dem_local"] = col
            intervalos, prev, inicio = [], None, None
            for fila in filas:
                if not fila or fila[0] is None or fila[1] is None:
                    if prev is None:
                        continue
                    break
                try:
                    a, b = minuto_programa(fila[0]), minuto_programa(fila[1])
                except (ValueError, TypeError):
                    if prev is None:
                        continue
                    break
                lo = a - 1 if a % 60 % 15 == 1 else a  # '00:01' marca el inicio 00:00
                hi = b or 1440
                if prev is not None and lo != prev:
                    raise ValueError(f"intervalo discontinuo en {fila[0]}-{fila[1]}")
                if not 0 <= lo < hi <= 1440:
                    raise ValueError(f"intervalo inválido {fila[0]}-{fila[1]}")
                inicio = lo if inicio is None else inicio
                intervalos.append((lo, hi, numero(fila[col])))
                prev = hi
                if hi == 1440:
                    break
            if not intervalos:
                raise ValueError("sin intervalos")
            r["cobertura_min"] = [inicio, prev]
            r["n_intervalos"] = len(intervalos)
            r["sub_horarios"] = sum(1 for lo, hi, _ in intervalos if hi - lo < 60)
            r["horas"] = [None if math.isnan(v) else float(v) for v in ponderar(intervalos)]
        finally:
            book.close()
        # Lector de producción (inferencia) sobre los mismos bytes
        try:
            from operacion import parse_plan
            fecha = r.get("fecha_libro")
            plan = parse_plan(raw, date.fromisoformat(fecha), r["archivo"]) if fecha else None
            if plan:
                r["lector_operacion"] = [float(h["local"]) for h in plan["hours"]]
        except Exception as exc:  # noqa: BLE001 - se informa, no se oculta
            r["lector_operacion_error"] = f"{type(exc).__name__}: {exc}"[:200]
    except Exception as exc:  # noqa: BLE001
        r["error"] = f"{type(exc).__name__}: {exc}"[:300]
    return r


def leer_carga_horaria(raw: bytes) -> dict:
    """Carga Horaria → Demanda SNI de un posdespacho (bytes)."""
    from openpyxl import load_workbook
    r = {}
    book = load_workbook(io.BytesIO(raw), read_only=True, data_only=True)
    try:
        hoja = next((s for s in book.sheetnames if norm(s) == "CARGA HORARIA"), None)
        if hoja is None:
            raise ValueError("sin hoja Carga Horaria")
        filas = iter(book[hoja].values)
        col, cab = None, 0
        for fila in filas:
            cab += 1
            for c in fila or ():
                if isinstance(c, str):
                    m = RE_FECHA_TXT.search(c)
                    if m and norm(m[2]).lower() in MESES and "fecha_libro" not in r:
                        r["fecha_libro"] = date(int(m[3]), MESES[norm(m[2]).lower()], int(m[1])).isoformat()
                        r["fecha_texto"] = c.strip()
                elif isinstance(c, datetime) and "fecha_libro" not in r:
                    r["fecha_libro"] = c.date().isoformat()
            for j, c in enumerate(fila or ()):
                if isinstance(c, str) and norm(c) == "DEMANDA SNI":
                    col = j
            if col is not None:
                break
            if cab > 30:
                raise ValueError("no se encontró la columna Demanda SNI")
        r["columna_demanda_sni"] = col
        intervalos, prev = [], 0
        for fila in filas:
            if not fila or fila[0] is None:
                if intervalos:
                    break
                continue  # fila de totales sin etiqueta
            try:
                hi = minuto_carga(fila[0])
            except (ValueError, TypeError):
                if intervalos:
                    break
                continue
            if hi <= prev:
                raise ValueError(f"etiqueta fuera de orden: {fila[0]!r}")
            intervalos.append((prev, hi, numero(fila[col])))
            prev = hi
            if hi == 1440:
                break
        if prev != 1440:
            raise ValueError(f"Carga Horaria no cubre el día (termina en minuto {prev})")
        r["n_intervalos"] = len(intervalos)
        r["sub_horarios"] = sum(1 for lo, hi, _ in intervalos if hi - lo < 60)
        r["horas"] = [float(v) for v in ponderar(intervalos)]
    finally:
        book.close()
    return r


def leer_posdespacho(ruta: str, miembro: str | None = None) -> dict:
    """Lee un posdespacho suelto o un miembro de un .zip."""
    r = {"ruta": ruta, "archivo": Path(ruta).name if miembro is None else f"{Path(ruta).name}::{miembro}"}
    try:
        if miembro is None:
            raw = Path(ruta).read_bytes()
        else:
            with zipfile.ZipFile(ruta) as z:
                raw = z.read(miembro)
        r["sha256"], r["bytes"] = sha256(raw), len(raw)
        r.update(leer_carga_horaria(raw))
    except Exception as exc:  # noqa: BLE001
        r["error"] = f"{type(exc).__name__}: {exc}"[:300]
    return r


# --------------------------------------------------------------------------- inventario
def inventario():
    """Clasifica los archivos crudos en programas, posdespachos, zips e ignorados."""
    programas, reales, zips, ignorados = [], [], [], []
    for p in sorted(DIR_PROG.rglob("*")):
        if not p.is_file():
            continue
        rel = p.relative_to(CRUDOS).as_posix()
        m = RE_PROG.match(p.name)
        if p.name.startswith("~$") or p.name.lower() == "thumbs.db" or not m:
            ignorados.append({"archivo": rel, "motivo": "temporal de Office" if p.name.startswith("~$")
                              else "Thumbs.db" if p.name.lower() == "thumbs.db" else "nombre no reconocido"})
            continue
        dd, mm, yyyy, v, rr, suf, pub = m.groups()
        f = date(int(yyyy), int(mm), int(dd))
        if rr:
            tipo, ver = "redespacho", f"R{rr}" + (f"_{suf}" if suf else "")
        elif v:
            tipo, ver = "programa_version", f"V{v}"
        else:
            tipo, ver = "programa_original", "original"
        programas.append({"fecha": f, "tipo": tipo, "version": ver + ("_PUBLICADO" if pub else ""),
                          "orden": int(v or 0), "ruta": str(p), "rel": rel,
                          "carpeta_mes_ok": f"{f.month:02d}" == p.parent.name[:2] and str(f.year) in p.parent.name})
    for p in sorted(DIR_REAL.rglob("*")):
        if not p.is_file():
            continue
        rel = p.relative_to(CRUDOS).as_posix()
        m, mz = RE_REAL.match(p.name), RE_ZIP.match(p.name)
        if p.name.startswith("~$") or p.name.lower() == "thumbs.db" or not (m or mz):
            ignorados.append({"archivo": rel, "motivo": "temporal de Office" if p.name.startswith("~$")
                              else "Thumbs.db" if p.name.lower() == "thumbs.db" else "nombre no reconocido"})
            continue
        if mz:
            zips.append({"fecha": date(int(mz[1]), int(mz[2]), int(mz[3])), "ruta": str(p), "rel": rel})
            continue
        mes = MESES.get(m[2].lower())
        if mes is None:
            ignorados.append({"archivo": rel, "motivo": "mes no reconocido"})
            continue
        reales.append({"fecha": date(int(m[3]), mes, int(m[1])), "ruta": str(p), "rel": rel})
    return programas, reales, zips, ignorados


def comparar(horas, ref, i0):
    """Devuelve (coinciden_24, diferencias por hora) frente al CSV (archivo − csv)."""
    v = np.array([np.nan if x is None else x for x in horas], dtype=float)
    d = v - ref[i0:i0 + 24]
    ok = bool(np.all(np.isfinite(d)) and np.all(np.abs(d) <= TOL))
    return ok, d, v


# --------------------------------------------------------------------------- principal
def main():
    t0 = time.time()
    datos = cargar()
    csv_path = ROOT / "historico.csv"
    prog_csv, real_csv = np.asarray(datos.program, float), np.asarray(datos.actual, float)
    n_dias = (FIN - INICIO).days + 1
    assert len(prog_csv) == n_dias * 24, "historico.csv no tiene 8,808 horas"

    # Coherencia con el histórico base de 8 columnas
    base = ROOT / "datos" / "Pulso_entrenamiento_2025-12-01_a_2026-12-02.csv"
    coherencia_base = None
    if base.exists():
        with open(base, encoding="utf-8-sig", newline="") as f:
            filas = list(csv.DictReader(f))
        bp = np.array([float(r["program"]) for r in filas])
        ba = np.array([float(r["actual"]) for r in filas])
        coherencia_base = {"archivo": base.relative_to(ROOT).as_posix(), "sha256": sha256(base.read_bytes()),
                           "filas": len(filas),
                           "program_identico": bool(len(bp) == len(prog_csv) and np.array_equal(bp, prog_csv)),
                           "actual_identico": bool(len(ba) == len(real_csv) and np.array_equal(ba, real_csv))}

    programas, reales, zips, ignorados = inventario()
    print(f"Inventario: {len(programas)} programas, {len(reales)} posdespachos, {len(zips)} zip, "
          f"{len(ignorados)} ignorados", flush=True)

    with ProcessPoolExecutor(max_workers=N_PROCESOS) as ex:
        fut_p = ex.map(leer_programa, [p["ruta"] for p in programas], chunksize=4)
        fut_r = ex.map(leer_posdespacho, [p["ruta"] for p in reales], chunksize=4)
        lect_p = list(fut_p)
        lect_r = list(fut_r)
        # Miembros de cada zip
        tareas_zip = []
        for z in zips:
            try:
                with zipfile.ZipFile(z["ruta"]) as zz:
                    miembros = [n for n in zz.namelist() if n.lower().endswith(".xlsx")]
                z["miembros"] = miembros
                tareas_zip += [(z, mb) for mb in miembros]
            except zipfile.BadZipFile as exc:
                z["error"] = str(exc)
        lect_z = list(ex.map(leer_posdespacho, [z["ruta"] for z, _ in tareas_zip], [m for _, m in tareas_zip]))
    print(f"Lectura terminada en {time.time() - t0:.0f} s", flush=True)

    for p, l in zip(programas, lect_p):
        p.update(l)
    for p, l in zip(reales, lect_r):
        p.update(l)

    manifiesto, invalidos = [], []
    por_dia_prog, por_dia_real = defaultdict(list), defaultdict(list)
    for p in programas:
        por_dia_prog[p["fecha"]].append(p)
    for p in reales:
        por_dia_real[p["fecha"]].append(p)

    def idx(f: date) -> int:
        return (f - EPOCH).days * 24

    def en_rango(f: date) -> bool:
        return INICIO <= f <= FIN

    # ---------------- programas
    disc_prog, jornadas_prog, sin_prog = [], [], []
    lector_op = {"coinciden": 0, "difieren": [], "error": []}
    for p in programas:
        if "error" in p:
            invalidos.append({"archivo": p["rel"], "tipo": "programa", "error": p["error"]})
        if p.get("fecha_libro") and p["fecha_libro"] != p["fecha"].isoformat():
            invalidos.append({"archivo": p["rel"], "tipo": "programa",
                              "error": f"fecha del libro {p['fecha_libro']} distinta del nombre"})
        if "lector_operacion" in p and "horas" in p:
            dd = np.array(p["lector_operacion"]) - np.array([np.nan if x is None else x for x in p["horas"]])
            if np.all(np.abs(dd) <= 1e-6):
                lector_op["coinciden"] += 1
            else:
                lector_op["difieren"].append({"archivo": p["rel"], "max_abs": float(np.nanmax(np.abs(dd)))})
        elif "lector_operacion_error" in p:
            lector_op["error"].append({"archivo": p["rel"], "error": p["lector_operacion_error"]})
        if en_rango(p["fecha"]) and "horas" in p:
            ok, d, _ = comparar(p["horas"], prog_csv, idx(p["fecha"]))
            p["coincide"], p["horas_coinciden"] = ok, int(np.sum(np.abs(d) <= TOL))
            p["max_abs_dif"] = float(np.nanmax(np.abs(d))) if np.any(np.isfinite(d)) else None

    for k in range(n_dias):
        f = INICIO + timedelta(days=k)
        cands = por_dia_prog.get(f, [])
        no_r = [c for c in cands if c["tipo"] != "redespacho"]
        if not no_r:
            sin_prog.append(f.isoformat())
            jornadas_prog.append({"fecha": f.isoformat(), "estado": "sin_archivo"})
            continue
        elegido = max(no_r, key=lambda c: c["orden"])
        for c in cands:
            c["elegido"] = c is elegido
        fila = {"fecha": f.isoformat(), "archivo": elegido["rel"], "version": elegido["version"],
                "sha256": elegido.get("sha256"), "otras_versiones": [c["rel"] for c in cands if c is not elegido],
                "titulo_libro": elegido.get("titulo")}
        if "horas" not in elegido:
            fila["estado"] = "archivo_invalido"
            fila["error"] = elegido.get("error")
        else:
            ok, d, v = comparar(elegido["horas"], prog_csv, idx(f))
            fila["estado"] = "coincide" if ok else "discrepa"
            fila["max_abs_dif"] = float(np.nanmax(np.abs(d))) if np.any(np.isfinite(d)) else None
            if not ok:
                for h in range(24):
                    if not (np.isfinite(d[h]) and abs(d[h]) <= TOL):
                        disc_prog.append({"fecha": f.isoformat(), "hora": h, "csv": float(prog_csv[idx(f) + h]),
                                          "archivo_valor": None if not np.isfinite(v[h]) else float(v[h]),
                                          "archivo": elegido["rel"],
                                          "diferencia": None if not np.isfinite(d[h]) else float(d[h])})
                fila["otra_version_coincide"] = [c["rel"] for c in cands if c is not elegido and c.get("coincide")]
                fila["versiones_horas_coinciden"] = {c["rel"]: c.get("horas_coinciden") for c in cands}
        jornadas_prog.append(fila)

    # ---------------- posdespachos
    disc_real, jornadas_real, sin_real = [], [], []
    for p in reales:
        if "error" in p:
            invalidos.append({"archivo": p["rel"], "tipo": "posdespacho", "error": p["error"]})
        if p.get("fecha_libro") and p["fecha_libro"] != p["fecha"].isoformat():
            invalidos.append({"archivo": p["rel"], "tipo": "posdespacho",
                              "error": f"fecha del libro {p['fecha_libro']} distinta del nombre"})
        if en_rango(p["fecha"]) and "horas" in p:
            ok, d, _ = comparar(p["horas"], real_csv, idx(p["fecha"]))
            p["coincide"], p["horas_coinciden"] = ok, int(np.sum(np.abs(d) <= TOL))
            p["max_abs_dif"] = float(np.nanmax(np.abs(d)))
    for k in range(n_dias):
        f = INICIO + timedelta(days=k)
        cands = por_dia_real.get(f, [])
        if not cands:
            sin_real.append(f.isoformat())
            jornadas_real.append({"fecha": f.isoformat(), "estado": "sin_archivo"})
            continue
        el = cands[0]
        fila = {"fecha": f.isoformat(), "archivo": el["rel"], "sha256": el.get("sha256"),
                "fecha_texto_libro": el.get("fecha_texto"), "duplicados": [c["rel"] for c in cands[1:]]}
        if "horas" not in el:
            fila.update(estado="archivo_invalido", error=el.get("error"))
        else:
            ok, d, v = comparar(el["horas"], real_csv, idx(f))
            fila["estado"] = "coincide" if ok else "discrepa"
            fila["max_abs_dif"] = float(np.nanmax(np.abs(d)))
            fila["intervalos_sub_horarios"] = el.get("sub_horarios")
            if not ok:
                for h in range(24):
                    if not abs(d[h]) <= TOL:
                        disc_real.append({"fecha": f.isoformat(), "hora": h, "csv": float(real_csv[idx(f) + h]),
                                          "archivo_valor": float(v[h]), "archivo": el["rel"],
                                          "diferencia": float(d[h])})
        jornadas_real.append(fila)

    # ---------------- zips (copias comprimidas del posdespacho)
    detalle_zip = []
    sha_suelto = {p["fecha"]: p.get("sha256") for p in reales}
    for (z, miembro), l in zip(tareas_zip, lect_z):
        fila = {"zip": z["rel"], "miembro": miembro, "fecha": z["fecha"].isoformat(), "sha256": l.get("sha256"),
                "identico_a_suelto": l.get("sha256") == sha_suelto.get(z["fecha"])}
        if "error" in l:
            fila["error"] = l["error"]
            invalidos.append({"archivo": f"{z['rel']}::{miembro}", "tipo": "posdespacho_zip", "error": l["error"]})
        elif en_rango(z["fecha"]):
            ok, d, _ = comparar(l["horas"], real_csv, idx(z["fecha"]))
            fila["coincide_csv"], fila["max_abs_dif"] = ok, float(np.nanmax(np.abs(d)))
        detalle_zip.append(fila)
    for z in zips:
        if "error" in z:
            invalidos.append({"archivo": z["rel"], "tipo": "zip", "error": z["error"]})

    # ---------------- manifiesto
    for p in sorted(programas, key=lambda c: (c["fecha"], c["orden"], c["version"])):
        manifiesto.append({"fecha": p["fecha"].isoformat(), "tipo": p["tipo"] + ("_elegido" if p.get("elegido") else ""),
                           "archivo": p["rel"], "version": p["version"], "sha256": p.get("sha256", ""),
                           "coincide": "" if "coincide" not in p else p["coincide"],
                           "horas_coinciden": p.get("horas_coinciden", ""),
                           "max_abs_dif_mw": "" if p.get("max_abs_dif") is None else round(p["max_abs_dif"], 6),
                           "error": p.get("error", "")})
    for p in reales:
        manifiesto.append({"fecha": p["fecha"].isoformat(), "tipo": "posdespacho", "archivo": p["rel"],
                           "version": "unica", "sha256": p.get("sha256", ""),
                           "coincide": "" if "coincide" not in p else p["coincide"],
                           "horas_coinciden": p.get("horas_coinciden", ""),
                           "max_abs_dif_mw": "" if p.get("max_abs_dif") is None else round(p["max_abs_dif"], 6),
                           "error": p.get("error", "")})
    for fz in detalle_zip:
        manifiesto.append({"fecha": fz["fecha"], "tipo": "posdespacho_zip", "archivo": f"{fz['zip']}::{fz['miembro']}",
                           "version": "copia_zip", "sha256": fz.get("sha256") or "",
                           "coincide": fz.get("coincide_csv", ""), "horas_coinciden": "",
                           "max_abs_dif_mw": "" if fz.get("max_abs_dif") is None else round(fz["max_abs_dif"], 6),
                           "error": fz.get("error", "")})
    manifiesto.sort(key=lambda r: (r["fecha"], r["tipo"], r["archivo"]))
    SALIDA.mkdir(parents=True, exist_ok=True)
    with open(SALIDA / "manifiesto_amm.csv", "w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(manifiesto[0]))
        w.writeheader()
        w.writerows(manifiesto)

    # ---------------- archivos de diciembre 2026 (fase de recuperación)
    dic26 = [{"fecha": p["fecha"].isoformat(), "archivo": p["rel"], "tipo": p["tipo"], "version": p["version"],
              "sha256": p.get("sha256"), "titulo_libro": p.get("titulo"), "cobertura_min": p.get("cobertura_min"),
              "coincide_csv": p.get("coincide"), "horas_coinciden": p.get("horas_coinciden"),
              "elegido_por_regla": bool(p.get("elegido")), "error": p.get("error"),
              "dem_local_24h": p.get("horas")}
             for p in programas if p["fecha"] >= date(2026, 12, 1)]
    dic26 += [{"fecha": p["fecha"].isoformat(), "archivo": p["rel"], "tipo": "posdespacho",
               "sha256": p.get("sha256"), "coincide_csv": p.get("coincide"), "error": p.get("error")}
              for p in reales if p["fecha"] >= date(2026, 12, 1)]

    # ---------------- ejemplos incluidos en el repo frente a los crudos
    sha_crudo = {Path(p["ruta"]).name: (p["rel"], p.get("sha256")) for p in programas + reales}
    ejemplos = []
    for p in sorted((ROOT / "datos" / "ejemplos_AMM").glob("*.xlsx")):
        rel, sh = sha_crudo.get(p.name, (None, None))
        h = sha256(p.read_bytes())
        fila = {"archivo": p.relative_to(ROOT).as_posix(), "sha256": h, "crudo": rel, "identico_al_crudo": h == sh}
        if not fila["identico_al_crudo"]:
            # Bytes distintos: se compara el contenido leído (24 h) contra el CSV.
            lec = leer_programa(str(p)) if p.name.upper().startswith("WEB") else leer_posdespacho(str(p))
            f = lec.get("fecha_libro")
            if "horas" in lec and f and en_rango(date.fromisoformat(f)):
                ref = prog_csv if p.name.upper().startswith("WEB") else real_csv
                ok, d, _ = comparar(lec["horas"], ref, idx(date.fromisoformat(f)))
                fila.update(contenido_coincide_csv=ok, max_abs_dif=float(np.nanmax(np.abs(d))))
            else:
                fila["error_lectura"] = lec.get("error")
        ejemplos.append(fila)

    def conteo(jornadas):
        c = defaultdict(int)
        for j in jornadas:
            c[j["estado"]] += 1
        return dict(c)

    resumen = {
        "historico_csv": {"archivo": "historico.csv", "sha256": sha256(csv_path.read_bytes()), "horas": len(prog_csv),
                          "desde": INICIO.isoformat(), "hasta": FIN.isoformat()},
        "coherencia_historico_base_8_columnas": coherencia_base,
        "tolerancia_mw": TOL,
        "inventario": {"programas": len(programas),
                       "programas_por_tipo": {t: sum(1 for p in programas if p["tipo"] == t)
                                              for t in ("programa_original", "programa_version", "redespacho")},
                       "posdespachos": len(reales), "zips": len(zips), "ignorados": len(ignorados),
                       "programas_fuera_de_carpeta_del_mes": [p["rel"] for p in programas if not p["carpeta_mes_ok"]]},
        "programa": {"jornadas": n_dias, **conteo(jornadas_prog), "horas_discrepan": len(disc_prog),
                     "jornadas_sin_archivo": sin_prog,
                     "jornadas_con_varias_versiones": sorted({p["fecha"].isoformat() for p in programas
                                                              if len(por_dia_prog[p["fecha"]]) > 1}),
                     "max_abs_dif_mw": max((j.get("max_abs_dif") or 0) for j in jornadas_prog)},
        "posdespacho": {"jornadas": n_dias, **conteo(jornadas_real), "horas_discrepan": len(disc_real),
                        "jornadas_sin_archivo": sin_real,
                        "max_abs_dif_mw": max((j.get("max_abs_dif") or 0) for j in jornadas_real),
                        "jornadas_con_cuartos_de_hora": sum(1 for j in jornadas_real
                                                            if (j.get("intervalos_sub_horarios") or 0) > 0)},
        "zips": {"miembros": len(detalle_zip),
                 "identicos_al_suelto": sum(1 for z in detalle_zip if z["identico_a_suelto"]),
                 "coinciden_csv": sum(1 for z in detalle_zip if z.get("coincide_csv"))},
        "lector_operacion_parse_plan": {"coinciden": lector_op["coinciden"], "difieren": len(lector_op["difieren"]),
                                        "errores": len(lector_op["error"])},
        "lector_operacion_causas": dict(Counter(x["error"] for x in lector_op["error"])),
        "ejemplos_AMM_identicos_al_crudo": f"{sum(e['identico_al_crudo'] for e in ejemplos)}/{len(ejemplos)}",
        "ejemplos_AMM_contenido_coincide": f"{sum(e['identico_al_crudo'] or bool(e.get('contenido_coincide_csv')) for e in ejemplos)}/{len(ejemplos)}",
        "archivos_invalidos": len(invalidos),
        "segundos": round(time.time() - t0, 1),
    }
    salida = {
        "descripcion": "Verificación de procedencia de historico.csv contra los libros crudos del AMM "
                       "(programa PROGRAMA→DEM/Local; posdespacho Carga Horaria→Demanda SNI).",
        "generado": datetime.now().isoformat(timespec="seconds"),
        "reglas": {
            "programa": "Original o mayor versión V del día (incluye sufijo _PUBLICADO); redespachos R aparte. "
                        "Intervalos ponderados por duración; '00:01' marca inicio 00:00.",
            "posdespacho": "Hoja Carga Horaria, columna Demanda SNI; etiquetas = fin de intervalo (1..24 y "
                           "cuartos de hora h.15/h.3/h.45); promedio ponderado por duración por hora.",
            "tolerancia_mw": TOL,
        },
        "resumen": resumen,
        "detalle": {
            "programa_por_jornada": jornadas_prog,
            "discrepancias_programa": disc_prog,
            "posdespacho_por_jornada": jornadas_real,
            "discrepancias_posdespacho": disc_real,
            "zips": detalle_zip,
            "archivos_invalidos": invalidos,
            "ignorados": ignorados,
            "lector_operacion_difieren": lector_op["difieren"],
            "lector_operacion_errores": lector_op["error"],
            "diciembre_2026": dic26,
            "ejemplos_AMM": ejemplos,
        },
    }
    with open(SALIDA / "verificacion_datos_amm.json", "w", encoding="utf-8") as f:
        json.dump(salida, f, ensure_ascii=False, indent=1, default=str)

    print(json.dumps(resumen, ensure_ascii=False, indent=1, default=str))


if __name__ == "__main__":
    main()
