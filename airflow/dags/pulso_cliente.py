"""Cliente HTTP del cierre horario de Pulso (sin dependencias del orquestador).

Lo usa el DAG pulso_cierre_horario y se prueba en test_dag_airflow.py sin el
orquestador instalado. Contrato con el servicio:
  POST {PULSO_URL}/api/cierre/{etapa}?hora=AAAA-MM-DDTHH
    200 {"estado": "ok"|"ya_hecho"|"omitido", ...} -> etapa terminada (repetir no duplica)
    409 {"estado": "pendiente", "faltan": [...]}    -> falta un insumo: reintentar
    422                                              -> hora mal formada o futura: no reintentar
    5xx, red o tiempo agotado                        -> fallo transitorio: reintentar
  POST {PULSO_URL}/api/cierre/incidencia?hora=...&etapa=...&mensaje=...
Si PULSO_CIERRE_TOKEN está definido, cada POST lleva la cabecera X-Pulso-Token con ese valor.
"""
import json
import os
from datetime import datetime, timedelta, timezone
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode
from urllib.request import Request, urlopen

GT = timezone(timedelta(hours=-6), "GT")  # Guatemala: UTC-6 fija, sin horario de verano
ETAPAS = ("recuperar", "observar", "pronosticar", "reportar", "entregar")
TERMINADO = {"ok", "ya_hecho", "omitido"}


class Pendiente(Exception):
    """409: el servicio espera un insumo (p. ej. el AMM aún no publica la hora). Se reintenta."""

    def __init__(self, mensaje, faltan=()):
        super().__init__(mensaje)
        self.faltan = list(faltan)


class Rechazado(Exception):
    """422 u otro 4xx definitivo: repetir la misma solicitud no cambiará el resultado."""


class Transitorio(Exception):
    """5xx, red, tiempo agotado o respuesta ilegible. Se reintenta."""


def base_url():
    return os.getenv("PULSO_URL", "http://pulso:8000").rstrip("/")


def reloj():
    """Hora actual en GT (se sustituye en las pruebas)."""
    return datetime.now(GT)


def tiempo_limite():
    return float(os.getenv("PULSO_TIMEOUT", "240"))


def hora_de_cierre(instante):
    """Inicio en GT del intervalo cerrado que corresponde a una ejecución.

    `instante` es el momento programado de la ejecución (no el reloj de la tarea), así
    que todos los intentos del mismo run apuntan al mismo cierre. Se lleva a GT, se
    trunca a la hora y se resta 1 h: 08:05 -> "…T07"; 00:05 del 05/12 -> "2026-12-04T23".
    Un datetime sin zona se interpreta como hora de Guatemala.
    """
    if not isinstance(instante, datetime):
        raise TypeError("Se esperaba un datetime")
    local = instante.replace(tzinfo=GT) if instante.tzinfo is None else instante.astimezone(GT)
    inicio = local.replace(minute=0, second=0, microsecond=0) - timedelta(hours=1)
    return inicio.strftime("%Y-%m-%dT%H")


def instante_programado(contexto):
    """Momento programado del run según la versión del orquestador.

    2.x (CronDataIntervalTimetable): data_interval_end = HH:05 (logical_date es HH-1:05).
    3.x (CronTriggerTimetable): data_interval_end = logical_date = run_after = HH:05.
    Ejecuciones manuales en 3.x pueden no tener logical_date: se usa run_after.
    Ejecución manual en 2.x: data_interval_end se alinea al cron anterior (un disparo a las 08:02
    da 07:05, que cerraría las 06), mientras logical_date es el instante del disparo; por eso en
    un run manual mandan run_after y logical_date.
    """
    dag_run = contexto.get("dag_run")
    tipo = getattr(dag_run, "run_type", None)
    manual = str(getattr(tipo, "value", tipo) or "").lower() == "manual"
    orden = ("run_after", "logical_date", "data_interval_end") if manual else         ("data_interval_end", "run_after", "logical_date")
    for clave in orden:
        valor = contexto.get(clave)
        if valor is not None:
            return valor
    for clave in orden:
        valor = getattr(dag_run, clave, None)
        if valor is not None:
            return valor
    raise ValueError("El contexto no trae el instante programado del run")


def _leer(cuerpo):
    try:
        return json.loads(cuerpo.decode("utf-8") if isinstance(cuerpo, bytes) else cuerpo or "null")
    except (ValueError, UnicodeDecodeError):
        return None


def _texto(cuerpo):
    texto = cuerpo.decode("utf-8", "replace") if isinstance(cuerpo, bytes) else str(cuerpo)
    return " ".join(texto.split())[:300]


def clasificar(estado_http, cuerpo, etapa="", hora=""):
    """Traduce la respuesta HTTP al resultado de la tarea: devuelve el JSON o lanza."""
    datos = _leer(cuerpo)
    ref = f"{etapa} {hora}".strip()
    if estado_http == 200:
        if isinstance(datos, dict) and datos.get("estado") in TERMINADO:
            return datos
        raise Transitorio(f"{ref}: respuesta 200 sin estado terminal válido: {_texto(cuerpo)}")
    if estado_http == 409:
        faltan = datos.get("faltan", []) if isinstance(datos, dict) else []
        raise Pendiente(f"{ref}: pendiente, faltan {', '.join(map(str, faltan)) or 'insumos'}", faltan)
    if estado_http in (408, 425, 429) or estado_http >= 500:
        raise Transitorio(f"{ref}: HTTP {estado_http}: {_texto(cuerpo)}")
    raise Rechazado(f"{ref}: HTTP {estado_http}: {_texto(cuerpo)}")


def _post(url, timeout):
    """POST sin cuerpo; devuelve (estado HTTP, bytes) o lanza Transitorio si no hubo respuesta."""
    token = os.getenv("PULSO_CIERRE_TOKEN", "").strip()
    cabeceras = {"X-Pulso-Token": token} if token else {}
    try:
        with urlopen(Request(url, data=b"", method="POST", headers=cabeceras), timeout=timeout) as r:
            return r.status, r.read()
    except HTTPError as e:
        try:
            return e.code, e.read()
        finally:
            e.close()
    except (URLError, TimeoutError, ConnectionError, OSError) as e:
        raise Transitorio(f"Sin respuesta de {url}: {e}") from e


def ejecutar_etapa(etapa, hora, base=None, timeout=None):
    """Llama a una etapa del cierre y devuelve el JSON del servicio (200) o lanza."""
    if etapa not in ETAPAS:
        raise Rechazado(f"Etapa desconocida: {etapa}")
    url = f"{base or base_url()}/api/cierre/{quote(etapa)}?{urlencode({'hora': hora})}"
    estado, cuerpo = _post(url, timeout or tiempo_limite())
    return clasificar(estado, cuerpo, etapa, hora)


def registrar_incidencia(etapa, hora, mensaje, base=None, timeout=30):
    """Registra una incidencia al agotar los reintentos. Nunca lanza: devuelve True si quedó."""
    url = f"{base or base_url()}/api/cierre/incidencia?" + urlencode(
        {"hora": hora, "etapa": etapa, "mensaje": str(mensaje)[:500]})
    try:
        estado, _ = _post(url, timeout)
        return 200 <= estado < 300
    except Exception:
        return False
