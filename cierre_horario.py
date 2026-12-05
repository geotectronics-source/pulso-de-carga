"""Cierre horario (F4): etapas idempotentes que Airflow (o el planificador interno) ejecuta a las
HH:05 GT para la hora recién cerrada, reporte fijo, alerta observada, aviso anticipado, entrega por
WhatsApp y webhook de estados de Meta.

Contrato HTTP (fijo, compartido con airflow/)
  hora = inicio del intervalo cerrado en GT, «AAAA-MM-DDTHH». A las 08:05 se procesa «…T07»; a las
  00:05 del 05/12 se procesa «2026-12-04T23» (el intervalo 23–24 pertenece al día anterior).
  Rótulo para las personas (reporte, alerta, aviso, incidencia): número de hora del AMM e intervalo,
  «Hora 8 · 07:00–08:00 GT». El AMM numera cada hora por su final (el periodo 00:01–01:00 del
  archivo de despacho es la hora 1), así que 23:00–24:00 es la «Hora 24» del mismo día. Los campos
  «intervalo» de las respuestas no cambian; GET /api/cierre añade «hora_amm» y «etiqueta».
  POST /api/cierre/{etapa}?hora=…  etapa ∈ recuperar, observar, pronosticar, reportar, entregar.
    200 {"hora","etapa","estado": ok|ya_hecho|omitido, "detalle"}: terminó; repetirla no duplica.
    409 {"estado":"pendiente","faltan":[…]}: falta un insumo (Airflow reintenta).
    422 hora mal formada o intervalo aún no cerrado · 404 etapa desconocida · 500 fallo interno.
  POST /api/cierre/incidencia?hora&etapa&mensaje  registra una incidencia (reintentos agotados).
  GET  /api/cierre/{hora}  estado de las cinco etapas, cierre congelado, reporte, avisos y mensajes.
  GET  /api/reportes/{dia} · GET /api/mensajes?dia=AAAA-MM-DD · GET|POST /api/whatsapp/webhook.

Etapas (reciben ``ahora`` para las pruebas; la red solo entra por las fuentes ya existentes)
  recuperar    amm_recuperacion.ciclo(): programa y posdespacho pendientes. Además barre las horas de
               las últimas 24 h que quedaron sin reporte (fuente tardía tras HH:35, servicio caído) y
               las reprocesa como cierre tardío (barrer_huecos).
  observar     operation_data(día, force=True) y clima del cierre (pronostico_vivo.weather). Exige
               DEM SNI y DEM/Local de la hora. El clima se registra pero no bloquea: es insumo del
               pronóstico (pronosticar responde 409 mientras falte), no del reporte. Airflow y el
               planificador interno la reintentan cada minuto de HH:05 a HH:35: el reporte sale en
               cuanto el AMM publica el DEM SNI (en vivo, entre HH:05 y HH:10).
  pronosticar  make_live(día del corte, ahora) para el corte hora+1 (a las 00:05, corte 0 del día
               nuevo con el cierre de las 23:00 previo) y comprueba la emisión en live_issue. Si el
               corte ya pasó y no hay emisión: «omitido» (no se fabrica una emisión con hora falsa).
  reportar     congela en ``cierre`` los ocho cuadros del tablero (mismos valores que /api/operacion
               y dist/operacion.js render()), escribe el reporte con plantilla, la alerta observada
               (engine.breach, > 5 % estricto, contra el programa del AMM vigente al cierre) y el
               aviso anticipado (curva Ridge oficial de la emisión del corte frente al programa).
  entregar     una fila en ``mensajes`` por (tipo, día, hora, destinatario) con INSERT OR IGNORE. Si
               con envío real algún mensaje queda «fallido» o «revisar», registra una incidencia.

Tablas: cierre_etapa, cierre (inmutable: triggers impiden UPDATE/DELETE), reporte (inmutable),
aviso, mensajes y cierre_incidencia. La conciliación posterior del posdespacho no las toca.

Decisiones
  * Sin WA_ENABLED=true todo queda «simulado» con destinatarios «simulado:coordinadores» y
    «simulado:gerentes» y nunca se sale a la red.
  * Cierre tardío (ya empezó el run de la hora siguiente, HH+2:05 desde el inicio del intervalo;
    p. ej. servicio caído y luego recuperado, o una hora rescatada por el barrido): se congela y se reporta igual (tardio=1), pero sus mensajes se registran como
    «omitido_tardio» y no se envían: el reporte de la hora más reciente ya informa el estado actual
    y así no se inunda a coordinadores y gerentes con horas atrasadas. Tampoco se calcula aviso
    anticipado (sus horas «futuras» pueden haber pasado).
  * Estados de un mensaje: simulado, pendiente, en_proceso, aceptado (Meta devolvió wamid),
    entregado/leido (webhook con ese wamid), fallido (rechazo explícito: 4xx o 429 agotado),
    revisar (resultado ambiguo: tiempo agotado, 5xx, respuesta sin id; nunca se reenvía a ciegas)
    y omitido_tardio. Un «en_proceso» encontrado al arrancar pasa a «revisar».
  * Las incidencias se deduplican por etapa (columna etapa de mensajes): una incidencia de recuperar
    no silencia la de observar de la misma hora.
  * Los POST /api/cierre/* rechazan un Origin ajeno y, con PULSO_CIERRE_TOKEN, exigen X-Pulso-Token.
  * El webhook POST exige WA_APP_SECRET y valida X-Hub-Signature-256: sin firma cualquiera podría
    fabricar evidencia de entrega. GET exige WA_VERIFY_TOKEN. Sin credenciales responde 403.
"""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import logging
import os
import re
import threading
import time
from datetime import date, datetime, time as dtime, timedelta
from decimal import ROUND_HALF_EVEN, ROUND_UP, Decimal
from threading import Lock
from urllib import error
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import JSONResponse, PlainTextResponse

from engine import breach
from horizon import GT

log = logging.getLogger("pulso.cierre")
router = APIRouter()

ETAPAS = ("recuperar", "observar", "pronosticar", "reportar", "entregar")
TERMINALES = ("ok", "omitido")
# Mismo orden que dist/operacion.js (tech): la suma en coma flotante coincide con el tablero.
TECNOLOGIAS = ("vapor", "geo", "viento", "solar", "hidro", "gas", "motores")
GRUPOS = ("coordinadores", "gerentes")
UMBRAL = 5                 # %; la alerta exige superarlo (engine.breach)
MINUTO = 5                 # HH:05 GT
REINTENTO = 300            # s entre intentos del planificador interno
REINTENTO_OBSERVAR = 60    # s; observar reintenta cada minuto: el AMM publica el DEM SNI entre HH:05 y HH:10
LIMITE = 35                # min; el planificador reintenta hasta HH:35 y luego registra incidencia
PLAZO_PRONOSTICO = 20      # min; pronosticar deja de reintentar a las HH:20 para no retrasar el reporte
MAX_PARAMETRO = 900        # caracteres del parámetro aplanado (Meta limita el cuerpo hidratado a 1024)
BARRIDO_HORAS, BARRIDO_MAX = 24, 6   # recuperar repasa las últimas 24 h sin reporte, hasta 6 por ciclo
MAX_429 = 4                # intentos ante 429 antes de marcar «fallido»
NO_BLOQUEANTES = ("recuperar", "pronosticar")   # su incidencia no impide reportar
PARADA = threading.Event()

_guardia, _bloqueos = Lock(), {}


def _migrar_mensajes(db):
    """Bases creadas antes de la columna etapa: se reconstruye mensajes con la clave nueva
    (tipo, día, hora, etapa, destinatario) para que cada etapa con incidencia tenga su propio aviso."""
    cols = [r[1] for r in db.execute("PRAGMA table_info(mensajes)")]
    if cols and "etapa" not in cols:
        db.executescript("""
        ALTER TABLE mensajes RENAME TO mensajes_v1;
        DROP INDEX IF EXISTS mensajes_wamid;""" + _MENSAJES + """
        INSERT INTO mensajes(id,tipo,dia,hora,destinatario,grupo,texto,estado,intentos,due,wamid,evidencia,creado,actualizado)
            SELECT id,tipo,dia,hora,destinatario,grupo,texto,estado,intentos,due,wamid,evidencia,creado,actualizado
            FROM mensajes_v1;
        DROP TABLE mensajes_v1;""")


_MENSAJES = """
    CREATE TABLE IF NOT EXISTS mensajes(id INTEGER PRIMARY KEY,
        tipo TEXT CHECK(tipo IN ('reporte','alerta','anticipado','incidencia')), dia TEXT, hora INTEGER,
        etapa TEXT NOT NULL DEFAULT '', destinatario TEXT, grupo TEXT CHECK(grupo IN ('coordinadores','gerentes')),
        texto TEXT, estado TEXT, intentos INTEGER NOT NULL DEFAULT 0, due REAL NOT NULL DEFAULT 0, wamid TEXT,
        evidencia TEXT, creado TEXT, actualizado TEXT, UNIQUE(tipo,dia,hora,etapa,destinatario));"""


def setup_cierre(db):
    _migrar_mensajes(db)
    db.executescript(_MENSAJES + """
    CREATE TABLE IF NOT EXISTS cierre_etapa(hora TEXT, etapa TEXT, estado TEXT NOT NULL,
        intentos INTEGER NOT NULL DEFAULT 0, detalle TEXT, actualizado TEXT, PRIMARY KEY(hora,etapa));
    CREATE TABLE IF NOT EXISTS cierre(dia TEXT, hora INTEGER, valores TEXT NOT NULL, fuentes TEXT NOT NULL,
        congelado TEXT NOT NULL, PRIMARY KEY(dia,hora));
    CREATE TABLE IF NOT EXISTS reporte(dia TEXT, hora INTEGER, texto TEXT NOT NULL, valores TEXT NOT NULL,
        creado TEXT NOT NULL, tardio INTEGER NOT NULL DEFAULT 0, PRIMARY KEY(dia,hora));
    CREATE TABLE IF NOT EXISTS aviso(dia TEXT, hora_cierre TEXT, hora_objetivo INTEGER,
        tipo TEXT CHECK(tipo IN ('alerta','anticipado')), referencia TEXT, creado TEXT,
        PRIMARY KEY(dia,hora_objetivo,tipo));
    CREATE INDEX IF NOT EXISTS mensajes_wamid ON mensajes(wamid);
    CREATE TABLE IF NOT EXISTS cierre_incidencia(id INTEGER PRIMARY KEY, hora TEXT, etapa TEXT, mensaje TEXT,
        creado TEXT);
    CREATE TRIGGER IF NOT EXISTS cierre_sin_update BEFORE UPDATE ON cierre
        BEGIN SELECT RAISE(ABORT,'cierre congelado: no se modifica'); END;
    CREATE TRIGGER IF NOT EXISTS cierre_sin_delete BEFORE DELETE ON cierre
        BEGIN SELECT RAISE(ABORT,'cierre congelado: no se borra'); END;
    CREATE TRIGGER IF NOT EXISTS reporte_sin_update BEFORE UPDATE ON reporte
        BEGIN SELECT RAISE(ABORT,'reporte archivado: no se modifica'); END;
    CREATE TRIGGER IF NOT EXISTS reporte_sin_delete BEFORE DELETE ON reporte
        BEGIN SELECT RAISE(ABORT,'reporte archivado: no se borra'); END;
    UPDATE mensajes SET estado='revisar' WHERE estado='en_proceso';
    """)


# --------------------------------------------------------------------------- utilidades
def _svc():
    import service  # perezoso: service importa este módulo y las pruebas parchean service.DB
    return service


def _ahora(ahora=None) -> datetime:
    return (ahora or datetime.now(GT)).astimezone(GT)


def _iso(dt: datetime) -> str:
    return dt.astimezone(GT).isoformat(timespec="seconds")


def _json(x) -> str:
    return json.dumps(x, ensure_ascii=False, default=str, allow_nan=False)


def _num(v) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and v == v and abs(v) != float("inf")


class Pendiente(Exception):
    """Falta un insumo: la etapa responde 409 y Airflow reintenta."""
    def __init__(self, faltan, detalle=None):
        super().__init__(", ".join(faltan))
        self.faltan, self.detalle = list(faltan), detalle or {}


class HoraInvalida(ValueError):
    pass


def leer_hora(hora: str) -> datetime:
    """«AAAA-MM-DDTHH» → inicio del intervalo en GT (sin validar que haya cerrado)."""
    m = re.fullmatch(r"(\d{4}-\d{2}-\d{2})T(\d{2})", str(hora or ""))
    if not m:
        raise HoraInvalida("hora debe tener el formato AAAA-MM-DDTHH (inicio del intervalo cerrado, GT)")
    try:
        return datetime.combine(date.fromisoformat(m[1]), dtime(int(m[2])), GT)
    except ValueError as exc:
        raise HoraInvalida(f"hora inválida: {exc}") from exc


def parse_hora(hora: str, ahora=None) -> datetime:
    inicio = leer_hora(hora)
    if inicio + timedelta(hours=1) > _ahora(ahora):
        raise HoraInvalida(f"el intervalo {clave(inicio)} aún no ha cerrado en Guatemala")
    return inicio


def clave(inicio: datetime) -> str:
    return inicio.strftime("%Y-%m-%dT%H")


def ultima_cerrada(ahora=None) -> datetime:
    """Inicio de la última hora cerrada en GT (a las 00:05 del 05/12 → 04/12 23:00)."""
    return _ahora(ahora).replace(minute=0, second=0, microsecond=0) - timedelta(hours=1)


def corte_de(inicio: datetime) -> tuple[date, int]:
    """Corte que usa el cierre: hora+1; el cierre de las 23:00 alimenta el corte 0 del día siguiente."""
    c = inicio + timedelta(hours=1)
    return c.date(), c.hour


def intervalo(h: int) -> str:
    return f"{h:02d}:00–{(h + 1) % 24 if h < 23 else 24:02d}:00"


def hora_amm(h: int) -> int:
    """Número de hora del AMM para el intervalo que empieza a las h: el AMM numera cada hora por su
    final (el periodo 00:01–01:00 del archivo de despacho es la hora 1), así que 09:00–10:00 es la
    hora 10 y 23:00–24:00 la hora 24 del mismo día."""
    return h + 1


def etiqueta(h: int, gt: bool = True) -> str:
    """Rótulo de una hora para las personas: número del AMM e intervalo del requisito,
    «Hora 10 · 09:00–10:00 GT». intervalo() y los campos «intervalo» no cambian."""
    return f"Hora {hora_amm(h)} · {intervalo(h)}" + (" GT" if gt else "")


def _fecha(d) -> str:
    return date.fromisoformat(str(d)).strftime("%d/%m/%Y")


def _mw(v) -> str:
    return f"{v:,.1f} MW" if _num(v) else "pendiente"


def _desvio(real, prog) -> Decimal:
    return (Decimal(str(real)) - Decimal(str(prog))) * 100 / Decimal(str(prog))


def _pct(real, prog) -> float:
    return float(round(_desvio(real, prog), 2))


def _pct_texto(real, prog) -> str:
    """Desvío para el texto. Con alerta (engine.breach, > 5 % estricto) nunca se lee «±5.00 %»:
    se añaden decimales hasta que el valor mostrado supere el umbral (5.0047 % → «+5.005 %»)."""
    exacto, alerta = _desvio(real, prog), breach(real, prog)
    for n in range(2, 7):
        q = exacto.quantize(Decimal(1).scaleb(-n), ROUND_HALF_EVEN)
        if not alerta or abs(q) > UMBRAL:
            return f"{q:+.{n}f}"
    return f"{exacto.quantize(Decimal('0.000001'), ROUND_UP):+.6f}"


def _bloqueo(key) -> Lock:
    with _guardia:
        return _bloqueos.setdefault(key, Lock())


def _etapa(db, hora, etapa):
    fila = db.execute("SELECT * FROM cierre_etapa WHERE hora=? AND etapa=?", (hora, etapa)).fetchone()
    return dict(fila, detalle=json.loads(fila["detalle"] or "{}")) if fila else None


def _registrar_etapa(hora, etapa, estado, detalle, ahora):
    with _svc().connect() as db:
        db.execute("""INSERT INTO cierre_etapa(hora,etapa,estado,intentos,detalle,actualizado) VALUES(?,?,?,1,?,?)
                      ON CONFLICT(hora,etapa) DO UPDATE SET estado=excluded.estado, intentos=intentos+1,
                      detalle=excluded.detalle, actualizado=excluded.actualizado""",
                   (hora, etapa, estado, _json(detalle), _iso(ahora)))


def _emision(db, dia, cut):
    """Última emisión archivada del corte (la misma que make_live usa como curva de hoy)."""
    fila = db.execute("""SELECT issued,signature,event,forecast FROM live_issue WHERE day=? AND cut=?
                         ORDER BY issued DESC, rowid DESC LIMIT 1""", (str(dia), cut)).fetchone()
    if not fila:
        return None
    ev = json.loads(fila["event"])
    return dict(issued=fila["issued"], firma=fila["signature"], curva=json.loads(fila["forecast"]),
                version_manana=ev.get("version"))


# --------------------------------------------------------------------------- ejecución de etapas
def ejecutar(etapa: str, hora: str, ahora=None) -> tuple[int, dict]:
    """Ejecuta una etapa del CONTRATO y devuelve (código HTTP, cuerpo). Idempotente: una etapa ya
    terminada (ok u omitido) responde «ya_hecho» sin repetir su efecto."""
    if etapa not in ETAPAS:
        return 404, dict(hora=hora, etapa=etapa, estado="desconocida",
                         detalle=dict(error=f"etapa desconocida; use una de {', '.join(ETAPAS)}"))
    ahora = _ahora(ahora)
    try:
        inicio = parse_hora(hora, ahora)
    except HoraInvalida as exc:
        return 422, dict(hora=hora, etapa=etapa, estado="invalida", detalle=dict(error=str(exc)))
    k = clave(inicio)
    with _bloqueo((k, etapa)):
        with _svc().connect() as db:
            previo = _etapa(db, k, etapa)
        if previo and previo["estado"] in TERMINALES:
            return 200, dict(hora=k, etapa=etapa, estado="ya_hecho",
                             detalle=dict(previo["detalle"], estado_registrado=previo["estado"],
                                          registrado=previo["actualizado"], intentos=previo["intentos"]))
        try:
            estado, detalle = FUNCIONES[etapa](inicio, ahora)
            codigo, cuerpo = 200, dict(hora=k, etapa=etapa, estado=estado, detalle=detalle)
        except Pendiente as p:
            estado, detalle = "pendiente", dict(p.detalle, faltan=p.faltan)
            codigo, cuerpo = 409, dict(hora=k, etapa=etapa, estado="pendiente", faltan=p.faltan, detalle=p.detalle)
        except Exception as exc:  # noqa: BLE001
            log.exception("Cierre %s · etapa %s", k, etapa)
            estado, detalle = "error", dict(error=f"{type(exc).__name__}: {exc}"[:500])
            codigo, cuerpo = 500, dict(hora=k, etapa=etapa, estado="error", detalle=detalle)
        _registrar_etapa(k, etapa, estado, detalle, ahora)
        return codigo, json.loads(_json(cuerpo))


def recuperar(inicio, ahora):
    import amm_recuperacion as ar
    r = ar.ciclo(ahora)
    if r.get("omitido"):
        detalle = dict(ciclo="otro ciclo de recuperación está en curso; observar usa lo que deje guardado")
    else:
        detalle = {k: r[k] for k in ("inicio", "procesados", "descargados", "nuevas_versiones", "pendientes",
                                     "vigilando", "errores", "interrumpido") if k in r}
    try:
        detalle["huecos"] = barrer_huecos(inicio, ahora)
    except Exception as exc:  # noqa: BLE001 — el barrido nunca impide el cierre de la hora actual
        log.exception("Barrido de huecos antes de %s", clave(inicio))
        detalle["huecos"] = dict(error=f"{type(exc).__name__}: {exc}"[:300])
    return "ok", detalle


def huecos(inicio) -> list[str]:
    """Horas de las últimas BARRIDO_HORAS anteriores a ``inicio`` sin reporte que el cierre debió
    producir: las que tuvieron algún intento (fuente que llegó tarde, reintentos agotados) y las
    posteriores al primer reporte de la ventana (servicio caído varias horas). Las horas previas a
    que Pulso operara no cuentan. Más recientes primero."""
    desde = inicio - timedelta(hours=BARRIDO_HORAS)
    horas = [desde + timedelta(hours=i) for i in range(BARRIDO_HORAS)]
    with _svc().connect() as db:
        reportadas = {(r[0], r[1]) for r in db.execute(
            "SELECT dia,hora FROM reporte WHERE dia BETWEEN ? AND ?", (str(desde.date()), str(inicio.date())))}
        intentadas = {r[0] for r in db.execute("SELECT DISTINCT hora FROM cierre_etapa WHERE hora>=? AND hora<?",
                                                (clave(desde), clave(inicio)))}
    primera = next((t for t in horas if (str(t.date()), t.hour) in reportadas), None)
    return [clave(t) for t in reversed(horas) if (str(t.date()), t.hour) not in reportadas
            and (clave(t) in intentadas or (primera is not None and t > primera))]


def barrer_huecos(inicio, ahora) -> list[dict]:
    """Reprocesa (observar → reportar → entregar) hasta BARRIDO_MAX horas sin reporte. Quedan
    archivadas como cierre tardío: sus mensajes se registran «omitido_tardio» (decisión vigente para
    no inundar a los destinatarios); si la fuente sigue sin el dato, la hora sigue pendiente."""
    out = []
    for k in huecos(inicio)[:BARRIDO_MAX]:
        r = dict(hora=k)
        for etapa in ("observar", "reportar", "entregar"):
            codigo, cuerpo = ejecutar(etapa, k, ahora)
            r[etapa] = cuerpo["estado"]
            if codigo != 200:
                r["faltan"] = cuerpo.get("faltan") or cuerpo.get("detalle")
                break
        out.append(r)
    return out


def _lectura(d, h, force=False):
    from operacion_api import operation_data
    data = operation_data(d, force=force)
    scada = (data.get("scada") or [{}] * 24)[h] or {}
    plan = data.get("plan") or {}
    plan_h = (plan.get("hours") or [{}] * 24)[h] or {}
    return data, scada, plan, plan_h


def observar(inicio, ahora):
    import pronostico_vivo as pv
    from multi_model import WEATHER
    d, h = inicio.date(), inicio.hour
    data, scada, plan, plan_h = _lectura(d, h, force=True)
    faltan = []
    if not _num(scada.get("real")):
        faltan.append("DEM SNI de la hora")
    if not (_num(plan_h.get("local")) and plan_h["local"] > 0):
        faltan.append("programa DEM/Local de la hora")
    dia_corte, cut = corte_de(inicio)
    vigente = (ahora.date(), ahora.hour) == (dia_corte, cut)
    clima = pv.weather(ahora.date(), ahora).get(f"{d}T{h:02d}:00")
    completo = bool(clima) and all(_num(clima.get(k)) for k in WEATHER)
    # El clima es insumo del pronóstico, no del reporte: si falta, observar termina igual y es
    # pronosticar quien responde 409 («Clima del cierre pendiente») y reintenta. Exigirlo aquí
    # dejaba la hora sin reporte cuando Open-Meteo se retrasaba más allá de los reintentos.
    detalle = dict(dem_sni=scada.get("real"), programa=plan_h.get("local"), archivo=plan.get("file"),
                   clima=clima if completo else None, consultado=data.get("queried"),
                   scada_at=data.get("scada_at"), plan_at=data.get("plan_at"), avisos=data.get("warnings", []))
    if not completo:
        detalle["clima_nota"] = ("pendiente: lo exige pronosticar; el reporte no depende del clima" if vigente
                                 else "no requerido: el corte de este cierre ya pasó (sin pronóstico que emitir)")
    if faltan:
        raise Pendiente(faltan, detalle)
    return "ok", detalle


def pronosticar(inicio, ahora):
    import pronostico_vivo as pv
    dia_corte, cut = corte_de(inicio)
    base = dict(dia_corte=str(dia_corte), corte=cut)
    if (ahora.date(), ahora.hour) == (dia_corte, cut):
        with pv.lock:   # el mismo candado que la vista en vivo: una sola emisión por firma
            state = pv.make_live(dia_corte, ahora)
        with _svc().connect() as db:
            e = _emision(db, dia_corte, cut)
        if not e:
            faltan = [w for w in state.get("warnings", []) if "pendiente" in w.lower()] or ["insumos del corte"]
            raise Pendiente(faltan, base)
        return "ok", dict(base, emision=e["issued"], objetivos_hoy=len(e["curva"]), firma=e["firma"])
    with _svc().connect() as db:
        e = _emision(db, dia_corte, cut)
    if e:
        return "ok", dict(base, emision=e["issued"], objetivos_hoy=len(e["curva"]), firma=e["firma"], ya_existia=True)
    return "omitido", dict(base, motivo=f"el corte {cut:02d}:00 del {dia_corte} ya pasó sin emisión; "
                                        "no se fabrica una emisión con hora falsa")


def _umd(db, d, h, plan):
    fila = db.execute("SELECT * FROM operation_umd WHERE day=? AND hour=? AND file=?",
                      (str(d), h, plan.get("file"))).fetchone()
    if not fila:
        return None, None
    grupo = next((g for g in plan.get("groups") or [] if g["start"] <= h <= g["end"]), None)
    units = grupo["units"] if grupo else []
    if not 1 <= fila["position"] <= len(units) or units[fila["position"] - 1][0] != fila["nemo"]:
        return None, "la marca guardada no coincide con la lista LDM vigente"
    nemo, planta, potencia, costo = units[fila["position"] - 1]
    return dict(nemo=nemo, planta=planta, potencia_mw=potencia, costo_usd_mwh=costo, posicion=fila["position"],
                lista=f"{grupo['label']} {grupo['start']:02d}:00–{grupo['end']:02d}:59", marcada=fila["marked"]), None


def campos(d, h, data, scada, plan, plan_h, db):
    """Los ocho cuadros del tablero (dist/operacion.js render()) para la hora: valores y fuentes."""
    tech = [scada.get(k) for k in TECNOLOGIAS]
    total = None
    if all(_num(v) for v in tech):
        total = 0
        for v in tech:
            total += v
    umd, nota_umd = _umd(db, d, h, plan)
    medicion = dict(consultado=data.get("scada_at") or data.get("queried"), unidad="MW")
    programa = dict(archivo=plan.get("file"), version=plan.get("version"), clase=plan.get("clase"),
                    sha256=plan.get("sha256"), recepcion=data.get("plan_at"), unidad="MW")
    valores = dict(demanda_local_observada=scada.get("real"), demanda_programada=plan_h.get("local"),
                   generacion_nacional=total, interconexion_observada=scada.get("inter"),
                   ser_i_programado=plan_h.get("ser"), mex_i_programado=plan_h.get("mex"),
                   ultima_maquina_despachada=umd, poe_programado=plan_h.get("poe"),
                   poe_central=plan_h.get("poe_plant"))
    fuentes = dict(
        demanda_local_observada=dict(medicion, fuente="DEM SNI · AMM"),
        demanda_programada=dict(programa, fuente="PROGRAMA · DEM/Local"),
        generacion_nacional=dict(medicion, fuente="Suma de 7 tecnologías · AMM", tecnologias=dict(zip(TECNOLOGIAS, tech))),
        interconexion_observada=dict(medicion, fuente="INTERCONEXIÓN · AMM"),
        ser_i_programado=dict(programa, fuente="Programa diario · SER-I"),
        mex_i_programado=dict(programa, fuente="Programa diario · MEX-I"),
        ultima_maquina_despachada=dict(archivo=plan.get("file"), fuente="LDM · marca del operador",
                                       estado="marcada" if umd else "pendiente de selección",
                                       **({"nota": nota_umd} if nota_umd else {}), unidad="US$/MWh"),
        poe_programado=dict(programa, fuente="Hoja POE del programa", unidad="US$/MWh"))
    return valores, fuentes


def plantilla(d, h, v, f, desvio, alerta, tardio, consultado) -> str:
    """Texto fijo del reporte horario a partir de los valores congelados."""
    umd = v["ultima_maquina_despachada"]
    umd_txt = (f"{umd['nemo']} · {umd['planta']} · {umd['potencia_mw']:,.1f} MW · {umd['costo_usd_mwh']:.2f} US$/MWh"
               f" · LDM {umd['lista']}" if umd else "pendiente de selección")
    poe = (f"{v['poe_programado']:.2f} US$/MWh · {v['poe_central'] or 'Hoja POE'}" if _num(v["poe_programado"])
           else "sin dato en el programa")
    archivo = f["demanda_programada"]["archivo"] or "programa pendiente"
    lineas = [
        "Pulso · Reporte horario del SNI",
        f"Jornada {_fecha(d)} · {etiqueta(h)}" + (" · cierre tardío" if tardio else ""),
        f"1) Demanda local observada: {_mw(v['demanda_local_observada'])} · DEM SNI · AMM",
        f"2) Demanda programada: {_mw(v['demanda_programada'])} · PROGRAMA DEM/Local · {archivo}",
        f"3) Generación nacional: {_mw(v['generacion_nacional'])} · suma de 7 tecnologías · AMM",
        f"4) Interconexión observada: {_mw(v['interconexion_observada'])} · INTERCONEXIÓN · AMM",
        f"5) SER-I programado: {_mw(v['ser_i_programado'])} · programa diario",
        f"6) MEX-I programado: {_mw(v['mex_i_programado'])} · programa diario",
        f"7) Última máquina despachada: {umd_txt}",
        f"8) POE programado: {poe}",
        f"Desvío real vs programa: {desvio} % · "
        + (f"ALERTA: supera ±{UMBRAL} %" if alerta else f"dentro del margen de ±{UMBRAL} %"),
        f"Consulta AMM: {consultado[:16].replace('T', ' ') if consultado else 'sin hora'} GT",
    ]
    return "\n".join(lineas)


def _texto_alerta(d, h, real, prog, archivo):
    return (f"Pulso · ALERTA de desvío · {_fecha(d)} · {etiqueta(h)}\n"
            f"Real {_mw(real)} (DEM SNI · AMM) · Programa {_mw(prog)} ({archivo})\n"
            f"Desvío {_pct_texto(real, prog)} % (umbral: más de ±{UMBRAL} %)")


def aplanado(texto) -> str:
    """Parámetro de plantilla tal como sale a Meta: sin saltos de línea, líneas unidas con « | »."""
    return " | ".join(" ".join(linea.split()) for linea in str(texto).splitlines() if linea.strip())


def _texto_anticipado(dia_corte, cut, issued, horas):
    """Horas recién señaladas. Si el detalle por hora excede MAX_PARAMETRO (p. ej. a medianoche con
    un programa desviado todo el día), agrupa horas consecutivas del mismo signo en tramos y, si aún
    no cabe, resume el resto: el detalle completo queda en la tabla aviso y en el tablero."""
    cab = f"Pulso · Aviso anticipado · {_fecha(dia_corte)} · emisión {issued[11:16]} GT (corte {cut:02d}:00)"
    pie = f"Comparación: curva Ridge oficial frente al programa del AMM; umbral más de ±{UMBRAL} %"
    det = [f"{etiqueta(r['hora'])}: Pulso {_mw(r['pronostico'])} vs programa {_mw(r['programa'])} "
           f"({_pct_texto(r['pronostico'], r['programa'])} %)" for r in horas]
    if len(aplanado("\n".join([cab, *det, pie]))) <= MAX_PARAMETRO:
        return "\n".join([cab, *det, pie])
    tramos = []
    for r in horas:
        if tramos and r["hora"] == tramos[-1][-1]["hora"] + 1 and (r["desvio_pct"] > 0) == (tramos[-1][-1]["desvio_pct"] > 0):
            tramos[-1].append(r)
        else:
            tramos.append([r])
    out, resto = [cab], len(horas)
    for t in tramos:
        extremos = sorted(t, key=lambda r: abs(_desvio(r["pronostico"], r["programa"])))
        rango = " a ".join(dict.fromkeys(_pct_texto(r["pronostico"], r["programa"]) for r in (extremos[0], extremos[-1])))
        tramo = (etiqueta(t[0]["hora"]) if len(t) == 1 else
                 f"Horas {hora_amm(t[0]['hora'])}–{hora_amm(t[-1]['hora'])} · "
                 f"{intervalo(t[0]['hora'])[:5]}–{intervalo(t[-1]['hora'])[-5:]} GT")
        linea = f"{tramo} ({len(t)} h): Pulso vs programa {rango} %"
        cola = [f"… y {resto - len(t)} horas más (ver tablero)"] if resto > len(t) else []
        if len(aplanado("\n".join([*out, linea, *cola, pie]))) > MAX_PARAMETRO:
            break
        out.append(linea)
        resto -= len(t)
    if resto:
        out.append(f"… y {resto} horas más (ver tablero)")
    return "\n".join([*out, pie])


def _resumen_reporte(fila):
    v = json.loads(fila["valores"])
    return dict(dia=fila["dia"], hora=fila["hora"], tardio=bool(fila["tardio"]), creado=fila["creado"],
                alerta=bool(v.get("alerta")), anticipado=[r["hora"] for r in (v.get("anticipado") or {}).get("horas", [])],
                campos=v["campos"])


def es_tardio(inicio, ahora) -> bool:
    """Tardío respecto a su propio run, no al reloj de reportar: ya empezó el run de la hora
    siguiente (HH+2:05 desde el inicio del intervalo), cuyo reporte informa el estado actual. Así un
    reporte que espera a una fuente o al pronóstico dentro de su run (p. ej. a las 09:00 para el
    cierre de las 07) sigue siendo el reporte vigente y se envía."""
    return ahora >= inicio + timedelta(hours=2, minutes=MINUTO)


def reportar(inicio, ahora):
    from operacion_api import operation_data
    svc = _svc()
    d, h, k = inicio.date(), inicio.hour, clave(inicio)
    with svc.connect() as db:
        fila = db.execute("SELECT * FROM reporte WHERE dia=? AND hora=?", (str(d), h)).fetchone()
    if fila:
        return "ok", dict(_resumen_reporte(fila), ya_existia=True)
    # Caché de 60 s de Operación: el mismo dato que devuelve /api/operacion en este momento.
    data, scada, plan, plan_h = _lectura(d, h)
    real, prog = scada.get("real"), plan_h.get("local")
    faltan = ([] if _num(real) else ["DEM SNI de la hora"]) + ([] if _num(prog) and prog > 0 else ["programa DEM/Local de la hora"])
    if faltan:
        raise Pendiente(faltan, dict(consultado=data.get("queried")))
    tardio = es_tardio(inicio, ahora)
    dia_corte, cut = corte_de(inicio)
    with svc.connect() as db:
        valores, fuentes = campos(d, h, data, scada, plan, plan_h, db)
        emision = _emision(db, dia_corte, cut)
    desvio, alerta = _pct(real, prog), breach(real, prog)
    archivo = plan.get("file")
    candidatos, motivo = [], None
    # A medianoche las horas futuras son las del día nuevo: se comparan con su propio programa.
    plan_corte = plan if dia_corte == d or tardio or not emision else (operation_data(dia_corte).get("plan") or {})
    if tardio:
        motivo = "cierre tardío: sin aviso anticipado (sus horas futuras pueden haber pasado)"
    elif not emision:
        motivo = f"sin emisión del corte {cut:02d}:00 del {dia_corte}"
    elif not plan_corte.get("hours"):
        motivo = f"sin programa del {dia_corte}"
    else:
        for i, pron in enumerate(emision["curva"]):
            ho = cut + i
            p = (plan_corte["hours"][ho] or {}).get("local")
            if _num(pron) and _num(p) and p > 0 and breach(pron, p):
                candidatos.append(dict(hora=ho, pronostico=pron, programa=p, desvio_pct=_pct(pron, p),
                                       emision=emision["issued"], firma=emision["firma"], corte=cut,
                                       dia=str(dia_corte), archivo=plan_corte.get("file"),
                                       version=plan_corte.get("version"), modelo="Ridge"))
    creado = _iso(ahora)
    with svc.connect() as db:
        db.execute("BEGIN IMMEDIATE")
        fila = db.execute("SELECT * FROM reporte WHERE dia=? AND hora=?", (str(d), h)).fetchone()
        if fila:   # otro proceso lo congeló entre tanto
            return "ok", dict(_resumen_reporte(fila), ya_existia=True)
        consultado = fuentes["demanda_local_observada"]["consultado"]
        db.execute("INSERT OR IGNORE INTO cierre VALUES(?,?,?,?,?)",
                   (str(d), h, _json(dict(valores, desvio_pct=desvio)), _json(fuentes), creado))
        bloque_alerta = None
        if alerta:
            ref = dict(real=real, programa=prog, desvio_pct=desvio, archivo=archivo, version=plan.get("version"),
                       recepcion=data.get("plan_at"), referencia="programa del AMM vigente al cierre")
            db.execute("INSERT OR IGNORE INTO aviso VALUES(?,?,?,?,?,?)", (str(d), k, h, "alerta", _json(ref), creado))
            bloque_alerta = dict(ref, texto=_texto_alerta(d, h, real, prog, archivo))
        nuevas = [c for c in candidatos if db.execute("INSERT OR IGNORE INTO aviso VALUES(?,?,?,?,?,?)",
                  (c["dia"], k, c["hora"], "anticipado", _json(c), creado)).rowcount]
        anticipado = dict(horas=nuevas, ya_avisadas=[c["hora"] for c in candidatos if c not in nuevas],
                          emision=emision and emision["issued"], motivo=motivo,
                          texto=_texto_anticipado(dia_corte, cut, emision["issued"], nuevas) if nuevas else None)
        texto = plantilla(d, h, valores, fuentes, _pct_texto(real, prog), alerta, tardio, consultado)
        reporte_val = dict(campos=valores, fuentes=fuentes, desvio_pct=desvio, alerta=bloque_alerta, anticipado=anticipado)
        db.execute("INSERT INTO reporte VALUES(?,?,?,?,?,?)", (str(d), h, texto, _json(reporte_val), creado, int(tardio)))
        fila = db.execute("SELECT * FROM reporte WHERE dia=? AND hora=?", (str(d), h)).fetchone()
    return "ok", _resumen_reporte(fila)


def _lista(var):
    return [s.strip() for s in os.getenv(var, "").split(",") if s.strip()]


def destinatarios() -> list[tuple[str, str]]:
    """(destinatario, grupo). Sin WA_ENABLED=true: destinatarios simulados. WA_RECIPIENTS es el
    respaldo de un grupo sin lista propia; un mismo número en ambos grupos recibe un solo mensaje."""
    if not _svc().enabled():
        return [(f"simulado:{g}", g) for g in GRUPOS]
    respaldo = _lista("WA_RECIPIENTS")
    out = []
    for g, var in zip(GRUPOS, ("WA_COORDINADORES", "WA_GERENTES")):
        out += [(n, g) for n in (_lista(var) or respaldo) if n not in [x for x, _ in out]]
    return out


def _encolar(db, tipo, d, h, texto, estado, dests, ahora, etapa="") -> int:
    """Una fila por (tipo, día, hora, etapa, destinatario); etapa solo distingue incidencias."""
    return sum(db.execute("""INSERT OR IGNORE INTO mensajes(tipo,dia,hora,etapa,destinatario,grupo,texto,estado,creado,actualizado)
                             VALUES(?,?,?,?,?,?,?,?,?,?)""", (tipo, str(d), h, etapa, n, g, texto, estado, _iso(ahora), _iso(ahora))).rowcount
               for n, g in dests)


def entregar(inicio, ahora):
    svc = _svc()
    d, h = inicio.date(), inicio.hour
    with svc.connect() as db:
        rep = db.execute("SELECT * FROM reporte WHERE dia=? AND hora=?", (str(d), h)).fetchone()
    if not rep:
        raise Pendiente(["reporte del cierre"])
    v = json.loads(rep["valores"])
    textos = [("reporte", rep["texto"])]
    if v.get("alerta"):
        textos.append(("alerta", v["alerta"]["texto"]))
    if (v.get("anticipado") or {}).get("texto"):
        textos.append(("anticipado", v["anticipado"]["texto"]))
    habilitado = svc.enabled()
    dests = destinatarios()
    if not dests:
        raise Pendiente(["destinatarios de WhatsApp (WA_COORDINADORES / WA_GERENTES)"])
    estado = "omitido_tardio" if rep["tardio"] else ("pendiente" if habilitado else "simulado")
    with svc.connect() as db:
        nuevos = sum(_encolar(db, tipo, d, h, texto, estado, dests, ahora) for tipo, texto in textos)
    if habilitado and not rep["tardio"]:
        while despachar_uno(str(d), h):
            pass
    with svc.connect() as db:
        filas = [dict(r) for r in db.execute("""SELECT tipo,destinatario,grupo,estado,intentos,wamid FROM mensajes
                                                WHERE dia=? AND hora=? AND tipo!='incidencia' ORDER BY id""", (str(d), h))]
    detalle = dict(simulado=not habilitado, tardio=bool(rep["tardio"]), nuevos=nuevos, mensajes=filas)
    malos = [m for m in filas if m["estado"] in ("fallido", "revisar")]
    if habilitado and not rep["tardio"] and malos:
        # Reintentar la etapa no reenvía (un «fallido» o «revisar» nunca se repite a ciegas): queda
        # constancia en cierre_incidencia y un aviso a coordinadores, y el detalle lo distingue.
        ok = sum(m["estado"] in ("aceptado", "entregado", "leido") for m in filas if m["tipo"] == "reporte")
        detalle.update(entrega="fallida" if not ok else "parcial", fallidos=len(malos))
        resumen = ", ".join(f"{m['tipo']}→{m['destinatario']}: {m['estado']}" for m in malos)
        registrar_incidencia(clave(inicio), "entregar", f"WhatsApp sin aceptar ({len(malos)}): {resumen}"[:500], ahora)
    return "ok", detalle


FUNCIONES = dict(recuperar=recuperar, observar=observar, pronosticar=pronosticar, reportar=reportar, entregar=entregar)


# --------------------------------------------------------------------------- despacho de WhatsApp
def _evidencia(fila, evento):
    previa = json.loads(fila["evidencia"] or "[]")
    return _json(previa + [evento])


def despachar_uno(dia=None, hora=None, ahora_ts=None) -> bool:
    """Envía un mensaje «pendiente» vencido (opcionalmente de un cierre). Lo reclama como
    «en_proceso» dentro de BEGIN IMMEDIATE antes de salir a la red, de modo que el trabajador y la
    etapa entregar nunca envían dos veces el mismo. Devuelve True si procesó uno."""
    svc, t = _svc(), ahora_ts or time.time()
    with svc.connect() as db:
        db.execute("BEGIN IMMEDIATE")
        sql, args = "SELECT * FROM mensajes WHERE estado='pendiente' AND due<=?", [t]
        if dia is not None:
            sql, args = sql + " AND dia=? AND hora=?", args + [dia, hora]
        fila = db.execute(sql + " ORDER BY due,id LIMIT 1", args).fetchone()
        if not fila:
            return False
        db.execute("UPDATE mensajes SET estado='en_proceso', intentos=intentos+1, actualizado=? WHERE id=?",
                   (_iso(datetime.now(GT)), fila["id"]))
    intentos, estado, wamid, due = fila["intentos"] + 1, "revisar", None, fila["due"]
    evento = dict(intento=intentos, momento=_iso(datetime.now(GT)))
    try:
        resp = svc.send_whatsapp(fila["destinatario"], fila["texto"], fila["tipo"])
        ids = [m.get("id") for m in resp.get("messages") or [] if isinstance(m, dict) and m.get("id")]
        evento["respuesta"] = resp
        if ids:
            estado, wamid = "aceptado", ids[0]
    except error.HTTPError as exc:
        try:
            cuerpo = exc.read().decode("utf-8", "replace")[:1000]
        except Exception:  # noqa: BLE001
            cuerpo = ""
        evento.update(http=exc.code, error=cuerpo)
        if exc.code == 429:
            estado, due = ("pendiente", t + 60 * 2 ** intentos) if intentos < MAX_429 else ("fallido", due)
        elif 400 <= exc.code < 500 and exc.code != 408:
            estado = "fallido"     # Meta rechazó la solicitud: no hubo envío
    except Exception as exc:  # noqa: BLE001 — tiempo agotado o red cortada a mitad: resultado ambiguo
        evento["error"] = f"{type(exc).__name__}: {exc}"[:500]
    with svc.connect() as db:
        db.execute("UPDATE mensajes SET estado=?, wamid=?, due=?, evidencia=?, actualizado=? WHERE id=?",
                   (estado, wamid, due, _evidencia(fila, evento), _iso(datetime.now(GT)), fila["id"]))
    return True


# --------------------------------------------------------------------------- webhook de Meta
ESTADOS_META = {"delivered": "entregado", "read": "leido", "failed": "fallido"}
RANGO = {"aceptado": 1, "entregado": 2, "leido": 3}


def _igual(recibido, esperado) -> bool:
    """compare_digest sobre bytes: con str lanza TypeError ante caracteres no ASCII (500 en vez de 403)."""
    return hmac.compare_digest(str(recibido or "").encode("utf-8", "surrogateescape"), esperado.encode("utf-8"))


def verificar_webhook(modo, token, reto):
    esperado = os.getenv("WA_VERIFY_TOKEN", "").strip()
    if not esperado or modo != "subscribe" or not _igual(token, esperado):
        raise HTTPException(403, "Verificación de webhook rechazada")
    return str(reto or "")


def procesar_webhook(raw: bytes, firma: str | None) -> dict:
    """Valida la firma HMAC-SHA256 y aplica los estados de Meta por wamid. Un estado no retrocede
    (un «delivered» tardío no borra un «read») y cada evento queda como evidencia."""
    secreto = os.getenv("WA_APP_SECRET", "").strip()
    if not secreto:
        raise HTTPException(403, "Webhook sin WA_APP_SECRET configurado")
    esperado = "sha256=" + hmac.new(secreto.encode(), raw, hashlib.sha256).hexdigest()
    if not firma or not _igual(firma, esperado):
        raise HTTPException(403, "Firma X-Hub-Signature-256 inválida")
    try:
        cuerpo = json.loads(raw)
    except ValueError as exc:
        raise HTTPException(400, "JSON inválido") from exc
    estados = [s for e in cuerpo.get("entry") or [] for c in e.get("changes") or []
               for s in (c.get("value") or {}).get("statuses") or []]
    aplicados, desconocidos = 0, 0
    with _svc().connect() as db:
        db.execute("BEGIN IMMEDIATE")
        for s in estados:
            fila = db.execute("SELECT * FROM mensajes WHERE wamid=?", (s.get("id"),)).fetchone()
            if not fila:
                desconocidos += 1
                continue
            nuevo, actual = ESTADOS_META.get(s.get("status")), fila["estado"]
            if nuevo == "fallido":
                nuevo = None if actual in ("entregado", "leido") else nuevo
            elif nuevo and RANGO.get(nuevo, 0) <= RANGO.get(actual, 0):
                nuevo = None
            evento = dict(webhook=s, recibido=_iso(datetime.now(GT)))
            db.execute("UPDATE mensajes SET estado=?, evidencia=?, actualizado=? WHERE id=?",
                       (nuevo or actual, _evidencia(fila, evento), _iso(datetime.now(GT)), fila["id"]))
            aplicados += 1
    return dict(recibidos=len(estados), aplicados=aplicados, desconocidos=desconocidos)


# --------------------------------------------------------------------------- incidencias
def registrar_incidencia(hora, etapa, mensaje, ahora=None) -> dict:
    """Registra la incidencia (Airflow la llama al agotar reintentos), marca la etapa no terminada y
    deja un aviso para coordinadores (simulado sin WA_ENABLED)."""
    ahora = _ahora(ahora)
    inicio = leer_hora(hora)
    k, etapa, mensaje = clave(inicio), str(etapa or "")[:40], str(mensaje or "")[:500]
    with _svc().connect() as db:
        cur = db.execute("INSERT INTO cierre_incidencia(hora,etapa,mensaje,creado) VALUES(?,?,?,?)",
                         (k, etapa, mensaje, _iso(ahora)))
        db.execute("""INSERT INTO cierre_etapa(hora,etapa,estado,intentos,detalle,actualizado) VALUES(?,?,'incidencia',0,?,?)
                      ON CONFLICT(hora,etapa) DO UPDATE SET estado='incidencia', actualizado=excluded.actualizado
                      WHERE cierre_etapa.estado NOT IN ('ok','omitido')""",
                   (k, etapa, _json(dict(incidencia=mensaje)), _iso(ahora)))
        texto = (f"Pulso · Incidencia del cierre {_fecha(inicio.date())} · {etiqueta(inicio.hour)}\n"
                 f"Etapa: {etapa}\n{mensaje}")
        dests = [x for x in destinatarios() if x[1] == "coordinadores"]
        _encolar(db, "incidencia", inicio.date(), inicio.hour, texto,
                 "pendiente" if _svc().enabled() else "simulado", dests, ahora, etapa=etapa)
    return dict(id=cur.lastrowid, hora=k, etapa=etapa, mensaje=mensaje)


# --------------------------------------------------------------------------- planificador interno
def interno_activo() -> bool:
    return os.getenv("PULSO_CIERRE_INTERNO", "false").strip().lower() == "true"


def iniciar():
    PARADA.clear()


def detener():
    PARADA.set()


def ejecutar_cierre(hora: str, reloj=None, espera: float = REINTENTO,
                    espera_observar: float = REINTENTO_OBSERVAR) -> list[dict]:
    """Las cinco etapas en orden para ``hora`` con reintentos hasta HH:35 de la hora de ejecución
    (pronosticar, hasta HH:20); al agotarlos registra incidencia. observar reintenta cada
    ``espera_observar`` s (60: el reporte sale en cuanto el AMM publica el DEM SNI, entre HH:05 y
    HH:10) y las demás etapas cada ``espera`` s. Recuperar y pronosticar no bloquean el reporte; si
    falla observar, reportar o entregar, la cadena se detiene. Orden: el tablero (pronosticar) se
    actualiza antes de reportar y entregar."""
    reloj = reloj or (lambda: datetime.now(GT))
    out = []
    for etapa in ETAPAS:
        # pronosticar no retiene el reporte más allá de HH:20: sin emisión, el reporte sale sin aviso
        # anticipado y la emisión del corte siguiente cubre esas horas futuras.
        limite = leer_hora(hora) + timedelta(hours=1, minutes=PLAZO_PRONOSTICO if etapa == "pronosticar" else LIMITE)
        pausa = espera_observar if etapa == "observar" else espera
        while True:
            codigo, cuerpo = ejecutar(etapa, hora, reloj())
            if codigo == 200:
                out.append(cuerpo)
                break
            if PARADA.is_set():
                return out
            # Tolerancia de media pausa (máx. 30 s): el último intento cae justo en el límite (HH:35)
            # tanto con pausas de 60 s como de 300 s.
            if codigo in (404, 422) or reloj() + timedelta(seconds=pausa) > limite + timedelta(seconds=min(60, pausa) / 2):
                motivo = ", ".join(cuerpo.get("faltan") or []) or json.dumps(cuerpo.get("detalle"), ensure_ascii=False)
                registrar_incidencia(hora, etapa, f"Reintentos agotados ({codigo}): {motivo}"[:500], reloj())
                out.append(dict(cuerpo, incidencia=True))
                if etapa in NO_BLOQUEANTES:
                    break
                return out
            if PARADA.wait(pausa):
                return out
    return out


def _reportado(hora: str) -> bool:
    inicio = leer_hora(hora)
    with _svc().connect() as db:
        return bool(db.execute("SELECT 1 FROM reporte WHERE dia=? AND hora=?", (str(inicio.date()), inicio.hour)).fetchone())


async def planificador():
    """Con PULSO_CIERRE_INTERNO=true ejecuta el cierre a las HH:05 GT. Al arrancar después de HH:05
    procesa enseguida la última hora cerrada si aún no tiene reporte (servicio recuperado). Cada
    cierre corre en un hilo daemon propio: cancelar la tarea no retiene el apagado y PARADA corta
    sus esperas entre reintentos (mismo patrón que amm_recuperacion.trabajador)."""
    loop, primera = asyncio.get_running_loop(), True
    while not PARADA.is_set():
        ahora = datetime.now(GT)
        objetivo = ahora.replace(minute=MINUTO, second=0, microsecond=0)
        if not (primera and ahora >= objetivo and not await asyncio.to_thread(_reportado, clave(ultima_cerrada(ahora)))):
            if ahora >= objetivo:
                objetivo += timedelta(hours=1)
            await asyncio.sleep((objetivo - ahora).total_seconds())
        primera = False
        hora = clave(ultima_cerrada())
        listo = loop.create_future()

        def correr(hora=hora):
            try:
                ejecutar_cierre(hora)
            except Exception:  # noqa: BLE001
                log.exception("Cierre interno %s", hora)
            finally:
                try:
                    loop.call_soon_threadsafe(lambda: listo.done() or listo.set_result(None))
                except RuntimeError:
                    pass  # el bucle ya se cerró al apagar
        threading.Thread(target=correr, name="pulso-cierre", daemon=True).start()
        await listo


# --------------------------------------------------------------------------- API
VENTANA_INCIDENCIA = 48    # h; una incidencia solo se acepta para horas cerradas recientes


def autorizar(request: Request):
    """Los POST del cierre (etapas e incidencia) son para Airflow o el planificador, no para un
    navegador: se rechaza un Origin ajeno (un POST sin cuerpo no lleva preflight de CORS y cualquier
    página podría dispararlo contra localhost) y, si PULSO_CIERRE_TOKEN está definido en .env, se
    exige la cabecera X-Pulso-Token con ese valor (Airflow la envía desde la misma variable)."""
    origen = request.headers.get("origin")
    if origen is not None and urlsplit(origen).netloc != request.headers.get("host"):
        raise HTTPException(403, "Las etapas del cierre no se invocan desde otro sitio")
    token = os.getenv("PULSO_CIERRE_TOKEN", "").strip()
    if token and not _igual(request.headers.get("x-pulso-token"), token):
        raise HTTPException(401, "Falta o no coincide X-Pulso-Token")


@router.post("/api/cierre/incidencia", summary="Registrar una incidencia del cierre horario (reintentos agotados)",
             dependencies=[Depends(autorizar)])
def incidencia(hora: str = Query(..., description="AAAA-MM-DDTHH, inicio del intervalo en GT"),
               etapa: str = Query(..., max_length=40), mensaje: str = Query("", max_length=2000)):
    if etapa not in ETAPAS:
        raise HTTPException(422, f"etapa desconocida; use una de {', '.join(ETAPAS)}")
    try:
        inicio = parse_hora(hora)
    except HoraInvalida as exc:
        raise HTTPException(422, str(exc)) from exc
    if inicio < ultima_cerrada() - timedelta(hours=VENTANA_INCIDENCIA):
        raise HTTPException(422, f"solo se registran incidencias de las últimas {VENTANA_INCIDENCIA} h")
    return registrar_incidencia(hora, etapa, mensaje)


@router.post("/api/cierre/{etapa}", summary="Ejecutar una etapa del cierre horario (idempotente)",
             dependencies=[Depends(autorizar)])
def etapa_cierre(etapa: str, hora: str = Query(..., description="AAAA-MM-DDTHH, inicio del intervalo cerrado en GT")):
    codigo, cuerpo = ejecutar(etapa, hora)
    return JSONResponse(cuerpo, status_code=codigo)


def _filas(db, sql, args):
    out = []
    for r in db.execute(sql, args):
        x = dict(r)
        for col in ("valores", "fuentes", "detalle", "referencia", "evidencia"):
            if isinstance(x.get(col), str):
                x[col] = json.loads(x[col])
        out.append(x)
    return out


@router.get("/api/cierre/{hora}", summary="Estado de las cinco etapas, cierre congelado, reporte y mensajes")
def consultar_cierre(hora: str):
    try:
        inicio = leer_hora(hora)
    except HoraInvalida as exc:
        raise HTTPException(422, str(exc)) from exc
    k, d, h = clave(inicio), str(inicio.date()), inicio.hour
    with _svc().connect() as db:
        etapas = {e["etapa"]: e for e in _filas(db, "SELECT * FROM cierre_etapa WHERE hora=?", (k,))}
        cierre = _filas(db, "SELECT * FROM cierre WHERE dia=? AND hora=?", (d, h))
        reporte = _filas(db, "SELECT * FROM reporte WHERE dia=? AND hora=?", (d, h))
        return dict(hora=k, dia=d, intervalo=intervalo(h) + " GT", hora_amm=hora_amm(h), etiqueta=etiqueta(h),
                    etapas={e: etapas.get(e, dict(etapa=e, estado="sin_ejecutar")) for e in ETAPAS},
                    cierre=cierre[0] if cierre else None, reporte=reporte[0] if reporte else None,
                    avisos=_filas(db, "SELECT * FROM aviso WHERE hora_cierre=? ORDER BY tipo,hora_objetivo", (k,)),
                    mensajes=_filas(db, "SELECT * FROM mensajes WHERE dia=? AND hora=? ORDER BY id", (d, h)),
                    incidencias=_filas(db, "SELECT * FROM cierre_incidencia WHERE hora=? ORDER BY id", (k,)))


@router.get("/api/reportes/{dia}", summary="Reportes horarios archivados de una jornada")
def reportes(dia: date):
    with _svc().connect() as db:
        return _filas(db, "SELECT * FROM reporte WHERE dia=? ORDER BY hora", (str(dia),))


@router.get("/api/mensajes", summary="Mensajes del cierre horario de una jornada y su estado de entrega")
def mensajes(dia: date):
    with _svc().connect() as db:
        return _filas(db, "SELECT * FROM mensajes WHERE dia=? ORDER BY hora,id", (str(dia),))


@router.get("/api/whatsapp/webhook", summary="Verificación del webhook de Meta", response_class=PlainTextResponse)
def webhook_verificar(request: Request):
    q = request.query_params
    return PlainTextResponse(verificar_webhook(q.get("hub.mode"), q.get("hub.verify_token"), q.get("hub.challenge")))


@router.post("/api/whatsapp/webhook", summary="Estados de entrega de Meta (firma HMAC-SHA256)")
async def webhook_estado(request: Request):
    raw = await request.body()
    return await asyncio.to_thread(procesar_webhook, raw, request.headers.get("X-Hub-Signature-256"))
