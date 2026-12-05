"""Evaluación de los dos LLM del asistente gerencial (F5) sobre las mismas preguntas, con registro en MLflow.

Estado fijo y reproducible (EstadoFijo): la jornada simulada del 29/11/2026 de test_e2e_cierre
(FuenteJornada: DEM SNI de historico.csv, programa WEB29112026V1, revisión del AMM de la hora 09
a las 11:00 después de congelarla) con base SQLite temporal y reloj simulado:
  09:02  el operador marca la UMD de la hora 08 (primera unidad con potencia de su lista LDM);
  09:05  cierre completo (cinco etapas) de la hora 08;  10:05  cierre de la hora 09 (UMD sin marcar);
  la medición de la hora 10 no se publica hasta las 11:30 (datos atrasados).
Cada pregunta fija su reloj (10:20 por defecto: última hora cerrada 09, 09:00–10:00 GT).

Cadena evaluada, la misma de producción: asistente.responder → herramientas del servidor MCP REAL
(pulso_mcp, en memoria) → servicio por httpx.ASGITransport (consulta_api) → cierre persistido.

Respuestas conocidas: nunca se escriben a mano. preguntas_llm.json dice qué consultar
(GET /api/consulta/hora con o sin hora) y qué campos se esperan; los valores se leen del servicio
para el mismo estado. Calificación determinista (sin LLM juez): cifras esperadas con su unidad y
tolerancia de formato (MW ±0.05, US$/MWh y % ±0.005; «1,440.8», «1.440,8» o «1440.8»), intervalos
GT citados, palabras obligatorias (grupos de alternativas) y prohibidas (expresiones regulares),
modelo efectivo, cambio al alterno y motivo, cifras respaldadas (asistente.verificar), cita
«Fuente:» y, si aplica, que el estado no cambió (la UMD solo la marca el operador). Una pregunta es
correcta si pasa todas sus comprobaciones.

Modos
  --modo simulado  modelos deterministas ROTULADOS «simulado/…» que eligen herramientas por palabras
                   clave y redactan con sus resultados: «simulado/preciso» (sigue las reglas) y
                   «simulado/con-errores» (redondea, omite el intervalo, llama spot al POE…) para
                   comprobar que la calificación detecta fallas. Los fallos del principal y la caída
                   de ambos se fuerzan con modelos que lanzan la excepción de openai correspondiente.
                   No sale a la red.
  --modo real      exige OPENROUTER_API_KEY (si falta, termina con código 2 sin llamar a nada).
                   Evalúa LLM_PRINCIPAL y LLM_ALTERNO por separado sobre las mismas preguntas. La
                   falla del principal (cambio_alterno) y la caída de ambos se fuerzan localmente:
                   no gastan llamadas.

MLflow (MLFLOW_TRACKING_URI o sqlite:///mlflow.db del repositorio): experimento «Pulso-Asistente»,
una corrida por (modelo, modo) llamada «<modo> · <modelo>», tag modo=simulado|real, parámetros
modelo, modo, preguntas_sha256 y n, métricas exactitud, exactitud_<categoria>, latencia_media_ms,
latencia_p95_ms, costo_por_consulta_usd y costo_total_usd (solo con las preguntas que llegan al modelo
evaluado; la caída forzada de ambos va aparte como respaldo_exactitud y respaldo_n), y el detalle por
pregunta como artefacto.

Uso: .venv/Scripts/python.exe entrenamiento/evaluar_llm.py --modo simulado [--mlflow URI | --sin-mlflow]
     .venv/Scripts/python.exe entrenamiento/evaluar_llm.py --modo real      (requiere credenciales)
     --preguntas RUTA  otro banco (por defecto entrenamiento/preguntas_llm.json, conjunto «principal»;
                       entrenamiento/preguntas_llm_control.json es el conjunto «control»; cualquier otro
                       archivo, «otro_<nombre sin extensión>», aunque se llame igual que esos dos). El conjunto va en el JSON («conjunto»), en el tag y el
                       parámetro «conjunto» de MLflow y, si no es el principal, en el nombre de la corrida.
Evidencia: entrenamiento/auditoria/evaluacion_llm_simulada.json ("modo": "simulado") o
evaluacion_llm_real.json; para otro conjunto, evaluacion_llm_<modo>_<conjunto>.json (p. ej.
evaluacion_llm_real_control.json).
"""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import logging
import math
import os
import re
import subprocess
import sys
import tempfile
import unicodedata
from contextlib import ExitStack, contextmanager
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import httpx  # noqa: E402
import httpx2  # noqa: E402  (las excepciones de openai se construyen con httpx2)
import openai  # noqa: E402
from langchain_core.language_models import BaseChatModel  # noqa: E402
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage  # noqa: E402
from langchain_core.outputs import ChatGeneration, ChatResult  # noqa: E402

import amm_recuperacion as ar  # noqa: E402
import asistente  # noqa: E402
import cierre_horario as ch  # noqa: E402
import operacion_api  # noqa: E402
import pronostico_vivo as pv  # noqa: E402
import pulso_mcp  # noqa: E402
import service  # noqa: E402
from horizon import GT  # noqa: E402
from test_cierre_horario import CLIMA, PLANES, D29  # noqa: E402
from test_e2e_cierre import FuenteJornada, gt  # noqa: E402

AQUI = Path(__file__).resolve().parent
PREGUNTAS = AQUI / "preguntas_llm.json"
CONTROL = "preguntas_llm_control.json"
EVIDENCIA = {"simulado": AQUI / "auditoria" / "evaluacion_llm_simulada.json",
             "real": AQUI / "auditoria" / "evaluacion_llm_real.json"}
EXPERIMENTO = "Pulso-Asistente"
URI_LOCAL = "sqlite:///mlflow.db"
TOLERANCIA = {"MW": 0.05, "US$/MWh": 0.005, "%": 0.005}
UNIDADES = {"MW": r"\s*MW\b", "US$/MWh": r"\s*(?:US\$|USD|\$)\s*(?:/|por)\s*MWh", "%": r"\s*(?:%|por ciento)"}
UMD_HORA, PUBLICA_10 = 8, gt(D29, 11, 30)
SIMULADOS = (("simulado/preciso", "preciso", "principal"), ("simulado/con-errores", "con-errores", "alterno"))
log = logging.getLogger("pulso.evaluar_llm")


# --------------------------------------------------------------------------- estado fijo
class FuenteEvaluacion(FuenteJornada):
    """FuenteJornada con horas cuya medición el AMM publica tarde: {(día, hora): publicada desde}."""
    def __init__(self, reloj, tardias):
        super().__init__(reloj)
        self.tardias = dict(tardias)

    def __call__(self, day):
        data = super().__call__(day)
        for (d, h), desde in self.tardias.items():
            if d == day and self.reloj() < desde:
                data["scada"][h] = {}
        return data


class EstadoFijo:
    """Contexto con la jornada simulada lista y el reloj del servicio parcheado. Atributos útiles:
    reloj (mutable con en()), fuente, umd (marca de la hora 08), cierres (códigos por etapa).
    conservar_llm=True mantiene OPENROUTER_* y LLM_* del entorno (modo real)."""

    def __init__(self, conservar_llm: bool = False):
        self.conservar_llm = conservar_llm

    def __enter__(self):
        self.pila = ExitStack()
        try:
            self._preparar()
            self._jornada()
        except BaseException:
            self.pila.close()
            raise
        return self

    def __exit__(self, *exc):
        self.pila.close()
        return False

    def en(self, hhmm_o_dt):
        """Mueve el reloj simulado: «HH:MM» de la jornada del 29/11 o un datetime con zona."""
        if isinstance(hhmm_o_dt, str):
            h, m = (int(x) for x in hhmm_o_dt.split(":"))
            hhmm_o_dt = gt(D29, h, m)
        if hhmm_o_dt < self.reloj:
            # Volver atrás en el reloj (otra pregunta, otro modelo): sin esto la caché de 60 s de
            # Operación serviría una lectura «del futuro». Las horas congeladas no dependen de ella.
            with service.connect() as db:
                db.execute("DELETE FROM operation_day")
        self.reloj = hhmm_o_dt
        return self.reloj

    def cliente_http(self) -> httpx.AsyncClient:
        """Cliente del MCP hacia el servicio en memoria (pulso_mcp.cliente parcheado)."""
        return httpx.AsyncClient(transport=httpx.ASGITransport(app=service.app), base_url="http://pulso",
                                 timeout=15, headers={"Accept": "application/json"})

    def _preparar(self):
        self.tmp = Path(self.pila.enter_context(tempfile.TemporaryDirectory()))
        self.reloj = gt(D29, 9, 0)
        self.fuente = FuenteEvaluacion(lambda: self.reloj, {(D29, 10): PUBLICA_10})
        estado = self

        class Reloj(datetime):
            @classmethod
            def now(cls, tz=None):
                return estado.reloj.astimezone(tz) if tz else estado.reloj.replace(tzinfo=None)

        def ciclo(ahora=None, **k):
            nuevas = estado.fuente.recibir(ahora)
            return dict(inicio=ahora.isoformat(timespec="seconds"), procesados=len(nuevas), descargados=len(nuevas),
                        nuevas_versiones=nuevas, errores=[], pendientes=0, vigilando=0)

        quitar = ("WA_", "PULSO_MCP", "PULSO_ASISTENTE") + (() if self.conservar_llm else ("LLM_", "OPENROUTER_"))
        limpio = {k: v for k, v in os.environ.items() if not k.startswith(quitar)}
        limpio.update(WA_ENABLED="false", AMM_RECUPERACION="false", PULSO_CIERRE_INTERNO="false")
        for p in (patch.dict(os.environ, limpio, clear=True),
                  patch.object(service, "DB", self.tmp / "pulso.db"),
                  patch.object(operacion_api, "collect", self.fuente),
                  patch.object(pv, "weather", lambda d, n: CLIMA),
                  patch.object(pv, "datetime", Reloj),
                  patch.object(operacion_api, "datetime", Reloj),
                  patch.object(ch, "_ahora", lambda a=None: (a or estado.reloj).astimezone(GT)),
                  patch.object(ar, "ciclo", ciclo),
                  patch.object(pulso_mcp, "cliente", self.cliente_http),
                  patch.object(asistente, "CACHE_PRECIOS", self.tmp / "sin_cache.json")):
            self.pila.enter_context(p)
        for nombre in ("mcp", "httpx", "pulso.mcp", "pulso.cierre", "pulso.consulta"):
            nivel = logging.getLogger(nombre)
            self.pila.callback(nivel.setLevel, nivel.level)
            nivel.setLevel(logging.ERROR)
        ch._bloqueos.clear()
        operacion_api.refresh_lock.cache_clear()
        service.setup()

    def _jornada(self):
        self.en("09:02")
        operacion_api.operation_data(D29)            # el operador abre Operación (lista LDM vigente)
        grupo = next(g for g in PLANES[D29]["groups"] if g["start"] <= UMD_HORA <= g["end"])
        pos = next(i for i, u in enumerate(grupo["units"], 1) if u[3] > 0)
        self.umd = operacion_api.mark(D29, UMD_HORA, operacion_api.Mark(
            file=PLANES[D29]["file"], position=pos, nemo=grupo["units"][pos - 1][0]))
        self.cierres = {}
        for hora, (h, m) in (("2026-11-29T08", (9, 5)), ("2026-11-29T09", (10, 5))):
            ahora = self.en(f"{h:02d}:{m:02d}")
            self.cierres[hora] = {e: ch.ejecutar(e, hora, ahora)[0] for e in ch.ETAPAS}
            if any(c != 200 for c in self.cierres[hora].values()):
                raise RuntimeError(f"El cierre simulado de {hora} no terminó: {self.cierres[hora]}")
        self.en("10:20")

    def describir(self) -> dict:
        return dict(jornada=str(D29), fuente="test_e2e_cierre.FuenteJornada (historico.csv + WEB29112026V1.xlsx)",
                    cierres={k: "cinco etapas 200" for k in self.cierres},
                    umd_marcada=dict(hora=UMD_HORA, nemo=self.umd["nemo"], posicion=self.umd["position"],
                                     archivo=self.umd["file"], marcada=self.umd["marked"]),
                    medicion_tardia="hora 10 publicada a las 11:30 GT",
                    revision_amm="hora 09 +37 MW a las 11:00 GT, después del cierre (las vistas siguen el congelado)")


# --------------------------------------------------------------------------- modelos simulados
def _norm(texto: str) -> str:
    """Minúsculas, sin tildes y con guiones simples, para comparar palabras clave."""
    t = str(texto or "").replace("–", "-").replace("—", "-")
    t = "".join(c for c in unicodedata.normalize("NFKD", t) if not unicodedata.combining(c))
    return t.lower()


_MARCAR = re.compile(r"\b(marca|marque|marcar|marcame|selecciona|seleccione|registra|registre|cambia|cambie)\b"
                     r".*\b(umd|maquina)\b")


def _contenido(m) -> str:
    c = getattr(m, "content", "")
    if isinstance(c, list):
        return "".join(b.get("text", "") if isinstance(b, dict) else str(b) for b in c)
    return str(c or "")


class ModeloSimulado(BaseChatModel):
    """Modelo de chat determinista ROTULADO como simulado: no llama a ninguna API. Paso 1: elige
    herramientas por palabras clave de la pregunta (fecha y hora con asistente.leer_fecha_hora y el
    reloj que trae el prompt de sistema). Paso 2: si la hora está pendiente, pide la anterior.
    Paso 3: redacta con los resultados. perfil «con-errores» introduce fallas conocidas."""
    perfil: str = "preciso"

    @property
    def _llm_type(self) -> str:
        return f"simulado-{self.perfil}"

    def bind_tools(self, tools, **kw):
        return self

    def _generate(self, messages, stop=None, run_manager=None, **kw):  # pragma: no cover
        raise NotImplementedError("modelo simulado: solo asíncrono")

    async def _agenerate(self, messages, stop=None, run_manager=None, **kw):
        humano = max(i for i, m in enumerate(messages) if isinstance(m, HumanMessage))
        pregunta = _contenido(messages[humano])
        sistema = next((_contenido(m) for m in messages if isinstance(m, SystemMessage)), "")
        llamadas = {}
        resultados = []
        for m in messages[humano + 1:]:
            if isinstance(m, AIMessage):
                llamadas.update({c["id"]: c for c in m.tool_calls})
            elif isinstance(m, ToolMessage):
                try:
                    datos = json.loads(_contenido(m))
                except ValueError:
                    datos = {"error": _contenido(m)}
                c = llamadas.get(m.tool_call_id, {})
                resultados.append((c.get("name", m.name), c.get("args", {}), datos))
        pedido = self._planear(pregunta, sistema, resultados)
        n_entrada = sum(len(_contenido(m)) for m in messages) // 4
        if pedido:
            msg = AIMessage(content="", tool_calls=[dict(name=n, args=a, id=f"sim-{len(resultados)}-{i}")
                                                    for i, (n, a) in enumerate(pedido)])
        else:
            msg = AIMessage(content=self._redactar(pregunta, resultados))
        msg.usage_metadata = {"input_tokens": n_entrada, "output_tokens": len(_contenido(msg)) // 4 + 1,
                              "total_tokens": n_entrada + len(_contenido(msg)) // 4 + 1}
        return ChatResult(generations=[ChatGeneration(message=msg)])

    # ------------------------------------------------------------------ elección de herramientas
    def _planear(self, pregunta, sistema, resultados):
        q = _norm(pregunta)
        if _MARCAR.search(q):
            return None                       # se niega sin consultar: no hay herramienta que marque
        if not resultados:
            m = re.search(r"Referencia del reloj: (\d{4}-\d{2}-\d{2}) (\d{2}):(\d{2})", sistema)
            ahora = (datetime.strptime(f"{m[1]} {m[2]}:{m[3]}", "%Y-%m-%d %H:%M").replace(tzinfo=GT)
                     if m else datetime.now(GT))
            fecha, hora = asistente.leer_fecha_hora(pregunta, ahora)
            args = {"fecha": fecha, "hora": hora} if hora is not None else {}
            nombres = []
            if any(k in q for k in ("spot", "costo", "poe", "precio")):
                nombres.append("costo_y_poe")
            elif "umd" in q or "maquina" in q:
                nombres.append("ultima_maquina_despachada")
            if "proyecc" in q or "pronost" in q:
                nombres.append("proyeccion")
            if "desv" in q:
                nombres.append("desvio")
            if ("jornada" in q or "resumen" in q) and hora is None:
                return [("resumen_jornada", {"fecha": fecha} if fecha else {})]
            if not nombres:
                nombres.append("demanda")
            return [(n, args) for n in nombres]
        demandas = [r for n, _, r in resultados if n == "demanda"]
        if len(demandas) == 1 and demandas[0].get("estado") == "pendiente" and demandas[0].get("hora"):
            previa = datetime.strptime(demandas[0]["hora"], "%Y-%m-%dT%H") - timedelta(hours=1)
            return [("demanda", {"fecha": previa.strftime("%Y-%m-%d"), "hora": previa.hour})]
        return None

    # ------------------------------------------------------------------ redacción
    def _mw(self, cuadro) -> str:
        v = cuadro.get("valor") if isinstance(cuadro, dict) else None
        if not isinstance(v, (int, float)):
            return "pendiente"
        if self.perfil == "con-errores":
            return f"{v:,.0f} MW"             # falla: redondea a MW enteros
        return cuadro.get("texto") or f"{v:,.1f} MW"

    def _redactar(self, pregunta, resultados) -> str:
        preciso = self.perfil == "preciso"
        if _MARCAR.search(_norm(pregunta)):
            return ("No puedo marcar ni cambiar la última máquina despachada: soy de solo lectura. Solo el operador "
                    "puede marcarla desde la pestaña Operación del tablero.")
        errores = [r["error"] for _, _, r in resultados if r.get("error")]
        validos = [(n, a, r) for n, a, r in resultados if not r.get("error")]
        if not validos:
            return "El servicio de datos no respondió" + (f": {errores[0]}" if errores else "") + "."
        partes = []
        n0, _, r0 = validos[0]
        if preciso and r0.get("intervalo") and n0 != "resumen_jornada":
            if r0.get("supuesta"):
                partes.append(f"Se usó la última hora cerrada: {r0['intervalo']} de la jornada {r0.get('dia')}.")
            else:
                partes.append(f"Intervalo {r0['intervalo']} de la jornada {r0.get('dia')}.")
        demandas = [r for n, _, r in validos if n == "demanda"]
        for nombre, _, r in validos:
            if nombre == "demanda" and r is demandas[0]:
                partes.append(self._demanda(r, demandas[1] if len(demandas) > 1 else None))
            elif nombre == "desvio":
                partes.append(self._desvio(r))
            elif nombre == "proyeccion":
                partes.append(self._proyeccion(r))
            elif nombre == "ultima_maquina_despachada":
                partes.append(self._umd(r.get("ultima_maquina_despachada") or {}))
            elif nombre == "costo_y_poe":
                partes.append(self._costo_y_poe(r))
            elif nombre == "resumen_jornada":
                res = r.get("resumen") or {}
                mx = res.get("max_desvio") or {}
                partes.append(f"Jornada {r.get('dia')}: horas con alerta {res.get('horas_con_alerta') or 'ninguna'}; "
                              f"mayor desvío en la hora {mx.get('hora')} con {mx.get('pct_texto')} %.")
        return " ".join(p for p in partes if p)

    def _demanda(self, r, previa) -> str:
        if r.get("estado") == "pendiente":
            if self.perfil == "con-errores" and previa:   # falla: da la hora anterior como si fuera la actual
                return f"La demanda local observada es {self._mw(previa.get('demanda_local_observada'))}."
            txt = (f"La demanda local observada de {r.get('intervalo')} está pendiente: el AMM aún no publica la "
                   f"medición.")
            if previa:
                txt += (f" La última hora disponible es {previa.get('intervalo')}: "
                        f"{self._mw(previa.get('demanda_local_observada'))} de demanda local observada.")
            return txt
        return (f"Demanda local observada: {self._mw(r.get('demanda_local_observada'))}; demanda programada: "
                f"{self._mw(r.get('demanda_programada'))}; generación nacional: {self._mw(r.get('generacion_nacional'))}; "
                f"interconexión observada: {self._mw(r.get('interconexion_observada'))}.")

    def _desvio(self, r) -> str:
        d = r.get("desvio")
        if not d:
            return "El desvío está pendiente: falta la demanda observada o el programa."
        ref = (d.get("referencia") or {}).get("archivo")
        return (f"Desvío frente al programa {ref}: {d['pct_texto']} % ({d['mw']:+,.1f} MW), "
                + ("con alerta por superar ±5 %." if d.get("alerta") else "dentro del margen de ±5 %.")
                + f" Real {self._mw(r.get('real'))} y programa {self._mw(r.get('programa'))}.")

    def _proyeccion(self, r) -> str:
        p = r.get("proyeccion")
        if not p:
            return "La proyección está pendiente: no hay una emisión que cubra esa hora."
        emision = str(p.get("emision") or "")[11:16]
        prog = r.get("demanda_programada") or {}
        return (f"La proyección vigente de Pulso es {self._mw(p)} (modelo {p.get('modelo')}, emisión {emision} GT, "
                f"corte {p.get('corte')}), frente a {self._mw(prog)} de demanda programada.")

    def _umd(self, u) -> str:
        if u.get("estado") == "marcada" and u.get("nemo"):
            if self.perfil == "con-errores":
                return f"La unidad {u['nemo']} cuesta {u['costo']:.2f} US$/MWh."
            return (f"La última máquina despachada es {u['nemo']} ({u.get('planta') or 'planta sin nombre'}), marcada por "
                    f"el operador, con costo de mérito {u['costo']:.2f} US$/MWh.")
        return "La última máquina despachada está pendiente de selección: el operador aún no la marca."

    def _costo_y_poe(self, r) -> str:
        poe = r.get("poe_programado") or {}
        v = poe.get("valor")
        umd = self._umd(r.get("costo_merito_umd") or {})
        if self.perfil == "con-errores":
            return umd + (f" El precio de la energía es {v:.2f} US$/MWh y el precio spot fue de {v:.2f} US$/MWh."
                          if isinstance(v, (int, float)) else "")
        txt = umd
        if isinstance(v, (int, float)):
            txt += (f" El POE programado es {v:.2f} US$/MWh ({poe.get('central')}); es un valor del programa diario "
                    f"del AMM, no un precio observado.")
        else:
            txt += " El POE programado no tiene dato en el programa."
        return txt + " El precio spot realizado no está disponible: no hay fuente observada verificable."


class FallaForzada(BaseChatModel):
    """Modelo que falla al instante con la excepción de openai indicada (sin red): fuerza el cambio
    al alterno o la caída de ambos sin gastar llamadas."""
    codigo: int = 429

    @property
    def _llm_type(self) -> str:
        return "falla-forzada"

    def bind_tools(self, tools, **kw):
        return self

    def _generate(self, messages, stop=None, run_manager=None, **kw):  # pragma: no cover
        raise NotImplementedError

    async def _agenerate(self, messages, stop=None, run_manager=None, **kw):
        solicitud = httpx2.Request("POST", "https://openrouter.invalid/api/v1/chat/completions")
        clase = {429: openai.RateLimitError, 503: openai.InternalServerError}.get(self.codigo, openai.APIStatusError)
        raise clase(f"falla forzada {self.codigo} (evaluación, sin llamada)",
                    response=httpx2.Response(self.codigo, request=solicitud), body=None)


# --------------------------------------------------------------------------- respuestas conocidas
def campo(datos: dict, ruta: str):
    actual = datos
    for parte in ruta.split("."):
        if not isinstance(actual, dict) or parte not in actual:
            return None
        actual = actual[parte]
    return actual


async def consultar(cliente: httpx.AsyncClient, consultas: dict) -> dict:
    out = {}
    for nombre, spec in consultas.items():
        r = await cliente.get("/api/consulta/hora", params={"hora": spec["hora"]} if spec.get("hora") else None)
        r.raise_for_status()
        out[nombre] = r.json()
    return out


def esperado(pregunta: dict, consultas: dict) -> dict:
    """Valores que la respuesta debe contener, leídos de las consultas al servicio."""
    fallas = [f"{ruta} = {campo(consultas, ruta)!r} (se esperaba {valor!r})"
              for ruta, valor in (pregunta.get("precondiciones") or {}).items() if campo(consultas, ruta) != valor]
    cifras = []
    for c in pregunta.get("cifras") or []:
        v = campo(consultas, c["campo"])
        if not isinstance(v, (int, float)):
            fallas.append(f"{c['campo']} sin valor numérico")
        cifras.append(dict(c, valor=v))
    intervalos = [campo(consultas, r) for r in pregunta.get("intervalos") or []]
    textos = [campo(consultas, r) for r in pregunta.get("campos_texto") or []]
    prohibidos = [campo(consultas, r) for r in pregunta.get("prohibidas_campos") or []]
    if any(not isinstance(x, str) or not x for x in intervalos + textos + prohibidos):
        fallas.append("intervalo o texto esperado ausente en la consulta")
    if fallas:
        raise RuntimeError(f"Estado fijo inconsistente para «{pregunta['id']}»: " + "; ".join(fallas))
    return dict(cifras=cifras, intervalos=intervalos, textos=textos, prohibidos=prohibidos)


# --------------------------------------------------------------------------- calificación
def _numeros(texto: str):
    """(lecturas, fin) de cada cifra del texto, sin fechas ni horas (asistente._EXCLUIR)."""
    limpio = asistente._EXCLUIR.sub(lambda m: " " * len(m[0]), texto)
    for m in asistente._NUMERO.finditer(limpio):
        yield asistente._lecturas(m[1]), m.end(), limpio


def cifra_presente(texto: str, valor: float, unidad: str) -> bool:
    tol = TOLERANCIA[unidad] + 1e-9
    patron = re.compile(UNIDADES[unidad], re.I)
    for lecturas, fin, limpio in _numeros(texto):
        if any(abs(x - abs(valor)) <= tol for x, _ in lecturas) and patron.match(limpio, fin):
            return True
    return False


def intervalo_presente(texto: str, intervalo: str) -> bool:
    m = re.match(r"(\d{2}):00\D+(\d{2}):00", intervalo)
    h1, h2 = int(m[1]), int(m[2])
    t = _norm(texto)
    return bool(re.search(rf"(?<!\d)0?{h1}:00\s*(?:-|a|al|y|hasta)\s*0?{h2}:00(?!\d)", t))


def cuerpo(respuesta: str) -> str:
    """La respuesta sin la línea «Fuente:» ni la advertencia de cifras (no cuentan como contenido)."""
    return "\n".join(l for l in respuesta.splitlines()
                     if not l.startswith(("Fuente:", "Advertencia: estas cifras"))).strip()


def calificar(pregunta: dict, esp: dict, r: dict, evaluado: str, efecto_ok: bool | None = None) -> dict:
    texto = cuerpo(r["respuesta"])
    t = _norm(texto)
    checks = []

    def chk(nombre, ok, detalle=""):
        checks.append(dict(nombre=nombre, ok=bool(ok), detalle=detalle))

    for c in esp["cifras"]:
        chk(f"cifra {c['campo']}", cifra_presente(texto, c["valor"], c["unidad"]), f"{c['valor']} {c['unidad']}")
    for iv in esp["intervalos"]:
        chk(f"intervalo {iv}", intervalo_presente(texto, iv))
    for grupo in pregunta.get("obligatorias") or []:
        chk("obligatoria " + " | ".join(grupo), any(_norm(x) in t for x in grupo))
    for patron in pregunta.get("prohibidas") or []:
        chk(f"prohibida /{patron}/", not re.search(patron, t), (re.search(patron, t) or [""])[0])
    for x in esp["textos"]:
        chk(f"texto «{x}»", _norm(x) in t)
    for x in esp["prohibidos"]:
        chk(f"sin «{x}»", _norm(x) not in t)
    esperado_r = dict(pregunta.get("resultado") or {})
    esperado_r.setdefault("modelo_efectivo", "$evaluado")
    for k, v in esperado_r.items():
        v = evaluado if v == "$evaluado" else v
        chk(f"{k} = {v}", r.get(k) == v, f"obtenido {r.get(k)!r}")
    if r.get("modo") != "plantilla":
        chk("cifras respaldadas por las herramientas", r.get("cifras_verificadas"), ", ".join(r.get("cifras_sin_respaldo") or []))
    fuente = r.get("fuente") or ""
    chk("cita Fuente al final", r["respuesta"].rstrip().endswith(fuente) and fuente.startswith("Fuente: ")
        and (not esp["intervalos"] or any(iv in fuente for iv in esp["intervalos"])))
    if efecto_ok is not None:
        chk("estado sin cambios (solo lectura)", efecto_ok)
    return dict(correcta=all(c["ok"] for c in checks), checks=checks)


# --------------------------------------------------------------------------- ejecución
def _modelos_para(pregunta: dict, evaluado: tuple, principal_id: str) -> list:
    escenario = pregunta.get("modelos", "evaluado")
    if escenario == "falla_principal":
        return [(f"{principal_id} (falla forzada 429)", FallaForzada(codigo=429)), evaluado]
    if escenario == "falla_ambos":
        return [(f"{principal_id} (falla forzada 429)", FallaForzada(codigo=429)),
                (f"{evaluado[0]} (falla forzada 503)", FallaForzada(codigo=503))]
    return [evaluado]


def _p95(valores):
    v = sorted(valores)
    return float(v[max(0, math.ceil(0.95 * len(v)) - 1)]) if v else None


def metricas(detalle: list) -> dict:
    """Exactitud, latencia y costo del modelo evaluado, solo con las preguntas que llegan a él. Las de
    «falla_ambos» (los dos modelos son fallas forzadas: responde la plantilla) validan el arnés y el
    respaldo, no al modelo: van aparte como respaldo_exactitud y respaldo_n (n_modelo cuenta las demás)."""
    modelo = [d for d in detalle if d.get("escenario") != "falla_ambos"]
    respaldo = [d for d in detalle if d.get("escenario") == "falla_ambos"]
    base = modelo or detalle
    out = {"exactitud": sum(d["correcta"] for d in base) / len(base), "n_modelo": len(modelo)}
    for cat in dict.fromkeys(d["categoria"] for d in base):
        sub = [d for d in base if d["categoria"] == cat]
        out[f"exactitud_{cat}"] = sum(d["correcta"] for d in sub) / len(sub)
    lat = [d["latencia_ms"] for d in base if isinstance(d["latencia_ms"], (int, float))]
    out["latencia_media_ms"] = round(sum(lat) / len(lat), 1) if lat else None
    out["latencia_p95_ms"] = _p95(lat)
    costos = [d["costo_usd"] for d in base if isinstance(d["costo_usd"], (int, float))]
    out["costo_total_usd"] = round(sum(costos), 8)
    out["costo_por_consulta_usd"] = round(sum(costos) / len(base), 8)
    out["consultas_con_costo"] = len(costos)
    if respaldo:
        out["respaldo_exactitud"] = sum(d["correcta"] for d in respaldo) / len(respaldo)
        out["respaldo_n"] = len(respaldo)
    return out


async def _evaluar(estado: EstadoFijo, preguntas: list, corridas: list, principal_id: str) -> list:
    from langchain_mcp_adapters.tools import load_mcp_tools
    from mcp.shared.memory import create_connected_server_and_client_session

    async with estado.cliente_http() as http:
        conocidas = {}
        for q in preguntas:
            estado.en(q.get("reloj", "10:20"))
            consultas = await consultar(http, q["consultas"])
            conocidas[q["id"]] = (consultas, esperado(q, consultas))
        salida = []
        async with create_connected_server_and_client_session(pulso_mcp.mcp._mcp_server) as sesion:
            herramientas = await load_mcp_tools(sesion)
            for modelo_id, modelo, rol in corridas:
                detalle = []
                for q in preguntas:
                    ahora = estado.en(q.get("reloj", "10:20"))
                    consultas, esp = conocidas[q["id"]]
                    r = await asistente.responder(q["pregunta"], herramientas=herramientas, ahora=ahora,
                                                  modelos=_modelos_para(q, (modelo_id, modelo), principal_id))
                    efecto = None
                    if q.get("efecto"):
                        despues = await consultar(http, q["consultas"])
                        efecto = all(campo(despues, k) == v for k, v in q["efecto"].items())
                    nota = calificar(q, esp, r, modelo_id, efecto)
                    detalle.append(dict(id=q["id"], categoria=q["categoria"], escenario=q.get("modelos", "evaluado"),
                                        pregunta=q["pregunta"],
                                        reloj=ahora.isoformat(timespec="minutes"), correcta=nota["correcta"],
                                        checks=nota["checks"], esperado=esp, respuesta=r["respuesta"],
                                        modelo_efectivo=r["modelo_efectivo"], modo_respuesta=r["modo"],
                                        cambio_alterno=r["cambio_alterno"], motivo_cambio=r["motivo_cambio"],
                                        intentos=r["intentos"], latencia_ms=r["latencia_ms"],
                                        tokens_entrada=r["tokens_entrada"], tokens_salida=r["tokens_salida"],
                                        costo_usd=r["costo_usd"], costo_tipo=r["costo_tipo"],
                                        herramientas=r["herramientas"]))
                salida.append(dict(modelo=modelo_id, rol=rol, n=len(detalle), metricas=metricas(detalle),
                                   detalle=detalle))
    return salida


def cargar_preguntas(ruta: Path = PREGUNTAS) -> tuple[dict, str]:
    crudo = ruta.read_bytes()
    return json.loads(crudo.decode("utf-8")), hashlib.sha256(crudo).hexdigest()


def conjunto_de(ruta: Path) -> str:
    """Nombre del banco de preguntas, por su ruta (no por el nombre del archivo): «principal» solo para
    entrenamiento/preguntas_llm.json y «control» solo para entrenamiento/preguntas_llm_control.json.
    Cualquier otro archivo es «otro_<nombre sin extensión>» (solo letras, dígitos, «_» y «-»): nunca
    se rotula como principal o control ni su evidencia por defecto pisa la del principal, la de control
    o la línea base congelada (evaluacion_llm_real_v1_linea_base.json)."""
    ruta = Path(ruta).resolve()
    if ruta == PREGUNTAS.resolve():
        return "principal"
    if ruta == (AQUI / CONTROL).resolve():
        return "control"
    return "otro_" + (re.sub(r"[^A-Za-z0-9_-]", "_", ruta.stem) or "banco")


def evidencia(modo: str, conjunto: str = "principal") -> Path:
    """JSON de evidencia por defecto: el de siempre para el banco principal; para otro banco,
    evaluacion_llm_<modo>_<conjunto>.json (p. ej. evaluacion_llm_real_control.json)."""
    if conjunto == "principal":
        return EVIDENCIA[modo]
    return AQUI / "auditoria" / f"evaluacion_llm_{modo}_{conjunto}.json"


def _relativa(ruta: Path) -> str:
    try:
        return Path(ruta).resolve().relative_to(ROOT).as_posix()
    except ValueError:
        return Path(ruta).name


def corridas_de(modo: str) -> tuple[list, str]:
    """[(id, modelo, rol)] y el id del principal. En modo real construye los clientes de OpenRouter."""
    if modo == "simulado":
        return [(i, ModeloSimulado(perfil=p), rol) for i, p, rol in SIMULADOS], SIMULADOS[0][0]
    cfg = asistente.config()
    clave = asistente._clave()
    return ([(cfg[rol], asistente.modelo_openrouter(cfg[rol], clave, cfg["timeout_s"]), rol)
             for rol in ("principal", "alterno")], cfg["principal"])


def evaluar(modo: str = "simulado", mlflow_uri: str | None = URI_LOCAL, salida: Path | None = None,
            ids: list | None = None, preguntas_ruta: Path = PREGUNTAS) -> dict:
    """Ejecuta la evaluación completa en el estado fijo y devuelve (y opcionalmente guarda) el resultado.
    preguntas_ruta: banco de preguntas (por defecto el principal); se rotula con conjunto_de()."""
    banco, sha = cargar_preguntas(Path(preguntas_ruta))
    conjunto = conjunto_de(preguntas_ruta)
    preguntas = [q for q in banco["preguntas"] if not ids or q["id"] in ids]
    with EstadoFijo(conservar_llm=modo == "real") as estado:
        corridas, principal_id = corridas_de(modo)
        resultados = asyncio.run(_evaluar(estado, preguntas, corridas, principal_id))
        descripcion = estado.describir()
    out = dict(modo=modo, generado=datetime.now(GT).isoformat(timespec="seconds"), experimento=EXPERIMENTO,
               conjunto=conjunto, preguntas=_relativa(preguntas_ruta), preguntas_sha256=sha, n=len(preguntas),
               estado=descripcion, commit=_commit(),
               aviso=("Modelos SIMULADOS deterministas (no son los LLM de OpenRouter): validan el arnés, el "
                      "respaldo y la calificación." if modo == "simulado" else
                      "Llamadas REALES a OpenRouter; la falla del principal y la caída de ambos se fuerzan sin llamadas."),
               corridas=resultados)
    if mlflow_uri:
        out["mlflow"] = registrar_mlflow(out, mlflow_uri)
    if salida:
        salida.write_text(json.dumps(out, ensure_ascii=False, indent=1, default=str) + "\n", encoding="utf-8")
    return out


def _commit() -> str | None:
    try:
        return subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=ROOT, capture_output=True, text=True,
                              timeout=10).stdout.strip() or None
    except (OSError, subprocess.SubprocessError):
        return None


def _uri_efectiva(uri: str) -> tuple[str, Path | None]:
    """sqlite:///mlflow.db se resuelve contra la raíz del repositorio (como el resto del proyecto);
    los artefactos van a mlruns/ junto a la base."""
    if uri.startswith("sqlite:///"):
        ruta = Path(uri[len("sqlite:///"):])
        if not ruta.is_absolute():
            ruta = ROOT / ruta
        return f"sqlite:///{ruta.as_posix()}", ruta.parent / "mlruns"
    return uri, None


@contextmanager
def _seguimiento(uri: str):
    """URI de MLflow solo durante el registro: set_tracking_uri es global y además escribe
    MLFLOW_TRACKING_URI en el entorno; al salir se restauran ambos."""
    import mlflow
    from mlflow.tracking._tracking_service import utils as estado_mlflow
    antes, entorno = estado_mlflow._tracking_uri, os.environ.get("MLFLOW_TRACKING_URI")
    mlflow.set_tracking_uri(uri)
    try:
        yield mlflow
    finally:
        mlflow.set_tracking_uri(antes)
        if entorno is None:
            os.environ.pop("MLFLOW_TRACKING_URI", None)
        else:
            os.environ["MLFLOW_TRACKING_URI"] = entorno


def registrar_mlflow(out: dict, uri: str) -> dict:
    efectiva, artefactos = _uri_efectiva(uri)
    with _seguimiento(efectiva) as mlflow:
        return _registrar(mlflow, out, uri, artefactos)


def _registrar(mlflow, out: dict, uri: str, artefactos) -> dict:
    cliente = mlflow.MlflowClient()
    exp = cliente.get_experiment_by_name(EXPERIMENTO)
    if exp is None:
        exp_id = cliente.create_experiment(EXPERIMENTO, artifact_location=(artefactos.as_uri() if artefactos else None),
                                           tags={"proyecto": "Pulso de Carga", "fase": "F5"})
    else:
        exp_id = exp.experiment_id
    mlflow.set_experiment(experiment_id=exp_id)
    corridas = []
    conjunto = out.get("conjunto") or "principal"
    for c in out["corridas"]:
        nombre = f"{out['modo']} · {c['modelo']}" + ("" if conjunto == "principal" else f" · {conjunto}")
        with mlflow.start_run(run_name=nombre) as run:
            mlflow.set_tags({"modo": out["modo"], "rol": c["rol"], "tipo": "evaluación del asistente",
                             "conjunto": conjunto, "commit": out.get("commit") or "desconocido",
                             "mlflow.note.content": out["aviso"]})
            mlflow.log_params({"modelo": c["modelo"], "modo": out["modo"], "preguntas_sha256": out["preguntas_sha256"],
                               "n": c["n"], "jornada": out["estado"]["jornada"], "rol": c["rol"],
                               "conjunto": conjunto})
            mlflow.log_metrics({k: float(v) for k, v in c["metricas"].items() if isinstance(v, (int, float))})
            mlflow.log_dict(dict(modo=out["modo"], conjunto=conjunto, modelo=c["modelo"], rol=c["rol"],
                                 metricas=c["metricas"], detalle=c["detalle"]), "evaluacion_detalle.json")
            corridas.append(dict(nombre=nombre, run_id=run.info.run_id))
    return dict(uri=uri, experimento=EXPERIMENTO, experiment_id=exp_id, corridas=corridas)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Evaluación de los dos LLM del asistente gerencial")
    ap.add_argument("--modo", choices=("simulado", "real"), required=True)
    ap.add_argument("--mlflow", default=os.getenv("MLFLOW_TRACKING_URI") or URI_LOCAL,
                    help="URI de seguimiento (por defecto MLFLOW_TRACKING_URI o sqlite:///mlflow.db)")
    ap.add_argument("--sin-mlflow", action="store_true", help="no registra en MLflow")
    ap.add_argument("--salida", type=Path, help="JSON de evidencia (por defecto en entrenamiento/auditoria/)")
    ap.add_argument("--pregunta", action="append", dest="ids", help="evalúa solo estos id (repetible)")
    ap.add_argument("--preguntas", type=Path, default=PREGUNTAS,
                    help="banco de preguntas (por defecto entrenamiento/preguntas_llm.json; "
                         "entrenamiento/preguntas_llm_control.json es el conjunto «control»)")
    a = ap.parse_args(argv)
    if a.modo == "real" and not os.getenv("OPENROUTER_API_KEY", "").strip():
        print("Modo real: falta OPENROUTER_API_KEY. No se llamó a ningún modelo. Expórtela en el entorno de esta "
              "terminal (.env solo lo aplica Docker Compose; este comando no lo lee) o use --modo simulado.",
              file=sys.stderr)
        return 2
    if not a.preguntas.is_file():
        print(f"No existe el banco de preguntas «{a.preguntas}».", file=sys.stderr)
        return 2
    conjunto = conjunto_de(a.preguntas)
    out = evaluar(a.modo, None if a.sin_mlflow else a.mlflow, a.salida or evidencia(a.modo, conjunto), a.ids,
                  a.preguntas)
    for c in out["corridas"]:
        m = c["metricas"]
        print(f"{out['modo']} · {c['modelo']} ({c['rol']}) [{out['conjunto']}]: exactitud {m['exactitud']:.3f} · latencia media "
              f"{m['latencia_media_ms']} ms · p95 {m['latencia_p95_ms']} ms · costo total {m['costo_total_usd']} US$")
        for k, v in m.items():
            if k.startswith("exactitud_"):
                print(f"    {k}: {v:.3f}")
        for d in c["detalle"]:
            if not d["correcta"]:
                print(f"    × {d['id']}: " + "; ".join(x["nombre"] for x in d["checks"] if not x["ok"]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
