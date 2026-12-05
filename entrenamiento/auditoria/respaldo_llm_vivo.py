"""Prueba EN VIVO del respaldo de modelos del asistente gerencial (F5, evidencia F7): OpenRouter real.

No es prueba unitaria: llama a OpenRouter con la clave del usuario y gasta unos centavos. Usa el mismo
estado fijo y reproducible de la evaluación (entrenamiento/evaluar_llm.EstadoFijo): jornada simulada
del 29/11/2026, base SQLite TEMPORAL, reloj simulado a las 10:20 GT (última hora cerrada 09:00–10:00
GT), herramientas del servidor MCP real en memoria y servicio por httpx.ASGITransport. No toca la pila
de Docker, ni MLflow, ni la base del repositorio, ni WhatsApp.

Pregunta de los tres casos: «¿Cuál fue la demanda de la última hora cerrada?».
  1. principal_inexistente: LLM_PRINCIPAL = id que no existe (openai/modelo-inexistente-pulso).
     OpenRouter lo rechaza de verdad; se espera el cambio al alterno (LLM_ALTERNO o
     anthropic/claude-haiku-4.5), que responde con la cifra del servicio.
  2. principal_espera_agotada: principal válido (LLM_PRINCIPAL o openai/gpt-4.1-mini) con un cliente
     de OpenRouter de 0.05 s de plazo (asistente.modelo_openrouter(id, clave, 0.05)); se espera
     «espera agotada» y el cambio al alterno, este con el plazo normal (LLM_TIMEOUT). En producción
     LLM_TIMEOUT es común a los dos modelos: bajarlo a 0.05 s haría fallar también al alterno.
  3. ambos_inexistentes: principal y alterno con ids que no existen; se espera la plantilla
     determinista con las cifras del servicio y la línea «Fuente:».
Por caso se registra modo de respuesta, modelo efectivo, cambio al alterno y motivo, intentos (con su
motivo y detalle), latencia, tokens, costo, cifras verificadas, la respuesta completa y comprobaciones
contra el servicio (cifra de demanda en MW, intervalo GT, «Fuente:» al final).

Credenciales: OPENROUTER_API_KEY del entorno del proceso; si falta, de la línea OPENROUTER_API_KEY del
archivo .env de la raíz del repositorio (o --env-archivo). asistente.py no carga .env (en la pila lo
aplica Docker Compose); este script lee solo las claves OPENROUTER_API_KEY, OPENROUTER_BASE_URL,
LLM_PRINCIPAL, LLM_ALTERNO y LLM_TIMEOUT que no estén ya en el entorno. La clave nunca se imprime: los
registros la enmascaran y la evidencia se revisa antes de escribirse. Sin clave termina con código 2
sin llamar a nada.

Tope de costo (--limite-usd, por defecto US$0.05): antes de llamar se estima el peor caso de las dos
ejecuciones del alterno con su precio por token (asistente.precios) y un tope de tokens por ejecución
(1.5 × el máximo observado en la evaluación real); si supera el límite, o el precio no se conoce,
termina con código 3 sin llamar. Entre casos se suma el costo reportado por OpenRouter y, si el
siguiente caso podría pasar el límite, se detiene (código 3) y la evidencia lo dice.

Uso: .venv/Scripts/python.exe entrenamiento/auditoria/respaldo_llm_vivo.py [--limite-usd 0.05]
       [--salida RUTA] [--env-archivo RUTA]
Evidencia: entrenamiento/auditoria/evidencia_respaldo_llm_vivo_<AAAAMMDD>.json (fecha GT de la
corrida; si ya existe, se agrega _<HHMM> y nunca se sobrescribe). Códigos de salida: 0 los tres
casos pasan, 1 alguna comprobación falló, 2 falta la clave, 3 tope de costo.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import subprocess
import sys
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
AQUI = Path(__file__).resolve().parent
for _p in (ROOT, ROOT / "entrenamiento"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

MODO = "en vivo (OpenRouter real; base SQLite temporal con el estado fijo simulado del 29/11/2026; sin WhatsApp)"
PREGUNTA = "¿Cuál fue la demanda de la última hora cerrada?"
RELOJ = "10:20"                                   # GT del 29/11/2026: última hora cerrada 09:00–10:00
INEXISTENTE_PRINCIPAL = "openai/modelo-inexistente-pulso"
INEXISTENTE_ALTERNO = "anthropic/modelo-inexistente-pulso"
TIMEOUT_CORTO = 0.05                              # s, cliente del principal en el caso 2
LIMITE_USD = 0.05
# Tope de tokens por ejecución del agente con un modelo válido: 1.5 × el máximo observado de
# claude-haiku-4.5 en evaluacion_llm_real.json (8 107 de entrada, 124 de salida en una consulta).
TOKENS_ENTRADA_TOPE, TOKENS_SALIDA_TOPE = 12_000, 800
DEL_ARCHIVO_ENV = ("OPENROUTER_API_KEY", "OPENROUTER_BASE_URL", "LLM_PRINCIPAL", "LLM_ALTERNO", "LLM_TIMEOUT")
SCRIPT = "entrenamiento/auditoria/respaldo_llm_vivo.py"

CASOS = (
    dict(id="principal_inexistente",
         descripcion="El principal es un id que no existe en OpenRouter; responde el alterno.",
         principal=INEXISTENTE_PRINCIPAL, alterno=None, timeout_principal=None,
         esperado=dict(modo="real", modelo_efectivo="$alterno", cambio_alterno=True,
                       resultados=["fallo", "ok"], motivos=["indisponible", "error"])),
    dict(id="principal_espera_agotada",
         descripcion=f"Principal válido con un cliente de {TIMEOUT_CORTO} s de plazo; responde el alterno.",
         principal=None, alterno=None, timeout_principal=TIMEOUT_CORTO,
         esperado=dict(modo="real", modelo_efectivo="$alterno", cambio_alterno=True,
                       resultados=["fallo", "ok"], motivos=["espera agotada"])),
    dict(id="ambos_inexistentes",
         descripcion="Principal y alterno son ids que no existen; responde la plantilla con las cifras del servicio.",
         principal=INEXISTENTE_PRINCIPAL, alterno=INEXISTENTE_ALTERNO, timeout_principal=None,
         esperado=dict(modo="plantilla", modelo_efectivo="plantilla", cambio_alterno=True,
                       resultados=["fallo", "fallo"], motivos=["indisponible", "error"])),
)


# --------------------------------------------------------------------------- credenciales
def leer_env_archivo(ruta: Path, nombres=DEL_ARCHIVO_ENV) -> dict:
    """Valores de las claves pedidas en un archivo con formato .env (KEY=VALOR, «export», comillas y
    comentarios «#»). Ignora todas las demás líneas; nunca registra los valores."""
    out = {}
    try:
        texto = Path(ruta).read_text(encoding="utf-8-sig")
    except (OSError, UnicodeDecodeError):
        return out
    for linea in texto.splitlines():
        linea = linea.strip()
        if not linea or linea.startswith("#") or "=" not in linea:
            continue
        if linea.startswith("export "):
            linea = linea[len("export "):].lstrip()
        nombre, valor = (x.strip() for x in linea.split("=", 1))
        if nombre not in nombres:
            continue
        if valor[:1] in ("'", '"'):
            fin = valor.find(valor[0], 1)
            valor = valor[1:fin] if fin > 0 else valor[1:]
        else:
            valor = valor.split(" #", 1)[0].strip()
        out[nombre] = valor
    return out


def cargar_entorno(env_archivo: Path) -> dict:
    """Completa os.environ (solo en este proceso) con las claves de DEL_ARCHIVO_ENV que falten y
    tengan valor en el archivo .env. Devuelve el origen de cada una («entorno», «.env» o «defecto»)."""
    del_archivo = leer_env_archivo(env_archivo) if Path(env_archivo).is_file() else {}
    origen = {}
    for nombre in DEL_ARCHIVO_ENV:
        if os.getenv(nombre, "").strip():
            origen[nombre] = "entorno"
        elif (del_archivo.get(nombre) or "").strip():
            os.environ[nombre] = del_archivo[nombre].strip()
            origen[nombre] = ".env"
        else:
            origen[nombre] = "defecto"
    return origen


class Enmascarar(logging.Filter):
    """Reemplaza la clave por «***» en cualquier registro que la contenga."""

    def __init__(self, secreto: str):
        super().__init__()
        self.secreto = secreto

    def filter(self, record):
        if self.secreto:
            texto = record.getMessage()
            if self.secreto in texto:
                record.msg, record.args = texto.replace(self.secreto, "***"), ()
        return True


# --------------------------------------------------------------------------- costo
def estimar_costo(alterno: str) -> tuple[float | None, dict]:
    """Peor caso previo: dos ejecuciones del alterno (casos 1 y 2) con el tope de tokens. El principal
    inexistente no consume tokens y el de 0.05 s no alcanza a responder."""
    import asistente
    p = asistente.precios(alterno)
    if not p:
        return None, dict(alterno=alterno, precio="no disponible")
    por_ejecucion = TOKENS_ENTRADA_TOPE * p["prompt"] + TOKENS_SALIDA_TOPE * p["completion"]
    return round(2 * por_ejecucion, 6), dict(alterno=alterno, precio_por_token=p, ejecuciones=2,
                                             tokens_entrada_tope=TOKENS_ENTRADA_TOPE,
                                             tokens_salida_tope=TOKENS_SALIDA_TOPE,
                                             por_ejecucion_usd=round(por_ejecucion, 6))


def costo_caso(r: dict) -> float:
    """Costo de la consulta: el total del asistente (real o estimado); si no está disponible pero hubo
    tokens, se estima con el tope por ejecución para no subestimar el gasto."""
    if isinstance(r.get("costo_usd"), (int, float)):
        return float(r["costo_usd"])
    if r.get("tokens_entrada") or r.get("tokens_salida"):
        import asistente
        p = asistente.precios(r.get("modelo_efectivo") or "") or {"prompt": 1e-5, "completion": 5e-5}
        return TOKENS_ENTRADA_TOPE * p["prompt"] + TOKENS_SALIDA_TOPE * p["completion"]
    return 0.0


# --------------------------------------------------------------------------- casos
def comprobar(caso: dict, r: dict, alterno: str, servicio: dict) -> list:
    import evaluar_llm as ev
    esp = caso["esperado"]
    efectivo = alterno if esp["modelo_efectivo"] == "$alterno" else esp["modelo_efectivo"]
    texto = ev.cuerpo(r["respuesta"])
    fuente = r.get("fuente") or ""
    checks = []

    def chk(nombre, ok, detalle=""):
        checks.append(dict(nombre=nombre, ok=bool(ok), detalle=detalle))

    chk(f"modo = {esp['modo']}", r.get("modo") == esp["modo"], f"obtenido {r.get('modo')!r}")
    chk(f"modelo_efectivo = {efectivo}", r.get("modelo_efectivo") == efectivo, f"obtenido {r.get('modelo_efectivo')!r}")
    chk("cambio_alterno", r.get("cambio_alterno") is esp["cambio_alterno"], f"obtenido {r.get('cambio_alterno')!r}")
    obtenidos = [i.get("resultado") for i in r.get("intentos") or []]
    chk("intentos " + " → ".join(esp["resultados"]), obtenidos == esp["resultados"], f"obtenido {obtenidos}")
    chk("motivo_cambio en " + " | ".join(esp["motivos"]), r.get("motivo_cambio") in esp["motivos"],
        f"obtenido {r.get('motivo_cambio')!r}")
    chk("cifra de demanda del servicio (MW)", ev.cifra_presente(texto, servicio["demanda_mw"], "MW"),
        f"{servicio['demanda_mw']} MW")
    chk("intervalo GT de la última hora cerrada", ev.intervalo_presente(texto, servicio["intervalo"]),
        servicio["intervalo"])
    chk("cifras verificadas", r.get("cifras_verificadas") is True, ", ".join(r.get("cifras_sin_respaldo") or []))
    chk("cita «Fuente:» al final", fuente.startswith("Fuente: ") and r["respuesta"].rstrip().endswith(fuente)
        and servicio["intervalo"] in fuente)
    return checks


async def ejecutar_casos(estado, clave: str, limite: float, por_ejecucion: float) -> tuple[list, dict, dict]:
    """Corre los casos en orden con el MCP real en memoria. Devuelve (casos, valores del servicio,
    estado del tope de costo)."""
    import asistente
    import evaluar_llm as ev
    import pulso_mcp
    from langchain_mcp_adapters.tools import load_mcp_tools
    from mcp.shared.memory import create_connected_server_and_client_session

    estado.en(RELOJ)
    async with estado.cliente_http() as http:
        actual = (await ev.consultar(http, {"actual": {}}))["actual"]
    servicio = dict(hora=actual.get("hora"), intervalo=actual.get("intervalo"), supuesta=actual.get("supuesta"),
                    estado=actual.get("estado"),
                    demanda_mw=ev.campo(actual, "cuadros.demanda_local_observada.valor"),
                    demanda_texto=ev.campo(actual, "cuadros.demanda_local_observada.texto"))
    if not isinstance(servicio["demanda_mw"], (int, float)) or not servicio["intervalo"]:
        raise RuntimeError(f"Estado fijo inconsistente: el servicio no dio la demanda de la última hora cerrada ({servicio})")

    resultados, gastado, tope = [], 0.0, dict(limite_usd=limite, abortado=False, motivo=None)
    async with create_connected_server_and_client_session(pulso_mcp.mcp._mcp_server) as sesion:
        herramientas = await load_mcp_tools(sesion)
        for caso in CASOS:
            llama_valido = caso["esperado"]["modo"] != "plantilla"
            if llama_valido and gastado + por_ejecucion > limite:
                tope.update(abortado=True, motivo=(f"antes de «{caso['id']}»: gastado {gastado:.6f} US$ + tope por "
                                                   f"ejecución {por_ejecucion:.6f} US$ > {limite} US$"))
                break
            entorno = {k: v for k, v in (("LLM_PRINCIPAL", caso["principal"]), ("LLM_ALTERNO", caso["alterno"])) if v}
            with patch.dict(os.environ, entorno):
                cfg = asistente.config()
                modelos = None                      # ruta de producción: config() → modelo_openrouter
                if caso["timeout_principal"]:
                    modelos = [(cfg["principal"], asistente.modelo_openrouter(cfg["principal"], clave,
                                                                              caso["timeout_principal"])),
                               (cfg["alterno"], asistente.modelo_openrouter(cfg["alterno"], clave, cfg["timeout_s"]))]
                ahora = estado.en(RELOJ)
                r = await asistente.responder(PREGUNTA, herramientas=herramientas, ahora=ahora, modelos=modelos)
            costo_r = costo_caso(r)
            gastado += costo_r
            checks = comprobar(caso, r, cfg["alterno"], servicio)
            resultados.append(dict(
                id=caso["id"], descripcion=caso["descripcion"],
                configuracion=dict(principal=cfg["principal"], alterno=cfg["alterno"],
                                   timeout_principal_s=caso["timeout_principal"] or cfg["timeout_s"],
                                   timeout_alterno_s=cfg["timeout_s"], ruta="modelos explícitos"
                                   if modelos else "producción (asistente.config + modelo_openrouter)"),
                esperado=caso["esperado"], ok=all(c["ok"] for c in checks), comprobaciones=checks,
                modo_respuesta=r["modo"], modelo_efectivo=r["modelo_efectivo"], cambio_alterno=r["cambio_alterno"],
                motivo_cambio=r["motivo_cambio"], intentos=r["intentos"], latencia_ms=r["latencia_ms"],
                tokens_entrada=r["tokens_entrada"], tokens_salida=r["tokens_salida"], costo_usd=r["costo_usd"],
                costo_tipo=r["costo_tipo"], costo_contado_usd=round(costo_r, 8),
                cifras_verificadas=r["cifras_verificadas"], cifras_sin_respaldo=r["cifras_sin_respaldo"],
                herramientas=r["herramientas"], respuesta=r["respuesta"], fuente=r["fuente"]))
            if gastado > limite:
                tope.update(abortado=True, motivo=f"después de «{caso['id']}»: gastado {gastado:.6f} US$ > {limite} US$")
                break
    tope["gastado_usd"] = round(gastado, 8)
    return resultados, servicio, tope


# --------------------------------------------------------------------------- evidencia
def _commit() -> str | None:
    try:
        return subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=ROOT, capture_output=True, text=True,
                              timeout=10).stdout.strip() or None
    except (OSError, subprocess.SubprocessError):
        return None


def ruta_libre(ahora: datetime) -> Path:
    """evidencia_respaldo_llm_vivo_<AAAAMMDD>.json; si existe, _<HHMM> (y un contador): nunca sobrescribe."""
    base = AQUI / f"evidencia_respaldo_llm_vivo_{ahora:%Y%m%d}.json"
    if not base.exists():
        return base
    for n in range(1, 100):
        ruta = base.with_name(f"{base.stem}_{ahora:%H%M}" + (f"_{n}" if n > 1 else "") + ".json")
        if not ruta.exists():
            return ruta
    raise RuntimeError("demasiadas evidencias del mismo minuto")


def comando(argv: list) -> str:
    partes = [".venv/Scripts/python.exe", SCRIPT]
    i = 0
    while i < len(argv):
        x = argv[i]
        nombre, igual, valor = x.partition("=")
        if igual and nombre in ("--salida", "--env-archivo"):
            partes.append(f"{nombre}={Path(valor).name}")
            i += 1
            continue
        if x in ("--salida", "--env-archivo") and i + 1 < len(argv):
            partes += [x, Path(argv[i + 1]).name]      # sin rutas personales
            i += 2
            continue
        partes.append(x)
        i += 1
    return " ".join(partes)


def escribir(out: dict, ruta: Path, secreto: str):
    texto = json.dumps(out, ensure_ascii=False, indent=1, default=str)
    if secreto and secreto in texto:                    # nunca debería pasar; si pasa, no se guarda
        out = json.loads(texto.replace(secreto, "***"))
        out["aviso_clave"] = "se enmascaró la clave en la evidencia"
        texto = json.dumps(out, ensure_ascii=False, indent=1, default=str)
    texto += "\n"
    ruta.parent.mkdir(parents=True, exist_ok=True)
    with open(ruta, "w", encoding="utf-8", newline="\n") as f:
        f.write(texto)


def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    for flujo in (sys.stdout, sys.stderr):              # consola cp1252 de Windows: «≤», «→» no rompen
        if hasattr(flujo, "reconfigure"):
            flujo.reconfigure(errors="replace")
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--limite-usd", type=float, default=LIMITE_USD, help="tope de costo total (por defecto 0.05)")
    ap.add_argument("--salida", type=Path, help="JSON de evidencia (por defecto, con fecha en entrenamiento/auditoria/)")
    ap.add_argument("--env-archivo", type=Path, default=ROOT / ".env",
                    help="archivo .env del que tomar OPENROUTER_API_KEY si no está en el entorno")
    a = ap.parse_args(argv)

    origen = cargar_entorno(a.env_archivo)
    clave = os.getenv("OPENROUTER_API_KEY", "").strip()
    if not clave:
        print("Falta OPENROUTER_API_KEY (ni en el entorno ni en el archivo .env). No se llamó a ningún modelo. "
              "Exporte la clave en esta terminal o defínala en .env y vuelva a ejecutar.", file=sys.stderr)
        return 2
    filtro = Enmascarar(clave)
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(name)s: %(message)s")
    for h in logging.getLogger().handlers:
        h.addFilter(filtro)

    import asistente
    from horizon import GT
    generado = datetime.now(GT)
    cfg = asistente.config()
    alterno_real = cfg["alterno"]
    estimado, detalle_estimado = estimar_costo(alterno_real)
    print(f"Clave de OpenRouter: presente (origen {origen['OPENROUTER_API_KEY']}). Principal {cfg['principal']}, "
          f"alterno {alterno_real}, LLM_TIMEOUT {cfg['timeout_s']} s.")
    if estimado is None:
        print(f"No se puede estimar el costo de {alterno_real} (sin precio en LLM_PRECIOS ni en la lista de modelos). "
              "No se llamó a ningún modelo. Actualice la caché con «python asistente.py --precios».", file=sys.stderr)
        return 3
    if estimado > a.limite_usd:
        print(f"Costo estimado {estimado:.4f} US$ > tope {a.limite_usd} US$. No se llamó a ningún modelo.", file=sys.stderr)
        return 3
    print(f"Costo estimado (peor caso) {estimado:.4f} US$ ≤ tope {a.limite_usd} US$. Ejecutando los tres casos…")

    import evaluar_llm as ev
    with ev.EstadoFijo(conservar_llm=True) as estado:
        casos, servicio, tope = asyncio.run(ejecutar_casos(estado, clave, a.limite_usd,
                                                           detalle_estimado["por_ejecucion_usd"]))
        descripcion = estado.describir()

    ok = len(casos) == len(CASOS) and all(c["ok"] for c in casos)
    from metadatos_git import sin_commit   # misma carpeta que este script
    out = dict(modo=MODO, generado=generado.isoformat(timespec="seconds"), commit=_commit(),
               sin_commit=sin_commit(ROOT), comando=comando(argv),
               conectividad="OpenRouter (clave del usuario); el MCP y el servicio van en memoria; sin WhatsApp",
               aviso=("Llamadas REALES a OpenRouter. El estado de datos es el simulado y reproducible de la "
                      "evaluación (EstadoFijo), con base SQLite temporal."),
               pregunta=PREGUNTA, reloj_simulado=f"2026-11-29T{RELOJ}-06:00", estado=descripcion,
               servicio=servicio,
               credenciales=dict(clave="presente (no se registra)", origen=origen),
               configuracion_base=dict(principal=cfg["principal"], alterno=alterno_real, timeout_s=cfg["timeout_s"]),
               costo=dict(estimado_previo_usd=estimado, estimacion=detalle_estimado, **tope),
               resumen=dict(casos=len(CASOS), ejecutados=len(casos), correctos=sum(c["ok"] for c in casos), ok=ok),
               casos=casos)
    salida = a.salida or ruta_libre(generado)
    escribir(out, salida, clave)
    for c in casos:
        fallas = [x["nombre"] for x in c["comprobaciones"] if not x["ok"]]
        print(f"{'OK ' if c['ok'] else 'X  '} {c['id']}: {c['modo_respuesta']} · {c['modelo_efectivo']} · motivo "
              f"{c['motivo_cambio']} · {c['latencia_ms']} ms · costo {c['costo_usd']} ({c['costo_tipo']})"
              + (f" · fallas: {'; '.join(fallas)}" if fallas else ""))
    print(f"Gastado {tope['gastado_usd']} US$. Evidencia: {salida.name}")
    if tope["abortado"]:
        print(f"Detenido por el tope de costo: {tope['motivo']}", file=sys.stderr)
        return 3
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
