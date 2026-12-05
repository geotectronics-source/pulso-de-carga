"""Pruebas del cliente y del DAG de reentrenamiento, sin Airflow ni red externa.

El cliente HTTP se prueba contra un servidor local falso (127.0.0.1, puerto efímero); el DAG se
importa con módulos airflow/pendulum falsos, como en test_dag_airflow.py.
"""
import importlib
import json
import socket
import sys
import threading
import types
import unittest
from datetime import date, datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock
from urllib.parse import parse_qs, urlsplit

DAGS = Path(__file__).resolve().parent / "airflow" / "dags"
sys.path.insert(0, str(DAGS))
import pulso_cliente as pc  # noqa: E402
import reentrenamiento_cliente as rc  # noqa: E402

GT = timezone(timedelta(hours=-6))


def corrida(motivo, corte, estado="ok", inicio="2026-12-11T03:31:00-06:00"):
    return {"id": f"{motivo}-{corte}", "motivo": motivo, "corte": corte, "estado": estado,
            "inicio": inicio, "fin": inicio}


ALARMA = {"alarma": True, "motivos": ["sesgo de 22 MW"]}
CALMA = {"alarma": False, "motivos": []}


class Decidir(unittest.TestCase):
    def test_dia_10_nada(self):
        self.assertIsNone(rc.decidir(date(2026, 12, 10), CALMA, []))

    def test_dia_11_mensual_con_corte_dia_1(self):
        self.assertEqual(rc.decidir(date(2026, 12, 11), CALMA, []),
                         {"motivo": "mensual", "corte": "2026-12-01"})

    def test_dia_12_sin_corrida_del_mes_mensual(self):
        # La corrida mensual del mes anterior no cuenta para este mes.
        previas = [corrida("mensual", "2026-11-01", inicio="2026-11-11T03:31:00-06:00")]
        self.assertEqual(rc.decidir(date(2026, 12, 12), CALMA, previas),
                         {"motivo": "mensual", "corte": "2026-12-01"})

    def test_con_corrida_mensual_terminada_nada(self):
        for estado in ("ok", "no_apto"):
            self.assertIsNone(rc.decidir(date(2026, 12, 12), CALMA, [corrida("mensual", "2026-12-01", estado)]))

    def test_corrida_pendiente_o_con_error_no_cuenta(self):
        for estado in ("pendiente", "error"):
            self.assertEqual(rc.decidir(date(2026, 12, 12), CALMA, [corrida("mensual", "2026-12-01", estado)]),
                             {"motivo": "mensual", "corte": "2026-12-01"})

    def test_corrida_manual_o_de_deriva_no_sustituye_la_mensual(self):
        otras = [corrida("manual", "2026-12-01"), corrida("deriva", "2026-12-01")]
        self.assertEqual(rc.decidir(date(2026, 12, 20), CALMA, otras)["motivo"], "mensual")

    def test_alarma_con_corrida_hace_3_dias_nada(self):
        hoy = date(2026, 12, 20)
        reciente = [corrida("mensual", "2026-12-01", inicio="2026-12-17T03:31:00-06:00")]
        self.assertIsNone(rc.decidir(hoy, ALARMA, reciente))

    def test_alarma_sin_corrida_reciente_deriva(self):
        hoy = date(2026, 12, 9)  # antes del día 11: no toca el mensual
        vieja = [corrida("mensual", "2026-11-01", inicio="2026-11-11T03:31:00-06:00")]
        self.assertEqual(rc.decidir(hoy, ALARMA, vieja), {"motivo": "deriva", "corte": "2026-11-28"})
        self.assertEqual(rc.decidir(hoy, ALARMA, []), {"motivo": "deriva", "corte": "2026-11-28"})
        self.assertIsNone(rc.decidir(hoy, CALMA, []))
        self.assertIsNone(rc.decidir(hoy, None, []))  # monitor caído: sin deriva

    def test_enfriamiento_borde_14_dias(self):
        hoy = date(2026, 12, 9)
        # Hace 13 días bloquea; hace 14 ya no.
        hace13 = [corrida("deriva", "2026-11-15", inicio="2026-11-26T03:31:00-06:00")]
        hace14 = [corrida("deriva", "2026-11-14", inicio="2026-11-25T03:31:00-06:00")]
        self.assertIsNone(rc.decidir(hoy, ALARMA, hace13))
        self.assertEqual(rc.decidir(hoy, ALARMA, hace14)["motivo"], "deriva")

    def test_corrida_reciente_fallida_no_bloquea_la_deriva(self):
        hoy = date(2026, 12, 9)
        fallida = [corrida("deriva", "2026-11-27", "error", inicio="2026-12-08T03:31:00-06:00")]
        self.assertEqual(rc.decidir(hoy, ALARMA, fallida)["motivo"], "deriva")

    def test_inicio_en_utc_se_lleva_a_gt(self):
        # 2026-11-26T02:00Z = 2026-11-25 20:00 GT: hace 14 días el 09/12, ya no bloquea.
        hoy = date(2026, 12, 9)
        self.assertEqual(rc.decidir(hoy, ALARMA, [corrida("deriva", "x", inicio="2026-11-26T02:00:00Z")]),
                         {"motivo": "deriva", "corte": "2026-11-28"})
        self.assertIsNone(rc.decidir(hoy, ALARMA, [corrida("deriva", "x", inicio="2026-11-26T08:00:00Z")]))

    def test_mensual_tiene_prioridad_sobre_deriva(self):
        self.assertEqual(rc.decidir(date(2026, 12, 11), ALARMA, [])["motivo"], "mensual")

    def test_hoy_como_datetime_utc(self):
        # 2026-12-11 05:00 UTC = 2026-12-10 23:00 GT: aún no es día 11 en Guatemala.
        self.assertIsNone(rc.decidir(datetime(2026, 12, 11, 5, tzinfo=timezone.utc), CALMA, []))

    def test_dia_programado(self):
        # 03:30 GT = 09:30 UTC (así lo entrega Airflow); manual en 3.x: run_after.
        t = datetime(2026, 12, 11, 9, 30, tzinfo=timezone.utc)
        self.assertEqual(rc.dia_programado({"data_interval_end": t}), date(2026, 12, 11))
        self.assertEqual(rc.dia_programado({"data_interval_end": datetime(2026, 12, 11, 2, tzinfo=timezone.utc)}),
                         date(2026, 12, 10))
        self.assertEqual(rc.dia_programado({"dag_run": types.SimpleNamespace(run_after=t)}), date(2026, 12, 11))


# ---------- Servidor HTTP falso ----------

class Falso(BaseHTTPRequestHandler):
    respuestas = {}  # (método, ruta) -> (código, cuerpo dict o bytes)
    recibidas = []

    def _responder(self, metodo):
        partes = urlsplit(self.path)
        type(self).recibidas.append({"metodo": metodo, "ruta": partes.path, "query": parse_qs(partes.query),
                                     "token": self.headers.get("X-Pulso-Token")})
        codigo, cuerpo = type(self).respuestas.get((metodo, partes.path), (404, {"detail": "no existe"}))
        datos = cuerpo if isinstance(cuerpo, bytes) else json.dumps(cuerpo).encode()
        self.send_response(codigo)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(datos)))
        self.end_headers()
        self.wfile.write(datos)

    def do_GET(self):
        self._responder("GET")

    def do_POST(self):
        self.rfile.read(int(self.headers.get("Content-Length") or 0))
        self._responder("POST")

    def log_message(self, *a):
        pass


class ClienteHTTP(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.srv = ThreadingHTTPServer(("127.0.0.1", 0), Falso)
        cls.hilo = threading.Thread(target=cls.srv.serve_forever, daemon=True)
        cls.hilo.start()
        cls.base = f"http://127.0.0.1:{cls.srv.server_address[1]}"

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()
        cls.srv.server_close()

    def setUp(self):
        Falso.respuestas, Falso.recibidas = {}, []

    def post(self, codigo, cuerpo, **kw):
        Falso.respuestas[("POST", "/reentrenar")] = (codigo, cuerpo)
        return rc.reentrenar(kw.pop("motivo", "mensual"), kw.pop("corte", None), base=self.base, timeout=5)

    def test_200_terminal_y_parametros(self):
        for estado in ("ok", "no_apto", "ya_hecho"):
            r = self.post(200, {"estado": estado, "corrida": "c1", "decisiones": {"Ridge": "apto"}},
                          corte=date(2026, 12, 1))
            self.assertEqual(r["estado"], estado)
        pedida = Falso.recibidas[-1]
        self.assertEqual((pedida["metodo"], pedida["ruta"]), ("POST", "/reentrenar"))
        self.assertEqual(pedida["query"], {"motivo": ["mensual"], "corte": ["2026-12-01"]})
        # Sin corte (deriva): el parámetro no viaja; el entrenador pone el suyo.
        self.post(200, {"estado": "ok"}, motivo="deriva")
        self.assertEqual(Falso.recibidas[-1]["query"], {"motivo": ["deriva"]})
        self.post(200, {"estado": "ok"}, corte="2026-11-01")
        self.assertEqual(Falso.recibidas[-1]["query"]["corte"], ["2026-11-01"])

    def test_200_sin_estado_terminal_es_transitorio(self):
        with self.assertRaises(rc.Transitorio):
            self.post(200, {"estado": "pendiente"})
        with self.assertRaises(rc.Transitorio):
            self.post(200, b"<html>no es json</html>")

    def test_409_pendiente_con_faltan(self):
        with self.assertRaises(rc.Pendiente) as c:
            self.post(409, {"estado": "pendiente", "faltan": ["posdespacho firme de 2026-11-30"]})
        self.assertEqual(c.exception.faltan, ["posdespacho firme de 2026-11-30"])

    def test_409_en_curso_es_pendiente(self):
        with self.assertRaises(rc.Pendiente) as c:
            self.post(409, {"estado": "en_curso"})
        self.assertIn("en curso", str(c.exception))
        self.assertEqual(c.exception.faltan, [])

    def test_4xx_rechazado(self):
        for codigo in (400, 401, 404, 422):
            with self.assertRaises(rc.Rechazado):
                self.post(codigo, {"detail": "no"})

    def test_5xx_y_saturacion_transitorio(self):
        for codigo in (429, 500, 503):
            with self.assertRaises(rc.Transitorio):
                self.post(codigo, {"estado": "error"})

    def test_red_transitorio(self):
        with socket.socket() as s:  # puerto libre sin servidor escuchando
            s.bind(("127.0.0.1", 0))
            libre = s.getsockname()[1]
        with self.assertRaises(rc.Transitorio):
            rc.reentrenar("mensual", base=f"http://127.0.0.1:{libre}", timeout=2)
        with self.assertRaises(rc.Transitorio):
            rc.estado_entrenador(base=f"http://127.0.0.1:{libre}", timeout=2)

    def test_motivo_desconocido_no_llama(self):
        with self.assertRaises(rc.Rechazado):
            rc.reentrenar("semanal", base=self.base)
        self.assertEqual(Falso.recibidas, [])

    def test_token_en_post_y_no_en_get(self):
        Falso.respuestas[("GET", "/estado")] = (200, {"corridas": [], "en_curso": False})
        with mock.patch.dict("os.environ", {"PULSO_CIERRE_TOKEN": "s3creto"}):
            self.post(200, {"estado": "ok"})
            rc.estado_entrenador(base=self.base)
        self.assertEqual(Falso.recibidas[0]["token"], "s3creto")
        self.assertIsNone(Falso.recibidas[1]["token"])
        Falso.recibidas.clear()
        with mock.patch.dict("os.environ", {"PULSO_CIERRE_TOKEN": "  "}):
            self.post(200, {"estado": "ok"})
        self.assertIsNone(Falso.recibidas[0]["token"])

    def test_consultas_get(self):
        Falso.respuestas[("GET", "/api/modelos/deriva")] = (200, ALARMA)
        Falso.respuestas[("GET", "/estado")] = (200, {"corridas": [corrida("mensual", "2026-12-01")],
                                                      "en_curso": False, "ultimo_dia_datos": "2026-11-30"})
        self.assertEqual(rc.obtener_deriva(base=self.base), ALARMA)
        self.assertEqual(rc.estado_entrenador(base=self.base)["corridas"][0]["corte"], "2026-12-01")
        self.assertEqual([(p["metodo"], p["ruta"]) for p in Falso.recibidas],
                         [("GET", "/api/modelos/deriva"), ("GET", "/estado")])
        rc.obtener_deriva(base=self.base, hasta=date(2026, 11, 28))
        self.assertEqual(Falso.recibidas[-1]["query"], {"hasta": ["2026-11-28"]})

    def test_consultas_con_error(self):
        Falso.respuestas[("GET", "/estado")] = (503, {"detail": "arrancando"})
        with self.assertRaises(rc.Transitorio):
            rc.estado_entrenador(base=self.base)
        Falso.respuestas[("GET", "/estado")] = (200, {"corridas": "no es lista"})
        with self.assertRaises(rc.Transitorio):
            rc.estado_entrenador(base=self.base)
        with self.assertRaises(rc.Rechazado):  # 404: la ruta no existe en el servicio
            rc.obtener_deriva(base=self.base)

    def test_urls_por_entorno(self):
        with mock.patch.dict("os.environ", {"PULSO_URL": "http://otro:9000/", "PULSO_ENTRENADOR_URL": "http://e:1/"}):
            self.assertEqual((rc.base_url(), rc.entrenador_url()), ("http://otro:9000", "http://e:1"))
        with mock.patch.dict("os.environ", {}, clear=True):
            self.assertEqual((rc.base_url(), rc.entrenador_url()), ("http://pulso:8000", "http://entrenador:8002"))

    def test_excepciones_compartidas_con_el_cierre(self):
        self.assertIs(rc.Pendiente, pc.Pendiente)
        self.assertIs(rc.Rechazado, pc.Rechazado)
        self.assertIs(rc.Transitorio, pc.Transitorio)


# ---------- DAG con módulos airflow/pendulum falsos ----------

class Tarea:
    def __init__(self, registro, fn, kwargs):
        self.fn, self.kwargs, self.task_id = fn, kwargs, kwargs.get("task_id", fn.__name__)
        self.upstream = set()
        registro[self.task_id] = self

    def __rshift__(self, otra):
        otra.upstream.add(self.task_id)
        return otra


class FailEx(Exception):
    pass


class SkipEx(Exception):
    pass


def stubs():
    estado = {"dag": None, "tareas": {}}

    def dag(**kw):
        def deco(fn):
            def construir():
                estado["dag"] = kw
                fn()
            return construir
        return deco

    def task(**kw):
        def deco(fn):
            return lambda: Tarea(estado["tareas"], fn, kw)
        return deco

    airflow = types.ModuleType("airflow")
    sdk = types.ModuleType("airflow.sdk")
    sdk.dag, sdk.task = dag, task
    exc = types.ModuleType("airflow.sdk.exceptions")
    exc.AirflowFailException, exc.AirflowSkipException = FailEx, SkipEx
    pendulum = types.ModuleType("pendulum")
    pendulum.datetime = lambda *a, tz=None: (a, tz)
    return estado, {"airflow": airflow, "airflow.sdk": sdk, "airflow.sdk.exceptions": exc,
                    "pendulum": pendulum}


class DagReentrenamiento(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.estado, modulos = stubs()
        with mock.patch.dict(sys.modules, modulos):
            sys.modules.pop("pulso_reentrenamiento", None)
            cls.mod = importlib.import_module("pulso_reentrenamiento")
        sys.modules.pop("pulso_reentrenamiento", None)
        cls.dag, cls.t = cls.estado["dag"], cls.estado["tareas"]

    def test_configuracion(self):
        d = self.dag
        self.assertEqual(d["dag_id"], "pulso_reentrenamiento")
        self.assertIs(d["is_paused_upon_creation"], True)
        self.assertEqual(d["schedule"], "30 3 * * *")
        self.assertEqual(d["start_date"], ((2026, 12, 1), "America/Guatemala"))
        self.assertIs(d["catchup"], False)
        self.assertEqual(d["max_active_runs"], 1)
        self.assertEqual(d["tags"], ["pulso", "modelos"])
        self.assertIn("pausado", d["doc_md"])
        r = self.t["reentrenar"].kwargs
        self.assertEqual((r["retries"], r["retry_delay"], r["execution_timeout"]),
                         (6, timedelta(minutes=30), timedelta(minutes=70)))
        # El POST espera hasta 60 min: el límite de la tarea debe dejarle terminar.
        self.assertGreater(r["execution_timeout"].total_seconds(), rc.TIEMPO_REENTRENAR)

    def test_orden(self):
        self.assertEqual(list(self.t), ["evaluar", "reentrenar"])
        self.assertEqual(self.t["evaluar"].upstream, set())
        self.assertEqual(self.t["reentrenar"].upstream, {"evaluar"})
        self.assertEqual({k: v.kwargs.get("trigger_rule", "all_success") for k, v in self.t.items()},
                         {"evaluar": "all_success", "reentrenar": "all_success"})

    def contexto(self, dia=11, xcom=None):
        ti = types.SimpleNamespace(task_id="x", xcom_pull=lambda task_ids: xcom if task_ids == "evaluar" else None)
        # 03:30 GT del día = 09:30 UTC
        return {"data_interval_end": datetime(2026, 12, dia, 9, 30, tzinfo=timezone.utc), "ti": ti}

    def evaluar(self, dia, deriva, corridas):
        efecto_deriva = deriva if isinstance(deriva, Exception) else None
        with mock.patch.object(self.mod, "obtener_deriva", side_effect=efecto_deriva, return_value=deriva), \
                mock.patch.object(self.mod, "estado_entrenador", return_value={"corridas": corridas}):
            return self.t["evaluar"].fn(**self.contexto(dia))

    def test_evaluar_decide_mensual(self):
        self.assertEqual(self.evaluar(11, CALMA, []), {"motivo": "mensual", "corte": "2026-12-01"})

    def test_evaluar_sin_motivo_omite(self):
        with self.assertRaises(SkipEx):
            self.evaluar(10, CALMA, [])
        with self.assertRaises(SkipEx):
            self.evaluar(12, CALMA, [corrida("mensual", "2026-12-01")])

    def test_evaluar_monitor_caido_no_impide_el_mensual(self):
        self.assertEqual(self.evaluar(11, rc.Transitorio("caído"), [])["motivo"], "mensual")
        with self.assertRaises(SkipEx):
            self.evaluar(9, rc.Rechazado("404"), [])

    def test_evaluar_deriva(self):
        self.assertEqual(self.evaluar(9, ALARMA, []), {"motivo": "deriva", "corte": "2026-11-28"})

    def test_evaluar_pide_la_deriva_de_los_dias_firmes(self):
        """La alarma que cuenta es la de los 7 días anteriores al corte de la deriva (hoy − 11)."""
        with mock.patch.object(self.mod, "obtener_deriva", return_value=CALMA) as od, \
                mock.patch.object(self.mod, "estado_entrenador", return_value={"corridas": []}):
            with self.assertRaises(SkipEx):
                self.t["evaluar"].fn(**self.contexto(9))
        od.assert_called_once_with(hasta=date(2026, 11, 28))

    def test_evaluar_sin_estado_del_entrenador_reintenta(self):
        with mock.patch.object(self.mod, "obtener_deriva", return_value=CALMA), \
                mock.patch.object(self.mod, "estado_entrenador", side_effect=rc.Transitorio("caído")):
            with self.assertRaises(rc.Transitorio):
                self.t["evaluar"].fn(**self.contexto(11))

    def test_reentrenar_llama_con_la_decision(self):
        with mock.patch.object(self.mod, "reentrenar", return_value={"estado": "ok"}) as m:
            r = self.t["reentrenar"].fn(**self.contexto(xcom={"motivo": "mensual", "corte": "2026-12-01"}))
        self.assertEqual(r, {"estado": "ok"})
        m.assert_called_once_with("mensual", "2026-12-01")
        with mock.patch.object(self.mod, "reentrenar", return_value={"estado": "ok"}) as m:
            self.t["reentrenar"].fn(**self.contexto(xcom={"motivo": "deriva", "corte": "2026-11-28"}))
        m.assert_called_once_with("deriva", "2026-11-28")

    def test_reentrenar_rechazado_falla_y_pendiente_reintenta(self):
        decision = {"motivo": "mensual", "corte": "2026-12-01"}
        with mock.patch.object(self.mod, "reentrenar", side_effect=rc.Rechazado("422 corte futuro")):
            with self.assertRaises(FailEx):
                self.t["reentrenar"].fn(**self.contexto(xcom=decision))
        for exc in (rc.Pendiente("faltan datos"), rc.Transitorio("500")):
            with mock.patch.object(self.mod, "reentrenar", side_effect=exc):
                with self.assertRaises(type(exc)):
                    self.t["reentrenar"].fn(**self.contexto(xcom=decision))

    def test_reentrenar_sin_decision_falla_sin_llamar(self):
        with mock.patch.object(self.mod, "reentrenar") as m:
            with self.assertRaises(FailEx):
                self.t["reentrenar"].fn(**self.contexto(xcom=None))
        m.assert_not_called()


if __name__ == "__main__":
    unittest.main()
