"""Pruebas del ElasticNet de 2.º grado: comparador a la vista (no es la curva oficial)."""
import hashlib, json, math, os, tempfile, unittest
from datetime import date, timedelta
from pathlib import Path
from unittest.mock import patch

from fastapi import HTTPException

import elastic_net
import ridge_v2
import service
from engine import FIELDS, ROOT
from test_cierre_horario import D29, PLANES, t
from test_medianoche import D30, HORA_23, Medianoche, plan_d30

CASO = ROOT / "entrenamiento" / "resultados" / "elasticnet_caso.json"
PRUEBA = ROOT / "entrenamiento" / "candidatos" / "elasticnet" / "elasticnet_prueba.json"
RESULTADO = ROOT / "entrenamiento" / "resultados" / "elasticnet.json"


def demo():
    return json.loads((ROOT / "dist" / "demo.js").read_text().split("=", 1)[1].rstrip(";\n"))


def caso():
    c = json.loads(CASO.read_text(encoding="utf8"))
    past = {int(k): tuple(v) for k, v in c["past"].items()}
    return c, {k: c[k] for k in ("date", "previous", "readings", "program")}, past


class Inferencia(unittest.TestCase):
    def test_reproduce_el_entrenamiento(self):
        """La inferencia del servicio (sin scikit-learn) da la predicción de prueba del script."""
        c, state, past = caso()
        pesos = json.loads(PRUEBA.read_text(encoding="utf8"))
        curva = elastic_net.curva(state, c["cut"], c["plan"], past.__getitem__, pesos, elastic_net.feriados())
        self.assertEqual(curva, c["esperado"])
        self.assertEqual(len(curva), 48 - c["cut"])
        self.assertTrue(all(isinstance(v, float) for v in curva))
        sin_plan = elastic_net.curva(state, c["cut"], None, past.__getitem__, pesos, elastic_net.feriados())
        self.assertEqual(sin_plan[:24 - c["cut"]], curva[:24 - c["cut"]])
        self.assertTrue(all(v is None for v in sin_plan[24 - c["cut"]:]))

    def test_no_usa_lecturas_futuras(self):
        """Con las horas posteriores al último cierre presentes y absurdas, la curva no cambia; y si una
        variable pidiera una hora posterior al cierre, la guarda de la inferencia lo impide."""
        c, state, past = caso()
        pesos = json.loads(PRUEBA.read_text(encoding="utf8"))
        futuro = dict(actual=9999.0, program=1.0, temperature=99.0, cloud=99.0, radiation=9999.0, wind=99.0)
        state["readings"] = c["readings"] + [futuro] * (24 - c["cut"])
        curva = elastic_net.curva(state, c["cut"], c["plan"], past.__getitem__, pesos, elastic_net.feriados())
        self.assertEqual(curva, c["esperado"])
        with patch.object(elastic_net, "variables", lambda recent, dev, *resto: dev(resto[-1])), \
                self.assertRaisesRegex(ValueError, "posterior al último cierre"):            # resto[-1]: la hora objetivo
            elastic_net.curva(state, c["cut"], c["plan"], past.__getitem__, pesos, elastic_net.feriados())

    def test_sin_historia_no_inventa(self):
        """Si falta la historia (desvíos de 7 días o mediana de 4 semanas) la hora queda sin valor."""
        c, state, _ = caso()
        pesos = json.loads(PRUEBA.read_text(encoding="utf8"))
        nan = float("nan")
        curva = elastic_net.curva(state, c["cut"], c["plan"], lambda i: (nan, nan), pesos, elastic_net.feriados())
        self.assertEqual(len(curva), 48 - c["cut"])
        self.assertTrue(all(v is None for v in curva))

    def test_un_dia_sin_programa_no_apaga_el_modelo(self):
        """En vivo puede faltar el programa (o el real) de un día reciente: el sesgo de 7 días se promedia
        con los días conocidos. Con menos de 4 días conocidos la hora queda sin valor."""
        c, state, past = caso()
        pesos = json.loads(PRUEBA.read_text(encoding="utf8"))
        start = (date.fromisoformat(c["date"]) - elastic_net.EPOCH).days * 24
        nan = float("nan")

        def sin_dias(*dias):          # días anteriores (1 = ayer) sin programa
            huecos = {i for d in dias for i in range(start - 24 * d, start - 24 * (d - 1))}
            return lambda i: (past[i][0], nan) if i in huecos else past[i]

        completa = elastic_net.curva(state, c["cut"], c["plan"], past.__getitem__, pesos, elastic_net.feriados())
        self.assertEqual(completa, c["esperado"])
        for dias in ((2,), (1,), (2, 3, 4)):
            curva = elastic_net.curva(state, c["cut"], c["plan"], sin_dias(*dias), pesos, elastic_net.feriados())
            self.assertTrue(all(isinstance(v, float) for v in curva), dias)
            self.assertNotEqual(curva, completa)
            self.assertLess(max(abs(a - b) for a, b in zip(curva, completa)), 60, dias)      # MW: sigue siendo razonable
        pocos = elastic_net.curva(state, c["cut"], c["plan"], sin_dias(2, 3, 4, 5), pesos, elastic_net.feriados())
        # Las horas de hoy posteriores al corte usan ayer..hace 7 días (3 conocidos): sin valor. Las de hoy ya
        # cerradas a esa hora no existen en la curva; mañana usa hoy..hace 6 días para las horas ya cerradas.
        self.assertTrue(any(v is None for v in pocos))

    def test_variables_en_el_orden_declarado(self):
        c, state, past = caso()
        dias = elastic_net.feriados()
        start = (date.fromisoformat(c["date"]) - elastic_net.EPOCH).days * 24
        last = start + c["cut"] - 1
        target = start + 17                                              # 17:00–18:00 de un día hábil

        def dev(i):
            a, p = (state["readings"][i - start]["actual"], state["readings"][i - start]["program"]) \
                if i >= start else past[i]
            return a / p - 1

        x = elastic_net.variables(state["readings"][-1], dev, 1500.0, elastic_net.libre(target, dias),
                                  state["program"][17], last, target)
        v = dict(zip(elastic_net.VARIABLES, x, strict=True))
        self.assertEqual(len(x), 23)
        self.assertEqual((v["es_05h"], v["es_06h"], v["es_17h"], v["es_18h"]), (0.0, 0.0, 1.0, 0.0))
        self.assertEqual((v["luz_05h"], v["luz_06h"], v["luz_18h"]), (0.0, 0.0, 0.0))
        self.assertAlmostEqual(v["luz_17h"], elastic_net.luz(target) - 0.5)
        self.assertAlmostEqual(v["mediana4s_rel"], 1500.0 / state["program"][17] - 1)
        self.assertAlmostEqual(v["desvio_misma_hora"], dev(target - 24))
        self.assertAlmostEqual(v["sesgo_7d"], sum(dev(target - 24 * j) for j in range(1, 8)) / 7)
        self.assertAlmostEqual(v["hora_sin"], math.sin(2 * math.pi * 17 / 24))

    def test_sol_de_guatemala(self):
        """Salida y puesta en los extremos del año (hora de Guatemala) y fracción de luz por hora."""
        salida, puesta = elastic_net.sol(date(2026, 6, 15))
        self.assertAlmostEqual(salida, 5 + 32 / 60, delta=0.05)          # 05:32
        self.assertAlmostEqual(puesta, 18 + 32 / 60, delta=0.05)         # 18:32
        salida, puesta = elastic_net.sol(date(2026, 11, 21))
        self.assertAlmostEqual(puesta, 17.5, delta=0.05)                 # 17:30, la más temprana del año
        base = (date(2026, 11, 21) - elastic_net.EPOCH).days * 24
        self.assertEqual(elastic_net.luz(base + 12), 1.0)
        self.assertEqual(elastic_net.luz(base + 2), 0.0)
        self.assertAlmostEqual(elastic_net.luz(base + 17), puesta - 17)
        self.assertEqual(elastic_net.luz(base + 18), 0.0)

    def test_pesos_en_sombra_coinciden_con_los_datos(self):
        pesos = elastic_net.load()
        self.assertEqual(tuple(pesos["variables"]), elastic_net.VARIABLES)
        self.assertEqual(pesos["datos_sha256"], hashlib.sha256((ROOT / "historico.csv").read_bytes()).hexdigest())
        self.assertEqual(sorted(map(int, pesos["hoy"])), list(range(1, 25)))
        self.assertEqual(sorted(map(int, pesos["manana"])), list(range(2, 49)))
        for k in ("hoy", "manana"):
            for lead, m in pesos[k].items():
                self.assertEqual((len(m["media"]), len(m["escala"])), (23, 23), (k, lead))
                self.assertTrue(m["terminos"], (k, lead))
                for j, kk, centro, escala, coef in m["terminos"]:
                    self.assertTrue(0 <= j < 23 and -1 <= kk < 23 and escala > 0 and coef != 0, (k, lead))
                    self.assertTrue(m["escala"][j] > 0 and (kk < 0 or m["escala"][kk] > 0), (k, lead))

    def test_evidencia_coherente(self):
        """El resultado versionado: selección solo con validación, controles e inferencia verificada."""
        r = json.loads(RESULTADO.read_text(encoding="utf8"))
        pesos = json.loads(PRUEBA.read_text(encoding="utf8"))
        self.assertTrue(r["verificacion_inferencia"]["coincide"])
        self.assertEqual(r["verificacion_inferencia"]["diferencias"], 0)
        self.assertEqual(r["metricas"]["prueba"], pesos["metricas_prueba"])
        ridge = r["referencias"]["ridge_produccion"]["prueba"]            # control: las cifras publicadas
        self.assertEqual([round(ridge[s]["mae"], 2) for s in ("siguiente", "hoy", "manana_programa")],
                         [29.19, 43.73, 46.34])
        self.assertEqual(round(r["referencias"]["lightgbm_produccion"]["prueba"]["manana_programa"]["mae"], 2), 41.79)
        for k in ("hoy", "manana"):
            mejor = min(r["rejilla_validacion"][k], key=lambda f: f["mae_validacion"])
            self.assertEqual((mejor["l1_ratio"], mejor["alpha"]), (r["elegido"][k]["l1_ratio"], r["elegido"][k]["alpha"]))
            self.assertEqual(pesos["configuracion"][k]["alpha"], r["elegido"][k]["alpha"])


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

    def test_comparador_a_la_vista_no_cambia_lo_oficial(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(service, "DB", Path(tmp) / "t.db"), \
                patch.dict(os.environ, {"WA_ENABLED": "false"}):
            d, day, state = self.jornada()
            self.assertEqual(state["forecasts"], d["forecasts"])
            for issue, original in zip(state["next_issues"], d["next_issues"], strict=True):
                self.assertEqual(list(issue["models"]), ["SARIMAX", "LightGBM", elastic_net.NOMBRE])   # el tablero la ve
                self.assertEqual(set(issue["sombra"]), {ridge_v2.NOMBRE})                               # Ridge v2 sigue oculto
                self.assertEqual({k: v for k, v in issue["models"].items() if k != elastic_net.NOMBRE}, original["models"])
                self.assertEqual(issue["corrected"], original["corrected"])
                curva = issue["models"][elastic_net.NOMBRE]
                self.assertEqual(len(curva), 48 - issue["cut"])
                self.assertTrue(all(isinstance(v, float) for v in curva[:24 - issue["cut"]]))
                self.assertEqual(curva[24 - issue["cut"]] is None, issue["corrected"] is None)
            reporte = service.shadow_report(day, elastic_net.NOMBRE)
            self.assertEqual(reporte["modelo"], elastic_net.NOMBRE)
            self.assertEqual(reporte["modelos"], [ridge_v2.NOMBRE, elastic_net.NOMBRE])
            self.assertIn("comparador", reporte["rol"])
            self.assertEqual(reporte["jornadas_en_vivo"], [])
            self.assertEqual(reporte["metricas_prueba"]["hoy"]["n"], 9300)
            hoy = reporte["por_dia"][str(day)]["hoy"]
            self.assertEqual(hoy["n"], 300)                              # 24 + 23 + … + 1 horas
            self.assertEqual(reporte["por_dia"][str(day)]["siguiente"]["n"], 24)
            self.assertIsNotNone(hoy["mae_sombra_mw"])
            otro = service.shadow_report(day)                            # por omisión, Ridge v2
            self.assertEqual(otro["modelo"], ridge_v2.NOMBRE)
            self.assertIn("sombra", otro["rol"])
            self.assertEqual(otro["por_dia"][str(day)]["hoy"]["mae_oficial_mw"], hoy["mae_oficial_mw"])
            self.assertNotEqual(otro["por_dia"][str(day)]["hoy"]["mae_sombra_mw"], hoy["mae_sombra_mw"])
            with self.assertRaises(HTTPException) as error:
                service.shadow_report(day, "Otro")
            self.assertEqual(error.exception.status_code, 422)

    def test_una_jornada_en_vivo_no_borra_la_de_la_api_del_dia_siguiente(self):
        """El real de mañana de una jornada en vivo no reemplaza la jornada ingresada por la API ese día."""
        with tempfile.TemporaryDirectory() as tmp, patch.object(service, "DB", Path(tmp) / "t.db"), \
                patch.dict(os.environ, {"WA_ENABLED": "false"}):
            d, day, state = self.jornada()
            antes = service.shadow_report(day, elastic_net.NOMBRE)["por_dia"][str(day)]
            ayer = str(day - timedelta(days=1))
            evento = dict(cut=0, issued=f"{ayer}T00:05:00-06:00", models={})
            with service.connect() as db:                                # una emisión en vivo del día anterior
                db.execute("INSERT INTO live_issue VALUES(?,?,?,?,?,?)",
                           (ayer, 0, "x", evento["issued"], json.dumps(evento), json.dumps([1500.0] * 48)))
            reporte = service.shadow_report(None, elastic_net.NOMBRE)
            self.assertEqual(reporte["jornadas_en_vivo"], [ayer])
            self.assertIn(str(day), reporte["por_dia"])
            self.assertEqual(reporte["por_dia"][str(day)], antes)
            self.assertEqual(antes["hoy"]["n"], 300)
            self.assertEqual(service.shadow_report(day, elastic_net.NOMBRE)["por_dia"][str(day)], antes)

    def test_el_real_de_manana_en_vivo_es_el_del_amm_aunque_haya_jornada_api(self):
        """Con una jornada API (simulada) el día siguiente, «mañana con programa» de la jornada en vivo se
        mide contra el DEM SNI congelado del AMM, en /api/sombra y en el desempeño del panel."""
        import operacion_api
        import panel_api
        with tempfile.TemporaryDirectory() as tmp, patch.object(service, "DB", Path(tmp) / "t.db"), \
                patch.dict(os.environ, {"WA_ENABLED": "false"}):
            d, day, state = self.jornada()                               # jornada API del día D+1
            ayer = str(day - timedelta(days=1))
            evento = dict(cut=10, issued=f"{ayer}T10:05:00-06:00", models={elastic_net.NOMBRE: [1490.0] * 38},
                          corrected=[1500.0] * 24)
            with service.connect() as db:                                # emisión en vivo del día D a las 10
                db.execute("INSERT INTO live_issue VALUES(?,?,?,?,?,?)",
                           (ayer, 10, "x", evento["issued"], json.dumps(evento), json.dumps([1500.0] * 38)))
            amm = lambda db, dia, plan=None: {str(h): {"real": 1500.0} for h in range(24)}  # noqa: E731
            with patch.object(operacion_api, "cierres_de", amm):
                with service.connect() as db:
                    states, vivos = service.jornadas_evaluables(db)
                self.assertEqual([x["actual"] for x in states[str(day)]["readings"]], [x["actual"] for x in d["readings"]])
                fila = panel_api.desempeno(states, vivos, {elastic_net.NOMBRE: "comparador"})[0]
                sombra = service.shadow_report(None, elastic_net.NOMBRE)
            for manana in (fila["acumulado"]["manana_programa"], sombra["acumulado"]["manana_programa"]):
                self.assertEqual(manana["n"], 24)
                self.assertEqual(manana["mae_oficial_mw"], 0.0)               # oficial 1500 = real del AMM
            self.assertEqual(sombra["por_dia"][ayer]["manana_programa"]["n"], 24)
            self.assertIn(str(day), sombra["por_dia"])                    # la jornada API sigue en la lista

    def test_un_fallo_del_elasticnet_no_detiene_la_emision_ni_a_los_demas(self):
        def roto(root=None):
            raise RuntimeError("pesos ilegibles")
        with tempfile.TemporaryDirectory() as tmp, patch.object(service, "DB", Path(tmp) / "t.db"), \
                patch.dict(os.environ, {"WA_ENABLED": "false"}), patch.object(elastic_net, "pesos_de", roto), \
                self.assertLogs("pulso.elasticnet", level="ERROR") as registro:
            d, day, state = self.jornada()
            self.assertEqual(state["forecasts"], d["forecasts"])
            for issue, original in zip(state["next_issues"], d["next_issues"], strict=True):
                self.assertEqual(issue["models"], original["models"])    # SARIMAX y LightGBM, intactos
                self.assertEqual(len(issue["sombra"][ridge_v2.NOMBRE]), 48 - issue["cut"])
            self.assertTrue(all("pesos ilegibles" in linea for linea in registro.output))
            self.assertEqual(service.versiones()["comparadores"], ["SARIMAX", "LightGBM"])

    def test_api_modelos_dice_el_papel_de_cada_modelo(self):
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("PULSO_RELEASES_DIR", None)
            m = service.versiones()
        self.assertEqual((m["origen"], m["seleccion"], m["oficial"]), ("archivos locales", None, "Ridge"))
        self.assertEqual(m["comparadores"], ["SARIMAX", "LightGBM", elastic_net.NOMBRE])
        self.assertEqual(m["retadores"], [ridge_v2.NOMBRE])
        with patch.object(elastic_net, "pesos_de", lambda root=None: None):
            self.assertEqual(service.versiones()["comparadores"], ["SARIMAX", "LightGBM"])

    def test_sin_pesos_el_servicio_sigue_igual(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(service, "DB", Path(tmp) / "t.db"), \
                patch.dict(os.environ, {"WA_ENABLED": "false"}), patch.object(elastic_net, "pesos_de", lambda root=None: None):
            d, day, state = self.jornada()
            self.assertEqual(state["forecasts"], d["forecasts"])
            self.assertEqual([i["models"] for i in state["next_issues"]], [i["models"] for i in d["next_issues"]])


class EnVivo(Medianoche):
    """Ruta en vivo (pronostico_vivo.make_live, la del cierre horario): el ElasticNet va en «models» de
    cada emisión, Ridge v2 en «sombra», y /api/sombra los compara con la curva oficial usando el DEM SNI
    congelado por el cierre."""

    def test_emision_en_vivo_y_evaluacion_con_cierres(self):
        with patch.dict(PLANES, {D30: plan_d30()}):                       # programa de mañana ya recibido
            self.cierre(HORA_23, t(D29, 0))
            for h in range(3):                                            # cierran 00, 01 y 02 h; emiten los cortes 1 a 3
                self.cierre(f"2026-11-29T{h:02d}", t(D29, h + 1))        # las cinco etapas: «reportar» congela el cierre
        e0 = self.emision(D29, 0)
        modelos = e0["evento"]["models"]
        self.assertEqual(list(modelos), ["SARIMAX", "LightGBM", elastic_net.NOMBRE])
        self.assertEqual(len(modelos[elastic_net.NOMBRE]), 48)
        self.assertTrue(all(isinstance(v, float) for v in modelos[elastic_net.NOMBRE]))
        self.assertEqual(len(e0["evento"]["sombra"][ridge_v2.NOMBRE]), 48)
        self.assertNotIn(ridge_v2.NOMBRE, modelos)                        # Ridge v2 sigue sin mostrarse

        reporte = service.shadow_report(None, elastic_net.NOMBRE)
        self.assertEqual(reporte["jornadas_en_vivo"], ["2026-11-29"])
        dia = reporte["por_dia"]["2026-11-29"]
        self.assertEqual((dia["siguiente"]["n"], dia["hoy"]["n"]), (3, 6))    # cortes 0–2 con 3, 2 y 1 horas cerradas
        self.assertEqual(dia["manana_programa"]["n"], 0)                      # mañana aún no cierra
        reales = {f["hora"]: json.loads(f["valores"])["demanda_local_observada"]
                  for f in self.filas("SELECT hora,valores FROM cierre WHERE dia=?", ("2026-11-29",))}
        oficial = sombra = 0.0
        for cut in range(3):
            e = self.emision(D29, cut)
            real = reales[cut]
            oficial += abs(e["curva"][0] - real)
            sombra += abs(e["evento"]["models"][elastic_net.NOMBRE][0] - real)
        self.assertEqual(dia["siguiente"]["mae_oficial_mw"], round(oficial / 3, 2))
        self.assertEqual(dia["siguiente"]["mae_sombra_mw"], round(sombra / 3, 2))
        self.assertEqual(reporte["acumulado"]["hoy"]["n"], 6)
        ridge2 = service.shadow_report(None, ridge_v2.NOMBRE)                 # el retador en sombra también se mide
        self.assertEqual(ridge2["por_dia"]["2026-11-29"]["hoy"]["n"], 6)
        self.assertEqual(ridge2["por_dia"]["2026-11-29"]["hoy"]["mae_oficial_mw"], dia["hoy"]["mae_oficial_mw"])
        # Con 3 horas cerradas no hay jornada completa: el criterio de promoción no se cumple.
        criterio = reporte["criterio_promocion"]
        self.assertEqual((criterio["jornadas_completas"], criterio["minimo_jornadas"], criterio["cumple"]), (0, 14, False))


class CriterioDePromocion(unittest.TestCase):
    """ridge_v2.criterio: 14 jornadas completas, «resto de hoy» mejor con p < 0.05 y nada peor por más de 1 MW."""

    @staticmethod
    def dias(n, ventaja_hoy, manana=0.0, cortes=24):
        completo = sum(range(25 - cortes, 25))                     # pares de «resto de hoy» de los últimos cortes
        out = {}
        for i in range(n):
            dif = ventaja_hoy + (1.5 if i % 2 else -1.5)          # diferencia de MAE del día, en MW
            out[f"2026-12-{7 + i:02d}"] = {
                "siguiente": dict(n=cortes, oficial=cortes * 30.0, sombra=cortes * (30.0 + ventaja_hoy)),
                "hoy": dict(n=completo, oficial=completo * 40.0, sombra=completo * (40.0 + dif)),
                "manana_programa": dict(n=576, oficial=576 * 45.0, sombra=576 * (45.0 + manana))}
        return out

    def test_t_de_student(self):
        self.assertAlmostEqual(ridge_v2._t_acumulada(1.7709, 13), 0.95, places=4)      # valor de tablas
        self.assertAlmostEqual(ridge_v2._t_acumulada(-2.6503, 13), 0.01, places=4)
        self.assertEqual(ridge_v2._t_acumulada(0.0, 5), 0.5)

    def test_cumple_con_14_jornadas_mejores(self):
        c = ridge_v2.criterio(self.dias(14, -4.0))
        self.assertEqual((c["jornadas_completas"], c["diferencia_mw"]["hoy"]), (14, -4.0))
        self.assertLess(c["dm_p_unilateral_hoy"], 0.05)
        self.assertTrue(c["cumple"])

    def test_jornada_en_vivo_sin_el_corte_de_medianoche(self):
        """En vivo el corte 00:00 no se emite (el real de las 23 h llega tarde): 23 cortes son una jornada."""
        c = ridge_v2.criterio(self.dias(14, -4.0, cortes=23))
        self.assertEqual((c["jornadas_completas"], c["minimo_cortes_por_jornada"], c["cumple"]), (14, 18, True))
        self.assertEqual(ridge_v2.criterio(self.dias(14, -4.0, cortes=18))["jornadas_completas"], 14)
        import deriva
        self.assertEqual(ridge_v2.MIN_CORTES_JORNADA, deriva.MIN_HORAS_DIA)                # una sola regla de día completo

    def test_no_cumple(self):
        self.assertFalse(ridge_v2.criterio(self.dias(13, -4.0))["cumple"])                 # faltan jornadas
        peor = ridge_v2.criterio(self.dias(14, 4.0))                                       # es peor que el oficial
        self.assertGreater(peor["dm_p_unilateral_hoy"], 0.95)
        self.assertFalse(peor["cumple"])
        self.assertFalse(ridge_v2.criterio(self.dias(14, -0.2))["cumple"])                 # mejora no significativa
        c = ridge_v2.criterio(self.dias(14, -4.0, manana=1.6))                             # mañana peor por más de 1 MW
        self.assertEqual(c["escenarios_peores_por_mas_de_1_mw"], ["manana_programa"])
        self.assertFalse(c["cumple"])
        incompletas = ridge_v2.criterio(self.dias(14, -4.0, cortes=17))                    # jornadas a medias no cuentan
        self.assertEqual((incompletas["jornadas_completas"], incompletas["cumple"]), (0, False))
        self.assertIsNone(incompletas["dm_p_unilateral_hoy"])


if __name__ == "__main__":
    unittest.main()
