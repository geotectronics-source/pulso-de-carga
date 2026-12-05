"""Cliente HTTP del reentrenamiento de Pulso (sin dependencias del orquestador).

Lo usa el DAG pulso_reentrenamiento y se prueba en test_dag_reentrenamiento.py sin el
orquestador instalado. Contratos:
  GET  {PULSO_URL}/api/modelos/deriva?hasta=D    -> monitor de deriva de los 7 días anteriores a D
                                                    ({"alarma": bool, "motivos": [...], ...})
  GET  {PULSO_ENTRENADOR_URL}/estado             -> {"corridas": [...], "ultimo_dia_datos": ..., "en_curso": bool}
  POST {PULSO_ENTRENADOR_URL}/reentrenar?motivo=mensual|deriva|manual[&corte=AAAA-MM-DD]
    200 {"estado": "ok"|"no_apto"|"ya_hecho", ...} -> corrida terminada (repetir no duplica)
    409 {"estado": "pendiente", "faltan": [...]}   -> faltan datos firmes: reintentar
    409 {"estado": "en_curso"}                      -> ya hay un entrenamiento corriendo: reintentar
    401, 422 u otro 4xx                             -> solicitud inválida: no reintentar
    5xx, red o tiempo agotado                       -> fallo transitorio: reintentar
Si PULSO_CIERRE_TOKEN está definido, el POST lleva la cabecera X-Pulso-Token (mismo secreto del cierre).

Política (decidir): reentrenamiento ordinario una vez al mes, desde el día DIA_MENSUAL, con corte
el día 1 del mes (los posdespachos del mes anterior ya son firmes: el AMM republica hasta D+10); y
reentrenamiento extraordinario cuando el monitor de deriva da alarma, como máximo uno cada
ENFRIAMIENTO_DERIVA_DIAS días. La alarma que cuenta es la de los 7 días ANTERIORES AL CORTE de ese
reentrenamiento (corte = hoy − DIAS_FIRMEZA, el último día firme + 1): son días que el reentrenamiento
sí ve. Con la alarma de la última semana (días aún no firmes) el reentrenamiento no vería ningún día
de la deriva y además gastaría el enfriamiento.
"""
import json
import os
import sys
from datetime import date, datetime, timedelta
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

# El cliente del cierre vive en la misma carpeta; se asegura su importación aunque el proceso que
# parsea o ejecuta la tarea no haya puesto la carpeta de DAGs en sys.path.
_AQUI = os.path.dirname(os.path.abspath(__file__))
if _AQUI not in sys.path:
    sys.path.insert(0, _AQUI)

# Mismas excepciones, zona y lectura del instante programado que el cierre horario.
from pulso_cliente import GT, Pendiente, Rechazado, Transitorio, instante_programado  # noqa: E402,F401

DIA_MENSUAL = 11               # día del mes del reentrenamiento ordinario (= reentrenamiento.DIA_MENSUAL)
ENFRIAMIENTO_DERIVA_DIAS = 14  # días mínimos entre una corrida y un reentrenamiento por deriva
DIAS_FIRMEZA = 11              # = reentrenamiento.DIAS_FIRMEZA: un día D es firme si D <= hoy − 11
MOTIVOS = ("mensual", "deriva", "manual")
TERMINADO = {"ok", "no_apto", "ya_hecho"}    # respuestas 200 válidas del entrenador
CORRIDA_HECHA = {"ok", "no_apto"}            # estados de corrida que cuentan como reentrenamiento hecho
TIEMPO_REENTRENAR = 3600.0                   # el POST es síncrono: el entrenamiento tarda minutos
TIEMPO_CONSULTA = 60.0


def base_url():
    return os.getenv("PULSO_URL", "http://pulso:8000").rstrip("/")


def entrenador_url():
    return os.getenv("PULSO_ENTRENADOR_URL", "http://entrenador:8002").rstrip("/")


def dia_programado(contexto):
    """Fecha GT del run (del instante programado, no del reloj: los reintentos deciden igual)."""
    instante = instante_programado(contexto)
    if not isinstance(instante, datetime):
        raise TypeError("Se esperaba un datetime")
    local = instante.replace(tzinfo=GT) if instante.tzinfo is None else instante.astimezone(GT)
    return local.date()


# ---------- HTTP ----------

def _leer(cuerpo):
    try:
        return json.loads(cuerpo.decode("utf-8") if isinstance(cuerpo, bytes) else cuerpo or "null")
    except (ValueError, UnicodeDecodeError):
        return None


def _texto(cuerpo):
    texto = cuerpo.decode("utf-8", "replace") if isinstance(cuerpo, bytes) else str(cuerpo)
    return " ".join(texto.split())[:300]


def _pedir(url, metodo, timeout, token=False):
    """Hace la solicitud y devuelve (estado HTTP, bytes); lanza Transitorio si no hubo respuesta."""
    cabeceras = {"Accept": "application/json"}
    secreto = os.getenv("PULSO_CIERRE_TOKEN", "").strip()
    if token and secreto:
        cabeceras["X-Pulso-Token"] = secreto
    datos = b"" if metodo == "POST" else None
    try:
        with urlopen(Request(url, data=datos, method=metodo, headers=cabeceras), timeout=timeout) as r:
            return r.status, r.read()
    except HTTPError as e:
        try:
            return e.code, e.read()
        finally:
            e.close()
    except (URLError, TimeoutError, ConnectionError, OSError) as e:
        raise Transitorio(f"Sin respuesta de {url}: {e}") from e


def _errores(estado_http, cuerpo, ref):
    """Lanza la excepción que corresponde a una respuesta distinta de 200."""
    datos = _leer(cuerpo)
    if estado_http == 409:
        if isinstance(datos, dict) and datos.get("estado") == "en_curso":
            raise Pendiente(f"{ref}: ya hay un entrenamiento en curso")
        faltan = datos.get("faltan", []) if isinstance(datos, dict) else []
        raise Pendiente(f"{ref}: pendiente, faltan {', '.join(map(str, faltan)) or 'datos firmes'}", faltan)
    if estado_http in (408, 425, 429) or estado_http >= 500:
        raise Transitorio(f"{ref}: HTTP {estado_http}: {_texto(cuerpo)}")
    raise Rechazado(f"{ref}: HTTP {estado_http}: {_texto(cuerpo)}")


def _consultar(url, ref, timeout):
    estado, cuerpo = _pedir(url, "GET", timeout)
    if estado != 200:
        _errores(estado, cuerpo, ref)
    datos = _leer(cuerpo)
    if not isinstance(datos, dict):
        raise Transitorio(f"{ref}: respuesta 200 ilegible: {_texto(cuerpo)}")
    return datos


def obtener_deriva(base=None, timeout=TIEMPO_CONSULTA, hasta=None):
    """Monitor de deriva del servicio operativo (GET /api/modelos/deriva), de los días anteriores a
    ``hasta`` (date; por omisión, hoy)."""
    consulta = f"?{urlencode({'hasta': hasta.isoformat()})}" if hasta else ""
    return _consultar(f"{base or base_url()}/api/modelos/deriva{consulta}", "deriva", timeout)


def corte_deriva(hoy):
    """Corte de un reentrenamiento por deriva: el día siguiente al último firme (hoy − DIAS_FIRMEZA)."""
    return hoy - timedelta(days=DIAS_FIRMEZA)


def estado_entrenador(base=None, timeout=TIEMPO_CONSULTA):
    """Estado del servicio de entrenamiento (GET /estado): corridas recientes y si hay una en curso."""
    datos = _consultar(f"{base or entrenador_url()}/estado", "estado del entrenador", timeout)
    if not isinstance(datos.get("corridas", []), list):
        raise Transitorio("estado del entrenador: «corridas» no es una lista")
    return datos


def reentrenar(motivo, corte=None, base=None, timeout=TIEMPO_REENTRENAR):
    """Pide un reentrenamiento y devuelve el JSON final del entrenador (200) o lanza.

    `corte` (date o "AAAA-MM-DD") es opcional: sin él, el entrenador usa el corte por defecto
    del motivo (mensual -> día 1 del mes; deriva -> hoy - días de firmeza).
    """
    if motivo not in MOTIVOS:
        raise Rechazado(f"Motivo desconocido: {motivo}")
    parametros = {"motivo": motivo}
    if corte is not None:
        parametros["corte"] = corte.isoformat() if isinstance(corte, date) else str(corte)
    ref = f"reentrenar {motivo}" + (f" corte {parametros['corte']}" if "corte" in parametros else "")
    url = f"{base or entrenador_url()}/reentrenar?{urlencode(parametros)}"
    estado, cuerpo = _pedir(url, "POST", timeout, token=True)
    if estado != 200:
        _errores(estado, cuerpo, ref)
    datos = _leer(cuerpo)
    if isinstance(datos, dict) and datos.get("estado") in TERMINADO:
        return datos
    raise Transitorio(f"{ref}: respuesta 200 sin estado terminal válido: {_texto(cuerpo)}")


# ---------- Política ----------

def _fecha(valor):
    """Fecha (GT) de un campo de corrida: "AAAA-MM-DD", ISO con hora (con o sin zona) o None."""
    if valor is None or valor == "":
        return None
    if isinstance(valor, datetime):
        instante = valor
    elif isinstance(valor, date):
        return valor
    else:
        texto = str(valor).strip().replace("Z", "+00:00")
        try:
            instante = datetime.fromisoformat(texto)
        except ValueError:
            return None
    return (instante if instante.tzinfo is None else instante.astimezone(GT)).date()


def decidir(hoy, deriva, corridas):
    """Decide si hoy toca reentrenar. Devuelve {"motivo": ..., "corte": "AAAA-MM-DD"} o None.

    - mensual: desde el día DIA_MENSUAL, si aún no hay una corrida «mensual» terminada (ok o no_apto)
      con corte el día 1 del mes de `hoy`. Una corrida pendiente o con error no cuenta: se reintenta
      al día siguiente.
    - deriva: si el monitor da alarma y ninguna corrida terminada (de cualquier motivo) empezó en los
      últimos ENFRIAMIENTO_DERIVA_DIAS días (hace menos de 14 días; la de hace exactamente 14 ya no
      bloquea). El corte es corte_deriva(hoy) y `deriva` debe ser el monitor de los 7 días anteriores
      a ese corte (obtener_deriva(hasta=corte_deriva(hoy))).
    El mensual tiene prioridad sobre la deriva. `deriva` puede ser None (monitor no disponible).
    """
    if isinstance(hoy, datetime):
        hoy = (hoy if hoy.tzinfo is None else hoy.astimezone(GT)).date()
    hechas = [c for c in corridas or () if isinstance(c, dict) and c.get("estado") in CORRIDA_HECHA]
    if hoy.day >= DIA_MENSUAL:
        corte = hoy.replace(day=1)
        if not any(c.get("motivo") == "mensual" and _fecha(c.get("corte")) == corte for c in hechas):
            return {"motivo": "mensual", "corte": corte.isoformat()}
    if isinstance(deriva, dict) and deriva.get("alarma") is True:
        desde = hoy - timedelta(days=ENFRIAMIENTO_DERIVA_DIAS)
        recientes = [c for c in hechas if (_fecha(c.get("inicio")) or date.min) > desde]
        if not recientes:
            return {"motivo": "deriva", "corte": corte_deriva(hoy).isoformat()}
    return None
