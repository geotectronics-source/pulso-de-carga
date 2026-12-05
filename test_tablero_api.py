"""Pruebas sin red de la API del tablero (F6): programa al cierre, archivo del pronóstico y guardas.

Decisión del equipo: una hora ya cerrada (congelada en la tabla cierre por el cierre de HH:05) se
muestra en todas las salidas con el programa congelado en su cierre y su desvío se mide contra ese
programa; las horas abiertas usan el programa vigente. Escenario: las horas 09–13 del 29/11 se
cierran con el programa V0 (WEB29112026V1.xlsx de datos/ejemplos_AMM) y después llega una revisión
V1 que cambia DEM/Local, SER-I, MEX-I y POE de todas las horas. Reutiliza la fuente simulada y la
base temporal de test_cierre_horario (Base, Fuente, PLANES, CLIMA)."""
import json
import os
import unittest
from copy import deepcopy
from datetime import date, datetime
from decimal import Decimal
from unittest.mock import patch

from fastapi.testclient import TestClient

import amm_recuperacion as ar
import cierre_horario as ch
import operacion_api
import pronostico_vivo as pv
import service
from horizon import GT
from test_cierre_horario import D28, D29, PLANES, Base, Fuente, t

V0 = PLANES[D29]
CERRADAS = range(9, 14)
ALERTA, EXACTA = 12, 11          # +5.01 % (alerta) y +5.00 % exacto (dentro del margen)
CAMPOS = ("local", "ser", "mex", "poe", "poe_plant")


def revision():
    """V1: el AMM revisa el programa del día completo después de los cierres de 09–13."""
    p = deepcopy(V0)
    p["file"] = "WEB29112026V2.xlsx"
    for x in p["hours"]:
        x.update(local=float(Decimal(str(x["local"])) * Decimal("1.04")), ser=x["ser"] + 10.0, mex=x["mex"] - 5.0,
                 poe=(x["poe"] or 0) + 3.5, poe_plant="CENTRAL REVISADA")
    return dict(p, version=2, clase="V")


V1 = revision()


class FuenteRevisable(Fuente):
    def __init__(self):
        super().__init__()
        self.plan = None

    def __call__(self, day):
        out = super().__call__(day)
        if self.plan and day == D29:
            out["plan"] = deepcopy(self.plan)
        return out


class Escenario(Base):
    def setUp(self):
        super().setUp()
        self.fuente = FuenteRevisable()
        self.reloj = t(D29, 14, 20)
        prueba = self

        class Reloj(datetime):
            @classmethod
            def now(cls, tz=None):
                return prueba.reloj.astimezone(tz) if tz else prueba.reloj.replace(tzinfo=None)

        for p in (patch.object(operacion_api, "collect", self.fuente), patch.object(pv, "datetime", Reloj),
                  patch.dict(os.environ, {"PULSO_OPERADOR_TOKEN": "", "PULSO_HOSTS": ""})):
            p.start()
            self.addCleanup(p.stop)
        operacion_api.refresh_lock.cache_clear()
        self.api = TestClient(service.app)

    def cerrar_con_v0(self):
        """Cierres de 09–13 con V0 (reportar + entregar a las HH+1:05), luego llega V1."""
        for h, f in ((ALERTA, "1.0501"), (EXACTA, "1.05")):
            self.fuente.reales[(D29, h)] = float(Decimal(str(V0["hours"][h]["local"])) * Decimal(f))
        for h in CERRADAS:
            res = self.cierre(f"2026-11-29T{h:02d}", t(D29, h + 1), ("reportar", "entregar"))
            self.assertEqual({e: c for e, (c, _) in res.items()}, dict(reportar=200, entregar=200))
        self.fuente.plan = V1
        self.fuente.ahora = self.reloj
        return {h: self.reporte(D29, h) for h in CERRADAS}


class ProgramaAlCierre(Escenario):
    def test_a_operacion_muestra_v0_en_horas_cerradas_y_v1_en_abiertas(self):
        reportes = self.cerrar_con_v0()
        r = self.api.get(f"/api/operacion/{D29}")
        self.assertEqual(r.status_code, 200)
        op = r.json()
        self.assertEqual(op["plan"]["file"], V1["file"])
        self.assertEqual(sorted(op["congeladas"], key=int), [str(h) for h in CERRADAS])
        self.assertEqual(sorted(op["cierres"], key=int), [str(h) for h in CERRADAS])
        for h in range(24):
            esperado = V0 if h in CERRADAS else V1
            self.assertEqual({k: op["plan"]["hours"][h][k] for k in CAMPOS},
                             {k: esperado["hours"][h][k] for k in CAMPOS}, h)
        with service.connect() as db:
            n = {x["hora"]: x["n"] for x in db.execute(
                "SELECT hora,count(*) n FROM mensajes WHERE dia=? AND tipo!='incidencia' GROUP BY hora", (str(D29),))}
        for h in CERRADAS:
            c, rep = op["cierres"][str(h)], reportes[h]
            campos = rep["valores"]["campos"]
            self.assertEqual(c["hora"], h)
            self.assertEqual(c["archivo"], V0["file"])
            self.assertEqual(c["programa"], dict(local=campos["demanda_programada"], ser=campos["ser_i_programado"],
                                                 mex=campos["mex_i_programado"], poe=campos["poe_programado"],
                                                 poe_plant=campos["poe_central"]))
            self.assertEqual(c["real"], campos["demanda_local_observada"])
            self.assertEqual(c["desvio_pct"], rep["valores"]["desvio_pct"])
            self.assertIn(f"Desvío real vs programa: {c['desvio_texto']} %", rep["texto"])
            self.assertEqual(c["alerta"], bool(rep["valores"]["alerta"]))
            self.assertTrue(c["reportado"])
            self.assertFalse(c["tardio"])
            self.assertEqual(c["reporte_creado"], rep["creado"])
            self.assertEqual(c["mensajes"], {"simulado": n[h]})
            self.assertEqual(c["incidencias"], 0)
            self.assertIsNone(c["umd"])
            self.assertTrue(c["revisado"])
            self.assertEqual(c["vigente"]["archivo"], V1["file"])
            self.assertEqual(c["vigente"]["local"], V1["hours"][h]["local"])
            self.assertEqual(c["congelado"], op["congeladas"][str(h)])
        self.assertTrue(op["cierres"][str(ALERTA)]["alerta"])
        self.assertEqual(op["cierres"][str(ALERTA)]["desvio_texto"], "+5.01")
        self.assertFalse(op["cierres"][str(EXACTA)]["alerta"])
        self.assertEqual(op["cierres"][str(EXACTA)]["desvio_texto"], "+5.00")
        # La caché guarda la lectura cruda (programa vigente) y las etapas del cierre la siguen leyendo.
        with service.connect() as db:
            crudo = operacion_api.cached(db, D29)
        self.assertEqual(crudo["plan"]["hours"][10]["local"], V1["hours"][10]["local"])
        self.assertEqual(operacion_api.operation_data(D29)["plan"]["hours"][10]["local"], V1["hours"][10]["local"])

    def test_b_pronostico_lleva_programa_al_cierre_y_modelo_el_vigente(self):
        reportes = self.cerrar_con_v0()
        with patch.object(pv, "predict", wraps=pv.predict) as modelo:
            r = self.api.get(f"/api/pronostico/{D29}")
        self.assertEqual(r.status_code, 200, r.text)
        s = r.json()
        self.assertFalse(s["archived"])
        self.assertEqual(len(s["readings"]), 14)
        self.assertEqual(s["frozen_hours"], list(CERRADAS))
        self.assertEqual(sorted(s["cierres"], key=int), [str(h) for h in CERRADAS])
        self.assertEqual(s["program_vigente"], [x["local"] for x in V1["hours"]])
        self.assertEqual(s["program"], [(V0 if h in CERRADAS else V1)["hours"][h]["local"] for h in range(24)])
        for r_ in s["readings"]:
            h = r_["hour"]
            if h in CERRADAS:
                rep = reportes[h]
                self.assertEqual((r_["program_ref"], r_["program_file"]), ("cierre", V0["file"]), h)
                self.assertEqual(r_["program"], rep["valores"]["campos"]["demanda_programada"])
                self.assertEqual(r_["actual"], rep["valores"]["campos"]["demanda_local_observada"])
                self.assertEqual(r_["deviation_pct"], rep["valores"]["desvio_pct"])
                self.assertIn(f"Desvío real vs programa: {r_['deviation_text']} %", rep["texto"])
                self.assertEqual(r_["alert"], bool(rep["valores"]["alerta"]))
            else:
                p = V1["hours"][h]["local"]
                self.assertEqual((r_["program_ref"], r_["program_file"], r_["program"]), ("vigente", V1["file"], p), h)
                self.assertEqual(r_["deviation_pct"], ch._pct(r_["actual"], p))
                self.assertEqual(r_["deviation_text"], ch._pct_texto(r_["actual"], p))
        self.assertTrue(s["readings"][ALERTA]["alert"])
        self.assertEqual(s["readings"][EXACTA]["deviation_text"], "+5.00")
        self.assertFalse(s["readings"][EXACTA]["alert"])
        self.assertEqual(s["previous"]["program_ref"], "vigente")      # el 28/11 no tiene cierres
        # La entrada del modelo sigue siendo el programa vigente (V1) y la última lectura sin superponer.
        _, last, programa, cut = modelo.call_args.args
        self.assertEqual((cut, programa), (14, [x["local"] for x in V1["hours"]]))
        self.assertEqual(last["program"], V1["hours"][13]["local"])
        self.assertNotIn("program_ref", last)
        # Lo guardado en live_run es lo mismo que se sirvió (Excel y portable lo leen de ahí).
        with service.connect() as db:
            guardado = json.loads(db.execute("SELECT payload FROM live_run WHERE day=?", (str(D29),)).fetchone()[0])
        self.assertEqual(guardado["readings"], s["readings"])
        self.assertEqual(guardado["program"], s["program"])

    def test_c_sin_revision_no_cambia_la_emision(self):
        """Antes de V1 el programa al cierre coincide con el vigente: misma firma, ninguna emisión extra."""
        self.fuente.ahora = t(D29, 10, 2)
        self.reloj = t(D29, 10, 2)
        self.assertEqual(self.api.get(f"/api/pronostico/{D29}").status_code, 200)
        self.assertEqual(self.cierre("2026-11-29T09", t(D29, 10, 6), ("reportar",))["reportar"][0], 200)
        self.fuente.ahora = self.reloj = t(D29, 10, 9)
        s = self.api.get(f"/api/pronostico/{D29}").json()
        self.assertEqual(s["readings"][9]["program_ref"], "cierre")
        self.assertEqual(s["program"], s["program_vigente"])
        self.assertEqual(self.contar("SELECT count(*) FROM live_issue WHERE day=? AND cut=10", (str(D29),)), 1)


class Archivo(Escenario):
    def test_d_dia_pasado_se_lee_sin_recalcular(self):
        reportes = self.cerrar_con_v0()
        vivo = self.api.get(f"/api/pronostico/{D29}").json()
        # La hora 14 se congela después del último live_run guardado (con V1 ya vigente).
        self.assertEqual(self.cierre("2026-11-29T14", t(D29, 15), ("reportar",))["reportar"][0], 200)
        self.reloj = t(date(2026, 11, 30), 10)

        def prohibido(*a, **k):
            raise AssertionError("el archivo no recalcula ni consulta el AMM")
        with patch.object(pv, "make_live", prohibido), patch.object(operacion_api, "collect", prohibido), \
                patch.object(ar, "programa_amm", prohibido), patch.object(ar, "real_amm", prohibido):
            r = self.api.get(f"/api/pronostico/{D29}")
            dias = self.api.get("/api/pronostico/dias")
        self.assertEqual(r.status_code, 200, r.text)
        s = r.json()
        self.assertTrue(s["archived"])
        self.assertEqual(s["forecasts"], vivo["forecasts"])
        self.assertEqual(s["frozen_hours"], [*CERRADAS, 14])
        self.assertEqual(s["program"][14], V1["hours"][14]["local"])
        self.assertEqual(s["cierres"]["14"]["archivo"], V1["file"])
        self.assertFalse(s["cierres"]["14"]["revisado"])
        for h in CERRADAS:
            self.assertEqual(s["readings"][h]["program"], V0["hours"][h]["local"])
            self.assertEqual(s["readings"][h]["deviation_pct"], reportes[h]["valores"]["desvio_pct"])
        self.assertEqual(dias.status_code, 200)
        self.assertEqual(dias.json(), [dict(date=str(D29), queried=vivo["queried"], readings=14, archived=True)])
        with service.connect() as db:   # solo lectura: live_run no cambia
            guardado = json.loads(db.execute("SELECT payload FROM live_run WHERE day=?", (str(D29),)).fetchone()[0])
        self.assertFalse(guardado["archived"])

    def test_e_futuro_422_y_sin_archivo_404(self):
        self.assertEqual(self.api.get("/api/pronostico/2026-11-30").status_code, 422)
        self.assertEqual(self.api.get(f"/api/pronostico/{D28}").status_code, 404)
        self.assertEqual(self.api.get("/api/pronostico/dias").json(), [])

    def test_f_archivo_anterior_al_contrato(self):
        """Un live_run guardado antes de program_vigente/cierres se sirve con referencia «vigente»."""
        viejo = dict(date=str(D28), source="amm", program=[1000.0] * 24, readings=[dict(hour=0, actual=1060.0, program=1000.0)],
                     previous=dict(hour=23, actual=990.0, program=1000.0), forecasts=[[], []], next_issues=[], next_plans=[],
                     warnings=[], queried="2026-11-28T01:00:30-06:00", today_version="WEB28112026V1.xlsx")
        with service.connect() as db:
            db.execute("INSERT INTO live_run VALUES(?,?,?)", (str(D28), "null", json.dumps(viejo)))
        s = self.api.get(f"/api/pronostico/{D28}").json()
        self.assertTrue(s["archived"])
        self.assertEqual(s["frozen_hours"], [])
        r = s["readings"][0]
        self.assertEqual((r["program_ref"], r["program_file"], r["deviation_pct"], r["deviation_text"], r["alert"]),
                         ("vigente", "WEB28112026V1.xlsx", 6.0, "+6.00", True))
        self.assertEqual(s["program_vigente"], [1000.0] * 24)


class Guardas(Escenario):
    def marcar(self, headers=None, hora=14):
        grupo = next(g for g in V0["groups"] if g["start"] <= hora <= g["end"])
        return self.api.put(f"/api/operacion/{D29}/umd/{hora}", headers=headers or {},
                            json=dict(file=V0["file"], position=1, nemo=grupo["units"][0][0]))

    def setUp(self):
        super().setUp()
        self.fuente.ahora = self.reloj
        operacion_api.operation_data(D29)   # lista vigente en caché, como con el tablero abierto

    def test_g_umd_mismo_sitio_y_clientes_sin_navegador(self):
        self.assertEqual(self.marcar().status_code, 200)                                   # curl / Airflow
        mismo = {"Host": "localhost:8000", "Origin": "http://localhost:8000", "Sec-Fetch-Site": "same-origin"}
        self.assertEqual(self.marcar(mismo).status_code, 200)                              # tablero
        self.assertEqual(self.marcar({"Host": "127.0.0.1:8000", "Origin": "http://127.0.0.1:8000"}).status_code, 200)
        self.assertEqual(self.marcar({"Origin": "http://ajeno.example"}).status_code, 403)
        self.assertEqual(self.marcar({"Origin": "null"}).status_code, 403)                 # HTML portable
        self.assertEqual(self.marcar({"Sec-Fetch-Site": "cross-site"}).status_code, 403)
        # DNS rebinding: Origin y Host coinciden pero el Host no está en PULSO_HOSTS.
        self.assertEqual(self.marcar({"Host": "ajeno.example:8000", "Origin": "http://ajeno.example:8000"}).status_code, 403)
        with patch.dict(os.environ, {"PULSO_HOSTS": "pulso.local:8000"}):
            self.assertEqual(self.marcar({"Host": "pulso.local:8000", "Origin": "http://pulso.local:8000"}).status_code, 200)

    def test_h_token_del_operador_opcional(self):
        with patch.dict(os.environ, {"PULSO_OPERADOR_TOKEN": "s3creto"}):
            self.assertEqual(self.marcar().status_code, 401)
            self.assertEqual(self.marcar({"X-Pulso-Token": "otro"}).status_code, 401)
            self.assertEqual(self.marcar({"X-Pulso-Token": "s3creto"}).status_code, 200)
            self.assertEqual(self.api.put(f"/api/days/{D29}", json={}).status_code, 401)
            self.assertEqual(self.api.post("/api/amm/solicitar/2026-11-01").status_code, 401)
        self.assertEqual(self.marcar().status_code, 200)

    def test_i_jornadas_y_solicitar_fecha(self):
        llamadas = []
        with patch.object(ar, "solicitar", lambda f: llamadas.append(f) or dict(insumos=[])):
            self.assertEqual(self.api.post("/api/amm/solicitar/2026-11-01", headers={"Origin": "http://ajeno.example"}).status_code, 403)
            self.assertEqual(llamadas, [])
            ok = self.api.post("/api/amm/solicitar/2026-11-01", headers={"Host": "localhost:8000", "Origin": "http://localhost:8000"})
            self.assertEqual(ok.status_code, 200)
            self.assertEqual(llamadas, [date(2026, 11, 1)])
        ajeno = {"Origin": "http://ajeno.example"}
        for ruta in (f"/api/days/{D29}", f"/api/days/{D29}/hours/3", f"/api/days/{D29}/next-program"):
            self.assertEqual(self.api.put(ruta, json={}, headers=ajeno).status_code, 403, ruta)
            # Mismo sitio: pasa la guarda y responde la validación del cuerpo.
            self.assertEqual(self.api.put(ruta, json={}, headers={"Host": "localhost:8000", "Origin": "http://localhost:8000"}).status_code, 422, ruta)

    def test_j_hora_sin_lista_de_merito_es_409(self):
        with service.connect() as db:
            datos = operacion_api.cached(db, D29)
            datos["plan"]["groups"] = [g for g in datos["plan"]["groups"] if not g["start"] <= 3 <= g["end"]]
            db.execute("UPDATE operation_day SET payload=? WHERE day=?", (json.dumps(datos), str(D29)))
        r = self.api.put(f"/api/operacion/{D29}/umd/3", json=dict(file=V0["file"], position=1, nemo="X"))
        self.assertEqual(r.status_code, 409)
        self.assertIn("lista de mérito", r.json()["detail"])


class TableroSinCache(unittest.TestCase):
    def test_k_dist_se_revalida_tras_un_despliegue(self):
        api = TestClient(service.app)
        r = api.get("/")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.headers.get("cache-control"), "no-cache")
        self.assertIn("tabAssistant", r.text)
        js = api.get("/asistente.js")
        self.assertEqual(js.headers.get("cache-control"), "no-cache")
        r304 = api.get("/asistente.js", headers={"If-None-Match": js.headers["etag"]})
        self.assertEqual(r304.status_code, 304)


if __name__ == "__main__":
    unittest.main()
