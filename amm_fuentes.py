"""Fuentes oficiales del AMM: descubrimiento, descarga y lectura validada de los dos libros diarios.

Módulo SIN estado persistente (solo una caché en memoria del índice de resultados). La cola de
fechas pendientes, el almacenamiento y la conciliación se construyen encima de esta interfaz.

Recorrido efectivo de descarga (verificado en vivo el 04/12/2026, User-Agent «Pulso-Demanda/1.0»)
--------------------------------------------------------------------------------------------------
Programa de despacho diario
  1. GET https://www.amm.org.gt/pd.php?fecha=DDMMAAAA&mes=M&anio=AAAA  (mes SIN cero a la izquierda).
     Responde 200 text/html (~1 KB) con <a href> absolutos a los libros publicados para esa fecha:
       .../pdfs2/programas_despacho/01_PROGRAMAS_DE_DESPACHO_DIARIO/AAAA/01_PROGRAMAS_DE_DESPACHO_DIARIO/MM_MES/WEBddmmaaaa.xlsx
       .../AAAA/02_PROGRAMAS_NUEVAS_VERSIONES/MM_MES/WEBddmmaaaaV1.xlsx        (nueva versión Vn)
       .../AAAA/03_PROGRAMAS_DE_REDESPACHO/MM_MES/WEBddmmaaaaR1_0501.xlsx      (redespacho Rn de las hh:mm)
     Ejemplos: 29/11/2026 → original + V1; 04/12/2026 → original + R1_0501.
  2. Fecha aún sin programa (05/12/2026 consultada el 04/12): 200 text/html (~0.5 KB) SIN enlaces.
     Un libro inexistente pedido directamente (WEB05122026.xlsx) devuelve 404 text/html (1275 bytes).
  Nombres válidos: WEBddmmaaaa[Vn][Rn[_hhmm]][_PUBLICADO].xlsx. Versión vigente = original o MAYOR Vn
  (a igual Vn se prefiere _PUBLICADO); los redespachos Rn se identifican y guardan aparte y nunca
  son vigentes. El libro trae la hoja PROGRAMA con la fecha en D3 y el título en D2
  («PROGRAMA DE DESPACHO V1», «PROGRAMA DE REDESPACHO no.1»); además INTERCAMBIO, LDM, POE, etc.

Posdespacho diario
  1. Índice https://www.amm.org.gt/ultpub/ultimas_pub_resul.php (200 text/html). Cada publicación es
     un enlace relativo descarga.php?tp=<base64>&rl=<base64>. Para el posdespacho diario tp decodifica a
     «RES_POSDDIARIO» (con doble D; se acepta también «RES_POSDIARIO») y rl a la URL real con un salto de
     línea final, p. ej. .../pdfs2/post_despacho/POSDESPACHO_DIARIO/2026/11_NOVIEMBRE/PD20261128.zip.
     El índice solo muestra UNA publicación (la última modificada, no necesariamente la jornada más
     reciente: el 04/12 mostraba la del 28/11, republicada el 03/12), así que de él se toma la carpeta
     base y la URL por fecha se construye con el patrón documentado (también es el respaldo si el índice
     falla): <base>/AAAA/MM_MES/PDAAAAMMDD.zip.
  2. Carpetas de mes verificadas (una consulta HEAD por mes de 2026 y 12/2025): 01_ENERO, 02_FEBRERO,
     03_MARZO, 04_ABRIL, 05_MAYO, 06_JUNIO, 07_JULIO, 08_AGOSTO, 09_SEPTIEMBRE (09_SETIEMBRE → 404),
     10_OCTUBRE, 11_NOVIEMBRE, 12_DICIEMBRE.
  3. Respuestas: 200 application/zip si existe (Last-Modified y ETag presentes); 404 text/html
     (1275 bytes) si aún no existe (PD20261203.zip el 04/12). La jornada D suele aparecer el día D+1
     hacia las 12:00 GT (Last-Modified 18:00 GMT), pero hay republicaciones posteriores (PD20261128.zip
     modificado el 03/12, con un libro de 3,882,075 bytes distinto del ejemplo de 3,859,089 bytes):
     la versión de un posdespacho es su huella; se recomienda usar ``sha256_libro`` (contenido del libro)
     para decidir si es una versión nueva, porque recomprimir el ZIP cambia su huella sin cambiar datos.
  4. El ZIP contiene UN libro «dd <mes> aaaa.xlsx» (p. ej. «28 noviembre 2026.xlsx»). Hoja «Carga
     Horaria», columna «Demanda SNI»; las etiquetas son FIN de intervalo (1..24 y cuartos 10.15, 10.3,
     10.45); cada hora es el promedio ponderado por duración. Fecha del libro en texto
     «domingo 29 de noviembre del 2026».

Clasificación de fallos (atributo ``estado``)
  sin_publicacion  404/410 del archivo, o pd.php sin enlace válido para la fecha cuando la página es la
                   de «Despachos Diarios» (texto «No se encontraron despachos diarios cargados»).
  error_acceso     timeout, error de red, 5xx, 429, 403 u otro estado inesperado, o una página HTML con
                   200 cuando se esperaba ZIP/XLSX (página intermedia o de mantenimiento: el archivo no
                   llegó, no hay evidencia de que el AMM publicara algo defectuoso), salvo que el HTML
                   diga claramente que el archivo no existe (entonces sin_publicacion); también una
                   página de pd.php con 200 que no es la de Despachos Diarios (mantenimiento, bloqueo).
  archivo_invalido ZIP/XLSX corrupto, varios o ningún libro en el ZIP, fecha del libro o del nombre
                   distinta de la pedida, falta hoja o columna, horas incompletas o fuera de rango.
Los fallos de acceso se reintentan dentro de la misma consulta con espera creciente (``ESPERAS``);
sin_publicacion y archivo_invalido no se reintentan (la cola los revisará en el siguiente ciclo).
Dentro de ``modo_interactivo()`` (ruta de una petición HTTP de la vista) se hace un solo intento con
timeout corto. ``PARADA`` interrumpe las esperas y las descargas en curso al apagar el servicio.
"""
from __future__ import annotations

import base64
import binascii
import contextvars
import hashlib
import http.client
import io
import math
import re
import time
import unicodedata
import warnings
import threading
import zipfile
from contextlib import contextmanager
from datetime import date, datetime
from datetime import time as dtime
from html.parser import HTMLParser
from urllib.error import HTTPError, URLError
from urllib.parse import unquote, urljoin, urlsplit
from urllib.request import Request, urlopen

from horizon import GT

PUBLIC = "https://www.amm.org.gt/"
HOST = "www.amm.org.gt"
AGENTE = "Pulso-Demanda/1.0"
INDICE_RESULTADOS = PUBLIC + "ultpub/ultimas_pub_resul.php"
PD_BASE = PUBLIC + "pdfs2/post_despacho/POSDESPACHO_DIARIO/"
TP_POSDESPACHO = {"RES_POSDDIARIO", "RES_POSDIARIO"}
CARPETAS_MES = ["01_ENERO", "02_FEBRERO", "03_MARZO", "04_ABRIL", "05_MAYO", "06_JUNIO", "07_JULIO",
                "08_AGOSTO", "09_SEPTIEMBRE", "10_OCTUBRE", "11_NOVIEMBRE", "12_DICIEMBRE"]
MESES = {m: i + 1 for i, m in enumerate(
    "enero febrero marzo abril mayo junio julio agosto septiembre octubre noviembre diciembre".split())}
MESES["setiembre"] = 9
ESPERAS = (3, 9)            # segundos entre reintentos de un fallo de acceso (espera creciente)
TIMEOUT = 30                # s por operación de socket (ruta de fondo)
TIMEOUT_INTERACTIVO = 10    # s por operación de socket en modo interactivo (sin reintentos)
DURACION_MAX = 180          # s como máximo para recibir un cuerpo completo (servidor muy lento)
MAX_BYTES = 64 * 2 ** 20    # tamaño máximo aceptado de una respuesta
TTL_INDICE = 6 * 3600       # caché del índice de resultados
TTL_RESPALDO = 15 * 60      # si el índice falla, no volver a consultarlo en este lapso
RANGO_MW = (200.0, 6000.0)  # plausibilidad de la demanda del SNI en MW (control de unidades)
CLASES = ("original", "V", "R")

RE_PROG = re.compile(r"^WEB(\d{2})(\d{2})(\d{4})(?:V(\d+))?(?:R(\d+)(?:_(\d{3,4}))?)?(_PUBLICADO)?\.xlsx$", re.I)
RE_LIBRO_PD = re.compile(r"^(\d{1,2}) ([a-z]+) (\d{4})\.xlsx$", re.I)
RE_FECHA_TXT = re.compile(r"(\d{1,2})\s+de\s+([a-záéíóú]+)\s+del?\s+(\d{4})", re.I)
RE_PD_URL = re.compile(r"^(https://www\.amm\.org\.gt/.+/)\d{4}/\d{2}_[A-Z]+/PD\d{8}\.zip$")
RE_NO_EXISTE = re.compile(r"\b404\b|not found|no existe|no se encontr", re.I)
RE_PD_VACIO = re.compile(r"NO SE ENCONTRARON DESPACHOS|<TITLE>[^<]*DESPACHOS DIARIOS")

_cache_indice: dict = {}
PARADA = threading.Event()  # se activa al apagar: corta esperas entre reintentos y descargas lentas
_interactivo = contextvars.ContextVar("amm_interactivo", default=False)


@contextmanager
def modo_interactivo():
    """Un solo intento con TIMEOUT_INTERACTIVO (sin ESPERAS) en el hilo actual."""
    token = _interactivo.set(True)
    try:
        yield
    finally:
        _interactivo.reset(token)


# --------------------------------------------------------------------------- excepciones
class FuenteAMM(Exception):
    """Fallo al obtener un insumo del AMM. ``estado`` clasifica el fallo para la cola."""
    estado = "fuente"

    def __init__(self, mensaje: str, url: str | None = None, status: int | None = None):
        super().__init__(mensaje)
        self.url, self.status = url, status


class SinPublicacion(FuenteAMM):
    estado = "sin_publicacion"


class ErrorAcceso(FuenteAMM):
    estado = "error_acceso"


class ArchivoInvalido(FuenteAMM):
    estado = "archivo_invalido"


# --------------------------------------------------------------------------- red
def _leer_cuerpo(r, url: str, timeout: float) -> bytes:
    """Lee por bloques con un plazo total y un tamaño máximo (el timeout de urlopen es por operación)."""
    limite, partes, total = time.monotonic() + max(DURACION_MAX, 4 * timeout), [], 0
    while chunk := r.read(1 << 16):
        partes.append(chunk)
        total += len(chunk)
        if total > MAX_BYTES:
            raise ErrorAcceso(f"respuesta mayor que {MAX_BYTES // 2 ** 20} MB", url=url)
        if time.monotonic() > limite:
            raise ErrorAcceso("descarga demasiado lenta: se superó el plazo total", url=url)
        if PARADA.is_set():
            raise ErrorAcceso("descarga interrumpida al detener el servicio", url=url)
    return b"".join(partes)


def http_get(url: str, timeout: float = TIMEOUT) -> dict:
    """GET con User-Agent propio. Única función que toca la red.

    Devuelve dict(status, body, headers, url_final) también para respuestas HTTP de error (404, 503…);
    las claves de ``headers`` van en minúsculas. Lanza ErrorAcceso ante timeout o error de red."""
    req = Request(url, headers={"User-Agent": AGENTE})
    try:
        with urlopen(req, timeout=timeout) as r:
            return dict(status=r.status, body=_leer_cuerpo(r, url, timeout),
                        headers={k.lower(): v for k, v in r.headers.items()}, url_final=r.geturl())
    except HTTPError as e:
        try:
            body = e.read()
        except (OSError, http.client.HTTPException):
            body = b""
        return dict(status=e.code, body=body, headers={k.lower(): v for k, v in (e.headers or {}).items()},
                    url_final=url)
    except (URLError, TimeoutError, OSError, http.client.HTTPException) as e:
        raise ErrorAcceso(f"sin respuesta del AMM: {type(e).__name__}: {e}"[:240], url=url) from e


def _cab(r: dict, nombre: str):
    """Cabecera sin distinguir mayúsculas (las pruebas pueden inyectar cualquier forma)."""
    return next((v for k, v in (r.get("headers") or {}).items() if k.lower() == nombre), None)


def _get(url: str) -> dict:
    """http_get con reintentos espaciados ante fallos de acceso (red, 5xx, 429). Devuelve status < 500.
    En modo interactivo: un solo intento con timeout corto. PARADA corta las esperas."""
    interactivo = _interactivo.get()
    esperas, timeout = ((), TIMEOUT_INTERACTIVO) if interactivo else (ESPERAS, TIMEOUT)
    error = None
    for i in range(len(esperas) + 1):
        try:
            r = http_get(url, timeout=timeout)
            if r["status"] < 500 and r["status"] != 429:
                return r
            error = ErrorAcceso(f"el AMM respondió HTTP {r['status']}", url=url, status=r["status"])
        except ErrorAcceso as exc:
            error = exc
        if i < len(esperas) and PARADA.wait(esperas[i]):
            break
    raise error


def _es_html(r: dict) -> bool:
    tipo = (_cab(r, "content-type") or "").lower()
    cuerpo = r["body"][:512].lstrip().lower()
    return "html" in tipo or cuerpo.startswith((b"<!doctype", b"<html", b"<head"))


def _binario(url: str) -> dict:
    """Descarga un ZIP/XLSX y clasifica la respuesta. Devuelve la respuesta 200 con cuerpo binario."""
    r = _get(url)
    st = r["status"]
    if st in (404, 410):
        raise SinPublicacion(f"el AMM aún no publica {_nombre(url)} (HTTP {st})", url=url, status=st)
    if st != 200:
        raise ErrorAcceso(f"el AMM respondió HTTP {st} para {_nombre(url)}", url=url, status=st)
    if _es_html(r) and not r["body"].startswith(b"PK"):
        texto = r["body"][:4000].decode("utf-8", "replace")
        if RE_NO_EXISTE.search(texto):
            raise SinPublicacion(f"el AMM indica que {_nombre(url)} no existe", url=url, status=st)
        raise ErrorAcceso(f"se esperaba un archivo y el AMM devolvió una página HTML ({_nombre(url)})",
                          url=url, status=st)
    if not r["body"]:
        raise ErrorAcceso(f"respuesta vacía para {_nombre(url)}", url=url, status=st)
    return r


def _nombre(url: str) -> str:
    return unquote(urlsplit(url).path.rsplit("/", 1)[-1])


def _ahora() -> str:
    return datetime.now(GT).isoformat(timespec="seconds")


def _sha(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


class _Enlaces(HTMLParser):
    def __init__(self, base: str):
        super().__init__()
        self.base, self.urls = base, []

    def handle_starttag(self, tag, attrs):
        href = dict(attrs).get("href")
        if tag == "a" and href:
            self.urls.append(urljoin(self.base, href.strip()))


def _enlaces(html: bytes, base: str) -> list[str]:
    p = _Enlaces(base)
    p.feed(html.decode("utf-8", "replace"))
    return p.urls


def _oficial(url: str) -> bool:
    partes = urlsplit(url)
    return partes.scheme == "https" and partes.hostname == HOST


# --------------------------------------------------------------------------- utilidades de lectura
def _norm(valor) -> str:
    """Mayúsculas sin acentos ni espacios extremos."""
    return "".join(c for c in unicodedata.normalize("NFD", str(valor).upper().strip())
                   if not unicodedata.combining(c))


def _numero(x) -> float:
    if isinstance(x, bool) or x is None:
        raise ValueError(f"valor no numérico: {x!r}")
    v = float(x)
    if not math.isfinite(v):
        raise ValueError("valor no finito")
    return v


def _minuto_carga(etiqueta) -> int:
    """Etiqueta de fin de intervalo de Carga Horaria: 1, 10.15, 10.3, '10:45', time -> minutos."""
    if isinstance(etiqueta, (dtime, datetime)):
        m = etiqueta.hour * 60 + etiqueta.minute
        return m or 1440
    if isinstance(etiqueta, str):
        s = etiqueta.strip()
        if ":" in s:
            h, m = map(int, s.split(":")[:2])
            return h * 60 + m
        etiqueta = float(s)
    if isinstance(etiqueta, bool):
        raise ValueError("etiqueta booleana")
    x = float(etiqueta)
    h = int(x)
    mm = int(round((x - h) * 100))
    if not (0 <= mm < 60) or not (0 <= h <= 24):
        raise ValueError(f"etiqueta horaria inválida: {etiqueta!r}")
    return h * 60 + mm


def _ponderar(intervalos) -> list[float]:
    """[(inicio, fin, valor)] en minutos -> 24 promedios ponderados por duración (NaN si incompleta)."""
    suma, cubierto = [0.0] * 24, [0] * 24
    for lo, hi, v in intervalos:
        for h in range(lo // 60, (hi - 1) // 60 + 1):
            d = min(hi, (h + 1) * 60) - max(lo, h * 60)
            suma[h] += v * d / 60
            cubierto[h] += d
    return [s if c == 60 else math.nan for s, c in zip(suma, cubierto)]


def _validar_horas(horas, que: str) -> list[float]:
    if len(horas) != 24 or not all(isinstance(v, (int, float)) and math.isfinite(v) for v in horas):
        faltan = [h for h, v in enumerate(horas) if not (isinstance(v, (int, float)) and math.isfinite(v))]
        raise ArchivoInvalido(f"{que}: horas incompletas ({len(horas)} valores; sin dato en {faltan[:6]})")
    lo, hi = RANGO_MW
    fuera = [h for h, v in enumerate(horas) if not lo <= v <= hi]
    if fuera:
        raise ArchivoInvalido(f"{que}: valores fuera de {lo:.0f}-{hi:.0f} MW en las horas {fuera[:6]} (¿unidades?)")
    return [float(v) for v in horas]


def _abrir_libro(raw: bytes):
    from openpyxl import load_workbook
    if not raw.startswith(b"PK"):
        raise ArchivoInvalido("no es un libro XLSX (firma ZIP ausente)")
    try:
        with warnings.catch_warnings():  # avisos de openpyxl sobre áreas de impresión: irrelevantes
            warnings.simplefilter("ignore", UserWarning)
            return load_workbook(io.BytesIO(raw), read_only=True, data_only=True)
    except Exception as exc:  # noqa: BLE001 - openpyxl lanza tipos variados ante un libro dañado
        raise ArchivoInvalido(f"libro XLSX dañado: {type(exc).__name__}: {exc}"[:240]) from exc


# --------------------------------------------------------------------------- programa diario
def _info_nombre_programa(nombre: str, day: date | None = None) -> dict | None:
    m = RE_PROG.match(nombre)
    if not m:
        return None
    dd, mm, aaaa, v, r, hora, pub = m.groups()
    try:
        fecha = date(int(aaaa), int(mm), int(dd))
    except ValueError:
        return None
    if day is not None and fecha != day:
        return None
    clase = "R" if r else "V" if v else "original"
    return dict(nombre=nombre, fecha=fecha.isoformat(), clase=clase, version=int(r or v or 0),
                version_base=int(v or 0), hora=hora.zfill(4) if hora else None, publicado=bool(pub))


def url_pd(day: date) -> str:
    """Página de publicaciones del programa diario para una fecha (mes sin cero a la izquierda)."""
    return f"{PUBLIC}pd.php?fecha={day:%d%m%Y}&mes={day.month}&anio={day.year}"


def programas_publicados(day: date) -> list[dict]:
    """Libros de programa publicados en pd.php para ``day``.

    Devuelve [dict(nombre, url, clase, version, version_base, hora, publicado, fecha)] ordenado por clase,
    versión y hora. Sin enlaces válidos para la fecha → SinPublicacion; página inaccesible → ErrorAcceso."""
    pagina = url_pd(day)
    r = _get(pagina)
    if r["status"] != 200:
        raise ErrorAcceso(f"pd.php respondió HTTP {r['status']}", url=pagina, status=r["status"])
    vistos, lista = set(), []
    for url in _enlaces(r["body"], PUBLIC):
        info = _info_nombre_programa(_nombre(url), day)
        if info and _oficial(url) and url not in vistos:
            vistos.add(url)
            lista.append({**info, "url": url})
    if not lista:
        # Solo la página propia de Despachos Diarios sin enlaces es «aún sin publicación»; cualquier otra
        # página con 200 (mantenimiento, error, bloqueo) es un fallo de acceso.
        if RE_PD_VACIO.search(_norm(r["body"][:20000].decode("utf-8", "replace"))):
            raise SinPublicacion(f"el AMM aún no lista un programa para {day:%d/%m/%Y}", url=pagina, status=200)
        raise ErrorAcceso("pd.php devolvió una página inesperada sin enlaces a programas", url=pagina, status=200)
    lista.sort(key=lambda x: (CLASES.index(x["clase"]), x["version"], x["hora"] or "", x["publicado"]))
    return lista


def vigente(lista) -> dict | None:
    """Versión vigente: original o mayor Vn (a igual Vn, la _PUBLICADO). Los redespachos R nunca."""
    cands = [x for x in lista or () if x.get("clase") in ("original", "V")]
    return max(cands, key=lambda x: (x["version"], bool(x.get("publicado")))) if cands else None


def _cabecera_programa(raw: bytes, day: date) -> dict:
    """Valida libro, hoja PROGRAMA y fecha del libro; devuelve fecha_libro y titulo."""
    book = _abrir_libro(raw)
    try:
        hojas = list(book.sheetnames)
        if "PROGRAMA" not in hojas:
            raise ArchivoInvalido(f"falta la hoja PROGRAMA (hojas: {hojas[:8]})")
        fecha, titulo = None, None
        for fila in book["PROGRAMA"].iter_rows(max_row=8, values_only=True):
            for c in fila or ():
                if isinstance(c, datetime) and fecha is None:
                    fecha = c.date()
                if isinstance(c, str) and "PROGRAMA DE" in _norm(c) and titulo is None:
                    titulo = c.strip()
    except ArchivoInvalido:
        raise
    except Exception as exc:  # noqa: BLE001
        raise ArchivoInvalido(f"no se pudo leer la hoja PROGRAMA: {type(exc).__name__}: {exc}"[:240]) from exc
    finally:
        book.close()
    if fecha is None:
        raise ArchivoInvalido("el programa no indica su fecha en la cabecera")
    if fecha != day:
        raise ArchivoInvalido(f"el programa corresponde al {fecha:%d/%m/%Y}, no al {day:%d/%m/%Y}")
    return dict(fecha_libro=fecha.isoformat(), titulo=titulo, hojas=hojas)


def leer_programa(raw: bytes, day: date, nombre: str) -> dict:
    """Lee y valida un libro de programa con ``operacion.parse_plan``.

    Devuelve el dict de parse_plan (file, groups, hours) más programa=[24 DEM/Local en MW], fecha_libro,
    titulo y hojas. Cualquier fallo de estructura, fecha o unidades → ArchivoInvalido."""
    info = _info_nombre_programa(nombre)
    if RE_PROG.match(nombre) and (info is None or info["fecha"] != day.isoformat()):
        raise ArchivoInvalido(f"el nombre {nombre} no corresponde al {day:%d/%m/%Y}")
    cab = _cabecera_programa(raw, day)
    from operacion import parse_plan
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", UserWarning)
            plan = parse_plan(raw, day, nombre)
    except Exception as exc:  # noqa: BLE001 - ValueError, KeyError, IndexError… = estructura inesperada
        raise ArchivoInvalido(f"programa con estructura inesperada: {type(exc).__name__}: {exc}"[:240]) from exc
    try:
        programa = [float(h["local"]) for h in plan["hours"]]
    except (KeyError, TypeError, ValueError) as exc:
        raise ArchivoInvalido("el programa no trae DEM/Local por hora") from exc
    return {**plan, **cab, "programa": _validar_horas(programa, "programa DEM/Local")}


def descargar_programa(item: dict, day: date) -> dict:
    """Descarga y lee un libro de ``programas_publicados``.

    Devuelve dict(nombre, url, clase, version, version_base, hora, publicado, raw, sha256, bytes,
    consultado, last_modified, etag, lectura). Para original/V la lectura debe ser válida (si no,
    ArchivoInvalido). Para un redespacho R se exige libro, hoja PROGRAMA y fecha correctos, pero si
    parse_plan no lo acepta se devuelve lectura=dict(error=…, programa=None) para guardarlo aparte."""
    url, nombre = item["url"], item.get("nombre") or _nombre(item["url"])
    if not _oficial(url):
        raise ErrorAcceso(f"URL fuera del portal oficial: {url}", url=url)
    consultado = _ahora()
    r = _binario(url)
    raw = r["body"]
    try:
        lectura = leer_programa(raw, day, nombre)
    except ArchivoInvalido as exc:
        if item.get("clase") != "R":
            exc.url = url
            raise
        lectura = {**_cabecera_programa(raw, day), "programa": None, "error": str(exc)}
    return dict(nombre=nombre, url=url, clase=item.get("clase"), version=item.get("version"),
                version_base=item.get("version_base"), hora=item.get("hora"), publicado=item.get("publicado"),
                raw=raw, sha256=_sha(raw), bytes=len(raw), consultado=consultado,
                last_modified=_cab(r, "last-modified"), etag=_cab(r, "etag"), url_final=r.get("url_final"),
                lectura=lectura)


# --------------------------------------------------------------------------- posdespacho diario
def _b64(texto: str) -> str:
    s = unquote(texto).strip()
    return base64.b64decode(s + "=" * (-len(s) % 4)).decode("utf-8").strip()


def _parametros(url: str) -> dict:
    """Query string sin convertir '+' en espacio (el base64 estándar puede contener '+')."""
    out = {}
    for par in urlsplit(url).query.split("&"):
        k, _, v = par.partition("=")
        out[k] = v
    return out


def indice_posdespacho(html: bytes) -> str | None:
    """URL real del posdespacho diario anunciado en ultimas_pub_resul.php (o None si no aparece)."""
    for enlace in _enlaces(html, PUBLIC + "ultpub/"):
        if "descarga.php" not in enlace:
            continue
        q = _parametros(enlace)
        try:
            tp, rl = _b64(q.get("tp", "")), _b64(q.get("rl", ""))
        except (binascii.Error, UnicodeDecodeError, ValueError):
            continue
        if tp.upper() in TP_POSDESPACHO and _oficial(rl) and RE_PD_URL.match(rl):
            return rl
    return None


def _base_posdespacho() -> str:
    """Carpeta base del posdespacho diario según el índice oficial; respaldo: patrón documentado."""
    ahora = time.monotonic()
    if _cache_indice and ahora < _cache_indice["vence"]:
        return _cache_indice["base"]
    base, ultimo, ttl = PD_BASE, None, TTL_RESPALDO
    try:
        r = _get(INDICE_RESULTADOS)
        if r["status"] == 200:
            ultimo = indice_posdespacho(r["body"])
            if ultimo:
                base, ttl = RE_PD_URL.match(ultimo)[1], TTL_INDICE
    except ErrorAcceso:
        pass
    _cache_indice.update(base=base, ultimo=ultimo, vence=ahora + ttl, consultado=_ahora())
    return base


def ultimo_posdespacho() -> str | None:
    """Última publicación del posdespacho diario que muestra el índice (de la caché si está vigente)."""
    _base_posdespacho()
    return _cache_indice.get("ultimo")


def posdespacho_url(day: date, indice: bool = True) -> str:
    """URL del ZIP del posdespacho de ``day``: <base>/AAAA/MM_MES/PDAAAAMMDD.zip.

    Con ``indice`` la base se resuelve desde ultimas_pub_resul.php (caché 6 h); si falla, patrón fijo."""
    base = _base_posdespacho() if indice else PD_BASE
    return f"{base}{day.year}/{CARPETAS_MES[day.month - 1]}/PD{day:%Y%m%d}.zip"


def _carga_horaria(raw: bytes) -> dict:
    """Carga Horaria → Demanda SNI (lógica validada en entrenamiento/verificar_datos_amm.py)."""
    r = {}
    book = _abrir_libro(raw)
    try:
        hoja = next((s for s in book.sheetnames if _norm(s) == "CARGA HORARIA"), None)
        if hoja is None:
            raise ArchivoInvalido(f"falta la hoja Carga Horaria (hojas: {list(book.sheetnames)[:8]})")
        filas = iter(book[hoja].values)
        col, cab = None, 0
        for fila in filas:
            cab += 1
            for c in fila or ():
                if isinstance(c, str):
                    m = RE_FECHA_TXT.search(c)
                    if m and _norm(m[2]).lower() in MESES and "fecha_libro" not in r:
                        r["fecha_libro"] = date(int(m[3]), MESES[_norm(m[2]).lower()], int(m[1])).isoformat()
                        r["fecha_texto"] = c.strip()
                elif isinstance(c, datetime) and "fecha_libro" not in r:
                    r["fecha_libro"] = c.date().isoformat()
            for j, c in enumerate(fila or ()):
                if isinstance(c, str) and _norm(c) == "DEMANDA SNI":
                    col = j
            if col is not None:
                break
            if cab > 30:
                raise ArchivoInvalido("no se encontró la columna Demanda SNI")
        if col is None:
            raise ArchivoInvalido("no se encontró la columna Demanda SNI")
        r["columna_demanda_sni"] = col
        intervalos, prev = [], 0
        for fila in filas:
            if not fila or fila[0] is None:
                if intervalos:
                    break
                continue  # fila de totales sin etiqueta
            try:
                hi = _minuto_carga(fila[0])
            except (ValueError, TypeError):
                if intervalos:
                    break
                continue
            if hi <= prev:
                raise ArchivoInvalido(f"Carga Horaria: etiqueta fuera de orden {fila[0]!r}")
            try:
                valor = _numero(fila[col] if col < len(fila) else None)
            except (ValueError, TypeError) as exc:
                raise ArchivoInvalido(f"Carga Horaria: Demanda SNI no numérica en {fila[0]!r}") from exc
            intervalos.append((prev, hi, valor))
            prev = hi
            if hi == 1440:
                break
        if prev != 1440:
            raise ArchivoInvalido(f"Carga Horaria no cubre el día (termina en el minuto {prev})")
        r["n_intervalos"] = len(intervalos)
        r["sub_horarios"] = sum(1 for lo, hi, _ in intervalos if hi - lo < 60)
        r["horas"] = _ponderar(intervalos)
    except ArchivoInvalido:
        raise
    except Exception as exc:  # noqa: BLE001
        raise ArchivoInvalido(f"no se pudo leer Carga Horaria: {type(exc).__name__}: {exc}"[:240]) from exc
    finally:
        book.close()
    return r


def _libro_de_zip(raw: bytes) -> tuple[str | None, bytes]:
    """Devuelve (miembro, bytes del libro). Acepta el XLSX directo (miembro None) o un ZIP con un .xlsx."""
    if not raw.startswith(b"PK"):
        raise ArchivoInvalido("no es un ZIP ni un XLSX (firma ausente)")
    try:
        with zipfile.ZipFile(io.BytesIO(raw)) as z:
            nombres = z.namelist()
            if "[Content_Types].xml" in nombres:
                return None, raw  # ya es el libro
            libros = [n for n in nombres if n.lower().endswith(".xlsx") and not n.rsplit("/", 1)[-1].startswith("~$")]
            if len(libros) != 1:
                raise ArchivoInvalido(f"el ZIP debe traer un único libro .xlsx y trae {len(libros)}: {nombres[:6]}")
            return libros[0], z.read(libros[0])
    except ArchivoInvalido:
        raise
    except (zipfile.BadZipFile, zipfile.LargeZipFile, OSError, EOFError, ValueError) as exc:
        raise ArchivoInvalido(f"ZIP dañado: {type(exc).__name__}: {exc}"[:240]) from exc


def leer_posdespacho(raw: bytes, day: date) -> dict:
    """Lee un posdespacho (ZIP con un único libro, o el libro directo) y lo valida contra ``day``.

    Devuelve dict(miembro, sha256_libro, bytes_libro, horas=[24 MW], fecha_libro, fecha_texto,
    n_intervalos, sub_horarios, columna_demanda_sni). Fecha distinta, sin fecha, hoja o columna
    ausente u horas incompletas → ArchivoInvalido."""
    miembro, libro = _libro_de_zip(raw)
    if miembro:
        m = RE_LIBRO_PD.match(miembro.rsplit("/", 1)[-1])
        mes = MESES.get(_norm(m[2]).lower()) if m else None
        if m and mes and (int(m[3]), mes, int(m[1])) != (day.year, day.month, day.day):
            raise ArchivoInvalido(f"el ZIP trae «{miembro}», que no corresponde al {day:%d/%m/%Y}")
    r = _carga_horaria(libro)
    if "fecha_libro" not in r:
        raise ArchivoInvalido("el posdespacho no indica su fecha")
    if r["fecha_libro"] != day.isoformat():
        raise ArchivoInvalido(f"el posdespacho corresponde al {r['fecha_libro']}, no al {day.isoformat()}")
    r["horas"] = _validar_horas(r["horas"], "posdespacho Demanda SNI")
    return dict(miembro=miembro, sha256_libro=_sha(libro), bytes_libro=len(libro), **r)


def descargar_posdespacho(day: date, indice: bool = True) -> dict:
    """Descarga y lee el posdespacho de ``day``.

    Devuelve dict(nombre, url, raw, sha256 (del ZIP tal como se descargó), bytes, consultado,
    last_modified, etag, huella_version (= sha256 del libro), lectura). 404 → SinPublicacion."""
    url = posdespacho_url(day, indice)
    consultado = _ahora()
    r = _binario(url)
    raw = r["body"]
    try:
        lectura = leer_posdespacho(raw, day)
    except ArchivoInvalido as exc:
        exc.url = url
        raise
    return dict(nombre=_nombre(url), url=url, raw=raw, sha256=_sha(raw), bytes=len(raw), consultado=consultado,
                last_modified=_cab(r, "last-modified"), etag=_cab(r, "etag"), url_final=r.get("url_final"),
                huella_version=lectura["sha256_libro"], lectura=lectura)
