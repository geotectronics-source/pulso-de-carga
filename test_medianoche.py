"""Pruebas sin red de la medianoche con fuente tardía y valores ausentes (F7, carril A).

Reproduce lo observado en vivo el 05/12/2026 (entrenamiento/auditoria/evidencia_medianoche_vivo_20261205.json):
el DEM SNI de la hora 23:00–24:00 del 04/12 («hora 24» de la gráfica del AMM) no estaba publicado
a las 00:05 ni a las 01:05 y apareció entre 01:05 y 02:05 GT. Aquí el día 28/11 hace de 04/12 y el
29/11 de 05/12, con la misma fuente simulada de test_cierre_horario (historico.csv y los libros
WEB28112026V1/WEB29112026V1).

Escenarios
  * Fuente tardía a medianoche con el DAG real (airflow/dags/pulso_cierre_horario.py con módulos de
    Airflow falsos, como test_dag_airflow): observar reintenta cada minuto (30 reintentos), responde
    409 de 00:05 a 00:35 (31 intentos) y registra su incidencia; reportar (all_done) falla sin observar y registra otra: dos avisos a coordinadores a
    las 00:35 (uno por etapa, decisión vigente de F4). A las 01:05 el barrido sigue pendiente; a las
    02:05 el barrido congela la hora como cierre tardío con mensajes «omitido_tardio», sin
    duplicados. El corte 0 del 29/11 NO se emite (política vigente: «no se fabrica una emisión con
    hora falsa»); la última emisión válida que cubre el día nuevo es la del corte 23 del 28/11.
  * Interconexión ausente en la gráfica: queda None («pendiente») en Operación, en el cierre
    congelado y en el texto del reporte; nunca se convierte en 0. Un 0.0 publicado se conserva tal
    cual (el AMM publica 0.0 en INTERCONEXIÓN cuando el intercambio neto es exportación y lo informa
    en INTER NETO, campo que Pulso no lee).
  * Medianoche normal: el corte 0 lleva 48 objetivos (24 de hoy + 24 de mañana) y el corte 19
    lleva 29 (5 + 24). La curva Ridge oficial de mañana existe solo con el programa de mañana; los
    modelos alternativos (SARIMAX, LightGBM) cubren siempre 48 − corte."""
import importlib
import json
import sys
import unittest
from copy import deepcopy
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import patch

import cierre_horario as ch
import operacion
import operacion_api
import pronostico_vivo as pv
from test_cierre_horario import Base, HIST, PLANES, D28, D29, mixto, t
from test_dag_airflow import FailEx, stubs   # también añade airflow/dags a sys.path
import pulso_cliente as pc

D30 = date(2026, 11, 30)
HORA_23 = "2026-11-28T23"            # 23:00–24:00 del 28/11 («hora 24» de la gráfica del AMM)
# Rótulos tal como los publica la gráfica del AMM (con tildes); operacion.FIELDS los normaliza.
ROTULOS = dict(vapor="TURBINA DE VAPOR", gas="TURBINA DE GAS", motores="MOTOR RECIPROCANTE",
               hidro="HIDROELÉCTRICA", geo="GEOTÉRMICA", solar="FOTOVOLTAICA", viento="EÓLICO",
               inter="INTERCONEXIÓN", real="DEM SNI")


def plan_d30():
    """Programa del 30/11 (no hay libro de ejemplo): el del 29/11 con otro nombre de archivo."""
    return dict(deepcopy(PLANES[D29]), file="WEB30112026.xlsx")


def dag_real():
    """Importa el DAG real con Airflow y pendulum falsos y devuelve (módulo, tareas, reintentos y
    espera de observar; sin valores propios de la tarea, los de default_args)."""
    estado, modulos = stubs()
    with patch.dict(sys.modules, modulos):
        sys.modules.pop("pulso_cierre_horario", None)
        mod = importlib.import_module("pulso_cierre_horario")
    sys.modules.pop("pulso_cierre_horario", None)
    args, obs = estado["dag"]["default_args"], estado["tareas"]["observar"].kwargs
    return mod, estado["tareas"], obs.get("retries", args["retries"]), obs.get("retry_delay", args["retry_delay"])


class Medianoche(Base):
    def setUp(self):
        super().setUp()
        self.reloj = None

    def ultimo(self, sql, args=()):
        filas = self.filas(sql, args)
        return filas[-1] if filas else None

    def emision(self, d, cut):
        f = self.ultimo("SELECT issued,event,forecast FROM live_issue WHERE day=? AND cut=? ORDER BY issued,rowid",
                        (str(d), cut))
        return f and dict(issued=f["issued"], evento=json.loads(f["event"]), curva=json.loads(f["forecast"]))

    def objetivos(self, e):
        """Objetivos de una emisión: curva Ridge de hoy + curva corregida de mañana (si hay programa)."""
        return len(e["curva"]) + len(e["evento"]["corrected"] or [])


class FuenteTardia(Medianoche):
    """La «hora 24» del 28/11 llega tarde: el DEM SNI aparece entre 01:05 y 02:05 del 29/11."""

    def correr_dag(self, mod, tareas, reintentos, espera, inicio):
        """Run de Airflow de ``inicio`` (HH:05 GT) con la semántica del DAG: recuperar → observar
        con ``reintentos`` reintentos cada ``espera`` (30 × 1 min) → pronosticar (all_success: no corre si observar falló) →
        reportar (all_done) → entregar. Las incidencias pasan por el on_failure_callback real."""
        fin = inicio.astimezone(timezone.utc)

        def ctx(tarea, exc=None, xcom=None):
            ti = SimpleNamespace(task_id=tarea, xcom_pull=lambda task_ids: xcom)
            return {"data_interval_end": fin, "ti": ti, "exception": exc}

        def ejecutar_etapa(etapa, hora):
            codigo, cuerpo = self.etapa(etapa, hora, self.reloj)
            return pc.clasificar(codigo, json.dumps(cuerpo), etapa, hora)

        def registrar(etapa, hora, mensaje):
            return bool(ch.registrar_incidencia(hora, etapa, mensaje, self.reloj))

        out = {}
        with patch.object(mod, "ejecutar_etapa", ejecutar_etapa), patch.object(mod, "registrar_incidencia", registrar):
            self.reloj = inicio
            out["recuperar"] = tareas["recuperar"].fn(**ctx("recuperar"))
            obs = None
            for intento in range(1 + reintentos):   # retries=30 cada minuto: 00:05, 00:06 … 00:35
                self.reloj = inicio + espera * intento
                try:
                    obs = tareas["observar"].fn(**ctx("observar"))
                    break
                except pc.Pendiente as e:
                    pendiente = e
            out["observar"] = obs
            if obs is None:
                mod._incidencia(ctx("observar", pendiente))
                try:
                    tareas["reportar"].fn(**ctx("reportar", xcom=None))
                except FailEx as e:   # AirflowFailException: sin reintentos, on_failure_callback
                    mod._incidencia(ctx("reportar", e))
                    out["reportar"] = str(e)
        return out

    def test_hora_23_tardia_a_medianoche(self):
        mod, tareas, reintentos, espera = dag_real()
        self.assertEqual((reintentos, espera), (30, timedelta(minutes=1)))
        # correr_dag reproduce estas reglas a mano: si el DAG cambia alguna (p. ej. entregar con all_done,
        # que en Airflow correría tras el fallo de reportar), la prueba debe enterarse.
        self.assertEqual({nombre: tarea.kwargs.get("trigger_rule") for nombre, tarea in tareas.items()},
                         dict(recuperar=None, observar="all_done", pronosticar=None, reportar="all_done", entregar=None))
        # Pulso operando: el cierre de las 22:00 sale normal a las 23:05 y emite el corte 23.
        res = self.cierre("2026-11-28T22", t(D28, 23))
        self.assertEqual({e: b["estado"] for e, (c, b) in res.items()}, {e: "ok" for e in ch.ETAPAS})
        e23 = self.emision(D28, 23)
        self.assertEqual((len(e23["curva"]), len(e23["evento"]["corrected"])), (1, 24))   # 1 de hoy + 24 del 29/11

        # 00:05 del 29/11: el AMM aún no publica el DEM SNI de la hora 24 del 28/11.
        self.fuente.ocultas.add((D28, 23))
        run = self.correr_dag(mod, tareas, reintentos, espera, t(D29, 0))
        self.assertIsNone(run["observar"])
        self.assertIn("observar no terminó", run["reportar"])
        etapas = ch.consultar_cierre(HORA_23)["etapas"]
        self.assertEqual({e: x["estado"] for e, x in etapas.items()},
                         dict(recuperar="ok", observar="incidencia", pronosticar="sin_ejecutar",
                              reportar="incidencia", entregar="sin_ejecutar"))
        self.assertEqual(etapas["observar"]["intentos"], 31)   # 00:05, 00:06 … 00:35
        self.assertEqual(etapas["observar"]["detalle"]["faltan"], ["DEM SNI de la hora"])
        inc = self.filas("SELECT etapa,mensaje,creado FROM cierre_incidencia WHERE hora=? ORDER BY id", (HORA_23,))
        self.assertEqual([i["etapa"] for i in inc], ["observar", "reportar"])
        self.assertEqual(inc[0]["mensaje"], f"observar {HORA_23}: pendiente, faltan DEM SNI de la hora")
        self.assertEqual(inc[1]["mensaje"], f"Sin reporte del cierre {HORA_23}: observar no terminó")
        self.assertEqual({i["creado"] for i in inc}, {ch._iso(t(D29, 0, 35))})
        # Dos avisos de incidencia por una sola causa (uno por etapa), solo a coordinadores.
        avisos = self.filas("SELECT etapa,destinatario,estado FROM mensajes WHERE tipo='incidencia' ORDER BY id")
        self.assertEqual(avisos, [dict(etapa="observar", destinatario="simulado:coordinadores", estado="simulado"),
                                  dict(etapa="reportar", destinatario="simulado:coordinadores", estado="simulado")])
        textos = [m["texto"] for m in self.filas("SELECT texto FROM mensajes WHERE tipo='incidencia' ORDER BY id")]
        self.assertTrue(all(x.startswith("Pulso · Incidencia del cierre 28/11/2026 · Hora 24 · 23:00–24:00 GT\n")
                            for x in textos), textos)
        self.assertEqual(self.contar("SELECT count(*) FROM cierre WHERE dia=? AND hora=23", (str(D28),)), 0)
        self.assertEqual(self.contar("SELECT count(*) FROM reporte WHERE dia=? AND hora=23", (str(D28),)), 0)

        # 00:30, tablero abierto: sin cierre de las 23:00 no hay emisión del corte 0.
        with pv.lock:
            vivo = pv.make_live(D29, t(D29, 0, 30))
        self.assertEqual(vivo["forecasts"], [[]])
        self.assertIn("DEM SNI pendiente para el último intervalo cerrado.", vivo["warnings"])
        self.assertIn("Proyección pendiente de los insumos del corte.", vivo["warnings"])
        self.assertIsNone(self.emision(D29, 0))

        # 01:05: el run del cierre de las 00:00 barre la hora 23 y sigue pendiente.
        res = self.cierre("2026-11-29T00", t(D29, 1))
        self.assertEqual(res["recuperar"][1]["detalle"]["huecos"],
                         [dict(hora=HORA_23, observar="pendiente", faltan=["DEM SNI de la hora"])])
        self.assertEqual({e: b["estado"] for e, (c, b) in res.items()}, {e: "ok" for e in ch.ETAPAS})
        self.assertFalse(self.reporte(D29, 0)["tardio"])
        self.assertEqual(self.objetivos(self.emision(D29, 1)), 23)   # corte 1: 23 de hoy; sin programa del 30/11
        self.assertEqual(ch.huecos(ch.leer_hora("2026-11-29T01")), [HORA_23])
        self.assertEqual(self.contar("SELECT count(*) FROM cierre_incidencia"), 2)   # el barrido no avisa

        # Entre 01:05 y 02:05 el AMM publica la hora; a las 02:05 el barrido la congela como tardía.
        self.fuente.ocultas.clear()
        res = self.cierre("2026-11-29T01", t(D29, 2))
        self.assertEqual(res["recuperar"][1]["detalle"]["huecos"],
                         [dict(hora=HORA_23, observar="ok", reportar="ok", entregar="ok")])
        rep = self.reporte(D28, 23)
        self.assertTrue(rep["tardio"])
        self.assertEqual(rep["creado"], ch._iso(t(D29, 2)))
        self.assertIn("Jornada 28/11/2026 · Hora 24 · 23:00–24:00 GT · cierre tardío", rep["texto"])
        self.assertEqual(rep["valores"]["campos"]["demanda_local_observada"], float(HIST[("2026-11-28", 23)]["actual"]))
        self.assertIn("cierre tardío", rep["valores"]["anticipado"]["motivo"])
        self.assertEqual(self.contar("SELECT count(*) FROM aviso WHERE hora_cierre=? AND tipo='anticipado'", (HORA_23,)), 0)
        msgs = self.filas("SELECT tipo,destinatario,estado FROM mensajes WHERE dia=? AND hora=23 AND tipo!='incidencia'",
                          (str(D28),))
        alerta = bool(rep["valores"]["alerta"])
        self.assertEqual(len(msgs), 2 * (1 + alerta))
        self.assertEqual({m["estado"] for m in msgs}, {"omitido_tardio"})
        etapas = ch.consultar_cierre(HORA_23)["etapas"]
        self.assertEqual(etapas["observar"]["intentos"], 33)   # 31 del run de 00:05 + barridos de 01:05 y 02:05
        self.assertEqual(etapas["pronosticar"]["estado"], "sin_ejecutar")   # el barrido no la ejecuta

        # Política vigente: el corte 0 del 29/11 nunca se emite; pronosticar lo declara «omitido».
        codigo, cuerpo = self.etapa("pronosticar", HORA_23, t(D29, 2, 10))
        self.assertEqual((codigo, cuerpo["estado"]), (200, "omitido"))
        self.assertIn("no se fabrica una emisión con hora falsa", cuerpo["detalle"]["motivo"])
        self.assertEqual(self.contar("SELECT count(*) FROM live_issue WHERE day=? AND cut=0", (str(D29),)), 0)
        with pv.lock:
            vivo = pv.make_live(D29, t(D29, 2, 20))
        self.assertEqual(vivo["forecasts"][0], [])
        self.assertEqual([len(f) for f in vivo["forecasts"][1:]], [23, 22])
        self.assertEqual(vivo["previous"]["actual"], float(HIST[("2026-11-28", 23)]["actual"]))   # ya congelada

        # Sin duplicados: el run de 03:05 ya no ve huecos y repetir las etapas no agrega filas.
        antes = (self.filas("SELECT * FROM reporte"), self.filas("SELECT * FROM mensajes"),
                 self.filas("SELECT * FROM cierre_incidencia"))
        res = self.cierre("2026-11-29T02", t(D29, 3), ("recuperar",))
        self.assertEqual(res["recuperar"][1]["detalle"]["huecos"], [])
        for etapa in ("observar", "reportar", "entregar"):
            self.assertEqual(self.etapa(etapa, HORA_23, t(D29, 3, 10))[1]["estado"], "ya_hecho")
        self.assertEqual(antes, (self.filas("SELECT * FROM reporte"), self.filas("SELECT * FROM mensajes"),
                                 self.filas("SELECT * FROM cierre_incidencia")))
        self.assertEqual(self.contar("""SELECT max(n) FROM (SELECT count(*) n FROM mensajes
                                        GROUP BY tipo,dia,hora,etapa,destinatario)"""), 1)


class Interconexion(Medianoche):
    """Interconexión ausente frente a un 0.0 publicado por el AMM."""

    def test_parse_scada_ausente_queda_none(self):
        filas = []
        for hora, valores in ((22, dict(real=1821.39, inter=None, vapor=800.0)),          # potencia null
                              (23, dict(real=1634.08, inter=0.0, vapor=794.44)),           # 0.0 publicado
                              (24, dict(real=1600.5, vapor=790.0))):                        # sin fila INTERCONEXIÓN
            filas += [dict(hora=str(hora), potencia=v, tipo=ROTULOS[k]) for k, v in valores.items()]
        filas.append(dict(hora="23", potencia=-6.91, tipo="INTER NETO"))   # campo que Pulso no lee
        horas = operacion.parse_scada(json.dumps(filas), D28, t(D29, 2))
        self.assertNotIn("inter", horas[21])
        self.assertEqual(horas[22]["inter"], 0.0)
        self.assertEqual(set(horas[22]), {"real", "inter", "vapor"})
        # «hora 24» es 23:00–24:00 del mismo día de la consulta, no las 00:00 del día siguiente.
        self.assertEqual((horas[23]["real"], "inter" in horas[23]), (1600.5, False))
        # Horas sin DEM SNI quedan vacías aunque el AMM publique 0.0 o valores parciales en las demás.
        # La consulta es posterior a esas horas (23:20 del mismo día), así que solo la regla «sin DEM SNI»
        # puede vaciarlas; la de horas futuras no interviene.
        filas = [dict(hora="9", potencia=114.96, tipo="INTERCONEXIÓN"), dict(hora="9", potencia=760.0, tipo="TURBINA DE VAPOR"),
                 dict(hora="10", potencia=0.0, tipo="INTERCONEXIÓN"), dict(hora="10", potencia=0.0, tipo="TURBINA DE VAPOR"),
                 dict(hora="11", potencia=1500.0, tipo="DEM SNI")]
        horas = operacion.parse_scada(json.dumps(filas), D29, t(D29, 23, 20))
        self.assertEqual(horas[8], {})
        self.assertEqual(horas[9], {})
        self.assertEqual(horas[10], {"real": 1500.0})   # control: una hora pasada con DEM SNI sí se conserva
        # El caso de la medianoche: «hora 24» del día anterior consultada a las 00:35 con el relleno 0.0
        # del AMM y sin DEM SNI no se guarda como un 0 observado.
        filas = [dict(hora="24", potencia=0.0, tipo="INTERCONEXIÓN"), dict(hora="24", potencia=0.0, tipo="TURBINA DE VAPOR")]
        self.assertEqual(operacion.parse_scada(json.dumps(filas), D28, t(D29, 0, 35))[23], {})

    def test_cierre_con_interconexion_ausente(self):
        """La gráfica (armada con los rótulos del AMM y leída con operacion.parse_scada) no trae
        INTERCONEXIÓN de las 23:00 del 28/11: el cierre la congela como None y el texto dice «pendiente»."""
        fuente = self.fuente

        def collect(day):
            data = fuente(day)
            filas = [dict(hora=str(h + 1), potencia=v, tipo=ROTULOS[k])
                     for h, x in enumerate(data["scada"]) for k, v in x.items()
                     if not (day == D28 and h == 23 and k == "inter")]
            return dict(data, scada=operacion.parse_scada(json.dumps(filas), day, fuente.ahora))
        with patch.object(operacion_api, "collect", collect):
            res = self.cierre(HORA_23, t(D29, 0), ("observar", "reportar"))
            self.assertEqual({e: b["estado"] for e, (c, b) in res.items()}, dict(observar="ok", reportar="ok"))
            v = self.reporte(D28, 23)["valores"]["campos"]
            self.assertIsNone(v["interconexion_observada"])
            self.assertIsNotNone(v["generacion_nacional"])
            self.assertIn("4) Interconexión observada: pendiente · INTERCONEXIÓN · AMM", self.reporte(D28, 23)["texto"])
            cierre = json.loads(self.filas("SELECT valores FROM cierre WHERE dia=? AND hora=23", (str(D28),))[0]["valores"])
            self.assertIsNone(cierre["interconexion_observada"])
            fuente.ahora = t(D29, 0, 20)
            op = operacion_api.operation_data(D28, force=True)
            self.assertIsNone(op["scada"][23].get("inter"))           # ni la fuente ni el cierre la vuelven 0
            self.assertEqual(op["scada"][22]["inter"], mixto(float(HIST[("2026-11-28", 22)]["actual"]), 22)["inter"])


class Objetivos(Medianoche):
    """Medianoche normal: 48 objetivos en el corte 0 y 29 en el corte 19 (requisito)."""

    def test_corte_0_sin_programa_de_manana(self):
        # Caso habitual en vivo: a las 00:05 el AMM aún no publica el programa del día siguiente.
        res = self.cierre(HORA_23, t(D29, 0), ("observar", "pronosticar"))
        self.assertEqual(res["pronosticar"][1]["detalle"]["objetivos_hoy"], 24)
        e0 = self.emision(D29, 0)
        self.assertIsNone(e0["evento"]["corrected"])
        self.assertEqual(self.objetivos(e0), 24)                                   # Ridge: solo hoy
        self.assertEqual({m: len(c) for m, c in e0["evento"]["models"].items()}, {"SARIMAX": 48, "LightGBM": 48, "ElasticNet": 48})

    def test_corte_0_tiene_48_y_corte_19_tiene_29(self):
        with patch.dict(PLANES, {D30: plan_d30()}):   # programa del 30/11 ya recibido
            res = self.cierre(HORA_23, t(D29, 0), ("observar", "pronosticar"))
            self.assertEqual(res["pronosticar"][1]["detalle"]["dia_corte"], "2026-11-29")
            e0 = self.emision(D29, 0)
            self.assertEqual((len(e0["curva"]), len(e0["evento"]["corrected"])), (24, 24))
            self.assertEqual(self.objetivos(e0), 48)
            self.assertEqual(e0["evento"]["version"], "WEB30112026.xlsx")
            self.assertEqual({m: len(c) for m, c in e0["evento"]["models"].items()}, {"SARIMAX": 48, "LightGBM": 48, "ElasticNet": 48})
            res = self.cierre("2026-11-29T18", t(D29, 19), ("observar", "pronosticar"))
            self.assertEqual(res["pronosticar"][1]["detalle"]["objetivos_hoy"], 5)
            e19 = self.emision(D29, 19)
            self.assertEqual(self.objetivos(e19), 29)
            self.assertEqual({m: len(c) for m, c in e19["evento"]["models"].items()}, {"SARIMAX": 29, "LightGBM": 29, "ElasticNet": 29})


if __name__ == "__main__":
    unittest.main()
