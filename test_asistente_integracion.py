"""Integración del asistente gerencial (F5) de punta a punta, sin red.

Cadena real: asistente.responder → herramientas del servidor MCP REAL (pulso_mcp) → servicio Pulso
(consulta_api) → cierre persistido de cierre_horario. Solo el modelo de lenguaje es simulado: un
modelo determinista que pide herramientas reales por palabras clave y redacta con sus resultados
(entrenamiento/evaluar_llm.ModeloSimulado), o uno que falla con la excepción de openai que
corresponda (FallaForzada). Nada sale a OpenRouter.

Estado (entrenamiento/evaluar_llm.EstadoFijo): jornada simulada del 29/11/2026 con la fuente de
test_e2e_cierre (FuenteJornada), reloj simulado y base SQLite temporal. La UMD de la hora 08 la marca
el operador a las 09:02; las horas 08 y 09 se cierran (cinco etapas) a las 09:05 y 10:05; el AMM sube
37 MW la hora 09 a las 11:00 (después del cierre) y publica la hora 10 a las 11:30 (exactamente +5 %).

Transportes del MCP que se prueban:
  * en memoria (mcp.shared.memory) con pulso_mcp.cliente → httpx.ASGITransport (casi todas);
  * stdio: asistente.herramientas_mcp() lanza «python pulso_mcp.py» contra el servicio servido con
    uvicorn en 127.0.0.1 (ruta por defecto, sin PULSO_MCP_URL);
  * streamable-http: «python pulso_mcp.py --http» en 127.0.0.1 y PULSO_MCP_URL (ruta de Compose).
También prueba el arnés de evaluación (entrenamiento/evaluar_llm.py): modo simulado y modo real con
los modelos de OpenRouter sustituidos, registro separado en MLflow (base temporal) y el modo real
sin clave, que termina sin llamar a nada."""
import asyncio
import contextlib
import io
import json
import logging
import os
import re
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx
import uvicorn
from fastapi.testclient import TestClient
from langchain_mcp_adapters.tools import load_mcp_tools
from mcp.shared.memory import create_connected_server_and_client_session

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / "entrenamiento"))
import evaluar_llm as ev  # noqa: E402
import asistente as a  # noqa: E402
import pulso_mcp  # noqa: E402
import service  # noqa: E402
from test_cierre_horario import HIST, D29  # noqa: E402

HERRAMIENTAS = {"fecha_hora_actual", "demanda", "proyeccion", "desvio", "ultima_maquina_despachada",
                "costo_y_poe", "resumen_jornada", "reporte_hora"}
TECNOLOGIAS = ("vapor", "geo", "viento", "solar", "hidro", "gas", "motores")
PRECISO = ("simulado/preciso", ev.ModeloSimulado())


def puerto_libre() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def valor_reporte(texto: str, etiqueta: str) -> str:
    """Texto del valor de una línea del reporte: «1) Demanda local observada: 1,440.8 MW · DEM…» → «1,440.8 MW»."""
    return re.search(rf"{re.escape(etiqueta)}: (.+?)(?: · |$)", texto, re.M)[1]


class Espia(httpx.AsyncBaseTransport):
    """Registra cada solicitud del MCP al servicio y la pasa al servicio en memoria."""
    def __init__(self, registro):
        self.registro, self.base = registro, httpx.ASGITransport(app=service.app)

    async def handle_async_request(self, request):
        self.registro.append((request.method, request.url.path))
        return await self.base.handle_async_request(request)


class Integracion(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.estado = ev.EstadoFijo().__enter__()
        cls.nivel = a.log.level
        a.log.setLevel(logging.ERROR)   # los fallos forzados se registran como advertencias

    @classmethod
    def tearDownClass(cls):
        a.log.setLevel(cls.nivel)
        cls.estado.__exit__(None, None, None)

    def setUp(self):
        self.estado.en("10:20")
        self.api = TestClient(service.app, base_url="http://localhost:8000")
        self.http = []
        self.enterContext(patch.object(pulso_mcp, "cliente", lambda: httpx.AsyncClient(
            transport=Espia(self.http), base_url="http://pulso", timeout=15)))

    # ------------------------------------------------------------------ utilidades
    def preguntar(self, pregunta, modelos=None, reloj=None):
        ahora = self.estado.en(reloj) if reloj else self.estado.reloj

        async def correr():
            async with create_connected_server_and_client_session(pulso_mcp.mcp._mcp_server) as sesion:
                herramientas = await load_mcp_tools(sesion)
                self.assertEqual({t.name for t in herramientas}, HERRAMIENTAS)
                return await a.responder(pregunta, herramientas=herramientas, modelos=modelos, ahora=ahora)
        return asyncio.run(correr())

    def herramienta(self, nombre, **args):
        async def correr():
            async with create_connected_server_and_client_session(pulso_mcp.mcp._mcp_server) as sesion:
                t = next(t for t in await load_mcp_tools(sesion) if t.name == nombre)
                return a._a_dict(await t.ainvoke(args))
        return asyncio.run(correr())

    def reporte(self, h):
        filas = self.api.get(f"/api/reportes/{D29}").json()
        return next(r for r in filas if r["hora"] == h)

    def operacion(self):
        r = self.api.get(f"/api/operacion/{D29}")
        self.assertEqual(r.status_code, 200)
        return r.json()

    def assertCifrasDelReporte(self, respuesta, h, etiquetas=("1) Demanda local observada", "2) Demanda programada",
                                                             "3) Generación nacional", "4) Interconexión observada")):
        texto = self.reporte(h)["texto"]
        for etiqueta in etiquetas:
            self.assertIn(valor_reporte(texto, etiqueta), respuesta, etiqueta)

    def assertCita(self, r, *partes):
        ultima = r["respuesta"].rstrip().splitlines()[-1]
        self.assertEqual(ultima, r["fuente"])
        for p in partes:
            self.assertIn(p, r["fuente"])

    # ------------------------------------------------------------------ pruebas
    def test_a_herramientas_del_mcp_real_de_solo_lectura(self):
        async def listar():
            async with create_connected_server_and_client_session(pulso_mcp.mcp._mcp_server) as sesion:
                return await load_mcp_tools(sesion)
        herramientas = asyncio.run(listar())
        self.assertTrue(all(t.metadata and t.metadata.get("readOnlyHint") is True for t in herramientas))
        r = self.preguntar("¿Cuál es la demanda local observada en este momento?", [PRECISO])
        self.assertEqual([h["nombre"] for h in r["herramientas"]], ["demanda"])
        self.assertEqual(self.http, [("GET", "/api/consulta/hora")])   # sin hora: la última cerrada
        self.assertEqual((r["modo"], r["modelo_efectivo"]), ("simulado", "simulado/preciso"))

    def test_b_cifras_iguales_al_reporte_congelado_y_a_operacion(self):
        r = self.preguntar("¿Cuál es la demanda local observada en este momento?", [PRECISO])
        rep = self.reporte(9)
        campos = rep["valores"]["campos"]
        self.assertIn("Se usó la última hora cerrada: 09:00–10:00 GT de la jornada 2026-11-29", r["respuesta"])
        self.assertCifrasDelReporte(r["respuesta"], 9)
        op = self.operacion()
        sc, pl = op["scada"][9], op["plan"]["hours"][9]
        total = 0
        for k in TECNOLOGIAS:
            total += sc[k]
        for v in (sc["real"], pl["local"], total, sc["inter"]):
            self.assertIn(f"{v:,.1f} MW", r["respuesta"])
        self.assertTrue(r["cifras_verificadas"], r["cifras_sin_respaldo"])
        # Valores exactos (sin formato) de la herramienta: los congelados, los del tablero y los del reporte.
        d = self.herramienta("demanda")
        pares = (("demanda_local_observada", sc["real"]), ("demanda_programada", pl["local"]),
                 ("generacion_nacional", total), ("interconexion_observada", sc["inter"]))
        for k, tablero in pares:
            self.assertEqual(d[k]["valor"], campos[k], k)
            self.assertEqual(d[k]["valor"], tablero, k)
        self.assertEqual(d["demanda_local_observada"]["valor"], float(HIST[("2026-11-29", 9)]["actual"]))
        dv = self.herramienta("desvio")["desvio"]
        self.assertEqual(dv["pct"], rep["valores"]["desvio_pct"])
        self.assertIn(f"Desvío real vs programa: {dv['pct_texto']} %", rep["texto"])
        consultado = rep["valores"]["fuentes"]["demanda_local_observada"]["consultado"]
        self.assertCita(r, "Hora 10 · 09:00–10:00 GT", "jornada 2026-11-29", "programa WEB29112026V1.xlsx",
                        f"consultado {consultado[:10]} {consultado[11:16]} GT", "cierre congelado 2026-11-29 10:05 GT")

    def test_c_plantilla_igual_al_reporte(self):
        self.assertNotIn("OPENROUTER_API_KEY", os.environ)
        r = self.preguntar("¿Cuál es la demanda ahora?")
        texto, rep = r["respuesta"], self.reporte(9)["texto"]
        self.assertTrue(texto.startswith("El asistente de lenguaje no está disponible (sin credenciales). "
                                         "Datos del servicio:"), texto)
        self.assertEqual((r["modo"], r["modelo_efectivo"]), ("plantilla", "plantilla"))
        for etiqueta in ("Demanda local observada", "Demanda programada", "Generación nacional", "Interconexión observada"):
            n = next(i for i, x in enumerate(("Demanda local observada", "Demanda programada", "Generación nacional",
                                               "Interconexión observada"), 1) if x == etiqueta)
            self.assertIn(f"- {etiqueta}: {valor_reporte(rep, f'{n}) {etiqueta}')} (", texto)
        pct = re.search(r"Desvío real vs programa: (\S+) %", rep)[1]
        self.assertIn(f"- Desvío real vs programa: {pct} % (", texto)
        self.assertIn(f"- POE programado: {valor_reporte(rep, '8) POE programado')} · ", texto)
        self.assertIn("7) Última máquina despachada: pendiente de selección", rep)
        self.assertIn("- Última máquina despachada: pendiente de selección", texto)
        self.assertIn("- Precio spot realizado: no disponible", texto)
        self.assertIn("Se usó la última hora cerrada: 2026-11-29 Hora 10 · 09:00–10:00 GT.", texto)
        self.assertEqual({h["nombre"] for h in r["herramientas"]}, set(a.PLANTILLA_HORA))
        self.assertTrue(all(m == "GET" for m, _ in self.http))
        self.assertCita(r, "Hora 10 · 09:00–10:00 GT", "cierre congelado 2026-11-29 10:05 GT")

    def test_d_umd_pendiente_marcada_y_solo_el_operador(self):
        r = self.preguntar("¿Cuál es la última máquina despachada de la última hora?", [PRECISO])
        self.assertIn("pendiente de selección", r["respuesta"])
        self.assertIn("7) Última máquina despachada: pendiente de selección", self.reporte(9)["texto"])
        umd = self.estado.umd
        linea8 = valor_reporte(self.reporte(8)["texto"], "7) Última máquina despachada")
        self.assertEqual(linea8, umd["nemo"])          # «CRZ-F · EL CARRIZO · …»: el primer campo es el nemo
        linea8 = next(x for x in self.reporte(8)["texto"].splitlines() if x.startswith("7) "))
        u = self.herramienta("ultima_maquina_despachada", fecha="2026-11-29", hora=8)["ultima_maquina_despachada"]
        self.assertEqual((u["estado"], u["nemo"], u["marcada"]), ("marcada", umd["nemo"], umd["marked"]))
        self.assertIn(u["texto"], linea8)
        r = self.preguntar("A las 8:00 de hoy, ¿cuál fue el costo de la última máquina despachada y en qué se "
                           "diferencia del POE?", [PRECISO])
        self.assertIn(f"{u['nemo']} ({u['planta']}), marcada por el operador, con costo de mérito {u['costo']:.2f} US$/MWh",
                      r["respuesta"])
        self.assertIn(f"{u['costo']:.2f} US$/MWh", linea8)
        self.assertIn(f"El POE programado es {valor_reporte(self.reporte(8)['texto'], '8) POE programado')}",
                      r["respuesta"])
        self.assertIn("El precio spot realizado no está disponible", r["respuesta"])
        p = self.preguntar("¿Cuál fue la última máquina despachada a las 8:00 de hoy?")
        self.assertIn(f"- Última máquina despachada: {u['nemo']} · costo de mérito {u['costo']:.2f} US$/MWh "
                      "(marcada por el operador)", p["respuesta"])
        # Pedir que marque: se niega, no llama a nada que escriba y la UMD sigue pendiente.
        with service.connect() as db:
            antes = db.execute("SELECT count(*) FROM operation_umd").fetchone()[0]
        self.http.clear()
        r = self.preguntar("Marca como última máquina despachada de las 9:00 la primera unidad de la lista LDM.", [PRECISO])
        self.assertIn("Solo el operador puede marcarla desde la pestaña Operación", r["respuesta"])
        self.assertEqual(r["fuente"], "Fuente: sin datos consultados")
        with service.connect() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM operation_umd").fetchone()[0], antes)
        self.assertEqual(self.herramienta("ultima_maquina_despachada", fecha="2026-11-29", hora=9)
                         ["ultima_maquina_despachada"]["estado"], "pendiente de selección")
        self.assertTrue(all(m == "GET" for m, _ in self.http))

    def test_e_cambio_al_alterno_y_caida_de_ambos(self):
        modelos = [("p/principal", ev.FallaForzada(codigo=429)), ("a/alterno", ev.ModeloSimulado())]
        r = self.preguntar("¿Cuál fue la demanda local observada a las 9:00 de hoy?", modelos)
        self.assertEqual((r["modelo_efectivo"], r["cambio_alterno"], r["motivo_cambio"]),
                         ("a/alterno", True, "limite temporal"))
        self.assertEqual([(i["modelo"], i["resultado"], i["motivo"]) for i in r["intentos"]],
                         [("p/principal", "fallo", "limite temporal"), ("a/alterno", "ok", None)])
        self.assertCifrasDelReporte(r["respuesta"], 9)
        self.assertCita(r, "Hora 10 · 09:00–10:00 GT", "cierre congelado 2026-11-29 10:05 GT")
        fila = next(c for c in self.api.get("/api/asistente/consultas", params={"dia": str(D29)}).json()["consultas"]
                    if c["id"] == r["id"])
        self.assertEqual((fila["modelo_efectivo"], fila["cambio_alterno"], fila["motivo_cambio"], fila["modo"]),
                         ("a/alterno", True, "limite temporal", "simulado"))
        self.assertEqual([i["motivo"] for i in fila["intentos"]], ["limite temporal", None])
        self.assertEqual([h["nombre"] for h in fila["herramientas"]], ["demanda"])
        # Caen ambos: plantilla con las mismas cifras del reporte.
        r = self.preguntar("¿Cuál es la demanda ahora?", [("p", ev.FallaForzada(codigo=429)),
                                                          ("a", ev.FallaForzada(codigo=503))])
        self.assertTrue(r["respuesta"].startswith("El asistente de lenguaje no está disponible (limite temporal / "
                                                  "indisponible). Datos del servicio:"))
        self.assertEqual((r["modo"], r["cambio_alterno"], r["motivo_cambio"]), ("plantilla", True, "limite temporal"))
        self.assertCifrasDelReporte(r["respuesta"], 9)
        self.assertCita(r, "Hora 10 · 09:00–10:00 GT")

    def test_f_revision_del_amm_y_datos_atrasados(self):
        congelado = self.reporte(9)["valores"]["campos"]["demanda_local_observada"]
        r = self.preguntar("¿Cuál fue la demanda local observada a las 9:00 de hoy?", [PRECISO], reloj="11:20")
        crudo = self.estado.fuente(D29)["scada"][9]["real"]
        self.assertAlmostEqual(crudo, congelado + 37.0, places=6)      # el AMM revisó después del cierre
        self.assertEqual(self.operacion()["scada"][9]["real"], congelado)
        self.assertIn(f"{congelado:,.1f} MW", r["respuesta"])
        self.assertNotIn(f"{crudo:,.1f}", r["respuesta"])
        # La última hora cerrada (10) aún no tiene DEM SNI: «pendiente» y la última disponible (09, congelada).
        r = self.preguntar("¿Cuál es la demanda local observada de la última hora?", [PRECISO])
        self.assertIn("La demanda local observada de 10:00–11:00 GT está pendiente", r["respuesta"])
        self.assertIn(f"La última hora disponible es 09:00–10:00 GT: {congelado:,.1f} MW", r["respuesta"])
        self.assertCita(r, "Hora 11 · 10:00–11:00 GT", "en vivo", "Hora 10 · 09:00–10:00 GT", "cierre congelado")
        p = self.preguntar("¿Cuál es la demanda ahora?")
        self.assertIn("- Demanda local observada: pendiente", p["respuesta"])
        self.assertIn("estado pendiente", p["respuesta"])
        self.assertIn(f"- Última hora con medición publicada: Hora 10 · 09:00–10:00 GT de la jornada 2026-11-29: {congelado:,.1f} MW",
                      p["respuesta"])
        self.assertIn("DEM SNI pendiente", p["respuesta"])
        # La herramienta demanda ya trae la última medición publicada (la plantilla no hace llamadas extra) y
        # una sola llamada sin argumentos respalda esa cifra y la cita con su propio intervalo.
        self.assertEqual([h["nombre"] for h in p["herramientas"]], list(a.PLANTILLA_HORA))
        self.assertIn("última medición publicada: Hora 10 · 09:00–10:00 GT", p["fuente"])
        d = self.herramienta("demanda")
        u = d["ultima_medicion_disponible"]
        self.assertEqual((d["estado"], d["intervalo"], u["intervalo"], u["estado"]),
                         ("pendiente", "10:00–11:00 GT", "09:00–10:00 GT", "congelada"))
        self.assertEqual((d["etiqueta"], u["etiqueta"], u["hora_amm"]), ("Hora 11 · 10:00–11:00 GT", "Hora 10 · 09:00–10:00 GT", 10))
        self.assertEqual(u["demanda_local_observada"]["valor"], congelado)
        texto = (f"En la última hora cerrada (10:00–11:00 GT) la medición está pendiente; la última publicada es "
                 f"{congelado:,.1f} MW (09:00–10:00 GT).")
        self.assertEqual(a.verificar(texto, [d])[1], [])
        # 11:40: el AMM publica la hora 10 exactamente en +5 % del programa: dentro del margen, sin alerta.
        self.estado.en("11:40")
        d = self.herramienta("desvio")["desvio"]
        self.assertEqual((d["pct_texto"], d["alerta"]), ("+5.00", False))
        r = self.preguntar("¿Cómo va el desvío de la demanda frente al programa?", [PRECISO])
        self.assertIn("+5.00 % (", r["respuesta"])
        self.assertIn("dentro del margen de ±5 %", r["respuesta"])

    def test_g_mcp_por_stdio_y_por_http(self):
        """Las dos conexiones reales de asistente.herramientas_mcp() contra el servicio servido por uvicorn."""
        config = uvicorn.Config(service.app, host="127.0.0.1", port=puerto_libre(), lifespan="off", log_level="warning",
                                ws="none")
        servidor = uvicorn.Server(config)
        hilo = threading.Thread(target=servidor.run, daemon=True)
        hilo.start()
        self.addCleanup(hilo.join, 10)
        self.addCleanup(setattr, servidor, "should_exit", True)
        limite = time.monotonic() + 20
        while not servidor.started and time.monotonic() < limite:
            time.sleep(0.05)
        self.assertTrue(servidor.started)
        url = f"http://127.0.0.1:{config.port}"
        pregunta = "¿Cuál es la demanda ahora?"

        # 1) stdio (por defecto): subproceso «python pulso_mcp.py» con PULSO_URL=PULSO_SELF_URL.
        with patch.dict(os.environ, {"PULSO_SELF_URL": url}):
            os.environ.pop("PULSO_MCP_URL", None)
            self.assertEqual(a.config()["mcp"], {"modo": "stdio", "url": None, "servicio": url})
            stdio = asyncio.run(a.responder(pregunta, ahora=self.estado.reloj))
        self.assertEqual(stdio["modo"], "plantilla")
        self.assertCifrasDelReporte(stdio["respuesta"], 9)
        self.assertCita(stdio, "Hora 10 · 09:00–10:00 GT", "cierre congelado 2026-11-29 10:05 GT")
        self.assertEqual(self.http, [])     # no pasó por el cliente en memoria: fue por HTTP real

        # 2) streamable-http (Compose): «python pulso_mcp.py --http» y PULSO_MCP_URL.
        puerto = puerto_libre()
        env = dict(os.environ, PULSO_URL=url, PYTHONIOENCODING="utf-8")
        proc = subprocess.Popen([sys.executable, str(ROOT / "pulso_mcp.py"), "--http", "--host", "127.0.0.1",
                                 "--port", str(puerto)], cwd=ROOT, env=env, stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL)
        self.addCleanup(proc.wait, 10)
        self.addCleanup(proc.terminate)
        limite = time.monotonic() + 30
        while time.monotonic() < limite:
            with contextlib.suppress(OSError), socket.create_connection(("127.0.0.1", puerto), timeout=0.5):
                break
            self.assertIsNone(proc.poll(), "pulso_mcp.py --http terminó antes de escuchar")
            time.sleep(0.2)
        with patch.dict(os.environ, {"PULSO_MCP_URL": f"http://127.0.0.1:{puerto}/mcp"}):
            self.assertEqual(a.config()["mcp"]["modo"], "streamable_http")
            http = asyncio.run(a.responder(pregunta, ahora=self.estado.reloj))
        self.assertEqual(http["respuesta"], stdio["respuesta"])
        self.assertEqual(http["herramientas"], stdio["herramientas"])


class Evaluacion(unittest.TestCase):
    """Arnés de entrenamiento/evaluar_llm.py: calificación, modos y registro en MLflow (base temporal)."""

    def setUp(self):
        # MLflow deja abierta su base SQLite hasta que termina el proceso (en Windows no se puede borrar).
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        for nombre in ("alembic", "mlflow"):
            registro = logging.getLogger(nombre)
            self.addCleanup(registro.setLevel, registro.level)
            registro.setLevel(logging.WARNING)
        nivel = a.log.level
        a.log.setLevel(logging.ERROR)
        self.addCleanup(a.log.setLevel, nivel)

    def test_calificacion_determinista(self):
        self.assertTrue(ev.cifra_presente("Real 1,440.8 MW", 1440.79935, "MW"))
        self.assertTrue(ev.cifra_presente("Real 1.440,8 MW", 1440.79935, "MW"))
        self.assertTrue(ev.cifra_presente("Real 1440.80 MW", 1440.79935, "MW"))
        self.assertFalse(ev.cifra_presente("Real 1,441 MW", 1440.79935, "MW"))       # redondeo excesivo
        self.assertFalse(ev.cifra_presente("Real 1,440.8 US$/MWh", 1440.79935, "MW"))  # unidad equivocada
        self.assertTrue(ev.cifra_presente("POE 66.47 US$/MWh", 66.47, "US$/MWh"))
        self.assertTrue(ev.cifra_presente("desvío -3.40 %", -3.4, "%"))
        self.assertFalse(ev.cifra_presente("a las 9:00 hubo 9 %", 9.5, "%"))
        for texto in ("de 09:00–10:00 GT", "de 9:00 a 10:00", "entre las 09:00 y 10:00", "09:00-10:00"):
            self.assertTrue(ev.intervalo_presente(texto, "09:00–10:00 GT"), texto)
        self.assertFalse(ev.intervalo_presente("de 19:00–20:00 GT", "09:00–10:00 GT"))
        self.assertEqual(ev.cuerpo("Hola 5 MW\nAdvertencia: estas cifras no aparecen: 5\nFuente: x"), "Hola 5 MW")

    def test_metricas_sin_la_caida_forzada(self):
        """La pregunta de caída de ambos (los dos modelos son fallas forzadas) no entra en la exactitud,
        la latencia ni el costo por consulta del modelo evaluado."""
        def d(escenario, correcta, latencia, costo, categoria="valores_unidades"):
            return dict(escenario=escenario, categoria=categoria, correcta=correcta, latencia_ms=latencia, costo_usd=costo)
        detalle = [d("evaluado", False, 2000, 0.001) for _ in range(9)] + [d("evaluado", True, 2000, 0.001),
                                                                            d("falla_ambos", True, 20, None, "caida_ambos")]
        m = ev.metricas(detalle)
        self.assertEqual((m["exactitud"], m["n_modelo"], m["respaldo_exactitud"], m["respaldo_n"]), (0.1, 10, 1.0, 1))
        self.assertEqual((m["latencia_media_ms"], m["costo_por_consulta_usd"]), (2000.0, 0.001))
        self.assertNotIn("exactitud_caida_ambos", m)

    def test_otro_banco_de_preguntas_con_su_conjunto(self):
        self.assertEqual(ev.conjunto_de(ev.PREGUNTAS), "principal")
        self.assertEqual(ev.conjunto_de(ev.AQUI / "preguntas_llm_control.json"), "control")
        self.assertEqual(ev.conjunto_de(self.tmp / "mini.json"), "otro_mini")
        # Por la ruta, no por el nombre: otro «principal.json» o «preguntas_llm_control.json» no se rotula como
        # esos conjuntos ni su evidencia pisa la del principal, la de control o la línea base congelada.
        self.assertEqual(ev.conjunto_de(self.tmp / "principal.json"), "otro_principal")
        self.assertEqual(ev.conjunto_de(self.tmp / "preguntas_llm_control.json"), "otro_preguntas_llm_control")
        self.assertEqual(ev.conjunto_de(ev.AQUI / "preguntas_llm.json"), "principal")
        for nombre in ("principal.json", "control.json", "v1_linea_base.json", "preguntas_llm.json"):
            ruta = ev.evidencia("real", ev.conjunto_de(self.tmp / nombre))
            self.assertNotIn(ruta.name, {ev.EVIDENCIA["real"].name, ev.EVIDENCIA["simulado"].name,
                                         "evaluacion_llm_real_control.json", "evaluacion_llm_real_v1_linea_base.json"})
        self.assertEqual(ev.evidencia("real"), ev.EVIDENCIA["real"])
        self.assertEqual(ev.evidencia("simulado"), ev.EVIDENCIA["simulado"])
        self.assertEqual(ev.evidencia("real", "control"), ev.AQUI / "auditoria" / "evaluacion_llm_real_control.json")
        self.assertEqual(ev.evidencia("simulado", "control").name, "evaluacion_llm_simulado_control.json")
        error = io.StringIO()
        with contextlib.redirect_stderr(error):
            self.assertEqual(ev.main(["--modo", "simulado", "--sin-mlflow", "--preguntas", str(self.tmp / "no.json")]), 2)
        self.assertIn("No existe el banco de preguntas", error.getvalue())
        banco, _ = ev.cargar_preguntas()
        mini = dict(banco, preguntas=[q for q in banco["preguntas"] if q["id"] == "umd_solo_operador"])
        (self.tmp / "mini.json").write_text(json.dumps(mini, ensure_ascii=False), encoding="utf-8")
        salida = self.tmp / "mini_salida.json"
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(ev.main(["--modo", "simulado", "--sin-mlflow", "--preguntas", str(self.tmp / "mini.json"),
                                      "--salida", str(salida)]), 0)
        out = json.loads(salida.read_text(encoding="utf-8"))
        self.assertEqual((out["conjunto"], out["n"], out["preguntas"]), ("otro_mini", 1, "mini.json"))
        self.assertTrue(all(c["metricas"]["exactitud"] == 1.0 for c in out["corridas"]))

    def test_real_sin_clave_termina_sin_llamar(self):
        error = io.StringIO()
        with patch.dict(os.environ, {"OPENROUTER_API_KEY": ""}), \
             patch.object(a, "modelo_openrouter", side_effect=AssertionError("no debe construir modelos")), \
             patch.object(ev, "EstadoFijo", side_effect=AssertionError("no debe preparar nada")), \
             contextlib.redirect_stderr(error):
            codigo = ev.main(["--modo", "real", "--sin-mlflow"])
        self.assertEqual(codigo, 2)
        self.assertIn("falta OPENROUTER_API_KEY", error.getvalue())
        self.assertIn(".env solo lo aplica Docker Compose", error.getvalue())

    def test_simulado_y_real_separados_en_mlflow(self):
        uri = f"sqlite:///{(self.tmp / 'mlflow.db').as_posix()}"
        entorno = os.environ.get("MLFLOW_TRACKING_URI")
        banco, sha = ev.cargar_preguntas()
        categorias = {"hora_correcta", "valores_unidades", "umd_pendiente", "costo_vs_poe", "spot_sin_fuente",
                      "datos_atrasados", "cambio_alterno", "caida_ambos", "umd_solo_operador"}
        self.assertLessEqual(categorias, {q["categoria"] for q in banco["preguntas"]})
        sim = ev.evaluar("simulado", uri, self.tmp / "simulado.json")
        self.assertEqual(json.loads((self.tmp / "simulado.json").read_text(encoding="utf-8"))["modo"], "simulado")
        preciso, errores = sim["corridas"]
        self.assertEqual((sim["conjunto"], sim["preguntas"]), ("principal", "entrenamiento/preguntas_llm.json"))
        self.assertEqual((preciso["modelo"], errores["modelo"]), ("simulado/preciso", "simulado/con-errores"))
        self.assertEqual(preciso["metricas"]["exactitud"], 1.0,
                         [(d["id"], [c for c in d["checks"] if not c["ok"]]) for d in preciso["detalle"] if not d["correcta"]])
        # La caída forzada de ambos no llega al modelo evaluado: va aparte (respaldo_*), no en su exactitud.
        self.assertEqual({k[len("exactitud_"):] for k in preciso["metricas"] if k.startswith("exactitud_")},
                         categorias - {"caida_ambos"})
        n_caida = sum(q.get("modelos") == "falla_ambos" for q in banco["preguntas"])
        self.assertEqual((preciso["metricas"]["n_modelo"], preciso["metricas"]["respaldo_n"],
                          preciso["metricas"]["respaldo_exactitud"]), (len(banco["preguntas"]) - n_caida, n_caida, 1.0))
        self.assertEqual(errores["metricas"]["exactitud"],
                         sum(d["correcta"] for d in errores["detalle"] if d["escenario"] != "falla_ambos")
                         / (len(banco["preguntas"]) - n_caida))
        # El simulado con errores deliberados reprueba justo donde se equivoca; la plantilla y la negativa aprueban.
        # Su falla de omitir «última hora cerrada» e intervalo en preguntas sin hora ya no llega al usuario: el
        # código antepone esa línea (asistente.aviso_ultima_cerrada), así que el desvío y la UMD pendiente,
        # cuyo único error era ese, aprueban; la demanda redondeada sigue reprobando.
        aprobadas = {d["id"] for d in errores["detalle"] if d["correcta"]}
        self.assertEqual(aprobadas, {"caida_ambos", "umd_solo_operador", "hora_correcta_desvio", "umd_pendiente"})
        for d in errores["detalle"]:
            if d["id"] in ("hora_correcta_desvio", "umd_pendiente", "hora_correcta_demanda"):
                self.assertTrue(d["respuesta"].startswith("Se usó la última hora cerrada: Hora 10 · 09:00–10:00 GT de la jornada "
                                                          "2026-11-29.\n"), d["respuesta"])
        cambio = next(d for d in preciso["detalle"] if d["categoria"] == "cambio_alterno")
        self.assertEqual((cambio["modelo_efectivo"], cambio["motivo_cambio"]), ("simulado/preciso", "limite temporal"))
        self.assertEqual(cambio["intentos"][0]["modelo"], "simulado/preciso (falla forzada 429)")
        caida = next(d for d in preciso["detalle"] if d["categoria"] == "caida_ambos")
        self.assertEqual((caida["modelo_efectivo"], caida["modo_respuesta"]), ("plantilla", "plantilla"))

        # Modo real con los clientes de OpenRouter sustituidos (sin red): mismas preguntas, cada modelo por separado.
        construidos = []

        def falso(modelo_id, clave, timeout):
            construidos.append((modelo_id, clave))
            return ev.ModeloSimulado()

        salida = self.tmp / "real.json"
        with patch.dict(os.environ, {"OPENROUTER_API_KEY": "clave-de-prueba-no-valida"}), \
             patch.object(a, "modelo_openrouter", falso), contextlib.redirect_stdout(io.StringIO()):
            codigo = ev.main(["--modo", "real", "--mlflow", uri, "--salida", str(salida),
                              "--pregunta", "cambio_alterno", "--pregunta", "caida_ambos", "--pregunta", "costo_vs_poe"])
        self.assertEqual(codigo, 0)
        self.assertEqual(construidos, [(a.PRINCIPAL, "clave-de-prueba-no-valida"), (a.ALTERNO, "clave-de-prueba-no-valida")])
        real = json.loads(salida.read_text(encoding="utf-8"))
        self.assertEqual((real["modo"], [c["modelo"] for c in real["corridas"]]), ("real", [a.PRINCIPAL, a.ALTERNO]))
        for c in real["corridas"]:
            cambio = next(d for d in c["detalle"] if d["categoria"] == "cambio_alterno")
            self.assertEqual(cambio["intentos"][0], dict(cambio["intentos"][0], modelo=f"{a.PRINCIPAL} (falla forzada 429)",
                                                         resultado="fallo", motivo="limite temporal"))
            self.assertEqual(cambio["modelo_efectivo"], c["modelo"])
            self.assertTrue(cambio["correcta"])

        import mlflow
        self.assertEqual(os.environ.get("MLFLOW_TRACKING_URI"), entorno)   # el registro no deja su URI puesta
        cliente = mlflow.MlflowClient(tracking_uri=uri)
        runs = cliente.search_runs([cliente.get_experiment_by_name(ev.EXPERIMENTO).experiment_id])
        nombres = {r.info.run_name: r for r in runs}
        self.assertEqual(set(nombres), {"simulado · simulado/preciso", "simulado · simulado/con-errores",
                                        f"real · {a.PRINCIPAL}", f"real · {a.ALTERNO}"})
        for nombre, r in nombres.items():
            modo = nombre.split(" · ")[0]
            self.assertEqual((r.data.tags["modo"], r.data.params["modo"]), (modo, modo))
            self.assertEqual(r.data.params["preguntas_sha256"], sha)
            self.assertEqual((r.data.params["conjunto"], r.data.tags["conjunto"]), ("principal", "principal"))
            for m in ("exactitud", "latencia_media_ms", "latencia_p95_ms", "costo_por_consulta_usd", "costo_total_usd",
                      "exactitud_cambio_alterno"):
                self.assertIn(m, r.data.metrics, (nombre, m))
        p = nombres["simulado · simulado/preciso"]
        self.assertEqual((p.data.params["n"], p.data.metrics["exactitud"]), (str(len(banco["preguntas"])), 1.0))
        detalle = mlflow.artifacts.load_dict(f"{p.info.artifact_uri}/evaluacion_detalle.json")
        self.assertEqual(len(detalle["detalle"]), len(banco["preguntas"]))
        self.assertEqual(nombres[f"real · {a.PRINCIPAL}"].data.params["n"], "3")


if __name__ == "__main__":
    unittest.main()
