"""Pruebas de operacion.parse_plan con libros reales del AMM (datos/ejemplos_AMM)."""
import csv, unittest
from datetime import date, timedelta
from io import BytesIO
from pathlib import Path
from openpyxl import Workbook
from operacion import parse_plan

ROOT = Path(__file__).resolve().parent
EJEMPLOS = ROOT / "datos" / "ejemplos_AMM"
# archivo -> (jornada, variante que ejercita)
LIBROS = {"WEB28112026V1.xlsx": (date(2026, 11, 28), "vigente"),
          "WEB29112026V1.xlsx": (date(2026, 11, 29), "vigente"),
          "WEB22112026V1.xlsx": (date(2026, 11, 22), "MEX-I con OD"),
          "WEB03012026V1.xlsx": (date(2026, 1, 3), "LDM sin horario"),
          "WEB24082026.xlsx": (date(2026, 8, 24), "rótulos LDM sueltos")}

def programado():
    """DEM/Local por (fecha, hora) según historico.csv, verificado en F2 contra los libros crudos."""
    with open(ROOT / "historico.csv", encoding="utf-8-sig", newline="") as f:
        return {(r["date"], int(r["hour"])): float(r["program"]) for r in csv.DictReader(f)}

class ParsePlan(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.ref = programado()
        cls.planes = {n: parse_plan((EJEMPLOS / n).read_bytes(), d, n) for n, (d, _) in LIBROS.items()}

    def test_dem_local_24_horas(self):
        for name, (day, _) in LIBROS.items():
            with self.subTest(name):
                plan = self.planes[name]
                self.assertEqual(plan["file"], name)
                self.assertEqual(len(plan["hours"]), 24)
                for h, row in enumerate(plan["hours"]):
                    self.assertAlmostEqual(row["local"], self.ref[day.isoformat(), h], delta=0.01)

    def test_listas_de_merito_cubren_el_dia(self):
        for name, plan in self.planes.items():
            with self.subTest(name):
                horas = [h for g in plan["groups"] for h in range(g["start"], g["end"] + 1)]
                self.assertEqual(horas, list(range(24)))
                self.assertTrue(all(g["units"] and set(g) == {"label", "start", "end", "units"} for g in plan["groups"]))

    def test_libros_vigentes_sin_avisos(self):
        for name in ("WEB28112026V1.xlsx", "WEB29112026V1.xlsx"):
            self.assertNotIn("avisos", self.planes[name])

    def test_od_en_intercambio(self):
        plan = self.planes["WEB22112026V1.xlsx"]
        self.assertEqual(plan["avisos"], ["MEX-I marcado OD (oferta disponible, sin intercambio programado) "
                                          "en 06:00-16:59; se toma 0 MW."])
        self.assertEqual([h["mex"] for h in plan["hours"][6:17]], [0.] * 11)
        self.assertEqual(plan["hours"][0]["mex"], -120.)
        self.assertAlmostEqual(plan["hours"][5]["mex"], -60.)

    def test_ldm_sin_horario_usa_bandas_de_poe(self):
        plan = self.planes["WEB03012026V1.xlsx"]
        self.assertEqual([(g["label"], g["start"], g["end"]) for g in plan["groups"]],
                         [("Demanda mínima", 0, 5), ("Demanda media", 6, 17),
                          ("Demanda máxima", 18, 21), ("Demanda mínima", 22, 23)])
        self.assertEqual(plan["groups"][0]["units"], plan["groups"][3]["units"])
        self.assertIn("columna BANDA de POE", plan["avisos"][0])

    def test_rotulos_ldm_sueltos(self):
        plan = self.planes["WEB24082026.xlsx"]
        self.assertEqual([(g["start"], g["end"]) for g in plan["groups"]],
                         [(0, 5), (6, 9), (10, 12), (13, 17), (18, 20), (21, 22), (23, 23)])
        self.assertEqual(plan["avisos"], ["LDM: 6 rótulo(s) sin lista debajo; se ignoran."])

    def test_fecha_erronea(self):
        name = "WEB28112026V1.xlsx"
        with self.assertRaisesRegex(ValueError, "fecha"):
            parse_plan((EJEMPLOS / name).read_bytes(), LIBROS[name][0] + timedelta(days=1), name)

    def test_libro_sin_hoja_programa(self):
        book = Workbook()
        book.active.title = "LDM"
        book.create_sheet("POE")
        raw = BytesIO()
        book.save(raw)
        with self.assertRaisesRegex(ValueError, "PROGRAMA"):
            parse_plan(raw.getvalue(), date(2026, 11, 28), "sin_programa.xlsx")

    def test_dem_local_no_numerico_rechaza(self):
        from openpyxl import load_workbook
        name = "WEB22112026V1.xlsx"
        book = load_workbook(EJEMPLOS / name)
        sheet = book["PROGRAMA"]
        col = next(c.column for c in sheet[11] if str(c.value).strip().upper() == "LOCAL")
        sheet.cell(row=25, column=col).value = "OD"
        raw = BytesIO()
        book.save(raw)
        with self.assertRaises(ValueError):
            parse_plan(raw.getvalue(), LIBROS[name][0], name)

    def test_archivo_no_excel(self):
        with self.assertRaises(ValueError):
            parse_plan(b"<html>404</html>", date(2026, 11, 28), "WEB28112026.xlsx")

if __name__ == "__main__":
    unittest.main()
