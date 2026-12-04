"""Auditoría: vuelca filas crudas de una hoja de un libro AMM (solo lectura)."""
import sys, warnings
from openpyxl import load_workbook
warnings.filterwarnings("ignore")
ruta, hoja, n0, n1 = sys.argv[1], sys.argv[2], int(sys.argv[3]), int(sys.argv[4])
wb = load_workbook(ruta, read_only=True, data_only=True)
print("HOJAS:", wb.sheetnames)
ws = wb[hoja]
for i, fila in enumerate(ws.iter_rows(values_only=True), 1):
    if i < n0: continue
    if i > n1: break
    print(i, [c for c in fila[:40]])
