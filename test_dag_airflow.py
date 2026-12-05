"""Pruebas del cliente del cierre horario y del DAG de Airflow, sin Airflow ni red."""
import importlib
import io
import json
import sys
import types
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock
from urllib.error import HTTPError, URLError

DAGS = Path(__file__).resolve().parent / "airflow" / "dags"
sys.path.insert(0, str(DAGS))
import pulso_cliente as pc  # noqa: E402

GT = timezone(timedelta(hours=-6))


class Respuesta:
    def __init__(self, status, datos):
        self.status, self._cuerpo = status, json.dumps(datos).encode()

    def read(self):
        return self._cuerpo

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def http_error(code, datos):
    return HTTPError("http://pulso", code, "x", {}, io.BytesIO(json.dumps(datos).encode()))


class HoraDeCierre(unittest.TestCase):
    def test_hh05_cierra_hora_anterior(self):
        self.assertEqual(pc.hora_de_cierre(datetime(2026, 12, 4, 8, 5, tzinfo=GT)), "2026-12-04T07")

    def test_medianoche_pasa_al_dia_anterior(self):
        self.assertEqual(pc.hora_de_cierre(datetime(2026, 12, 5, 0, 5, tzinfo=GT)), "2026-12-04T23")

    def test_utc_se_convierte_a_gt(self):
        # 14:05 UTC = 08:05 GT (así entrega Airflow logical_date / data_interval_end)
        self.assertEqual(pc.hora_de_cierre(datetime(2026, 12, 4, 14, 5, tzinfo=timezone.utc)),
                         "2026-12-04T07")
        self.assertEqual(pc.hora_de_cierre(datetime(2026, 12, 5, 6, 5, tzinfo=timezone.utc)),
                         "2026-12-04T23")

    def test_sin_zona_se_toma_como_gt(self):
        self.assertEqual(pc.hora_de_cierre(datetime(2026, 12, 4, 8, 5)), "2026-12-04T07")

    def test_reintento_del_mismo_run_misma_hora(self):
        # El reintento de las 08:40 conserva el contexto del run de las 08:05; el reloj no influye.
        programado = datetime(2026, 12, 4, 14, 5, tzinfo=timezone.utc)
        contexto = {"data_interval_end": programado, "logical_date": programado - timedelta(hours=1)}
        self.assertEqual(pc.hora_de_cierre(pc.instante_programado(contexto)), "2026-12-04T07")
        self.assertEqual(pc.hora_de_cierre(datetime(2026, 12, 4, 8, 40, tzinfo=GT)), "2026-12-04T07")

    def test_instante_segun_version(self):
        t = datetime(2026, 12, 4, 14, 5, tzinfo=timezone.utc)
        # Airflow 2.x: logical_date es el inicio del intervalo; manda data_interval_end
        self.assertEqual(pc.instante_programado({"logical_date": t - timedelta(hours=1),
                                                 "data_interval_end": t}), t)
        # Airflow 3.x manual sin logical_date: run_after
        self.assertEqual(pc.instante_programado({"logical_date": None, "data_interval_end": None,
                                                 "run_after": t}), t)
        self.assertEqual(pc.instante_programado({"dag_run": types.SimpleNamespace(run_after=t)}), t)
        with self.assertRaises(ValueError):
            pc.instante_programado({})

    def test_disparo_manual_usa_el_instante_del_disparo(self):
        # 2.x manual a las 08:02: data_interval_end se alinea al cron anterior (07:05) y daría «…T06».
        disparo = datetime(2026, 12, 4, 8, 2, tzinfo=GT)
        for tipo in ("manual", types.SimpleNamespace(value="manual")):
            ctx = {"data_interval_end": datetime(2026, 12, 4, 7, 5, tzinfo=GT), "logical_date": disparo,
                   "dag_run": types.SimpleNamespace(run_type=tipo)}
            self.assertEqual(pc.hora_de_cierre(pc.instante_programado(ctx)), "2026-12-04T07")
        programado = {"data_interval_end": datetime(2026, 12, 4, 8, 5, tzinfo=GT),
                      "logical_date": datetime(2026, 12, 4, 7, 5, tzinfo=GT),
                      "dag_run": types.SimpleNamespace(run_type="scheduled")}
        self.assertEqual(pc.hora_de_cierre(pc.instante_programado(programado)), "2026-12-04T07")


class Clasificacion(unittest.TestCase):
    def llamar(self, efecto):
        with mock.patch.object(pc, "urlopen", side_effect=efecto) as m:
            try:
                return pc.ejecutar_etapa("observar", "2026-12-04T07", base="http://pulso:8000")
            finally:
                self.url = m.call_args[0][0].full_url if m.call_args else None
                self.metodo = m.call_args[0][0].get_method() if m.call_args else None

    def test_200_terminal(self):
        for estado in ("ok", "ya_hecho", "omitido"):
            r = self.llamar([Respuesta(200, {"hora": "2026-12-04T07", "etapa": "observar",
                                             "estado": estado, "detalle": {}})])
            self.assertEqual(r["estado"], estado)
        self.assertEqual(self.url, "http://pulso:8000/api/cierre/observar?hora=2026-12-04T07")
        self.assertEqual(self.metodo, "POST")

    def test_200_sin_estado_terminal_es_transitorio(self):
        with self.assertRaises(pc.Transitorio):
            self.llamar([Respuesta(200, {"estado": "raro"})])

    def test_409_pendiente(self):
        with self.assertRaises(pc.Pendiente) as c:
            self.llamar(http_error(409, {"estado": "pendiente", "faltan": ["DEM SNI 07"]}))
        self.assertEqual(c.exception.faltan, ["DEM SNI 07"])

    def test_422_rechazado(self):
        with self.assertRaises(pc.Rechazado):
            self.llamar(http_error(422, {"detail": "hora futura"}))

    def test_500_transitorio(self):
        with self.assertRaises(pc.Transitorio):
            self.llamar(http_error(500, {"detail": "boom"}))
        with self.assertRaises(pc.Transitorio):
            self.llamar(http_error(503, {}))

    def test_red_transitorio(self):
        for e in (URLError("connection refused"), TimeoutError("timed out"), ConnectionResetError()):
            with self.assertRaises(pc.Transitorio):
                self.llamar(e)

    def test_etapa_desconocida(self):
        with self.assertRaises(pc.Rechazado):
            pc.ejecutar_etapa("borrar", "2026-12-04T07")

    def test_incidencia_no_lanza(self):
        with mock.patch.object(pc, "urlopen", return_value=Respuesta(200, {"estado": "ok"})) as m:
            self.assertTrue(pc.registrar_incidencia("observar", "2026-12-04T07", "AMM sin publicar\nx",
                                                    base="http://pulso:8000"))
        url = m.call_args[0][0].full_url
        self.assertTrue(url.startswith("http://pulso:8000/api/cierre/incidencia?"))
        self.assertIn("hora=2026-12-04T07", url)
        self.assertIn("etapa=observar", url)
        self.assertIn("mensaje=AMM+sin+publicar%0Ax", url)
        with mock.patch.object(pc, "urlopen", side_effect=URLError("caído")):
            self.assertFalse(pc.registrar_incidencia("observar", "2026-12-04T07", "x"))

    def test_token_compartido_en_cabecera(self):
        with mock.patch.dict("os.environ", {"PULSO_CIERRE_TOKEN": "s3creto"}):
            self.llamar([Respuesta(200, {"estado": "ok"})])
            with mock.patch.object(pc, "urlopen", return_value=Respuesta(200, {"estado": "ok"})) as m:
                pc.registrar_incidencia("observar", "2026-12-04T07", "x", base="http://pulso:8000")
            self.assertEqual(m.call_args[0][0].get_header("X-pulso-token"), "s3creto")
        with mock.patch.dict("os.environ", {"PULSO_CIERRE_TOKEN": ""}):
            with mock.patch.object(pc, "urlopen", return_value=Respuesta(200, {"estado": "ok"})) as m:
                pc.ejecutar_etapa("observar", "2026-12-04T07", base="http://pulso:8000")
            self.assertIsNone(m.call_args[0][0].get_header("X-pulso-token"))

    def test_url_por_entorno(self):
        with mock.patch.dict("os.environ", {"PULSO_URL": "http://otro:9000/"}):
            self.assertEqual(pc.base_url(), "http://otro:9000")
        with mock.patch.dict("os.environ", {}, clear=True):
            self.assertEqual(pc.base_url(), "http://pulso:8000")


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
    exc.AirflowFailException = FailEx
    pendulum = types.ModuleType("pendulum")
    pendulum.datetime = lambda *a, tz=None: (a, tz)
    return estado, {"airflow": airflow, "airflow.sdk": sdk, "airflow.sdk.exceptions": exc,
                    "pendulum": pendulum}


class DagAirflow(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.estado, modulos = stubs()
        with mock.patch.dict(sys.modules, modulos):
            sys.modules.pop("pulso_cierre_horario", None)
            cls.mod = importlib.import_module("pulso_cierre_horario")
        sys.modules.pop("pulso_cierre_horario", None)
        cls.dag, cls.t = cls.estado["dag"], cls.estado["tareas"]

    def test_configuracion(self):
        d = self.dag
        self.assertEqual(d["dag_id"], "pulso_cierre_horario")
        self.assertEqual(d["schedule"], "5 * * * *")
        self.assertEqual(d["start_date"][1], "America/Guatemala")
        self.assertIs(d["catchup"], False)
        self.assertEqual(d["max_active_runs"], 1)
        a = d["default_args"]
        self.assertEqual(a["retries"], 6)
        self.assertEqual(a["retry_delay"], timedelta(minutes=5))
        self.assertIs(a["on_failure_callback"], self.mod._incidencia)
        # observar reintenta cada minuto (el AMM publica el DEM SNI entre HH:05 y HH:10): 30 × 1 min,
        # último intento hacia HH:35 como antes. Las demás etapas conservan 6 × 5 min.
        obs = self.t["observar"].kwargs
        self.assertEqual((obs["retries"], obs["retry_delay"]), (30, timedelta(minutes=1)))
        self.assertEqual(obs["retries"] * obs["retry_delay"], a["retries"] * a["retry_delay"])
        self.assertEqual({k for k, v in self.t.items() if "retry_delay" in v.kwargs}, {"observar"})
        self.assertEqual({k: v.kwargs.get("retries", a["retries"]) for k, v in self.t.items()},
                         dict(recuperar=2, observar=30, pronosticar=6, reportar=6, entregar=6))

    def test_orden_y_reglas(self):
        t = self.t
        self.assertEqual(list(t), ["recuperar", "observar", "pronosticar", "reportar", "entregar"])
        self.assertEqual(t["recuperar"].upstream, set())
        self.assertEqual(t["observar"].upstream, {"recuperar"})
        self.assertEqual(t["pronosticar"].upstream, {"observar"})
        self.assertEqual(t["reportar"].upstream, {"observar", "pronosticar"})
        self.assertEqual(t["entregar"].upstream, {"reportar"})
        regla = {k: v.kwargs.get("trigger_rule", "all_success") for k, v in t.items()}
        self.assertEqual(regla, {"recuperar": "all_success", "observar": "all_done",
                                 "pronosticar": "all_success", "reportar": "all_done",
                                 "entregar": "all_success"})
        self.assertEqual(t["recuperar"].kwargs.get("retries"), 2)

    def contexto(self, xcom=None):
        ti = types.SimpleNamespace(task_id="x", xcom_pull=lambda task_ids: xcom)
        return {"data_interval_end": datetime(2026, 12, 4, 14, 5, tzinfo=timezone.utc), "ti": ti}

    def test_tareas_llaman_al_servicio(self):
        with mock.patch.object(self.mod, "ejecutar_etapa", return_value={"estado": "ok"}) as m:
            self.t["observar"].fn(**self.contexto())
            self.t["reportar"].fn(**self.contexto(xcom={"estado": "ok"}))
        self.assertEqual(m.call_args_list, [mock.call("observar", "2026-12-04T07"),
                                            mock.call("reportar", "2026-12-04T07")])

    def test_422_falla_sin_reintento_y_409_reintenta(self):
        with mock.patch.object(self.mod, "ejecutar_etapa", side_effect=pc.Rechazado("hora futura")):
            with self.assertRaises(FailEx):
                self.t["entregar"].fn(**self.contexto())
        with mock.patch.object(self.mod, "ejecutar_etapa", side_effect=pc.Pendiente("falta")):
            with self.assertRaises(pc.Pendiente):
                self.t["observar"].fn(**self.contexto())

    def test_pronosticar_no_retiene_el_reporte_despues_de_hh20(self):
        # Programado 08:05 GT: hasta las 08:19 un 409 se reintenta; desde las 08:20 falla sin reintento
        # para que reportar (all_done) salga dentro del run aunque observar haya terminado tarde.
        pendiente = pc.Pendiente("pronosticar 2026-12-04T07: pendiente, faltan Clima del cierre pendiente")
        with mock.patch.object(self.mod, "ejecutar_etapa", side_effect=pendiente):
            with mock.patch.object(self.mod, "reloj", return_value=datetime(2026, 12, 4, 8, 15, tzinfo=GT)):
                with self.assertRaises(pc.Pendiente):
                    self.t["pronosticar"].fn(**self.contexto())
            with mock.patch.object(self.mod, "reloj", return_value=datetime(2026, 12, 4, 8, 35, tzinfo=GT)):
                with self.assertRaises(FailEx) as c:
                    self.t["pronosticar"].fn(**self.contexto())
        self.assertIn("Clima del cierre pendiente", str(c.exception))
        self.assertIn("08:20 GT", str(c.exception))
        # observar no tiene plazo propio: la fuente tardía se sigue esperando con los reintentos.
        with mock.patch.object(self.mod, "ejecutar_etapa", side_effect=pendiente),                 mock.patch.object(self.mod, "reloj", return_value=datetime(2026, 12, 4, 8, 35, tzinfo=GT)):
            with self.assertRaises(pc.Pendiente):
                self.t["observar"].fn(**self.contexto())

    def test_reportar_falla_sin_observar(self):
        with mock.patch.object(self.mod, "ejecutar_etapa") as m:
            with self.assertRaises(FailEx):
                self.t["reportar"].fn(**self.contexto(xcom=None))
        m.assert_not_called()

    def test_incidencia_al_agotar_reintentos(self):
        ctx = self.contexto()
        ctx["ti"].task_id = "observar"
        ctx["exception"] = pc.Pendiente("pendiente, faltan DEM SNI")
        with mock.patch.object(self.mod, "registrar_incidencia", return_value=True) as m:
            self.mod._incidencia(ctx)
        m.assert_called_once_with("observar", "2026-12-04T07", "pendiente, faltan DEM SNI")


if __name__ == "__main__":
    unittest.main()
