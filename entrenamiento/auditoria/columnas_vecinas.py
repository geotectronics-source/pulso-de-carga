"""Auditoría: imprime columnas j0..j1 de filas n0..n1 de una hoja (solo lectura)."""
import sys, warnings
from openpyxl import load_workbook
warnings.filterwarnings("ignore")
ruta, hoja, j0, j1, n0, n1 = sys.argv[1], sys.argv[2], *map(int, sys.argv[3:7])
wb = load_workbook(ruta, read_only=True, data_only=True)
for i, f in enumerate(wb[hoja].iter_rows(values_only=True, max_row=n1), 1):
    if i >= n0:
        print(i, f[:2], list(f[j0:j1 + 1]))
