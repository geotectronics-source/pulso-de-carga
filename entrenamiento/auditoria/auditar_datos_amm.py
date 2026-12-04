"""Auditoría adversarial de entrenamiento/verificar_datos_amm.py (implementación independiente).

No reutiliza ninguna función del script auditado. Para cada jornada:
- Programa: lista TODOS los archivos WEBddmmyyyy* de la carpeta del mes, aplica de forma
  independiente la regla «original o mayor V (sin R)», ubica la columna cuyo encabezado es DEM
  (fila superior) / Local (fila inferior), expande cada intervalo DESDE–HASTA a resolución de
  minuto (1440 valores) y promedia por hora. Controles adicionales:
    * identidad DEM/Local = Total − SER-I − MEX-I en cada fila;
    * la suma de las 24 horas reproduce la fila ENERGIA (MWh) del propio libro;
    * el título «PROGRAMA DE DESPACHO Vn» coincide con el sufijo del nombre;
    * el promedio SIN ponderar difiere del CSV (prueba de que la ponderación importa).
- Posdespacho: Carga Horaria → Demanda SNI; etiquetas = fin de intervalo; expansión a minutos;
  la suma de las 24 horas reproduce el total diario (fila superior) del propio libro.
- Se compara con historico.csv y con el detalle del JSON del agente.
Solo lectura. Uso: .venv/Scripts/python.exe entrenamiento/auditoria/auditar_datos_amm.py
"""
from __future__ import annotations

import csv
import json
import random
import re
import sys
import unicodedata
import warnings
from concurrent.futures import ProcessPoolExecutor
from datetime import date, datetime, timedelta
from pathlib import Path

import numpy as np

warnings.filterwarnings("ignore")
ROOT = Path(__file__).resolve().parents[2]
CRUDOS = ROOT.parent / "Datos Programados y Datos Reales"
MES = "ENERO FEBRERO MARZO ABRIL MAYO JUNIO JULIO AGOSTO SEPTIEMBRE OCTUBRE NOVIEMBRE DICIEMBRE".split()
MES_MIN = [m.lower() for m in MES]
ABR = "ENE FEB MAR ABR MAY JUN JUL AGO SEP OCT NOV DIC".split()


def sin_acentos(x) -> str:
    return "".join(c for c in unicodedata.normalize("NFD", str(x).upper().strip()) if not unicodedata.combining(c))


def hhmm(s) -> int:
    h, m = str(s).strip().split(":")[:2]
    return int(h) * 60 + int(m)


def archivos_programa(f: date) -> list[Path]:
    carpeta = CRUDOS / "Datos Programados" / f"{f.month:02d} PDD_{MES[f.month - 1]}_{f.year}"
    return sorted(p for p in carpeta.glob(f"WEB{f:%d%m%Y}*.xlsx") if not p.name.startswith("~$"))


def regla_version(arch: list[Path]) -> Path:
    """Original o mayor V; los R (redespachos) se excluyen."""
    cand = []
    for p in arch:
        m = re.fullmatch(rf"WEB{p.name[3:11]}(V(\d+))?(_PUBLICADO)?\.xlsx", p.name, re.I)
        if m:
            cand.append((int(m[2] or 0), p))
    return max(cand)[1]


def programa_independiente(ruta: str) -> dict:
    from openpyxl import load_workbook
    wb = load_workbook(ruta, read_only=True, data_only=True)
    filas = list(wb["PROGRAMA"].iter_rows(values_only=True, max_row=80))
    wb.close()
    titulo = next((c for f in filas[:5] for c in f if isinstance(c, str) and "PROGRAMA" in c.upper()), None)
    # Columna DEM/Local, columnas Total, SER-I, MEX-I en la misma fila de etiquetas
    jd = fila_lab = None
    for i in range(len(filas) - 1):
        for j, c in enumerate(filas[i]):
            if isinstance(c, str) and sin_acentos(c) == "DEM" and sin_acentos(filas[i + 1][j]) == "LOCAL":
                jd, fila_lab = j, i + 1
                break
        if jd is not None:
            break
    lab = [sin_acentos(c) if c is not None else "" for c in filas[fila_lab]]
    jt, js, jm = lab.index("TOTAL"), lab.index("SER-I"), lab.index("MEX-I")
    i_en = next(i for i, f in enumerate(filas) if f[0] and sin_acentos(f[0]) == "ENERGIA")
    i_d = next(i for i, f in enumerate(filas) if f[0] and sin_acentos(f[0]) == "DESDE")
    minuto = np.full(1440, np.nan)
    filas_val, ident = [], []
    for f in filas[i_d + 1:]:
        if f[0] is None or ":" not in str(f[0]):
            break
        a, b = hhmm(f[0]), hhmm(f[1])
        ini = a - 1  # «hh:01» = inicio hh:00
        fin = 1440 if b == 0 else b
        assert np.all(np.isnan(minuto[ini:fin])), "solapamiento"
        v = float(f[jd])
        minuto[ini:fin] = v
        filas_val.append((ini, fin, v))
        try:
            ident.append(abs(float(f[jt]) - float(f[js]) - float(f[jm]) - v))
        except (TypeError, ValueError):
            ident.append(np.nan)
        if fin == 1440:
            break
    horas = minuto.reshape(24, 60).mean(axis=1)
    sin_pond = []
    for h in range(24):
        vs = [v for ini, fin, v in filas_val if h * 60 <= ini < (h + 1) * 60]
        sin_pond.append(np.mean(vs))
    return {"titulo": titulo, "col": jd, "horas": horas.tolist(), "sin_ponderar": sin_pond,
            "energia_libro": float(filas[i_en][jd]), "energia_suma": float(np.nansum(horas)),
            "identidad_max": float(np.nanmax(ident)) if ident else None, "n_intervalos": len(filas_val),
            "cubre": bool(np.all(np.isfinite(minuto)))}


def posdespacho_independiente(ruta: str) -> dict:
    from openpyxl import load_workbook
    wb = load_workbook(ruta, read_only=True, data_only=True)
    filas = list(wb["Carga Horaria"].iter_rows(values_only=True, max_row=150))
    wb.close()
    i_c = j = None
    for i, f in enumerate(filas):
        for jj, c in enumerate(f):
            if isinstance(c, str) and sin_acentos(c) == "DEMANDA SNI":
                i_c, j = i, jj
        if j is not None:
            break
    fecha_txt = next((c for f in filas[:i_c] for c in f if isinstance(c, str) and " de " in c), None)
    total_libro = filas[i_c + 1][j]
    minuto = np.full(1440, np.nan)
    prev, etiquetas = 0, []
    for f in filas[i_c + 1:]:
        e = f[0]
        if e is None:
            continue
        if not isinstance(e, (int, float)):
            break
        s = f"{float(e):.2f}"  # 10.3 -> '10.30' -> 10:30
        h, m = s.split(".")
        fin = int(h) * 60 + int(m)
        minuto[prev:fin] = float(f[j])
        etiquetas.append(e)
        prev = fin
        if fin == 1440:
            break
    horas = minuto.reshape(24, 60).mean(axis=1)
    return {"fecha_texto": fecha_txt, "col": j, "horas": horas.tolist(), "total_libro": total_libro,
            "suma": float(np.nansum(horas)), "n_intervalos": len(etiquetas),
            "sub_horarios": sum(1 for e in etiquetas if float(e) != int(float(e))), "cubre": prev == 1440}


def tarea(f: date) -> dict:
    r = {"fecha": f.isoformat()}
    arch = archivos_programa(f)
    r["archivos_programa"] = [p.name for p in arch]
    try:
        el = regla_version(arch)
        r["elegido"] = el.name
        r["prog"] = programa_independiente(str(el))
        r["otros"] = {p.name: programa_independiente(str(p))["horas"] for p in arch if p != el}
    except Exception as e:  # noqa: BLE001
        r["error_prog"] = repr(e)
    try:
        ruta = CRUDOS / "Datos Reales" / f"PD {f.year} {f.month:02d} {ABR[f.month - 1]}" / f"{f.day:02d} {MES_MIN[f.month - 1]} {f.year}.xlsx"
        r["real_archivo"] = ruta.name
        r["real"] = posdespacho_independiente(str(ruta))
    except Exception as e:  # noqa: BLE001
        r["error_real"] = repr(e)
    return r


def main():
    with open(ROOT / "historico.csv", encoding="utf-8-sig") as fh:
        filas = list(csv.DictReader(fh))
    prog = np.array([float(x["program"]) for x in filas])
    act = np.array([float(x["actual"]) for x in filas])
    ini = date(2025, 12, 1)
    dias = [ini + timedelta(days=k) for k in range(len(filas) // 24)]
    for k, f in enumerate(dias):  # fila k*24 debe ser la fecha f, hora 0
        assert filas[k * 24]["date"] == f.isoformat() and filas[k * 24]["hour"] == "0"
    agente = json.loads((ROOT / "entrenamiento/resultados/verificacion_datos_amm.json").read_text(encoding="utf-8"))
    ag_prog = {j["fecha"]: j for j in agente["detalle"]["programa_por_jornada"]}

    with ProcessPoolExecutor(6) as ex:
        res = list(ex.map(tarea, dias, chunksize=4))

    tol = 0.01
    resumen = dict(prog_ok=0, prog_mal=[], real_ok=0, real_mal=[], energia_prog_mal=[], energia_real_mal=[],
                   identidad_mal=[], titulo_no_coincide=[], version_distinta_agente=[], sin_ponderar_difiere=0,
                   dias_con_subhorario_prog=0, max_prog=0.0, max_real=0.0, max_ident=0.0,
                   max_energia_prog=0.0, max_energia_real=0.0, errores=[])
    for k, r in enumerate(res):
        f = r["fecha"]
        if "error_prog" in r or "error_real" in r:
            resumen["errores"].append({k2: r.get(k2) for k2 in ("fecha", "error_prog", "error_real")})
            continue
        p, q = r["prog"], r["real"]
        dp = np.abs(np.array(p["horas"]) - prog[k * 24:(k + 1) * 24])
        dr = np.abs(np.array(q["horas"]) - act[k * 24:(k + 1) * 24])
        resumen["max_prog"] = max(resumen["max_prog"], float(dp.max()))
        resumen["max_real"] = max(resumen["max_real"], float(dr.max()))
        (resumen.__setitem__("prog_ok", resumen["prog_ok"] + 1) if dp.max() <= tol else resumen["prog_mal"].append(f))
        (resumen.__setitem__("real_ok", resumen["real_ok"] + 1) if dr.max() <= tol else resumen["real_mal"].append(f))
        ep = abs(p["energia_suma"] - p["energia_libro"])
        resumen["max_energia_prog"] = max(resumen["max_energia_prog"], ep)
        if ep > 0.05:
            resumen["energia_prog_mal"].append((f, p["energia_suma"], p["energia_libro"]))
        er = abs(q["suma"] - float(q["total_libro"]))
        resumen["max_energia_real"] = max(resumen["max_energia_real"], er)
        if er > 0.05:
            resumen["energia_real_mal"].append((f, q["suma"], q["total_libro"]))
        if p["identidad_max"] is not None:
            resumen["max_ident"] = max(resumen["max_ident"], p["identidad_max"])
            if p["identidad_max"] > 0.01:
                resumen["identidad_mal"].append((f, p["identidad_max"]))
        m = re.search(r"V(\d+)", r["elegido"])
        tv = re.search(r"\bV(\d+)\b", p["titulo"] or "")
        if (m[1] if m else None) != (tv[1] if tv else None):
            resumen["titulo_no_coincide"].append((f, r["elegido"], p["titulo"]))
        if Path(ag_prog[f]["archivo"]).name != r["elegido"]:
            resumen["version_distinta_agente"].append((f, r["elegido"], ag_prog[f]["archivo"]))
        if np.abs(np.array(p["sin_ponderar"]) - prog[k * 24:(k + 1) * 24]).max() > tol:
            resumen["sin_ponderar_difiere"] += 1
        if p["n_intervalos"] > 24:
            resumen["dias_con_subhorario_prog"] += 1
    resumen["dias_con_varios_programas"] = {r["fecha"]: r["archivos_programa"] for r in res
                                            if len(r.get("archivos_programa", [])) > 1}
    resumen["dias_sin_ponderar_carga_difiere"] = None
    print(json.dumps(resumen, ensure_ascii=False, indent=1, default=str))

    # Muestra para revisión manual detallada
    rnd = random.Random(20261203)
    muestra = sorted(set(rnd.sample(range(len(dias)), 5)) | {dias.index(date(2026, 1, 16)),
                                                            dias.index(date(2026, 4, 28)),
                                                            dias.index(date(2026, 12, 2))})
    for k in muestra:
        r = res[k]
        p, q = r["prog"], r["real"]
        print(f"\n=== {r['fecha']} archivos={r['archivos_programa']} elegido={r['elegido']} titulo={p['titulo']!r}")
        print(f"  programa col={p['col']} intervalos={p['n_intervalos']} ENERGIA libro={p['energia_libro']:.4f} "
              f"suma24={p['energia_suma']:.4f} identidad_max={p['identidad_max']:.2e}")
        print(f"  posdespacho {r['real_archivo']} texto={q['fecha_texto']!r} col={q['col']} intervalos={q['n_intervalos']} "
              f"(subhorarios={q['sub_horarios']}) total libro={q['total_libro']} suma24={q['suma']:.4f}")
        for h in range(24):
            i = k * 24 + h
            print(f"  h{h:02d} prog archivo={p['horas'][h]:10.4f} csv={prog[i]:10.4f} sinpond={p['sin_ponderar'][h]:10.4f}"
                  f" | real archivo={q['horas'][h]:10.4f} csv={act[i]:10.4f}")
        for n, hs in r["otros"].items():
            print(f"  otra versión {n}: max|dif vs csv|={np.abs(np.array(hs) - prog[k*24:(k+1)*24]).max():.5f} "
                  f"max|dif vs elegido|={np.abs(np.array(hs) - np.array(p['horas'])).max():.3f}")


if __name__ == "__main__":
    sys.exit(main())
