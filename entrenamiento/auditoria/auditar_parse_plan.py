"""Auditoría: reejecuta operacion.parse_plan sobre todos los programas crudos y lo coteja.

Para cada WEB*.xlsx de «Datos Programados» (solo lectura):
- parse_plan acepta el libro o se informa la causa del rechazo;
- hours[h]["local"] coincide (tol 0.01 MW) con DEM/Local de verificar_datos_amm.leer_programa;
- en filas con "OD" en SER-I o MEX-I el balance del libro Total - SER - MEX = Local se cumple
  tomando OD como 0 MW (justifica el tratamiento de parse_plan);
- se cuentan los avisos (variantes toleradas) y los horarios de listas de mérito resultantes.
Uso: .venv/Scripts/python.exe entrenamiento/auditoria/auditar_parse_plan.py
"""
import sys, re, warnings
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from datetime import date
from pathlib import Path
warnings.filterwarnings("ignore")
ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT), str(ROOT / "entrenamiento")]
CR = ROOT.parent / "Datos Programados y Datos Reales" / "Datos Programados"
TOL = 0.01

def balance_od(raw):
    """Máximo |Total - SER - MEX - Local| en filas con OD, tomando OD = 0; None si no hay OD."""
    from io import BytesIO
    from openpyxl import load_workbook
    from operacion import norm
    book = load_workbook(BytesIO(raw), read_only=True, data_only=True)
    try:
        rows = list(book["PROGRAMA"].iter_rows(values_only=True, max_row=80))
        labels = [norm(x) for x in rows[10]]
        ser, mex, loc = (labels.index(k) for k in ("SER-I", "MEX-I", "LOCAL"))
        assert labels[ser - 1] == "TOTAL"
        val = lambda x: 0. if norm(x) == "OD" else float(x)
        gaps = [abs(r[ser - 1] - val(r[ser]) - val(r[mex]) - r[loc]) for r in rows[17:]
                if r[0] is not None and r[1] is not None and "OD" in (norm(r[ser]), norm(r[mex]))]
        return max(gaps) if gaps else None
    finally:
        book.close()

def uno(p):
    from operacion import parse_plan
    from verificar_datos_amm import leer_programa
    m = re.match(r"WEB(\d\d)(\d\d)(\d{4})", p.name)
    raw = p.read_bytes()
    out = dict(name=p.name)
    try:
        plan = parse_plan(raw, date(int(m[3]), int(m[2]), int(m[1])), p.name)
    except Exception as e:
        out["status"] = f"{type(e).__name__}: {e}"[:90]
        return out
    out["status"] = "ok"
    out["avisos"] = [re.sub(r" en \d.*", "", a) for a in plan.get("avisos", [])]
    out["grupos"] = tuple((g["start"], g["end"]) for g in plan["groups"])
    ref = leer_programa(str(p)).get("horas")
    out["dif_local"] = max(abs(h["local"] - r) for h, r in zip(plan["hours"], ref)) if ref and None not in ref else None
    out["balance_od"] = balance_od(raw)
    return out

if __name__ == "__main__":
    arch = sorted(CR.rglob("WEB*.xlsx"))
    with ProcessPoolExecutor(6) as ex:
        res = list(ex.map(uno, arch, chunksize=4))
    print(len(res), "programas:", Counter(r["status"] for r in res))
    fallos = [r["name"] for r in res if r["status"] != "ok"]
    if fallos:
        print("último fallo (aaaammdd):", max(n[7:11] + n[5:7] + n[3:5] for n in fallos), fallos[:10])
    ok = [r for r in res if r["status"] == "ok"]
    sin_ref = [r["name"] for r in ok if r["dif_local"] is None]
    malos = [(r["name"], round(r["dif_local"], 4)) for r in ok if r["dif_local"] is not None and r["dif_local"] > TOL]
    print(f"DEM/Local vs leer_programa: {len(ok) - len(sin_ref) - len(malos)} coinciden (tol {TOL} MW),",
          f"{len(malos)} difieren {malos[:5]}, {len(sin_ref)} sin referencia {sin_ref[:5]}")
    od = [r["balance_od"] for r in ok if r["balance_od"] is not None]
    print(f"libros con OD: {len(od)}; máx |Total-SER-MEX-Local| con OD=0: {max(od, default=0):.6f} MW")
    print("avisos:", Counter(a for r in ok for a in r["avisos"]))
    print("horarios de LDM:", Counter(r["grupos"] for r in ok))
