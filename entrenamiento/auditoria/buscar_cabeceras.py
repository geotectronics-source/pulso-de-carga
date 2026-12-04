"""Auditoría: localiza cabeceras con DEM/LOCAL/SNI/DEMANDA en un libro (solo lectura)."""
import sys, warnings
from openpyxl import load_workbook
from openpyxl.utils import get_column_letter
warnings.filterwarnings("ignore")
ruta, hoja = sys.argv[1], sys.argv[2]
wb = load_workbook(ruta, read_only=True, data_only=True)
filas = list(wb[hoja].iter_rows(values_only=True, max_row=int(sys.argv[3]) if len(sys.argv) > 3 else 25))
for i, f in enumerate(filas):
    for j, c in enumerate(f):
        if isinstance(c, str) and any(k in c.upper() for k in ("DEM", "LOCAL", "SNI", "TOTAL", "EXPORT", "IMPORT", "INTERC")):
            debajo = filas[i + 1][j] if i + 1 < len(filas) and j < len(filas[i + 1]) else None
            print(f"fila {i+1} col {get_column_letter(j+1)} ({j}): {c!r}  | debajo: {debajo!r}")
