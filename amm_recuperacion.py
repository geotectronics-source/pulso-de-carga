"""Recuperación automática de los libros diarios del AMM: almacenamiento, cola persistente, ciclo,
conciliación con el DEM SNI observado y API. Se apoya en ``amm_fuentes`` (descarga y validación).

Almacenamiento (SQLite de ``service.DB`` y archivos en ``<directorio de la base>/amm/``)
  amm_archivo       una fila por versión: UNIQUE(tipo, fecha, sha256). ``sha256`` es la huella de la
                    versión: la del libro XLSX del programa y la del libro dentro del ZIP del
                    posdespacho (recomprimir el ZIP no crea una versión nueva); ``sha256_archivo`` es la
                    del archivo tal como se descargó. Una huella ya guardada no se duplica ni cambia su
                    ``primera_recepcion``; ``consultado`` registra la última descarga que la confirmó.
                    El archivo crudo se escribe de forma atómica (temporal en el mismo directorio +
                    os.replace) ANTES de insertar la fila: una fila siempre apunta a un archivo completo.
  amm_nombre        nombres publicados ya descargados y su huella (dos nombres con el mismo contenido,
                    p. ej. V1 y V1_PUBLICADO, son una sola versión y ninguno se vuelve a descargar).
  amm_cola          una fila por (tipo, fecha) con estado, intentos, próximo intento, último resultado,
                    URL del último intento y ``falta`` (versión listada más reciente que la vigente
                    guardada y que no se pudo recuperar).
  amm_intento       bitácora de solo inserción de cada consulta: URL, hora, resultado, HTTP y mensaje.
  amm_conciliacion  posdespacho frente al DEM SNI observado archivado, por hora y versión.

Política de la cola
  * Programa de la fecha D: «pendiente» hasta guardar la primera versión válida (original o Vn);
    luego «vigilando» (pd.php cada VIGILAR_PROGRAMA para captar nuevas V y redespachos R, y una
    última consulta al terminar la jornada D en GT) y después «completo». Solo se cierra con una
    consulta correcta posterior al fin de D: si la mayor versión original/V listada no se pudo
    descargar o validar, la fecha sigue «vigilando» con espera creciente y la vista Operación avisa
    que muestra una versión anterior. Un redespacho R que falla no bloquea el cierre tras
    INTENTOS_R intentos (R nunca es vigente).
  * Posdespacho de D: «pendiente» hasta una lectura válida; luego «vigilando» con una consulta diaria
    hasta D+DIAS_POSDESPACHO y después «completo». Justificación: el AMM republica posdespachos días
    después (PD20261128.zip se modificó el 03/12); una huella nueva es otra versión y se re-concilia.
    Antes de las HORA_POSDESPACHO de D+1 un 404 no cuenta como intento: se reprograma a esa hora.
  * Espera tras un intento sin éxito: min(BASE_ESPERA·2^intentos, tope), con tope TOPE_CERCANO para
    los programas de hoy y mañana y los posdespachos de los dos últimos días, y TOPE_LEJANO para lo
    demás. El programa de hoy o de mañana aún sin publicar se sondea cada SONDEO_CERCANO (sin espera
    creciente: se sabe que llegará ese mismo día). «sin_publicacion», «error_acceso»,
    «archivo_invalido» y «error_interno» (fallo de Pulso, no del AMM) se registran distinto en
    ``ultimo_resultado``. Un archivo inválido o de otra fecha no se guarda ni marca la fecha como
    completa: sigue pendiente hasta una descarga válida. Un intento correcto reinicia los intentos.
  * Los programas ya guardados no se vuelven a descargar (se reconocen por su nombre en pd.php; el AMM
    publica cada revisión con un nombre nuevo). El posdespacho se descarga en cada consulta porque se
    republica con el mismo nombre.
  * Cada elemento se reclama en la base (proximo = ahora + RECLAMO) antes de consultar el AMM, de
    modo que dos procesos sobre la misma base (servicio y Airflow en F4) no lo procesan a la vez.

Disparadores: ``encolar_faltantes`` + ``ciclo`` al arrancar (hilo aparte), ``ciclo`` cada PERIODO s
desde service.lifespan (y desde Airflow a las HH:05 en F4), ``solicitar`` para una fecha histórica y
``plan_operacion`` cuando la vista Operación pide el programa de una fecha. Todo es idempotente.
``ciclo`` tiene un presupuesto de tiempo, se corta tras CORTE_ERRORES errores de acceso seguidos y
devuelve ``nuevas_versiones`` (contrato para F4: una versión nueva del programa de hoy o de mañana
debe encadenar la reemisión con su hora de recepción, ``primera_recepcion``).

La ruta interactiva (``plan_operacion``, dentro de una petición HTTP) no espera a la red: si hay una
versión guardada y el trabajador está activo devuelve lo guardado; si no, hace un solo intento con
timeout corto y plazo total, y si otro hilo está consultando la misma fecha responde con lo guardado.

La conciliación solo escribe en amm_conciliacion: no crea avisos de WhatsApp ni modifica emisiones,
observaciones ni reportes archivados (live_issue, live_run, days, notices, operation_day).
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import sqlite3
import tempfile
import threading
import time
from contextlib import nullcontext
from datetime import date, datetime, time as dtime, timedelta
from pathlib import Path
from threading import Lock

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request
from fastapi import Path as ParametroRuta
from fastapi.responses import FileResponse

import amm_fuentes as af
from horizon import GT

log = logging.getLogger("pulso.amm")
router = APIRouter()

BASE_ESPERA = 300            # s; primera espera tras un intento sin éxito
TOPE_CERCANO = 3600          # s; tope de espera para lo que la operación necesita pronto
TOPE_LEJANO = 6 * 3600       # s; tope para el resto
SONDEO_CERCANO = 300         # s entre consultas del programa de hoy o mañana aún sin publicar
VIGILAR_PROGRAMA = 300       # s entre consultas de pd.php mientras se vigilan revisiones
VIGILAR_POSDESPACHO = 86400  # s entre consultas de un posdespacho ya recibido
HORA_POSDESPACHO = 10        # h GT de D+1 antes de la cual un 404 del posdespacho de D no cuenta
DIAS_POSDESPACHO = 10        # días tras la jornada durante los que se vigilan republicaciones
DIAS_ATRAS = 35              # ventana de faltantes (rezagos de 4 semanas de los modelos + margen)
PERIODO = 300                # s entre ciclos del trabajador del servicio
RECLAMO = 900                # s que un elemento queda reservado mientras se procesa
PRESUPUESTO_CICLO = 240      # s; el ciclo no empieza elementos nuevos pasado este tiempo
CORTE_ERRORES = 3            # errores de acceso seguidos que interrumpen el ciclo (AMM caído)
PLAZO_INTERACTIVO = 20       # s; la ruta interactiva no empieza descargas nuevas pasado este plazo
INTENTOS_R = 3               # intentos tras los que un redespacho R fallido no impide cerrar la fecha
LIMITE_ESTADO = 200          # filas de la cola que devuelve /api/amm/estado
TIPOS = ("programa", "posdespacho")
GRAVEDAD = ("archivo_invalido", "error_acceso", "error_interno", "sin_publicacion")

_guardia, _bloqueos, _ciclo = Lock(), {}, Lock()


def setup_recuperacion(db):
    db.executescript("""
    CREATE TABLE IF NOT EXISTS amm_archivo(id INTEGER PRIMARY KEY,
        tipo TEXT NOT NULL CHECK(tipo IN ('programa','posdespacho')), fecha TEXT NOT NULL, nombre TEXT,
        clase TEXT, version INTEGER, url TEXT, sha256 TEXT NOT NULL, sha256_archivo TEXT, bytes INTEGER,
        last_modified TEXT, etag TEXT, consultado TEXT, primera_recepcion TEXT NOT NULL, ruta TEXT,
        lectura TEXT, UNIQUE(tipo,fecha,sha256));
    CREATE TABLE IF NOT EXISTS amm_nombre(tipo TEXT, fecha TEXT, nombre TEXT, sha256 TEXT, visto TEXT,
        PRIMARY KEY(tipo,fecha,nombre));
    CREATE TABLE IF NOT EXISTS amm_cola(tipo TEXT, fecha TEXT, estado TEXT NOT NULL DEFAULT 'pendiente',
        intentos INTEGER NOT NULL DEFAULT 0, proximo REAL NOT NULL DEFAULT 0, ultimo_resultado TEXT,
        mensaje TEXT, actualizado TEXT, origen TEXT, url TEXT, falta TEXT, PRIMARY KEY(tipo,fecha));
    CREATE TABLE IF NOT EXISTS amm_intento(id INTEGER PRIMARY KEY, tipo TEXT, fecha TEXT, url TEXT,
        consultado TEXT, resultado TEXT, http_status INTEGER, mensaje TEXT, origen TEXT);
    CREATE INDEX IF NOT EXISTS amm_intento_fecha ON amm_intento(fecha, tipo);
    CREATE TABLE IF NOT EXISTS amm_conciliacion(fecha TEXT, hora INTEGER, observado_dem_sni REAL,
        posdespacho REAL, diferencia REAL, fuente TEXT, sha256_posdespacho TEXT, registrado TEXT,
        PRIMARY KEY(fecha,hora,sha256_posdespacho));
    """)
    columnas = {r[1] for r in db.execute("PRAGMA table_info(amm_cola)")}
    for col in ("url", "falta"):  # bases creadas antes de estas columnas
        if col not in columnas:
            db.execute(f"ALTER TABLE amm_cola ADD COLUMN {col} TEXT")


# --------------------------------------------------------------------------- utilidades
def _svc():
    import service  # perezoso: service importa este módulo y las pruebas parchean service.DB
    return service


def _ahora(ahora=None) -> datetime:
    return (ahora or datetime.now(GT)).astimezone(GT)


def _iso(dt: datetime) -> str:
    return dt.astimezone(GT).isoformat(timespec="seconds")


def _dia(fecha) -> date:
    if isinstance(fecha, datetime):
        return fecha.date()
    return fecha if isinstance(fecha, date) else date.fromisoformat(str(fecha))


def _fin(d: date) -> datetime:
    """Fin de la jornada D en Guatemala (00:00 GT de D+1)."""
    return datetime.combine(d + timedelta(days=1), dtime(), GT)


def _bloqueo(key) -> Lock:
    with _guardia:
        return _bloqueos.setdefault(key, Lock())


def _leer(db, sql, args=()):
    """Consulta tolerante a una base sin las tablas de recuperación (devuelve [])."""
    try:
        return db.execute(sql, args).fetchall()
    except sqlite3.OperationalError:
        return []


def _con(db, fn):
    if db is not None:
        return fn(db)
    with _svc().connect() as nueva:
        return fn(nueva)


def recuperacion_activa() -> bool:
    return os.getenv("AMM_RECUPERACION", "true").strip().lower() != "false"


# --------------------------------------------------------------------------- almacenamiento
def _escribir(path: Path, raw: bytes):
    """Escritura atómica: temporal en el mismo directorio, fsync y os.replace."""
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists() and path.stat().st_size == len(raw):
        return  # el nombre incluye la huella del contenido
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".tmp_", suffix=".part")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(raw)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def limpiar_temporales(edad: float = 3600) -> int:
    """Borra temporales .tmp_*.part de escrituras interrumpidas (proceso terminado a la fuerza)."""
    raiz, n = _svc().DB.parent / "amm", 0
    if raiz.is_dir():
        for p in raiz.rglob(".tmp_*.part"):
            try:
                if time.time() - p.stat().st_mtime > edad:
                    p.unlink()
                    n += 1
            except OSError:
                pass
    return n


def guardar(tipo: str, fecha, d: dict) -> tuple[dict, bool]:
    """Guarda una versión descargada (dict de amm_fuentes.descargar_*). Devuelve (fila, nueva)."""
    svc, fecha = _svc(), str(_dia(fecha))
    huella = d.get("huella_version") or d["sha256"]
    alias = "INSERT OR IGNORE INTO amm_nombre VALUES(?,?,?,?,?)"
    with svc.connect() as db:
        fila = db.execute("SELECT * FROM amm_archivo WHERE tipo=? AND fecha=? AND sha256=?",
                          (tipo, fecha, huella)).fetchone()
        if fila:
            db.execute("UPDATE amm_archivo SET consultado=? WHERE id=? AND (consultado IS NULL OR consultado<?)",
                       (d["consultado"], fila["id"], d["consultado"]))
            db.execute(alias, (tipo, fecha, d["nombre"], huella, d["consultado"]))
            return dict(fila), False
    nombre = re.sub(r"[^\w.\-]", "_", d["nombre"])
    rel = Path("amm") / tipo / fecha / f"{d['sha256'][:12]}_{nombre}"
    _escribir(svc.DB.parent / rel, d["raw"])
    extra = {k: d.get(k) for k in ("version_base", "hora", "publicado", "url_final")} if tipo == "programa" \
        else {"url_final": d.get("url_final")}
    lectura = json.dumps({**d["lectura"], **extra}, allow_nan=False, ensure_ascii=False)
    with svc.connect() as db:
        db.execute("BEGIN IMMEDIATE")
        version = d.get("version") if tipo == "programa" else 1 + db.execute(
            "SELECT count(*) FROM amm_archivo WHERE tipo=? AND fecha=?", (tipo, fecha)).fetchone()[0]
        cur = db.execute("""INSERT OR IGNORE INTO amm_archivo(tipo,fecha,nombre,clase,version,url,sha256,
            sha256_archivo,bytes,last_modified,etag,consultado,primera_recepcion,ruta,lectura)
            VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                         (tipo, fecha, d["nombre"], d.get("clase") or tipo, version, d["url"], huella, d["sha256"],
                          d["bytes"], d.get("last_modified"), d.get("etag"), d["consultado"], d["consultado"],
                          rel.as_posix(), lectura))
        nueva = cur.rowcount == 1
        db.execute(alias, (tipo, fecha, d["nombre"], huella, d["consultado"]))
        fila = dict(db.execute("SELECT * FROM amm_archivo WHERE tipo=? AND fecha=? AND sha256=?",
                               (tipo, fecha, huella)).fetchone())
    if not nueva and fila["ruta"] != rel.as_posix():
        try:
            (svc.DB.parent / rel).unlink()  # otra ejecución guardó la misma versión entre tanto
        except OSError:
            pass
    return fila, nueva


# --------------------------------------------------------------------------- lecturas
def _programa_fila(db, fecha):
    filas = _leer(db, """SELECT id,version,json_extract(lectura,'$.publicado') AS publicado FROM amm_archivo
                         WHERE tipo='programa' AND fecha=? AND clase IN ('original','V')""", (str(fecha),))
    if not filas:
        return None
    mejor = max(filas, key=lambda r: (r["version"] or 0, bool(r["publicado"]), r["id"]))
    return db.execute("SELECT * FROM amm_archivo WHERE id=?", (mejor["id"],)).fetchone()


def programa_vigente(fecha, db=None) -> dict | None:
    """Versión vigente recuperada (original o mayor Vn; nunca R) con el parse completo de parse_plan
    (file, groups, hours[, avisos]) para la vista Operación, más url, nombre, clase, version, sha256,
    primera_recepcion, consultado, titulo, programa (24 MW DEM/Local) y, si el AMM lista una versión
    más reciente que no se pudo recuperar, ``aviso_recuperacion``."""
    def leer(db):
        fila = _programa_fila(db, _dia(fecha))
        if fila is None:
            return None
        lec = json.loads(fila["lectura"])
        plan = {k: lec[k] for k in ("file", "groups", "hours", "avisos") if k in lec}
        out = {**plan, "url": fila["url"], "nombre": fila["nombre"], "clase": fila["clase"],
               "version": fila["version"], "sha256": fila["sha256"], "primera_recepcion": fila["primera_recepcion"],
               "consultado": fila["consultado"], "titulo": lec.get("titulo"), "programa": lec.get("programa")}
        falta = _leer(db, "SELECT falta FROM amm_cola WHERE tipo='programa' AND fecha=?", (str(_dia(fecha)),))
        if falta and falta[0][0]:
            out["aviso_recuperacion"] = (f"el AMM lista {falta[0][0]}; se muestra {fila['nombre']}, "
                                         "la versión más reciente recuperada.")
        return out
    return _con(db, leer)


def programa_amm(fecha, db=None) -> list | None:
    """DEM/Local de la versión vigente recuperada del AMM (sin mirar el histórico local)."""
    def leer(db):
        fila = _programa_fila(db, _dia(fecha))
        return json.loads(fila["lectura"]).get("programa") if fila else None
    return _con(db, leer)


def real_amm(fecha, db=None) -> list | None:
    """Demanda SNI del posdespacho más reciente recuperado (sin mirar el histórico local)."""
    def leer(db):
        filas = _leer(db, """SELECT json_extract(lectura,'$.horas') FROM amm_archivo WHERE tipo='posdespacho'
                             AND fecha=? ORDER BY id DESC LIMIT 1""", (str(_dia(fecha)),))
        return json.loads(filas[0][0]) if filas and filas[0][0] else None
    return _con(db, leer)


def real_horario(fecha, db=None) -> list:
    """DEM SNI horario de la fecha: histórico local (history_actual.json) y, si no lo tiene, el
    posdespacho vigente más reciente. [None]*24 si no hay ninguno."""
    hist = _svc().archive().get(str(_dia(fecha)))
    return list(hist) if hist else (real_amm(fecha, db) or [None] * 24)


def programa_horario(fecha, db=None) -> list | None:
    """Programa DEM/Local: histórico local (models/program_history.json) o la versión vigente recuperada."""
    hist = _svc().program_archive().get(str(_dia(fecha)))
    return list(hist) if hist else programa_amm(fecha, db)


# --------------------------------------------------------------------------- cola
def _encolar(db, tipo, fecha, origen, urgente_ts=None) -> bool:
    """Inserta el elemento si no existe. Con ``urgente_ts`` adelanta su consulta, salvo que el último
    intento sea de hace menos de BASE_ESPERA (solicitudes repetidas no golpean al AMM)."""
    ahora = _ahora()
    cur = db.execute("""INSERT OR IGNORE INTO amm_cola(tipo,fecha,estado,intentos,proximo,origen,actualizado)
                        VALUES(?,?,'pendiente',0,0,?,?)""", (tipo, str(fecha), origen, _iso(ahora)))
    if urgente_ts is not None and cur.rowcount == 0:
        reciente = _iso(datetime.fromtimestamp(urgente_ts, GT) - timedelta(seconds=BASE_ESPERA))
        db.execute("""UPDATE amm_cola SET proximo=MIN(proximo,?), origen=? WHERE tipo=? AND fecha=?
                      AND estado!='completo' AND (actualizado IS NULL OR actualizado<=?)""",
                   (urgente_ts, origen, tipo, str(fecha), reciente))
    return cur.rowcount == 1


def _guardados(db):
    return {(r[0], r[1]) for r in _leer(db, """SELECT DISTINCT tipo,fecha FROM amm_archivo
                                              WHERE tipo='posdespacho' OR clase IN ('original','V')""")}


def _local(tipo, fecha, guardados):
    svc, key = _svc(), str(fecha)
    hist = svc.program_archive() if tipo == "programa" else svc.archive()
    if key in hist:
        return "histórico"
    return "archivo AMM" if (tipo, key) in guardados else None


def encolar_faltantes(hoy=None, origen: str = "ciclo") -> list[dict]:
    """Encola los programas de hoy y mañana y, de (hoy − DIAS_ATRAS) a ayer, los programas y
    posdespachos que no están en el histórico local ni en amm_archivo. Devuelve lo encolado."""
    hoy = _dia(hoy) if hoy else _ahora().date()
    nuevos = []
    with _svc().connect() as db:
        guardados = _guardados(db)
        candidatos = [("programa", hoy), ("programa", hoy + timedelta(days=1))]
        for i in range(1, DIAS_ATRAS + 1):
            d = hoy - timedelta(days=i)
            candidatos += [(t, d) for t in TIPOS if not _local(t, d, guardados)]
        for tipo, d in candidatos:
            if _encolar(db, tipo, d, origen):
                nuevos.append(dict(tipo=tipo, fecha=str(d)))
    return nuevos


def solicitar(fecha, origen: str = "usuario", ahora=None) -> dict:
    """Encola los insumos que faltan localmente para una fecha (hasta mañana) y adelanta su consulta.
    Un programa recuperado cuya cola registra un fallo (p. ej. la mayor V no se pudo leer) también se
    vuelve a buscar. Cada insumo indica ``buscar`` (se consultará el AMM) y su estado en la cola."""
    ahora, d = _ahora(ahora), _dia(fecha)
    hoy = ahora.date()
    if d > hoy + timedelta(days=1):
        raise ValueError("Solo se pueden solicitar fechas hasta mañana.")
    tipos = ["programa"] + (["posdespacho"] if d < hoy else [])
    insumos = []
    with _svc().connect() as db:
        guardados = _guardados(db)
        for tipo in tipos:
            fuente = _local(tipo, d, guardados)
            cola = db.execute("SELECT * FROM amm_cola WHERE tipo=? AND fecha=?", (tipo, str(d))).fetchone()
            fallido = bool(cola) and cola["estado"] != "completo" and cola["ultimo_resultado"] not in (None, "ok")
            if fuente == "histórico" or (fuente and not fallido):
                insumos.append(dict(tipo=tipo, estado="disponible", fuente=fuente, buscar=False))
                continue
            _encolar(db, tipo, d, origen, urgente_ts=ahora.timestamp())
            cola = db.execute("SELECT * FROM amm_cola WHERE tipo=? AND fecha=?", (tipo, str(d))).fetchone()
            insumos.append(dict(tipo=tipo, estado=cola["estado"], fuente=fuente, buscar=True,
                                ultimo_resultado=cola["ultimo_resultado"], mensaje=cola["mensaje"],
                                proximo=_epoch_iso(cola["proximo"])))
    return dict(fecha=str(d), solicitado=_iso(ahora), insumos=insumos)


def _epoch_iso(ts):
    return _iso(datetime.fromtimestamp(ts, GT)) if ts else None


def espera(tipo: str, fecha, intentos: int, hoy, resultado: str | None = None) -> float:
    """Segundos hasta el siguiente intento tras uno sin éxito.

    Programa de hoy o mañana aún sin publicar: SONDEO_CERCANO fijo. Resto: min(BASE_ESPERA·2^intentos,
    tope), con TOPE_CERCANO para programas de hoy/mañana y posdespachos de los dos últimos días."""
    d, hoy = _dia(fecha), _dia(hoy)
    if tipo == "programa" and d >= hoy and resultado == "sin_publicacion":
        return SONDEO_CERCANO
    cercano = d >= hoy if tipo == "programa" else d >= hoy - timedelta(days=2)
    return min(BASE_ESPERA * 2 ** min(intentos, 20), TOPE_CERCANO if cercano else TOPE_LEJANO)


# --------------------------------------------------------------------------- procesamiento
def _nombres(d: date) -> set:
    with _svc().connect() as db:
        return {r[0] for r in _leer(db, """SELECT nombre FROM amm_archivo WHERE tipo='programa' AND fecha=?
                                          UNION SELECT nombre FROM amm_nombre WHERE tipo='programa' AND fecha=?""",
                                    (str(d), str(d)))}


def _clave_version(x) -> tuple:
    return (x["version"] or 0, bool(x["publicado"]))


def _procesar_programa(d: date, plazo: float | None = None) -> dict:
    """Descarga los libros listados aún no guardados. ``falta`` describe la mayor versión original/V
    listada que no quedó guardada (o None); ``solo_r`` indica que todos los fallos son redespachos."""
    lista = af.programas_publicados(d)
    objetivo, conocidos = af.vigente(lista), _nombres(d)
    nuevas, fallos, omitidos = [], [], 0
    for item in lista:
        if item["nombre"] in conocidos:
            continue
        if plazo is not None and time.monotonic() > plazo:
            omitidos += 1  # ruta interactiva: el resto se descarga en la siguiente consulta
            continue
        try:
            fila, nueva = guardar("programa", d, af.descargar_programa(item, d))
        except af.FuenteAMM as exc:
            fallos.append((item, exc))
            continue
        if nueva:
            nuevas.append(fila)
    with _svc().connect() as db:
        vig = _programa_fila(db, d)
        vig_clave = (vig["version"] or 0, bool(json.loads(vig["lectura"]).get("publicado"))) if vig else None
    falta = None
    if objetivo and objetivo["nombre"] not in _nombres(d) and (vig is None or vig_clave < _clave_version(objetivo)):
        motivo = next((f"{e.estado}: {e}" for it, e in fallos if it["nombre"] == objetivo["nombre"]), "descarga pendiente")
        falta = f"{objetivo['nombre']} ({motivo})"[:300]
    base = dict(nuevas=nuevas, url=af.url_pd(d), falta=falta, solo_r=bool(fallos) and all(
        it["clase"] == "R" for it, _ in fallos))
    if fallos:
        peor = min((e for _, e in fallos), key=lambda e: GRAVEDAD.index(e.estado) if e.estado in GRAVEDAD else 0)
        return dict(base, resultado=peor.estado, url=peor.url or base["url"], status=peor.status,
                    mensaje="; ".join(f"{it['nombre']}: {e}" for it, e in fallos)[:500])
    if omitidos:
        return dict(base, resultado="pendiente_descarga",
                    mensaje=f"{len(lista)} libro(s) listados; {omitidos} quedan para la siguiente consulta")
    if vig is None:
        return dict(base, resultado="sin_publicacion",
                    mensaje="el AMM solo lista redespachos; falta el programa original o una versión V")
    return dict(base, resultado="ok", mensaje=f"{len(lista)} libro(s) listados; {len(nuevas)} nuevo(s)")


def _procesar_posdespacho(d: date) -> dict:
    desc = af.descargar_posdespacho(d)
    fila, nueva = guardar("posdespacho", d, desc)
    conciliar(d, fila)
    return dict(resultado="ok", nuevas=[fila] if nueva else [], url=desc["url"],
                mensaje=f"{desc['nombre']} versión {fila['version']}" + (" (nueva)" if nueva else " (sin cambios)"))


def _valido(tipo, d) -> bool:
    with _svc().connect() as db:
        if tipo == "programa":
            return _programa_fila(db, d) is not None
        return bool(_leer(db, "SELECT 1 FROM amm_archivo WHERE tipo='posdespacho' AND fecha=?", (str(d),)))


def _siguiente(tipo: str, d: date, ahora: datetime, intentos: int, res: dict) -> tuple[str, int, float]:
    """(estado, intentos, proximo) tras procesar un elemento."""
    ts, resultado = ahora.timestamp(), res["resultado"]
    ok, seguir = resultado == "ok", resultado == "pendiente_descarga"
    valido = _valido(tipo, d)
    nuevos = 0 if ok else intentos if seguir else intentos + 1
    proximo = ts  # pendiente_descarga: seguir en la siguiente consulta
    if not ok and not seguir:
        proximo = ts + espera(tipo, d, intentos, ahora.date(), resultado)
    if not valido:
        if tipo == "posdespacho" and resultado == "sin_publicacion":
            publica = datetime.combine(d + timedelta(days=1), dtime(HORA_POSDESPACHO), GT)
            if ahora < publica:  # aún no es hora de publicación: no cuenta como intento
                return "pendiente", intentos, publica.timestamp()
        return "pendiente", nuevos, proximo
    fin = _fin(d) + (timedelta(days=DIAS_POSDESPACHO) if tipo == "posdespacho" else timedelta())
    if ok:
        cerrar = ahora >= fin
        proximo = min(ts + (VIGILAR_PROGRAMA if tipo == "programa" else VIGILAR_POSDESPACHO), fin.timestamp())
    elif tipo == "posdespacho":
        cerrar = ahora >= fin + timedelta(days=1)  # ya hay una versión válida; republicación sin confirmar
    else:  # programa: solo un redespacho R que sigue fallando deja cerrar una jornada ya terminada
        cerrar = (ahora >= fin + timedelta(days=1) and res.get("solo_r", False) and not res.get("falta")
                  and nuevos >= INTENTOS_R)
    return ("completo" if cerrar else "vigilando"), nuevos, proximo


def procesar(tipo: str, fecha, ahora=None, solo_vencido: bool = True, interactivo: bool = False,
             origen: str = "ciclo") -> dict | None:
    """Consulta el AMM para un elemento de la cola y actualiza su estado. Devuelve el resultado, o
    None si no correspondía (completo, proximo en el futuro, reclamado por otro proceso o, en modo
    interactivo, otro hilo ya está consultando la misma fecha)."""
    ahora, d = _ahora(ahora), _dia(fecha)
    svc, ts = _svc(), ahora.timestamp()
    candado = _bloqueo((tipo, str(d)))
    if not candado.acquire(blocking=not interactivo):
        return None
    try:
        with svc.connect() as db:
            _encolar(db, tipo, d, origen)
            fila = dict(db.execute("SELECT * FROM amm_cola WHERE tipo=? AND fecha=?", (tipo, str(d))).fetchone())
            if solo_vencido:
                if fila["estado"] == "completo" or fila["proximo"] > ts:
                    return None
                # Reclamo atómico en la base: otro proceso con la misma base no toma el mismo elemento.
                if db.execute("""UPDATE amm_cola SET proximo=? WHERE tipo=? AND fecha=? AND proximo<=?
                                 AND estado!='completo'""", (ts + RECLAMO, tipo, str(d), ts)).rowcount != 1:
                    return None
        consultado = _iso(_ahora())
        try:
            with af.modo_interactivo() if interactivo else nullcontext():
                plazo = time.monotonic() + PLAZO_INTERACTIVO if interactivo else None
                res = _procesar_programa(d, plazo) if tipo == "programa" else _procesar_posdespacho(d)
        except af.FuenteAMM as exc:
            res = dict(resultado=exc.estado, mensaje=str(exc)[:500], nuevas=[], url=exc.url, status=exc.status)
        except Exception as exc:  # noqa: BLE001 - un fallo interno no debe detener la cola
            log.exception("Recuperación AMM %s %s", tipo, d)
            res = dict(resultado="error_interno", mensaje=f"fallo interno: {type(exc).__name__}: {exc}"[:500], nuevas=[])
        estado, intentos, proximo = _siguiente(tipo, d, ahora, fila["intentos"], res)
        with svc.connect() as db:
            db.execute("""UPDATE amm_cola SET estado=?,intentos=?,proximo=?,ultimo_resultado=?,mensaje=?,
                          actualizado=?,url=COALESCE(?,url),falta=CASE WHEN ? THEN ? ELSE falta END
                          WHERE tipo=? AND fecha=?""",
                       (estado, intentos, proximo, res["resultado"], res["mensaje"], _iso(ahora), res.get("url"),
                        "falta" in res, res.get("falta"), tipo, str(d)))
            db.execute("""INSERT INTO amm_intento(tipo,fecha,url,consultado,resultado,http_status,mensaje,origen)
                          VALUES(?,?,?,?,?,?,?,?)""", (tipo, str(d), res.get("url"), consultado, res["resultado"],
                                                      res.get("status"), res["mensaje"], origen))
        return dict(tipo=tipo, fecha=str(d), estado=estado, resultado=res["resultado"], mensaje=res["mensaje"],
                    intentos=intentos, proximo=_epoch_iso(proximo), url=res.get("url"), falta=res.get("falta"),
                    nuevas=[dict(nombre=f["nombre"], clase=f["clase"], version=f["version"], sha256=f["sha256"],
                                 primera_recepcion=f["primera_recepcion"]) for f in res["nuevas"]],
                    revision=bool(res["nuevas"]) and _conteo(tipo, d) > len(res["nuevas"]))
    finally:
        candado.release()


def _conteo(tipo, d) -> int:
    with _svc().connect() as db:
        return db.execute("SELECT count(*) FROM amm_archivo WHERE tipo=? AND fecha=?", (tipo, str(d))).fetchone()[0]


def ciclo(ahora=None, limite: int = 20, encolar: bool = True, presupuesto: float = PRESUPUESTO_CICLO) -> dict:
    """Procesa los elementos vencidos de la cola (proximo <= ahora). Reutilizable desde Airflow (F4).

    Cada elemento usa su propio instante (``ahora`` + tiempo transcurrido), de modo que la espera
    creciente cuenta desde el intento real. No empieza elementos nuevos tras ``presupuesto`` s, tras
    CORTE_ERRORES errores de acceso seguidos (``interrumpido``) ni con ``amm_fuentes.PARADA`` activa.
    Devuelve dict(inicio, procesados, descargados, nuevas_versiones, pendientes, vigilando, errores,
    resultados, reconciliadas[, interrumpido]). Si otro ciclo está en curso devuelve dict(omitido=True).
    ``nuevas_versiones`` (con ``primera_recepcion``) es el contrato para encadenar la reemisión en F4."""
    if not _ciclo.acquire(blocking=False):
        return dict(omitido=True)
    try:
        base, t0 = _ahora(ahora), time.monotonic()
        if encolar:
            encolar_faltantes(base.date())
        with _svc().connect() as db:
            filas = db.execute("""SELECT tipo,fecha FROM amm_cola WHERE estado!='completo' AND proximo<=?
                                  ORDER BY proximo, tipo='programa' DESC, fecha DESC LIMIT ?""",
                               (base.timestamp(), limite)).fetchall()
        out = dict(inicio=_iso(base), procesados=0, descargados=0, nuevas_versiones=[], errores=[], resultados=[])
        seguidos = 0
        for tipo, fecha in filas:
            if af.PARADA.is_set():
                out["interrumpido"] = "servicio detenido"
                break
            if time.monotonic() - t0 > presupuesto:
                out["interrumpido"] = "presupuesto de tiempo agotado"
                break
            r = procesar(tipo, fecha, base + timedelta(seconds=time.monotonic() - t0))
            if r is None:
                continue
            out["procesados"] += 1
            out["descargados"] += len(r["nuevas"])
            if r["revision"]:
                out["nuevas_versiones"] += [dict(tipo=tipo, fecha=fecha, **n) for n in r["nuevas"]]
            if r["resultado"] in ("error_acceso", "archivo_invalido", "error_interno"):
                out["errores"].append(dict(tipo=tipo, fecha=fecha, resultado=r["resultado"], mensaje=r["mensaje"]))
            out["resultados"].append(r)
            seguidos = seguidos + 1 if r["resultado"] == "error_acceso" else 0
            if seguidos >= CORTE_ERRORES:
                out["interrumpido"] = f"{seguidos} errores de acceso seguidos: el AMM no responde"
                break
        out["reconciliadas"] = reconciliar_pendientes(base.date())
        with _svc().connect() as db:
            cuenta = dict(db.execute("SELECT estado,count(*) FROM amm_cola GROUP BY estado").fetchall())
        out.update(pendientes=cuenta.get("pendiente", 0), vigilando=cuenta.get("vigilando", 0))
        return out
    finally:
        _ciclo.release()


def plan_operacion(day, ahora=None) -> dict:
    """Plan del día para la vista Operación desde la recuperación, sin bloquear la petición.

    Con una versión guardada y el trabajador activo devuelve lo guardado (el ciclo vigila revisiones
    cada VIGILAR_PROGRAMA). Si no hay versión guardada, o la recuperación de fondo está desactivada,
    y el elemento está vencido, hace una consulta interactiva (un intento, timeout corto, plazo total,
    sin esperar a otro hilo). Lanza ValueError si aún no hay versión válida."""
    ahora, d = _ahora(ahora), _dia(day)
    if d > ahora.date() + timedelta(days=1):
        raise ValueError("El AMM aún no lista un programa diario para esta fecha.")
    with _svc().connect() as db:
        _encolar(db, "programa", d, "usuario")
    plan = programa_vigente(d)
    if plan is None or not recuperacion_activa():
        procesar("programa", d, ahora, interactivo=True, origen="usuario")
        plan = programa_vigente(d)
    if plan is None:
        with _svc().connect() as db:
            fila = db.execute("SELECT * FROM amm_cola WHERE tipo='programa' AND fecha=?", (str(d),)).fetchone()
        if not fila or fila["ultimo_resultado"] in (None, "sin_publicacion"):
            raise ValueError("El AMM aún no lista un programa diario para esta fecha.")
        if fila["ultimo_resultado"] == "pendiente_descarga":
            raise ValueError("El AMM ya lista el programa; su descarga continúa.")
        raise ValueError(f"{fila['ultimo_resultado']}: {fila['mensaje']}")
    return plan


# --------------------------------------------------------------------------- conciliación
def observado(fecha, db) -> tuple[list, list]:
    """DEM SNI observado archivado por hora y su fuente: operation_day (gráfica del AMM), luego
    live_run y luego jornadas reales ingresadas por API (no las simuladas)."""
    obs, fuente = [None] * 24, [None] * 24

    def poner(h, v, src):
        if 0 <= h < 24 and obs[h] is None and isinstance(v, (int, float)) and v == v:
            obs[h], fuente[h] = float(v), src
    for (payload,) in _leer(db, "SELECT payload FROM operation_day WHERE day=?", (str(fecha),)):
        for h, r in enumerate(json.loads(payload).get("scada") or []):
            poner(h, (r or {}).get("real"), "operation_day")
    for (payload,) in _leer(db, "SELECT payload FROM live_run WHERE day=?", (str(fecha),)):
        for r in json.loads(payload).get("readings") or []:
            poner(r.get("hour", -1), r.get("actual"), "live_run")
    for (state,) in _leer(db, "SELECT state FROM days WHERE day=?", (str(fecha),)):
        s = json.loads(state)
        if not s.get("simulated"):
            for r in s.get("readings") or []:
                poner(r.get("hour", -1), r.get("actual"), "days")
    return obs, fuente


def conciliar(fecha, fila: dict | None = None) -> int:
    """Registra, por hora, posdespacho − DEM SNI observado para una versión del posdespacho (la más
    reciente si no se indica). Idempotente: una fila por (fecha, hora, versión); solo completa una
    observación que antes faltaba. No toca emisiones, observaciones, reportes ni avisos."""
    d = str(_dia(fecha))
    with _svc().connect() as db:
        if fila is None:
            fila = db.execute("""SELECT * FROM amm_archivo WHERE tipo='posdespacho' AND fecha=?
                                 ORDER BY id DESC LIMIT 1""", (d,)).fetchone()
            if fila is None:
                return 0
        horas = json.loads(fila["lectura"])["horas"]
        obs, fuente = observado(d, db)
        ahora = _iso(_ahora())
        filas = [(d, h, obs[h], horas[h], None if obs[h] is None else round(horas[h] - obs[h], 4), fuente[h],
                  fila["sha256"], ahora) for h in range(24)]
        db.executemany("""INSERT INTO amm_conciliacion(fecha,hora,observado_dem_sni,posdespacho,diferencia,fuente,
            sha256_posdespacho,registrado) VALUES(?,?,?,?,?,?,?,?)
            ON CONFLICT(fecha,hora,sha256_posdespacho) DO UPDATE SET observado_dem_sni=excluded.observado_dem_sni,
            diferencia=excluded.diferencia, fuente=excluded.fuente, registrado=excluded.registrado
            WHERE amm_conciliacion.observado_dem_sni IS NULL AND excluded.observado_dem_sni IS NOT NULL""", filas)
    return len(filas)


def reconciliar_pendientes(hoy=None) -> int:
    """Completa la conciliación de las horas que no tenían DEM SNI observado cuando llegó el
    posdespacho y que ahora sí lo tienen archivado (solo base local; últimos DIAS_ATRAS días).
    Devuelve el número de horas completadas."""
    desde = str((_dia(hoy) if hoy else _ahora().date()) - timedelta(days=DIAS_ATRAS))
    with _svc().connect() as db:
        huecos = _leer(db, """SELECT fecha,hora,sha256_posdespacho FROM amm_conciliacion
                             WHERE observado_dem_sni IS NULL AND fecha>=?""", (desde,))
        if not huecos:
            return 0
        n, ahora, obs_por_fecha = 0, _iso(_ahora()), {}
        for fecha, hora, sha in huecos:
            if fecha not in obs_por_fecha:
                obs_por_fecha[fecha] = observado(fecha, db)
            obs, fuente = obs_por_fecha[fecha]
            if obs[hora] is None:
                continue
            n += db.execute("""UPDATE amm_conciliacion SET observado_dem_sni=?, diferencia=round(posdespacho-?,4),
                               fuente=?, registrado=? WHERE fecha=? AND hora=? AND sha256_posdespacho=?
                               AND observado_dem_sni IS NULL""",
                            (obs[hora], obs[hora], fuente[hora], ahora, fecha, hora, sha)).rowcount
    return n


# --------------------------------------------------------------------------- disparadores
def iniciar():
    """Prepara un arranque del servicio (rehabilita la red tras un apagado previo en el mismo proceso)."""
    af.PARADA.clear()


def detener():
    """Parada cooperativa: corta esperas entre reintentos, descargas en curso y el ciclo entre elementos."""
    af.PARADA.set()


def arranque():
    """Al arrancar (o tras una interrupción): limpia temporales, encola faltantes y procesa lo vencido."""
    try:
        limpiar_temporales()
        encolar_faltantes(origen="arranque")
        ciclo(encolar=False)
    except Exception:  # noqa: BLE001
        log.exception("Recuperación AMM al arrancar")


async def trabajador(periodo: float = PERIODO):
    """Ejecuta ``ciclo`` cada ``periodo`` s en un hilo daemon propio (no en el ejecutor por defecto,
    al que el apagado del bucle esperaría): cancelar la tarea no retiene el cierre del proceso."""
    loop = asyncio.get_running_loop()
    while not af.PARADA.is_set():
        await asyncio.sleep(periodo)
        listo = loop.create_future()

        def correr():
            try:
                ciclo()
            except Exception:  # noqa: BLE001
                log.exception("Ciclo de recuperación AMM")
            finally:
                try:
                    loop.call_soon_threadsafe(lambda: listo.done() or listo.set_result(None))
                except RuntimeError:
                    pass  # el bucle ya se cerró al apagar
        threading.Thread(target=correr, name="amm-ciclo", daemon=True).start()
        await listo


def _procesar_fecha(fecha, tipos=TIPOS):
    for tipo in tipos:
        try:
            procesar(tipo, fecha, origen="usuario")
        except Exception:  # noqa: BLE001
            log.exception("Solicitud AMM %s %s", tipo, fecha)


# --------------------------------------------------------------------------- API
def _publica(fila) -> dict:
    out = {k: fila[k] for k in fila.keys() if k != "lectura"}
    lec = json.loads(fila["lectura"] or "{}")
    out["lectura"] = {k: v for k, v in lec.items() if k not in ("groups", "hours")}
    if "groups" in lec:
        out["lectura"]["listas_de_merito"] = len(lec["groups"])
    return out


def _cola(fila) -> dict:
    return {**dict(fila), "proximo": _epoch_iso(fila["proximo"])}


@router.get("/api/amm/estado", summary="Cola de recuperación del AMM y últimos resultados")
def estado():
    with _svc().connect() as db:
        resumen = dict(db.execute("SELECT estado,count(*) FROM amm_cola GROUP BY estado").fetchall())
        cola = [_cola(r) for r in db.execute(
            "SELECT * FROM amm_cola ORDER BY estado='completo', fecha DESC, tipo LIMIT ?", (LIMITE_ESTADO,))]
        ultimos = [_publica(r) for r in db.execute("SELECT * FROM amm_archivo ORDER BY id DESC LIMIT 10")]
    return dict(consultado=_iso(_ahora()), activo=recuperacion_activa(), resumen=resumen, cola=cola,
                cola_truncada=sum(resumen.values()) > len(cola), ultimos_archivos=ultimos)


@router.get("/api/amm/archivos/{fecha}", summary="Versiones recuperadas de una fecha con su evidencia")
def archivos(fecha: date):
    with _svc().connect() as db:
        filas = db.execute("SELECT * FROM amm_archivo WHERE fecha=? ORDER BY tipo, id", (str(fecha),)).fetchall()
        vig = _programa_fila(db, fecha)
        cola = [_cola(r) for r in db.execute("SELECT * FROM amm_cola WHERE fecha=? ORDER BY tipo", (str(fecha),))]
        intentos = [dict(r) for r in db.execute("""SELECT tipo,url,consultado,resultado,http_status,mensaje,origen
            FROM amm_intento WHERE fecha=? ORDER BY id DESC LIMIT 50""", (str(fecha),))]
    pd = [f for f in filas if f["tipo"] == "posdespacho"]
    vigentes = {vig["id"] if vig else None, pd[-1]["id"] if pd else None}
    return dict(fecha=str(fecha), cola=cola,
                programa_vigente=vig["nombre"] if vig else None,
                posdespacho_vigente=pd[-1]["sha256"] if pd else None,
                archivos=[{**_publica(f), "vigente": f["id"] in vigentes} for f in filas],
                intentos=intentos)


@router.get("/api/amm/archivo/{id}", summary="Descargar el archivo crudo de una versión guardada")
def archivo(id: int = ParametroRuta(ge=1, le=2**63 - 1)):
    # Un id mayor que un INTEGER de SQLite hacía fallar la consulta con 500 (OverflowError); ahora es 422.
    svc = _svc()
    with svc.connect() as db:
        fila = db.execute("SELECT nombre,ruta FROM amm_archivo WHERE id=?", (id,)).fetchone()
    path = svc.DB.parent / fila["ruta"] if fila else None
    if not path or not path.is_file():
        raise HTTPException(404, "Archivo no encontrado")
    return FileResponse(path, filename=fila["nombre"])


@router.get("/api/amm/conciliacion/{fecha}", summary="Posdespacho frente al DEM SNI observado, por versión")
def conciliacion(fecha: date):
    with _svc().connect() as db:
        versiones = db.execute("""SELECT sha256,version,nombre,primera_recepcion FROM amm_archivo
                                  WHERE tipo='posdespacho' AND fecha=? ORDER BY id""", (str(fecha),)).fetchall()
        out = []
        for v in versiones:
            horas = [dict(r) for r in db.execute("""SELECT hora,observado_dem_sni,posdespacho,diferencia,fuente,registrado
                FROM amm_conciliacion WHERE fecha=? AND sha256_posdespacho=? ORDER BY hora""", (str(fecha), v["sha256"]))]
            dif = [abs(h["diferencia"]) for h in horas if h["diferencia"] is not None]
            out.append(dict(sha256_posdespacho=v["sha256"], version=v["version"], nombre=v["nombre"],
                            primera_recepcion=v["primera_recepcion"], horas=horas, horas_observadas=len(dif),
                            mae_mw=round(sum(dif) / len(dif), 3) if dif else None,
                            max_abs_mw=round(max(dif), 3) if dif else None))
    return dict(fecha=str(fecha), definicion="diferencia = posdespacho − DEM SNI observado (MW)", versiones=out)


def _autorizar(request: Request):
    """Como la marca de la UMD (operacion_api.autorizar_operador): un navegador solo desde el mismo
    sitio y con Host de PULSO_HOSTS; con PULSO_OPERADOR_TOKEN se exige X-Pulso-Token."""
    from operacion_api import autorizar_operador
    autorizar_operador(request)


@router.post("/api/amm/solicitar/{fecha}", summary="Solicitar la recuperación de una fecha histórica",
             dependencies=[Depends(_autorizar)])
def solicitar_fecha(fecha: date, background: BackgroundTasks):
    try:
        res = solicitar(fecha)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    tipos = tuple(i["tipo"] for i in res["insumos"] if i["buscar"])
    if recuperacion_activa() and tipos:
        background.add_task(_procesar_fecha, fecha, tipos)  # solo lo que falta y solo si está vencido
    return res
