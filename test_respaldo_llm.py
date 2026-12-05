"""Prueba sin red del script en vivo del respaldo de modelos (entrenamiento/auditoria/respaldo_llm_vivo.py).

El script real llama a OpenRouter; aquí la fábrica de clientes (asistente.modelo_openrouter) se
sustituye por un modelo falso que se comporta como OpenRouter en cada caso: un id «inexistente» falla
con 400 de openai, un cliente con plazo menor a 1 s falla con APITimeoutError y uno válido responde
como el modelo simulado de la evaluación (herramientas reales del MCP en memoria) con un costo
«real» fijo. Comprueba las tres rutas (alterno por id inexistente, alterno por espera agotada y
plantilla con las cifras del servicio), el formato de la evidencia, que la clave nunca aparece en la
evidencia ni en la salida, la falta de clave (código 2), la lectura del archivo .env y el tope de
costo (código 3, antes y durante la corrida). Nada sale a la red."""
import contextlib
import io
import json
import logging
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx2
import openai

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / "entrenamiento" / "auditoria"))
sys.path.insert(0, str(ROOT / "entrenamiento"))
import asistente  # noqa: E402
import evaluar_llm as ev  # noqa: E402
import respaldo_llm_vivo as rv  # noqa: E402

CLAVE = "sk-or-v1-PRUEBA-no-real-0123456789abcdef"
CAMPOS = ("modo", "generado", "commit", "comando", "pregunta", "servicio", "costo", "resumen", "casos")
CAMPOS_CASO = ("intentos", "modelo_efectivo", "motivo_cambio", "latencia_ms", "costo_usd", "cifras_verificadas",
               "respuesta", "comprobaciones", "ok")


class OpenRouterFalso(ev.ModeloSimulado):
    """Imita a OpenRouter sin red. El mensaje de error incluye la clave a propósito: la evidencia debe
    enmascararla aunque un proveedor la devolviera."""
    modelo_id: str = ""
    plazo: float = 25.0
    costo: float = 0.001

    async def _agenerate(self, messages, stop=None, run_manager=None, **kw):
        solicitud = httpx2.Request("POST", "https://openrouter.invalid/api/v1/chat/completions")
        if "inexistente" in self.modelo_id:
            raise openai.BadRequestError(f"Error code: 400 - clave {CLAVE} - {self.modelo_id} is not a valid model ID",
                                         response=httpx2.Response(400, request=solicitud), body=None)
        if self.plazo < 1:
            raise openai.APITimeoutError(request=solicitud)
        resultado = await super()._agenerate(messages, stop, run_manager, **kw)
        for g in resultado.generations:
            g.message.response_metadata = {"token_usage": {"cost": self.costo}}
        return resultado


def fabrica(costo=0.001, construidos=None):
    def modelo_openrouter(modelo_id, clave, timeout):
        assert clave == CLAVE
        if construidos is not None:
            construidos.append((modelo_id, timeout))
        return OpenRouterFalso(modelo_id=modelo_id, plazo=timeout, costo=costo)
    return modelo_openrouter


class RespaldoVivoSinRed(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.sin_env = self.tmp / "no.env"            # nunca el .env del repositorio
        limpio = {k: v for k, v in os.environ.items() if not k.startswith(("OPENROUTER_", "LLM_"))}
        self.enterContext(patch.dict(os.environ, limpio, clear=True))
        # Registros: la raíz queda solo con un manejador que escribe en memoria, para comprobar que la
        # advertencia «Modelo … falló: <mensaje con la clave>» sale enmascarada (main agrega su filtro a los
        # manejadores de la raíz) sin ensuciar la consola. Al importar las dependencias ya puede haber un
        # manejador en el stderr real; se restaura al terminar.
        self.registros = io.StringIO()
        manejador = logging.StreamHandler(self.registros)
        manejador.setFormatter(logging.Formatter("%(levelname)s %(name)s: %(message)s"))
        self.enterContext(patch.object(logging.getLogger(), "handlers", [manejador]))
        self.nivel = asistente.log.level
        asistente.log.setLevel(logging.WARNING)        # los fallos esperados se registran como advertencias
        self.addCleanup(asistente.log.setLevel, self.nivel)

    def correr(self, *args, costo=0.001, construidos=None):
        salida, error = io.StringIO(), io.StringIO()
        with patch.object(asistente, "modelo_openrouter", fabrica(costo, construidos)), \
             patch.object(asistente, "es_real", lambda m: isinstance(m, OpenRouterFalso)), \
             contextlib.redirect_stdout(salida), contextlib.redirect_stderr(error):
            codigo = rv.main(["--env-archivo", str(self.sin_env), *args])
        return codigo, salida.getvalue(), error.getvalue()

    def test_tres_casos_y_formato_de_la_evidencia(self):
        os.environ["OPENROUTER_API_KEY"] = CLAVE
        ruta = self.tmp / "evidencia.json"
        construidos = []
        codigo, salida, error = self.correr("--salida", str(ruta), construidos=construidos)
        self.assertEqual(codigo, 0, salida + error)
        texto = ruta.read_text(encoding="utf-8")
        self.assertNotIn(CLAVE, texto)
        self.assertNotIn(CLAVE, salida + error)
        registros = self.registros.getvalue()
        self.assertIn(f"Modelo {rv.INEXISTENTE_PRINCIPAL} falló", registros)   # la ruta del registro sí se ejerció
        self.assertIn("***", registros)
        self.assertNotIn(CLAVE, registros)
        self.assertNotIn(str(self.tmp), texto)       # sin rutas locales en la evidencia
        out = json.loads(texto)
        for k in CAMPOS:
            self.assertIn(k, out)
        self.assertTrue(out["modo"].startswith("en vivo"))
        self.assertRegex(out["generado"], r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}-06:00$")
        self.assertEqual(out["comando"], ".venv/Scripts/python.exe entrenamiento/auditoria/respaldo_llm_vivo.py "
                                         "--env-archivo no.env --salida evidencia.json")
        self.assertEqual(out["credenciales"]["origen"]["OPENROUTER_API_KEY"], "entorno")
        self.assertEqual(out["resumen"], dict(casos=3, ejecutados=3, correctos=3, ok=True))
        self.assertEqual(out["servicio"]["hora"], "2026-11-29T09")
        casos = {c["id"]: c for c in out["casos"]}
        self.assertEqual(list(casos), ["principal_inexistente", "principal_espera_agotada", "ambos_inexistentes"])
        for c in casos.values():
            for k in CAMPOS_CASO:
                self.assertIn(k, c)
            self.assertTrue(c["ok"], [x for x in c["comprobaciones"] if not x["ok"]])
            self.assertTrue(c["respuesta"].rstrip().endswith(c["fuente"]))
            self.assertTrue(c["fuente"].startswith("Fuente: "))

        uno = casos["principal_inexistente"]
        self.assertEqual((uno["modo_respuesta"], uno["modelo_efectivo"], uno["motivo_cambio"]),
                         ("real", asistente.ALTERNO, "error"))         # 400 de openai → «error»
        self.assertEqual(uno["intentos"][0]["modelo"], rv.INEXISTENTE_PRINCIPAL)
        self.assertIn("***", uno["intentos"][0]["detalle"])            # la clave del mensaje, enmascarada
        self.assertEqual((uno["costo_usd"], uno["costo_tipo"]), (0.002, "real"))   # dos llamadas del alterno

        dos = casos["principal_espera_agotada"]
        self.assertEqual((dos["modo_respuesta"], dos["modelo_efectivo"], dos["motivo_cambio"]),
                         ("real", asistente.ALTERNO, "espera agotada"))
        self.assertEqual(dos["configuracion"]["timeout_principal_s"], rv.TIMEOUT_CORTO)
        self.assertIn((asistente.PRINCIPAL, rv.TIMEOUT_CORTO), construidos)
        self.assertIn((asistente.ALTERNO, asistente.TIMEOUT), construidos)

        tres = casos["ambos_inexistentes"]
        self.assertEqual((tres["modo_respuesta"], tres["modelo_efectivo"]), ("plantilla", "plantilla"))
        self.assertEqual([i["resultado"] for i in tres["intentos"]], ["fallo", "fallo"])
        self.assertIn(out["servicio"]["demanda_texto"], tres["respuesta"])
        self.assertIsNone(tres["costo_usd"])
        self.assertEqual(out["costo"]["gastado_usd"], 0.004)
        self.assertFalse(out["costo"]["abortado"])

    def test_alterno_del_entorno(self):
        os.environ.update(OPENROUTER_API_KEY=CLAVE, LLM_ALTERNO="openai/gpt-4.1-mini", LLM_PRINCIPAL="openai/gpt-4o-mini")
        ruta = self.tmp / "evidencia.json"
        with patch.object(asistente, "precios", lambda m: {"prompt": 1e-6, "completion": 5e-6}):
            codigo, salida, error = self.correr("--salida", str(ruta))
        self.assertEqual(codigo, 0, salida + error)
        out = json.loads(ruta.read_text(encoding="utf-8"))
        efectivos = [c["modelo_efectivo"] for c in out["casos"]]
        self.assertEqual(efectivos, ["openai/gpt-4.1-mini", "openai/gpt-4.1-mini", "plantilla"])
        self.assertEqual(out["casos"][1]["configuracion"]["principal"], "openai/gpt-4o-mini")

    def test_sin_clave_termina_con_codigo_2_sin_llamar(self):
        self.sin_env.write_text("OTRA=1\n", encoding="utf-8")
        with patch.object(ev, "EstadoFijo", side_effect=AssertionError("no debe preparar nada")):
            codigo, salida, error = self.correr()
        self.assertEqual(codigo, 2)
        self.assertIn("Falta OPENROUTER_API_KEY", error)

    def test_clave_desde_archivo_env(self):
        self.sin_env.write_text(f"# comentario\nexport OPENROUTER_API_KEY=\"{CLAVE}\"\nLLM_ALTERNO=x/y # nota\n"
                                "WA_TOKEN=no-se-lee\n", encoding="utf-8")
        self.assertEqual(rv.leer_env_archivo(self.sin_env), {"OPENROUTER_API_KEY": CLAVE, "LLM_ALTERNO": "x/y"})
        os.environ["LLM_ALTERNO"] = "a/b"                                  # el entorno manda
        origen = rv.cargar_entorno(self.sin_env)
        self.assertEqual((origen["OPENROUTER_API_KEY"], origen["LLM_ALTERNO"], origen["LLM_TIMEOUT"]),
                         (".env", "entorno", "defecto"))
        self.assertEqual((os.environ["OPENROUTER_API_KEY"], os.environ["LLM_ALTERNO"]), (CLAVE, "a/b"))
        self.assertNotIn("WA_TOKEN", os.environ)

    def test_enmascara_la_clave_en_los_registros(self):
        registro = logging.LogRecord("pulso.asistente", logging.WARNING, __file__, 1, "falló: %s", (f"x {CLAVE} y",), None)
        rv.Enmascarar(CLAVE).filter(registro)
        self.assertEqual(registro.getMessage(), "falló: x *** y")

    def test_tope_de_costo_previo(self):
        os.environ["OPENROUTER_API_KEY"] = CLAVE
        with patch.object(asistente, "precios", lambda m: {"prompt": 1e-5, "completion": 5e-5}), \
             patch.object(ev, "EstadoFijo", side_effect=AssertionError("no debe llamar")):
            codigo, _, error = self.correr()
        self.assertEqual(codigo, 3)
        self.assertIn("No se llamó a ningún modelo", error)
        with patch.object(asistente, "precios", lambda m: None), \
             patch.object(ev, "EstadoFijo", side_effect=AssertionError("no debe llamar")):
            codigo, _, error = self.correr()
        self.assertEqual(codigo, 3)

    def test_tope_de_costo_durante_la_corrida(self):
        os.environ["OPENROUTER_API_KEY"] = CLAVE
        ruta = self.tmp / "evidencia.json"
        codigo, salida, error = self.correr("--salida", str(ruta), costo=0.02)   # 0.04 US$ en el caso 1
        self.assertEqual(codigo, 3, salida + error)
        out = json.loads(ruta.read_text(encoding="utf-8"))
        self.assertTrue(out["costo"]["abortado"])
        self.assertEqual([c["id"] for c in out["casos"]], ["principal_inexistente"])
        self.assertEqual(out["resumen"]["ejecutados"], 1)
        self.assertFalse(out["resumen"]["ok"])

    def test_nombre_con_fecha_sin_sobrescribir(self):
        from datetime import datetime
        from horizon import GT
        ahora = datetime(2026, 12, 5, 14, 7, tzinfo=GT)
        with patch.object(rv, "AQUI", self.tmp):
            primera = rv.ruta_libre(ahora)
            self.assertEqual(primera.name, "evidencia_respaldo_llm_vivo_20261205.json")
            primera.write_text("{}", encoding="utf-8")
            self.assertEqual(rv.ruta_libre(ahora).name, "evidencia_respaldo_llm_vivo_20261205_1407.json")


if __name__ == "__main__":
    unittest.main()
