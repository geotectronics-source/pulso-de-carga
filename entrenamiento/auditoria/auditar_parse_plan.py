"""Auditoría: reejecuta operacion.parse_plan sobre todos los programas y cuenta causas de error."""
import sys, re, warnings
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from datetime import date
from pathlib import Path
warnings.filterwarnings("ignore")
ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
CR = ROOT.parent / "Datos Programados y Datos Reales" / "Datos Programados"

def uno(p):
    from operacion import parse_plan
    m = re.match(r"WEB(\d\d)(\d\d)(\d{4})", p.name)
    try:
        parse_plan(p.read_bytes(), date(int(m[3]), int(m[2]), int(m[1])), p.name)
        return p.name, "ok"
    except Exception as e:
        return p.name, f"{type(e).__name__}: {e}"[:90]

if __name__ == "__main__":
    arch = sorted(p for p in CR.rglob("WEB*.xlsx"))
    with ProcessPoolExecutor(6) as ex:
        res = list(ex.map(uno, arch, chunksize=4))
    print(len(res), Counter(r for _, r in res))
    ultimo_fallo = max((n[7:11] + n[5:7] + n[3:5] for n, r in res if r != "ok"))
    print("último fallo (aaaammdd):", ultimo_fallo)
    print("noviembre 2026 fallos:", [n for n, r in res if r != "ok" and n[5:11] == "112026"])
