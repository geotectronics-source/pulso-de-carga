"""Pruebas del retador Ridge v2 en modo sombra."""
import csv, hashlib, json, os, tempfile, unittest
from datetime import date
from pathlib import Path
from unittest.mock import patch

import ridge_v2
import service
from engine import FIELDS, ROOT

CASO = ROOT / "entrenamiento" / "resultados" / "ridge_v2_caso.json"
PRUEBA = ROOT / "entrenamiento" / "candidatos" / "ridge_v2" / "ridge_v2_prueba.json"


def demo():
    return json.loads((ROOT / "dist" / "demo.js").read_text().split("=", 1)[1].rstrip(";\n"))


class Inferencia(unittest.TestCase):
    def test_reproduce_el_entrenamiento(self):
        """La inferencia del servicio da exactamente la predicción de prueba del script."""
        caso = json.loads(CASO.read_text(encoding="utf8"))
        pesos = json.loads(PRUEBA.read_text(encoding="utf8"))
        past = {int(k): tuple(v) for k, v in caso["past"].items()}
        state = {k: caso[k] for k in ("date", "previous", "readings", "program")}
        curva = ridge_v2.sombra(state, caso["cut"], caso["plan"], past.__getitem__, pesos, ridge_v2.feriados())
        self.assertEqual(curva, caso["esperado"])
        self.assertEqual(len(curva), 48 - caso["cut"])
        sin_plan = ridge_v2.sombra(state, caso["cut"], None, past.__getitem__, pesos, ridge_v2.feriados())
        self.assertEqual(sin_plan[:24 - caso["cut"]], curva[:24 - caso["cut"]])
        self.assertTrue(all(v is None for v in sin_plan[24 - caso["cut"]:]))

    def test_no_usa_lecturas_futuras(self):
        """Con las horas posteriores al último cierre presentes y absurdas, la curva no cambia; y si una
        variable pidiera una hora posterior al cierre, la guarda de la inferencia lo impide."""
        caso = json.loads(CASO.read_text(encoding="utf8"))
        pesos = json.loads(PRUEBA.read_text(encoding="utf8"))
        past = {int(k): tuple(v) for k, v in caso["past"].items()}
        state = {k: caso[k] for k in ("date", "previous", "program")}
        futuro = dict(actual=9999.0, program=1.0, temperature=99.0, cloud=99.0, radiation=9999.0, wind=99.0)
        state["readings"] = caso["readings"] + [futuro] * (24 - caso["cut"])
        curva = ridge_v2.sombra(state, caso["cut"], caso["plan"], past.__getitem__, pesos, ridge_v2.feriados())
        self.assertEqual(curva, caso["esperado"])
        with patch.object(ridge_v2, "variables", lambda recent, dev, *resto: dev(resto[-1])), \
                self.assertRaisesRegex(ValueError, "posterior al último cierre"):            # resto[-1]: la hora objetivo
            ridge_v2.sombra(state, caso["cut"], caso["plan"], past.__getitem__, pesos, ridge_v2.feriados())

    def test_feriados_reproducen_el_historico(self):
        dias = ridge_v2.feriados()
        with open(ROOT / "historico.csv", encoding="utf-8-sig", newline="") as f:
            for i, r in enumerate(csv.DictReader(f)):
                esperado = float(r["es_fin_semana"] == "1" or r["es_feriado"] == "1")
                self.assertEqual(ridge_v2.libre(i, dias), esperado, (r["date"], r["hour"]))

    def test_pesos_en_sombra_coinciden_con_los_datos(self):
        pesos = ridge_v2.load()
        self.assertEqual(tuple(pesos["variables"]), ridge_v2.VARIABLES)
        self.assertEqual(pesos["datos_sha256"], hashlib.sha256((ROOT / "historico.csv").read_bytes()).hexdigest())
        self.assertEqual(sorted(map(int, pesos["hoy"])), list(range(1, 25)))
        self.assertEqual(sorted(map(int, pesos["manana"])), list(range(2, 49)))


class Servicio(unittest.TestCase):
    def jornada(self):
        d = demo()
        day = date.fromisoformat(d["date"])
        prev = {k: d["previous"][k] for k in ("program",) + FIELDS}
        service.setup()
        service.opening(day, service.Opening(program=d["program"], previous=prev, simulated=True))
        for i in range(24):
            for plan in d.get("next_plans", []):
                if int(plan["received_at"][11:13]) == i:
                    service.next_program(day, service.NextPlan(**plan))
            service.observe(day, i, service.Reading(**{k: d["readings"][i][k] for k in FIELDS}))
        return d, day, service.view(day)

    def test_sombra_no_cambia_lo_oficial(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(service, "DB", Path(tmp) / "t.db"), \
                patch.dict(os.environ, {"WA_ENABLED": "false"}):
            d, day, state = self.jornada()
            self.assertEqual(state["forecasts"], d["forecasts"])
            for issue in state["next_issues"]:
                self.assertNotIn(ridge_v2.NOMBRE, issue["models"])       # el tablero no la ve
                curva = issue["sombra"][ridge_v2.NOMBRE]
                self.assertEqual(len(curva), 48 - issue["cut"])
                self.assertTrue(all(isinstance(v, float) for v in curva[:24 - issue["cut"]]))
                self.assertEqual(curva[24 - issue["cut"]] is None, issue["corrected"] is None)
            reporte = service.shadow_report(day)
            hoy = reporte["por_dia"][str(day)]["hoy"]
            self.assertEqual(hoy["n"], 300)                              # 24 + 23 + … + 1 horas
            self.assertEqual(reporte["por_dia"][str(day)]["siguiente"]["n"], 24)
            self.assertIsNotNone(hoy["mae_sombra_mw"])

    def test_un_fallo_de_la_sombra_no_detiene_la_emision(self):
        def roto():
            raise RuntimeError("pesos ilegibles")
        with tempfile.TemporaryDirectory() as tmp, patch.object(service, "DB", Path(tmp) / "t.db"), \
                patch.dict(os.environ, {"WA_ENABLED": "false"}), patch.object(service, "shadow_model", roto):
            d, day, state = self.jornada()
            self.assertEqual(state["forecasts"], d["forecasts"])
            self.assertTrue(all("pesos ilegibles" in i["sombra"]["error"] for i in state["next_issues"]))


if __name__ == "__main__":
    unittest.main()
