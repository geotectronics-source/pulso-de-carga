"""Fit on consecutive complete local days. Emit demo snapshots and a timed holdout score."""
import argparse
import csv
import datetime as dt
import json
import math
import random
import numpy as np
from engine import ROOT, FIELDS, features, predict

BASE = [1230,1170,1130,1110,1135,1220,1360,1485,1580,1620,1650,1690,
        1670,1630,1620,1655,1700,1780,1930,2010,1950,1770,1540,1350]


def synthetic():
    rng = random.Random(913)
    rows = []
    error = 0
    first = dt.date(2026, 5, 27)
    for i in range(184):
        day = first + dt.timedelta(days=i)
        heat = rng.uniform(-3, 4)
        cloud_base = rng.uniform(20, 80)
        for h in range(24):
            sun = max(0, math.sin(math.pi*(h-6)/12))
            temp = 22 + heat + 7*sun + rng.uniform(-0.8, 0.8)
            cloud = min(100,max(0,cloud_base+rng.uniform(-15,15)))
            rad = 850*sun*(1-.006*cloud)
            wind = rng.uniform(1,7)
            program = round(BASE[h]*(.94 if day.weekday()>4 else 1)*rng.uniform(.992,1.008),1)
            error = .74*error + .26*(.009*(temp-24) - .0002*(cloud-50)
                    + .000012*rad - .001*(wind-4)) + rng.gauss(0,.009)
            if i == 183 and h in (17,18):
                error += .054
            rows.append(dict(date=day.isoformat(), hour=h, program=program,
                             actual=round(program*(1+error),1), temperature=round(temp,1),
                             cloud=round(cloud,1), radiation=round(rad,1), wind=round(wind,1)))
    return rows


def csv_rows(path):
    rows = []
    with open(path, newline="", encoding="utf-8-sig") as f:
        for row in csv.DictReader(f):
            rows.append(dict(date=dt.date.fromisoformat(row["date"]).isoformat(),
                hour=int(row["hour"]), **{k:float(row[k]) for k in ("program",)+FIELDS}))
    rows.sort(key=lambda r:(r["date"],r["hour"]))
    for i,r in enumerate(rows):
        if r["hour"] != i%24 or r["program"] <= 0 or r["actual"] < 0 or not all(
                math.isfinite(r[k]) for k in ("program",)+FIELDS):
            raise ValueError("Se requieren días completos y valores válidos")
        if i and i%24==0 and (dt.date.fromisoformat(r["date"])-dt.date.fromisoformat(rows[i-1]["date"])).days!=1:
            raise ValueError("Las fechas deben ser consecutivas")
        if i%24 and r["date"]!=rows[i-1]["date"]:
            raise ValueError("Fecha inesperada dentro de un día")
    if len(rows)<24*30 or len(rows)%24:
        raise ValueError("El entrenamiento requiere al menos 30 días completos")
    return rows


def train(rows):
    weights = []
    for lead in range(1, 25):
        samples = [(features(rows[i-lead], r["hour"], r["program"]), r["actual"]/r["program"] - 1)
                   for i, r in enumerate(rows) if i >= lead and r["hour"] >= lead-1]
        x, y = map(np.asarray, zip(*samples))
        penalty = np.eye(x.shape[1]) * 2
        penalty[0, 0] = 0
        weights.append(np.linalg.solve(x.T @ x + penalty, x.T @ y).tolist())
    return weights


def assess(rows, start, weights):
    errors = {lead: [] for lead in range(1,25)}
    for i in range(start, len(rows), 24):
        day = rows[i:i+24]
        program = [r["program"] for r in day]
        for cut in range(24):
            for offset, prediction in enumerate(predict(weights, rows[i+cut-1], program, cut)):
                r = day[cut+offset]
                errors[offset+1].append((abs(r["actual"]-r["program"]),abs(r["actual"]-prediction)))
    result = {}
    for lead, values in errors.items():
        mae = np.mean(values, axis=0)
        result[lead] = {"n":len(values), "mae_program":round(float(mae[0]),2),
                        "mae_model":round(float(mae[1]),2)}
    return result


def write_demo(rows, weights, source, climate_note=None, extras=None):
    day = rows[-24:]
    program = [r["program"] for r in day]
    forecasts = [predict(weights, rows[-25+t], program, t) for t in range(24)] + [[]]
    demo = dict(date=day[0]["date"], program=program, previous=rows[-25], readings=day,
                forecasts=forecasts, simulated=True, source=source)
    if climate_note:
        demo["climate_note"] = climate_note
    if extras:
        demo.update(extras)
    dist = ROOT / "dist"
    (dist / "demo.js").write_text("window.DEMO="+json.dumps(demo)+";", encoding="utf-8")
    write_portable()

def write_portable(out=None):
    """Demo_Pulso.html: el tablero en un solo archivo que abre sin servidor. Incrusta cada hoja de estilo y
    cada script local que enlaza dist/index.html (las URL externas quedan como están). `out` permite
    escribirlo en otra ruta (las pruebas); por defecto, ROOT/Demo_Pulso.html."""
    import re
    from pathlib import Path
    dist = ROOT / "dist"
    base = dist.resolve()
    html = (dist / "index.html").read_text(encoding="utf-8")
    html = html.replace("<html ", '<html data-pulso-portable="true" ', 1)

    def local(name):
        if "://" in name or name.startswith("//"):
            return None
        path = (dist / name).resolve()
        return path.read_text(encoding="utf-8") if path.is_file() and base in path.parents else None

    # El HTML cierra <script>/<style> con «</script»/«</style» en cualquier mayúscula, y «<!--» dentro de un
    # script cambia cómo se busca ese cierre. Los snapshots traen texto del AMM (json.dumps no escapa «<» ni «/»).
    # «<\/script» y «\x3C!--» son el mismo texto dentro de cadenas, plantillas y expresiones regulares de JS;
    # en CSS, «<\/style» es el mismo texto.
    def style(m):
        css = local(m.group(1))
        return m.group(0) if css is None else "<style>" + re.sub(r"(?i)</(style)", r"<\\/\1", css) + "</style>"

    def script(m):
        js = local(m.group(1))
        if js is None:
            return m.group(0)
        return "<script>" + re.sub(r"(?i)</(script)", r"<\\/\1", js).replace("<!--", r"\x3C!--") + "</script>"

    html = re.sub(r'<link rel="stylesheet" href="([^"]+)">', style, html)
    html = re.sub(r'<script src="([^"]+)"></script>', script, html)
    target = Path(out) if out else ROOT / "Demo_Pulso.html"
    target.write_text(html, encoding="utf-8")
    return target


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("--csv",help="Histórico horario local, días completos")
    args=parser.parse_args()
    rows=csv_rows(args.csv) if args.csv else synthetic()
    boundary=int((len(rows)//24)*.80)*24
    weights=train(rows[:boundary])
    scores=assess(rows,boundary,weights)
    (ROOT/"weights.json").write_text(json.dumps(weights))
    (ROOT/"evaluation.json").write_text(json.dumps(dict(source="csv" if args.csv else "synthetic",
        train_end=rows[boundary-1]["date"], test_start=rows[boundary]["date"],
        test_end=rows[-1]["date"], metrics=scores),indent=2))
    write_demo(rows, weights, "historical" if args.csv else "synthetic")
    print("MAE a una hora (MW)", scores[1])
