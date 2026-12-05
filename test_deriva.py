"""Pruebas sin red del monitor de deriva (deriva.py) y de los feriados en inferencia (multi_model).

Deriva: base SQLite temporal (service.DB) con el esquema real (service.setup); se escriben a mano filas
de la tabla cierre (DEM SNI y programa al cierre) y de live_issue (curva Ridge oficial por corte) con
errores elegidos para que MAE y sesgos se conozcan de antemano. El reloj se fija en deriva._ahora.

Feriados: el calendario unido (models/feriados.json + config.json) no cambia el pasado, marca los
feriados de fin de año que config.json no trae y una emisión de un día pasado de historico.csv da
exactamente lo mismo que antes del cambio."""
import contextlib
import io
import json
import math
import os
import tempfile
import unittest
from datetime import date, datetime, timedelta
from pathlib import Path
from unittest.mock import patch

import numpy as np

import deriva
import multi_model
import service
from engine import ROOT
from horizon import GT
from train import csv_rows

HOY = date(2026, 12, 5)          # ventana de 7 días: 28/11 … 04/12
VENTANA = [HOY - timedelta(days=k) for k in range(7, 0, -1)]


def real(d, h):
    """DEM SNI sintético: múltiplos de 0.5 MW para que las medias sean exactas."""
    return 1400.0 + 12.5 * h + 0.5 * d.day


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        for p in (patch.object(service, "DB", self.tmp / "t.db"),
                  patch.object(deriva, "_ahora", lambda: datetime(HOY.year, HOY.month, HOY.day, 3, 30, tzinfo=GT)),
                  patch.dict(os.environ, {"WA_ENABLED": "false", "AMM_RECUPERACION": "false"})):
            p.start()
            self.addCleanup(p.stop)
        service.setup()

    def poblar(self, d, error, prog=30.0, horas=range(24), cortes=range(24), issued=None, firma="a"):
        """Cierres de ``horas`` (programa = real ± prog alternado) y una emisión por corte con
        pronóstico real + error(corte, hora) para las horas corte..23."""
        with service.connect() as db:
            for h in horas:
                p = real(d, h) + (prog if h % 2 else -prog)
                db.execute("INSERT OR IGNORE INTO cierre VALUES(?,?,?,?,?)",
                           (str(d), h, json.dumps(dict(demanda_local_observada=real(d, h), demanda_programada=p)),
                            "{}", f"{d}T{h + 1 if h < 23 else 23}:05:00-06:00"))
            for c in cortes:
                curva = [real(d, h) + error(c, h) for h in range(c, 24)]
                cuando = issued(c) if issued else f"{d}T{c:02d}:05:00-06:00"
                db.execute("INSERT INTO live_issue VALUES(?,?,?,?,?,?)",
                           (str(d), c, firma, cuando, "{}", json.dumps(curva)))

    def informe(self, dias=7):
        with service.connect() as db:
            return deriva.deriva(db, HOY, dias)


class Deriva(Base):
    def test_sin_alarma_y_metricas_exactas(self):
        for d in VENTANA:
            self.poblar(d, lambda c, h: 14.5)         # sesgo justo por debajo del umbral
        r = self.informe()
        self.assertEqual(r["ventana"], dict(desde="2026-11-28", hasta="2026-12-04", dias=7))
        self.assertEqual([x["dia"] for x in r["dias"]], [str(d) for d in VENTANA])
        for x in r["dias"]:
            self.assertEqual((x["horas"], x["n_hoy"], x["completo"]), (24, 300, True))
            self.assertEqual((x["mae_siguiente"], x["sesgo_siguiente"], x["mae_programa"]), (14.5, 14.5, 30.0))
            self.assertEqual((x["mae_hoy"], x["sesgo_hoy"]), (14.5, 14.5))
        s = r["resumen"]
        self.assertEqual((s["dias_completos"], s["horas_siguiente"], s["n_hoy"]), (7, 168, 2100))
        self.assertEqual((s["sesgo_hoy"], s["mae_siguiente"], s["mae_programa"]), (14.5, 14.5, 30.0))
        self.assertFalse(r["alarma"])
        self.assertEqual(r["motivos"], [])
        self.assertEqual(r["umbrales"]["sesgo_mw"], deriva.UMBRAL_SESGO_MW)

    def test_sesgo_sostenido_mayor_al_umbral(self):
        for d in VENTANA:
            self.poblar(d, lambda c, h: 15.5)
        r = self.informe()
        self.assertTrue(r["alarma"])
        self.assertEqual(r["resumen"]["sesgo_hoy"], 15.5)
        self.assertEqual(len(r["motivos"]), 1)
        self.assertIn("sobrestima", r["motivos"][0])
        self.assertIn("15.5 MW", r["motivos"][0])

    def test_sesgo_negativo_se_mide_en_valor_absoluto(self):
        for d in VENTANA:
            # Solo los pares lejanos llevan sesgo: «hoy» = −20·(276/300) = −18.4 MW; «siguiente» = 0.
            self.poblar(d, lambda c, h: 0.0 if h == c else -20.0)
        r = self.informe()
        self.assertEqual(r["resumen"]["sesgo_hoy"], -18.4)
        self.assertEqual(r["resumen"]["mae_siguiente"], 0.0)
        self.assertTrue(r["alarma"])
        self.assertIn("subestima", r["motivos"][0])

    def test_siguiente_peor_que_programa(self):
        # Hora siguiente ±20 (sin sesgo) contra un programa a ±10; el resto de los pares exactos.
        for d in VENTANA:
            self.poblar(d, lambda c, h: (20.0 if h % 2 else -20.0) if h == c else 0.0, prog=10.0)
        r = self.informe()
        s = r["resumen"]
        self.assertEqual((s["mae_siguiente"], s["mae_programa"], s["sesgo_hoy"]), (20.0, 10.0, 0.0))
        self.assertTrue(r["alarma"])
        self.assertEqual(len(r["motivos"]), 1)
        self.assertIn("peor que el programa", r["motivos"][0])

    def test_siguiente_mejor_que_programa_no_alarma(self):
        # Mismo caso con el programa aún peor (±25): ya no hay alarma.
        for d in VENTANA:
            self.poblar(d, lambda c, h: (20.0 if h % 2 else -20.0) if h == c else 0.0, prog=25.0)
        r = self.informe()
        self.assertEqual((r["resumen"]["mae_siguiente"], r["resumen"]["mae_programa"]), (20.0, 25.0))
        self.assertFalse(r["alarma"])

    def test_dia_incompleto_no_alarma(self):
        for d in VENTANA[:-1]:
            self.poblar(d, lambda c, h: 40.0)
        self.poblar(VENTANA[-1], lambda c, h: 40.0, horas=range(17))     # 17 horas < MIN_HORAS_DIA
        r = self.informe()
        ultimo = r["dias"][-1]
        self.assertEqual((ultimo["horas"], ultimo["completo"]), (17, False))
        self.assertEqual(r["resumen"]["dias_completos"], 6)
        self.assertEqual(r["resumen"]["sesgo_hoy"], 40.0)    # el resumen solo usa días completos
        self.assertFalse(r["alarma"])
        self.assertEqual(r["motivos"], [])

    def test_dieciocho_horas_ya_es_completo(self):
        for d in VENTANA[:-1]:
            self.poblar(d, lambda c, h: 40.0)
        self.poblar(VENTANA[-1], lambda c, h: 40.0, horas=range(18))
        r = self.informe()
        self.assertEqual((r["dias"][-1]["horas"], r["dias"][-1]["completo"]), (18, True))
        self.assertEqual(r["dias"][-1]["n_hoy"], sum(h + 1 for h in range(18)))
        self.assertTrue(r["alarma"])

    def test_cortes_sin_emision_no_cuentan_en_siguiente(self):
        for d in VENTANA:
            self.poblar(d, lambda c, h: 40.0, cortes=range(17))       # 24 cierres, 17 cortes emitidos
        r = self.informe()
        self.assertEqual({(x["horas"], x["completo"]) for x in r["dias"]}, {(17, False)})
        self.assertEqual(r["dias"][0]["n_hoy"], sum(24 - c for c in range(17)))
        self.assertFalse(r["alarma"])

    def test_varias_emisiones_del_mismo_corte_usa_la_ultima(self):
        for d in VENTANA:
            self.poblar(d, lambda c, h: 2.0)
        d3, d4 = VENTANA[3], VENTANA[4]
        # Emisión anterior insertada DESPUÉS (rowid mayor) pero emitida antes: no debe usarse.
        self.poblar(d3, lambda c, h: 500.0, issued=lambda c: f"{d3}T{c:02d}:01:00-06:00", firma="vieja")
        # Revisión con el mismo instante que la original: desempata el rowid (la última insertada).
        self.poblar(d4, lambda c, h: -3.0, issued=lambda c: f"{d4}T{c:02d}:05:00-06:00", firma="nueva")
        # Revisión emitida más tarde: reemplaza a la original.
        self.poblar(d4, lambda c, h: -7.0, cortes=[5], issued=lambda c: f"{d4}T{c:02d}:40:00-06:00", firma="tarde")
        r = self.informe()
        x3, x4 = r["dias"][3], r["dias"][4]
        self.assertEqual((x3["mae_siguiente"], x3["sesgo_siguiente"], x3["sesgo_hoy"]), (2.0, 2.0, 2.0))
        self.assertEqual((x4["horas"], x4["n_hoy"]), (24, 300))
        self.assertEqual(x4["sesgo_siguiente"], round((23 * -3.0 - 7.0) / 24, 3))
        self.assertEqual(x4["sesgo_hoy"], round(((300 - 19) * -3.0 + 19 * -7.0) / 300, 3))
        self.assertFalse(r["alarma"])

    def test_solo_cuenta_la_ventana_de_ayer_hacia_atras(self):
        for d in VENTANA:
            self.poblar(d, lambda c, h: 1.0)
        self.poblar(HOY, lambda c, h: 900.0)                      # hoy: aún abierto
        self.poblar(VENTANA[0] - timedelta(days=1), lambda c, h: 900.0)   # fuera de la ventana
        r = self.informe()
        self.assertEqual(r["resumen"]["mae_siguiente"], 1.0)
        r3 = self.informe(3)
        self.assertEqual([x["dia"] for x in r3["dias"]], ["2026-12-02", "2026-12-03", "2026-12-04"])

    def test_ventana_vacia(self):
        r = self.informe()
        self.assertEqual(r["resumen"]["dias_completos"], 0)
        self.assertIsNone(r["resumen"]["mae_siguiente"])
        self.assertFalse(r["alarma"])

    def test_http(self):
        from fastapi.testclient import TestClient
        for d in VENTANA:
            self.poblar(d, lambda c, h: 15.5)
        api = TestClient(service.app)
        res = api.get("/api/modelos/deriva")
        self.assertEqual(res.status_code, 200)
        cuerpo = res.json()
        self.assertTrue(cuerpo["alarma"])
        self.assertEqual(set(cuerpo), {"ventana", "umbrales", "dias", "resumen", "alarma", "motivos", "calendario"})
        self.assertEqual(api.get("/api/modelos/deriva", params={"dias": 3}).json()["ventana"]["dias"], 3)
        self.assertEqual(api.get("/api/modelos/deriva", params={"dias": 0}).status_code, 422)
        # La ruta /api/modelos existente sigue respondiendo (no la tapa el router nuevo).
        self.assertNotEqual(api.get("/api/modelos").status_code, 404)


HASTA = date(2026, 11, 24)                     # ventana de 7 días: 17/11 … 23/11
VENTANA_HASTA = [HASTA - timedelta(days=k) for k in range(7, 0, -1)]


class DerivaHasta(Base):
    """GET /api/modelos/deriva?hasta=AAAA-MM-DD: fin exclusivo de la ventana; 422 si es futuro en Guatemala."""

    def setUp(self):
        super().setUp()
        from fastapi.testclient import TestClient
        self.api = TestClient(service.app)
        for d in VENTANA_HASTA:
            self.poblar(d, lambda c, h: 15.5)      # semana firme con sesgo: alarma
        for d in VENTANA:
            self.poblar(d, lambda c, h: 1.0)       # última semana sin sesgo: sin alarma

    def get(self, **params):
        return self.api.get("/api/modelos/deriva", params=params)

    def test_funcion_con_hasta_pasado(self):
        with service.connect() as db:
            r = deriva.deriva(db, HASTA, 7)
        self.assertEqual(r["ventana"], dict(desde="2026-11-17", hasta="2026-11-23", dias=7))
        self.assertEqual([x["dia"] for x in r["dias"]], [str(d) for d in VENTANA_HASTA])
        self.assertTrue(r["alarma"])
        self.assertEqual(r["resumen"]["sesgo_hoy"], 15.5)

    def test_http_hasta_mueve_la_ventana(self):
        sin = self.get()
        con = self.get(hasta="2026-11-24")
        self.assertEqual((sin.status_code, con.status_code), (200, 200))
        self.assertEqual(sin.json()["ventana"], dict(desde="2026-11-28", hasta="2026-12-04", dias=7))
        self.assertFalse(sin.json()["alarma"])
        cuerpo = con.json()
        self.assertEqual(cuerpo["ventana"], dict(desde="2026-11-17", hasta="2026-11-23", dias=7))
        self.assertTrue(cuerpo["alarma"])
        self.assertEqual(cuerpo["resumen"]["dias_completos"], 7)
        self.assertIn("sobrestima", cuerpo["motivos"][0])

    def test_http_hasta_es_fin_exclusivo(self):
        # hasta = 25/11: la ventana pasa a 18/11 … 24/11 (el 24 no tiene datos: incompleto, sin alarma).
        cuerpo = self.get(hasta="2026-11-25").json()
        self.assertEqual(cuerpo["ventana"], dict(desde="2026-11-18", hasta="2026-11-24", dias=7))
        self.assertEqual((cuerpo["dias"][-1]["dia"], cuerpo["dias"][-1]["completo"]), ("2026-11-24", False))
        self.assertFalse(cuerpo["alarma"])

    def test_http_hasta_con_dias(self):
        cuerpo = self.get(hasta="2026-11-24", dias=3).json()
        self.assertEqual(cuerpo["ventana"], dict(desde="2026-11-21", hasta="2026-11-23", dias=3))
        self.assertTrue(cuerpo["alarma"])

    def test_http_hasta_hoy_igual_que_sin_hasta(self):
        self.assertEqual(self.get(hasta=str(HOY)).json(), self.get().json())

    def test_http_hasta_futuro_es_422(self):
        for futuro in (HOY + timedelta(days=1), HOY + timedelta(days=400)):
            res = self.get(hasta=str(futuro))
            self.assertEqual(res.status_code, 422, futuro)
            self.assertIn("futuro", json.dumps(res.json(), ensure_ascii=False))

    def test_http_hasta_invalido_es_422(self):
        for malo in ("2026-13-01", "ayer", "05/12/2026"):
            self.assertEqual(self.get(hasta=malo).status_code, 422, malo)

    def test_http_futuro_se_juzga_en_hora_de_guatemala(self):
        # 23:30 del 04/12 en Guatemala = 05:30 del 05/12 en UTC: el 05/12 todavía es futuro.
        with patch.object(deriva, "_ahora", lambda: datetime(2026, 12, 4, 23, 30, tzinfo=GT)):
            self.assertEqual(self.get(hasta="2026-12-05").status_code, 422)
            res = self.get(hasta="2026-12-04")
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.json()["ventana"]["hasta"], "2026-12-03")

    def test_http_calendario_se_mide_desde_hoy(self):
        # El aviso del calendario de feriados es de hoy, no del fin de la ventana pedida: con
        # hasta = hoy − 11 (el DAG) el aviso no debe llegar 11 días tarde.
        sin = self.get().json()["calendario"]
        con = self.get(hasta="2026-11-24").json()["calendario"]
        self.assertEqual(con, sin)


class Calendario(unittest.TestCase):
    def test_ultima_fecha_del_calendario_real(self):
        dias = json.loads((ROOT / "models" / "feriados.json").read_text(encoding="utf8"))["dias"]
        c = deriva.calendario(HOY)
        self.assertEqual(c["ultima_fecha"], max(dias))
        self.assertEqual(c["dias_restantes"], (date.fromisoformat(max(dias)) - HOY).days)
        self.assertIsNone(c["aviso"])

    def test_aviso_cuando_quedan_menos_de_60_dias(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "models").mkdir()
            (Path(tmp) / "models" / "feriados.json").write_text(
                json.dumps({"dias": {"2027-01-01": 0, "2027-03-01": 0}}), encoding="utf8")
            with patch.object(deriva, "ROOT", Path(tmp)):
                sin = deriva.calendario(date(2026, 12, 31))            # 60 días: aún no
                con = deriva.calendario(date(2027, 1, 1))              # 59 días
        self.assertEqual((sin["ultima_fecha"], sin["dias_restantes"], sin["aviso"]), ("2027-03-01", 60, None))
        self.assertEqual(con["dias_restantes"], 59)
        self.assertIn("2027-03-01", con["aviso"])
        self.assertIn("feriados.json", con["aviso"])


def indice(d):
    return (d - EPOCH).days


EPOCH = multi_model.EPOCH


class FeriadosInferencia(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.spec, _ = multi_model.bundle()
        cls.filas = csv_rows(ROOT / "historico.csv")

    def test_a_no_cambia_el_pasado(self):
        union = multi_model.holiday_hours(self.spec)
        dias = len(self.filas) // 24
        self.assertEqual(self.filas[-1]["date"], str(EPOCH + timedelta(days=dias - 1)))
        for k in range(dias):
            self.assertEqual(union.get(str(k), 24), self.spec["holiday_hours"].get(str(k), 24), k)
        # config.json reproduce el es_feriado de historico.csv; con la unión sigue igual hora por hora.
        import csv
        with open(ROOT / "historico.csv", encoding="utf-8-sig", newline="") as f:
            feriado = [float(r["es_feriado"]) for r in csv.DictReader(f)]
        marca = [float(union.get(str(i // 24), 24) <= i % 24) for i in range(len(feriado))]
        self.assertEqual(marca, feriado)

    def test_b_fin_de_anio_es_feriado(self):
        union = multi_model.holiday_hours(self.spec)
        for d in ("2026-12-24", "2026-12-25", "2027-01-01"):
            self.assertNotIn(str(indice(date.fromisoformat(d))), self.spec["holiday_hours"], d)
        self.assertEqual(union[str(indice(date(2026, 12, 24)))], 12)
        self.assertEqual(union[str(indice(date(2026, 12, 25)))], 0)
        self.assertEqual(union[str(indice(date(2027, 1, 1)))], 0)
        self.assertNotIn(str(indice(date(2026, 12, 23))), union)
        # Prioridad del spec solo en los días entrenados (antes de valid_from_hour).
        d24 = indice(date(2026, 12, 24))
        entrenado = multi_model.holiday_hours({"holiday_hours": {str(d24): 0}, "valid_from_hour": (d24 + 1) * 24})
        self.assertEqual(entrenado[str(d24)], 0)
        self.assertEqual(entrenado[str(d24 + 1)], 0)
        # Día futuro que la release copió del calendario de su momento: manda el feriados.json vigente.
        futuro = multi_model.holiday_hours({"holiday_hours": {str(d24): 0, str(d24 - 1): 0},
                                            "valid_from_hour": (d24 - 5) * 24})
        self.assertEqual(futuro[str(d24)], 12)
        self.assertNotIn(str(d24 - 1), futuro)

    def test_b_calendario_ilegible_no_detiene_la_emision(self):
        def roto():
            raise ValueError("day is out of range for month")
        with patch.object(multi_model, "feriados_dias", roto), patch("sys.stderr"):
            union = multi_model.holiday_hours(self.spec)
        self.assertEqual(union, dict(self.spec["holiday_hours"]))

    def test_b_alternatives_aplica_el_feriado_del_24(self):
        """Emisión sintética del 24/12/2026 a las 10 h: el SARIMAX cambia exactamente en el coeficiente
        de feriado desde las 12 h (y todo el 25), y no antes."""
        dia, corte = date(2026, 12, 24), 10
        start = indice(dia) * 24
        def lectura(i):
            a = 1500 + 200 * math.sin(2 * math.pi * (i % 24) / 24) + 15 * math.cos(i / 7)
            return dict(actual=a, program=a * 1.01 + 5, temperature=22.0, cloud=40.0, radiation=300.0, wind=3.0)
        state = dict(date=str(dia), previous=lectura(start - 1), readings=[lectura(start + h) for h in range(corte)],
                     program=[lectura(start + h)["program"] for h in range(24)])
        def past(i):
            r = lectura(i)
            return r["actual"], r["program"]
        nueva = multi_model.alternatives(state, corte, None, past)
        with patch.object(multi_model, "feriados_dias", lambda: {}):
            vieja = multi_model.alternatives(state, corte, None, past)
        b_prog = self.spec["seasonal"]["program"]["beta"][-1]
        b_med = self.spec["seasonal"]["median"]["beta"][-1]
        self.assertGreater(min(abs(b_prog), abs(b_med)), 1.0)
        dif = np.array(nueva["SARIMAX"]) - np.array(vieja["SARIMAX"])
        self.assertEqual(dif[:2].tolist(), [0.0, 0.0])                       # 10 y 11 h del 24
        np.testing.assert_allclose(dif[2:24 - corte], b_prog, atol=0.1 + 1e-9)   # 12–23 h del 24
        np.testing.assert_allclose(dif[24 - corte:], b_med, atol=0.1 + 1e-9)     # todo el 25
        self.assertNotEqual(nueva["LightGBM"][2:], vieja["LightGBM"][2:])

    def test_c_emision_pasada_identica(self):
        """Estado armado como build_historical.py con historico.csv: emisiones de días pasados
        (incluido el feriado del 01/11/2026) con y sin programa de mañana, antes y después."""
        filas = self.filas
        def past(i):
            return filas[i]["actual"], filas[i]["program"]
        casos = 0
        for dia in (date(2026, 11, 1), date(2026, 11, 2), date(2026, 11, 29), date(2026, 12, 1)):
            start = indice(dia) * 24
            hoy = filas[start:start + 24]
            manana = filas[start + 24:start + 48]
            for corte in (0, 3, 13, 23):
                state = dict(date=str(dia), previous=filas[start - 1], readings=hoy[:corte],
                             program=[r["program"] for r in hoy])
                for plan in (None, dict(version="V1", program=[r["program"] for r in manana])):
                    nueva = multi_model.alternatives(state, corte, plan, past)
                    # Comportamiento anterior a la unión: solo los feriados del spec.
                    with patch.object(multi_model, "holiday_hours", lambda spec: dict(spec["holiday_hours"])):
                        vieja = multi_model.alternatives(state, corte, plan, past)
                    self.assertEqual(set(nueva), {"SARIMAX", "LightGBM"})
                    self.assertEqual(len(nueva["SARIMAX"]), 48 - corte)
                    self.assertEqual(nueva, vieja, (dia, corte, plan is not None))
                    casos += 1
        self.assertEqual(casos, 32)


class FeriadosRelease(unittest.TestCase):
    """holiday_hours con un models/feriados.json temporal (lectura real de feriados_dias, sin caché
    compartida): el spec manda solo en los días entrenados; después, el calendario vigente."""
    CORTE = date(2027, 1, 1)                       # valid_from_hour de la release sintética

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        (self.root / "models").mkdir()
        self.addCleanup(multi_model.feriados_dias.cache_clear)   # se ejecuta al final: sin restos del temporal
        p = patch.object(multi_model, "ROOT", self.root)
        p.start()
        self.addCleanup(p.stop)
        multi_model.feriados_dias.cache_clear()

    def calendario(self, dias=None, texto=None):
        ruta = self.root / "models" / "feriados.json"
        ruta.write_text(texto if texto is not None else json.dumps({"dias": dias}), encoding="utf8")
        multi_model.feriados_dias.cache_clear()

    def spec(self, feriados):
        return {"holiday_hours": {str(indice(date.fromisoformat(d))): h for d, h in feriados.items()},
                "valid_from_hour": indice(self.CORTE) * 24}

    def test_feriado_futuro_corregido_en_feriados_json(self):
        # La release copió el 30/06/2027 (Día del Ejército) y el 31/12/2027 desde las 0 h; el calendario
        # se corrigió después: el feriado pasa al 29/06 y el 31/12 empieza a las 12 h. Manda feriados.json.
        spec = self.spec({"2027-06-30": 0, "2027-12-31": 0, "2027-01-01": 0})
        self.calendario({"2027-01-01": 0, "2027-06-29": 0, "2027-12-31": 12})
        union = multi_model.holiday_hours(spec)
        self.assertEqual(union, {str(indice(date(2027, 1, 1))): 0, str(indice(date(2027, 6, 29))): 0,
                                 str(indice(date(2027, 12, 31))): 12})
        self.assertNotIn(str(indice(date(2027, 6, 30))), union)
        # El spec no se modifica.
        self.assertEqual(spec["holiday_hours"][str(indice(date(2027, 6, 30)))], 0)

    def test_feriado_futuro_quitado_de_feriados_json(self):
        spec = self.spec({"2027-06-30": 0})
        self.calendario({"2027-09-15": 0})
        self.assertEqual(multi_model.holiday_hours(spec), {str(indice(date(2027, 9, 15))): 0})

    def test_dia_entrenado_manda_el_spec(self):
        # Días anteriores al corte: lo que vio el entrenamiento, aunque el calendario diga otra cosa.
        spec = self.spec({"2026-06-30": 0, "2026-12-24": 12, "2026-12-31": 12})
        self.calendario({"2026-06-29": 0, "2026-12-24": 0, "2026-11-01": 0, "2027-01-01": 0})
        union = multi_model.holiday_hours(spec)
        self.assertEqual(union[str(indice(date(2026, 6, 30)))], 0)
        self.assertEqual(union[str(indice(date(2026, 12, 24)))], 12)       # no 0
        self.assertEqual(union[str(indice(date(2026, 12, 31)))], 12)       # solo en el spec
        self.assertNotIn(str(indice(date(2026, 6, 29))), union)            # solo en el calendario
        self.assertNotIn(str(indice(date(2026, 11, 1))), union)
        self.assertEqual(union[str(indice(date(2027, 1, 1)))], 0)           # futuro: del calendario

    def test_limite_es_valid_from_hour(self):
        # El día del corte ya no está entrenado (manda el calendario); el anterior sí (manda el spec).
        spec = self.spec({"2026-12-31": 12, "2027-01-01": 12})
        self.calendario({"2026-12-31": 0, "2027-01-01": 0})
        union = multi_model.holiday_hours(spec)
        self.assertEqual(union[str(indice(date(2026, 12, 31)))], 12)
        self.assertEqual(union[str(indice(date(2027, 1, 1)))], 0)

    def test_calendario_ilegible_usa_solo_el_spec(self):
        spec = self.spec({"2026-12-24": 12, "2027-06-30": 0})
        casos = {"fecha imposible": dict(dias={"2027-02-30": 0}),
                 "json roto": dict(texto="{\"dias\": {"),
                 "sin dias": dict(texto=json.dumps({"nota": "x"}))}
        for nombre, caso in casos.items():
            with self.subTest(nombre):
                self.calendario(**caso)
                err = io.StringIO()
                with contextlib.redirect_stderr(err):
                    union = multi_model.holiday_hours(spec)
                self.assertEqual(union, spec["holiday_hours"])
                self.assertIsNot(union, spec["holiday_hours"])
                self.assertIn("ADVERTENCIA", err.getvalue())
                self.assertIn("feriados.json", err.getvalue())
        with self.subTest("archivo ausente"):
            (self.root / "models" / "feriados.json").unlink()
            multi_model.feriados_dias.cache_clear()
            err = io.StringIO()
            with contextlib.redirect_stderr(err):
                self.assertEqual(multi_model.holiday_hours(spec), spec["holiday_hours"])
            self.assertIn("feriados.json", err.getvalue())

    def test_feriados_dias_que_lanza_usa_solo_el_spec(self):
        spec = self.spec({"2026-12-24": 12, "2027-06-30": 0})
        def roto():
            raise RuntimeError("calendario")
        err = io.StringIO()
        with patch.object(multi_model, "feriados_dias", roto), contextlib.redirect_stderr(err):
            union = multi_model.holiday_hours(spec)
        self.assertEqual(union, spec["holiday_hours"])     # incluido el feriado futuro del spec
        self.assertIn("RuntimeError", err.getvalue())


if __name__ == "__main__":
    unittest.main()
