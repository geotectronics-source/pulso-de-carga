"""Persistencia amortiguada (entrenamiento/persistencia.py): la referencia ingenua de la tabla comparativa.

Sin red: usa el histórico versionado y el resultado guardado en entrenamiento/resultados/persistencia.json."""
import json
import sys
import unittest
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / "entrenamiento"))

import persistencia as PA  # noqa: E402
import protocolo as P  # noqa: E402


def _sintetico(n=P.WARMUP + 240, razon=0.8):
    """Serie en la que el desvío real − programa decae exactamente con ``razon`` cada hora."""
    programa = 1500.0 + 100.0 * np.sin(np.arange(n) / 4.0)
    desvio = 5000.0 * razon ** (np.arange(n) % 96)          # se reinicia cada 4 días para no anularse
    desvio[np.arange(n) % 96 == 0] = 5000.0
    real = programa + desvio
    cero = np.zeros(n)
    return P.Datos([], np.array([""] * n), real, programa, cero, np.zeros((4, n)), np.full(n, np.nan), "sintetico")


class Definicion(unittest.TestCase):
    def test_phi_recupera_el_decaimiento_y_no_usa_pares_sin_programa(self):
        d = _sintetico()
        pr = P.pares(d.n)
        # Solo pares que no cruzan un reinicio del desvío: ahí el objetivo es razon^lead · último desvío.
        limpio = (pr.last % 96) + pr.lead < 96
        phi = PA.ajustar(d, pr, limpio)
        for lead in (1, 2, 12, 48):
            self.assertAlmostEqual(phi[lead], 0.8 ** lead, places=9)
        e = PA.error(d, pr, phi)
        self.assertTrue(np.isnan(e[~pr.plan]).all())             # sin programa no pronostica
        self.assertLess(np.abs(e[pr.plan & limpio]).max(), 1e-6)

    def test_el_pronostico_solo_usa_el_ultimo_cierre_y_el_programa(self):
        d = P.cargar()
        pr = P.pares(d.n)
        phi = PA.ajustar(d, pr, P.bloque(pr, P.TEST)[0])
        e = PA.error(d, pr, phi)
        k = int(np.flatnonzero(pr.plan & (pr.lead == 5) & (pr.origin == P.index("2026-11-10") + 9))[0])
        esperado = d.program[pr.target[k]] + phi[5] * (d.actual[pr.last[k]] - d.program[pr.last[k]])
        self.assertAlmostEqual(e[k] + d.actual[pr.target[k]], esperado, places=9)


class SinFuga(unittest.TestCase):
    def test_los_phi_de_la_prueba_no_ven_noviembre(self):
        d = P.cargar()
        pr = P.pares(d.n)
        tr, _ = P.bloque(pr, P.TEST)
        phi = PA.ajustar(d, pr, tr)
        corte = P.index("2026-11-01")
        self.assertLess(pr.target[tr].max(), corte)
        alterado = P.Datos(d.rows, d.dates, d.actual.copy(), d.program, d.holiday, d.climate, d.week, d.sha256)
        alterado.actual[corte:] += 500.0                          # cambiar lo posterior al corte no mueve los φ
        np.testing.assert_array_equal(PA.ajustar(alterado, pr, tr), phi)
        self.assertTrue(((phi[1:] > 0) & (phi[1:] < 1)).all())    # amortigua: nunca amplifica ni invierte
        self.assertGreater(phi[1], phi[2])
        self.assertGreater(phi[2], phi[6])


class Resultado(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.guardado = json.loads(PA.RESULTADO.read_text(encoding="utf8"))
        cls.calculado = PA.calcular(con_controles=False)

    def test_el_resultado_guardado_coincide_con_el_recalculo(self):
        for clave in ("modelo", "rol", "definicion", "datos", "phi", "metricas"):
            self.assertEqual(self.guardado[clave], self.calculado[clave], clave)
        self.assertEqual(self.guardado["referencias"]["prueba"]["AMM / mediana"],
                         self.calculado["referencias"]["prueba"]["AMM / mediana"])

    def test_mismos_pares_que_los_demas_modelos(self):
        prueba = self.guardado["metricas"]["prueba"]
        self.assertEqual([prueba[s]["n"] for s in PA.SCOPES], [744, 9300, 17856])
        self.assertEqual(self.guardado["metricas"]["validacion"]["acumulada"]["hoy"]["n"], 45000)
        self.assertAlmostEqual(self.guardado["referencias"]["prueba"]["AMM / mediana"]["siguiente"]["mae"], 48.89, places=2)

    def test_controles_y_lectura(self):
        ref = self.guardado["referencias"]["prueba"]
        for (nombre, escenario), mae in P.REFERENCIAS_MAE.items():
            if nombre in ref and escenario in ref[nombre]:
                self.assertAlmostEqual(ref[nombre][escenario]["mae"], mae, places=2)
        prueba = self.guardado["metricas"]["prueba"]
        aporte = self.guardado["aporte_de_ridge_sobre_la_persistencia_mw"]
        for s in PA.SCOPES:
            self.assertAlmostEqual(aporte[s], ref["Ridge"][s]["mae"] - prueba[s]["mae"], places=4)
            self.assertLess(prueba[s]["mae"], ref["AMM / mediana"][s]["mae"])     # mejora al programa del AMM
        dm = self.guardado["diebold_mariano_prueba"]
        self.assertEqual(sorted(dm), ["vs_amm", "vs_lightgbm", "vs_ridge", "vs_sarimax"])
        self.assertEqual(dm["vs_ridge"]["hoy"]["jornadas"], 31)
        self.assertGreater(dm["vs_ridge"]["siguiente"]["p_valor_hln"], 0.05)      # Ridge no la supera con evidencia


if __name__ == "__main__":
    unittest.main()
