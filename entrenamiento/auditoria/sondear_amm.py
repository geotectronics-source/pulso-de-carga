"""Sondeo EN VIVO del recorrido de descarga del AMM (no es prueba unitaria: usa la red).

Para cada fecha: lista los programas publicados en pd.php, descarga la versión vigente (original o
mayor V) y el posdespacho PDAAAAMMDD.zip, valida ambos libros con amm_fuentes y compara las 24 horas
con historico.csv (program y actual, tolerancia 0.01 MW) cuando la fecha está en el histórico.
No guarda nada: solo informa URL, huellas, cabeceras y diferencias.

Uso: .venv/Scripts/python.exe entrenamiento/auditoria/sondear_amm.py 2026-11-29 2026-12-01 [--redespachos]
Cada fecha hace 3 consultas al AMM (pd.php, programa, ZIP) más una única al índice de resultados.
"""
import csv
import sys
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
import amm_fuentes as af  # noqa: E402

TOL = 0.01


def historico():
    with open(ROOT / "historico.csv", encoding="utf-8-sig", newline="") as f:
        out = {}
        for r in csv.DictReader(f):
            out.setdefault(r["date"], {})[int(r["hour"])] = (float(r["program"]), float(r["actual"]))
    return out


def comparar(nombre, valores, ref):
    if ref is None:
        print(f"    {nombre}: fecha fuera de historico.csv; solo se reporta la lectura")
        print("    " + " ".join(f"{v:.1f}" for v in valores))
        return None
    d = [v - r for v, r in zip(valores, ref)]
    ok = sum(abs(x) <= TOL for x in d)
    print(f"    {nombre}: {ok}/24 horas coinciden con historico.csv (máx |dif| = {max(map(abs, d)):.4f} MW)")
    for h, x in enumerate(d):
        if abs(x) > TOL:
            print(f"      h{h:02d}: AMM {valores[h]:.3f}  csv {ref[h]:.3f}  dif {x:+.3f}")
    return ok == 24


def sondear(day, hist, redespachos=False):
    print(f"\n=== {day.isoformat()} ===")
    fila = hist.get(day.isoformat())
    ref_p = [fila[h][0] for h in range(24)] if fila else None
    ref_a = [fila[h][1] for h in range(24)] if fila else None
    try:
        lista = af.programas_publicados(day)
        print(f"  pd.php: {af.url_pd(day)}")
        for x in lista:
            print(f"    - {x['nombre']:28s} clase={x['clase']:8s} versión={x['version']} hora={x['hora']}")
        vig = af.vigente(lista)
        print(f"  vigente: {vig['nombre'] if vig else 'ninguno'}")
        objetivos = [vig] if vig else []
        objetivos += [x for x in lista if redespachos and x["clase"] == "R"]
        for item in objetivos:
            d = af.descargar_programa(item, day)
            print(f"  programa {d['nombre']}: {d['bytes']:,} bytes sha256={d['sha256'][:16]}… "
                  f"Last-Modified={d['last_modified']} consultado={d['consultado']}")
            print(f"    libro: {d['lectura']['titulo']} fecha={d['lectura']['fecha_libro']}")
            if d["lectura"].get("programa"):
                comparar("DEM/Local", d["lectura"]["programa"], ref_p if item is vig else None)
            else:
                print(f"    sin lectura horaria: {d['lectura'].get('error')}")
    except af.FuenteAMM as exc:
        print(f"  programa: [{exc.estado}] {exc}")
    try:
        d = af.descargar_posdespacho(day)
        lec = d["lectura"]
        print(f"  posdespacho {d['url']}")
        print(f"    ZIP {d['bytes']:,} bytes sha256={d['sha256'][:16]}… Last-Modified={d['last_modified']} "
              f"ETag={d['etag']} consultado={d['consultado']}")
        print(f"    libro «{lec['miembro']}» {lec['bytes_libro']:,} bytes sha256={lec['sha256_libro'][:16]}… "
              f"fecha «{lec.get('fecha_texto')}» intervalos={lec['n_intervalos']} (sub-horarios {lec['sub_horarios']})")
        comparar("Demanda SNI", lec["horas"], ref_a)
    except af.FuenteAMM as exc:
        print(f"  posdespacho: [{exc.estado}] {exc} ({exc.url})")


def main(args):
    redespachos = "--redespachos" in args
    fechas = [date.fromisoformat(a) for a in args if not a.startswith("--")] or [date(2026, 11, 29)]
    hist = historico()
    print(f"Índice de resultados: última publicación del posdespacho = {af.ultimo_posdespacho()}")
    for day in fechas:
        sondear(day, hist, redespachos)


if __name__ == "__main__":
    main(sys.argv[1:])
