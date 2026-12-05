"""Consulta de solo lectura (F5) para el asistente gerencial y el servidor MCP (pulso_mcp.py).

Contrato HTTP (fijo, compartido con pulso_mcp.py y asistente.py). Todo GET; nada se modifica.
  GET /api/consulta/ahora           reloj de Guatemala y última hora cerrada con su estado.
  GET /api/consulta/hora?hora=AAAA-MM-DDTHH   los ocho cuadros de la hora, desvío, proyección,
                                    spot «no disponible» y procedencia. Sin hora: la última cerrada
                                    («supuesta»: true y «nota»). 422 si la hora está mal formada.
  GET /api/consulta/jornada/{dia}   las 24 horas de la jornada con real, programa, desvío, alerta y
                                    proyección, más un resumen (máximo desvío, alertas, pendientes).

«hora» es el inicio del intervalo en GT: «2026-11-29T14» = 14:00–15:00 GT. Cada hora trae además
«hora_amm» (1..24), el número con que el AMM la publica, que es el FINAL del intervalo (el periodo
00:01–01:00 del archivo de despacho es la hora 1: 14:00–15:00 es la hora 15 y 23:00–24:00 la 24), y
«etiqueta», el rótulo para las personas: «Hora 15 · 14:00–15:00 GT» (cierre_horario.etiqueta). El campo
«intervalo» no cambia; el de la jornada completa («00:00–24:00 GT») no lleva etiqueta.

Una sola verdad: no se recalcula nada por cuenta propia.
  * Hora con cierre congelado (tabla cierre de cierre_horario.py): sus valores y fuentes congelados,
    idénticos al reporte y a /api/operacion (que los superpone con operacion_api.congelados).
  * Hora pasada sin cierre: operacion_api.operation_data (la misma lectura del tablero, con caché
    de 60 s y superposición de congelados) y cierre_horario.campos (los ocho cuadros del reporte).
  * Hora futura (o el intervalo en curso): solo programados y proyección; estado «futura».
  * Desvío con cierre_horario._pct y _pct_texto, alerta con engine.breach (> 5 % estricto).
  * Proyección: la última emisión archivada en live_issue cuyo corte cubre la hora (curva Ridge
    oficial de hoy) o, para mañana, la emisión más reciente del día anterior con la misma regla que
    dist/next.js: Ridge corregido con el programa de mañana, si no SARIMAX preliminar y, en su
    defecto, la mediana de cuatro semanas. El Ridge de mañana se compara con el programa de la
    versión que usó la emisión (live_run.next_plans, como el tablero); si el vigente es otro, nota
    y «frente_al_vigente». La diferencia lleva diferencia_pct_texto (cierre_horario._pct_texto).
  * Programa revisado después del cierre: la hora congelada conserva el programa vigente al cierre
    (el del reporte); la nota informa la versión vigente que muestra el tablero.
  * Fechas fuera de 2000-01-01 a 2100-12-31: 422.
  * UMD: la marca del operador vigente (la que muestra la pestaña Operación). Si se marcó después
    del cierre, se informa con una nota: el reporte archivado conserva «pendiente de selección».
  * Precio spot realizado: siempre «no disponible» (no hay fuente observada verificable).
  * poe_menos_costo_umd: POE programado − costo de mérito de la UMD marcada (US$/MWh, con signo y
    Decimal, como la diferencia de la proyección); None si la UMD está pendiente o falta el POE. Va
    fuera de «cuadros»: no cambia el tablero, el reporte ni el Excel.

Las rutas son síncronas a propósito: FastAPI las ejecuta en su grupo de hilos y la lectura de
Operación (que puede consultar al AMM) no bloquea el event loop, por el que vuelven las llamadas
del MCP y del asistente al propio servicio. Un dato ausente nunca produce 500: queda «pendiente».
"""
from __future__ import annotations

import json
import logging
import sqlite3
from datetime import date, datetime, timedelta
from decimal import Decimal

from fastapi import APIRouter, HTTPException, Query, Response

import cierre_horario as ch
import operacion_api
from engine import breach

log = logging.getLogger("pulso.consulta")
router = APIRouter()

MW, USD_MWH = "MW", "US$/MWh"
SPOT = {"estado": "no disponible", "motivo": "sin fuente observada verificable del precio spot realizado"}
FUENTE_DEM_SNI = "DEM SNI · AMM"
# Jornadas consultables: fuera de este rango la aritmética de fechas desborda (año 1 o 9999) y no hay
# datos que mostrar; se responde 422 en lugar de 500.
DIA_MIN, DIA_MAX = date(2000, 1, 1), date(2100, 12, 31)


def _svc():
    import service  # perezoso: service importa este módulo y las pruebas parchean service.DB
    return service


def _num(v) -> bool:
    return ch._num(v)


def _intervalo(h: int) -> str:
    return ch.intervalo(h) + " GT"


def _etiqueta(h: int) -> str:
    """«Hora 10 · 09:00–10:00 GT»: número de hora del AMM (final del intervalo) e intervalo GT."""
    return ch.etiqueta(h)


# --------------------------------------------------------------------------- lecturas persistidas
def _congelados(db, d) -> dict[int, tuple[dict, dict, str]]:
    """Horas del día con cierre congelado: {hora: (valores, fuentes, congelado)}."""
    try:
        filas = db.execute("SELECT hora,valores,fuentes,congelado FROM cierre WHERE dia=?", (str(d),)).fetchall()
    except sqlite3.OperationalError:
        return {}
    return {f["hora"]: (json.loads(f["valores"]), json.loads(f["fuentes"]), f["congelado"]) for f in filas}


def _reportadas(db, d) -> set[int]:
    try:
        return {r[0] for r in db.execute("SELECT hora FROM reporte WHERE dia=?", (str(d),))}
    except sqlite3.OperationalError:
        return set()


def _lectura(d) -> dict:
    """La misma lectura de Operación que el tablero. Si la fuente falla del todo, una lectura vacía
    con aviso: la consulta responde con estado «pendiente», nunca con 500."""
    try:
        return operacion_api.operation_data(d)
    except Exception as exc:  # noqa: BLE001
        log.exception("Lectura de Operación del %s", d)
        return dict(date=str(d), queried=None, scada=None, plan=None,
                    warnings=[f"Lectura de Operación no disponible ({type(exc).__name__})"])


def _plan_guardado(db, d) -> dict:
    """Programa de la última lectura de Operación guardada (sin salir a la red)."""
    try:
        return (operacion_api.cached(db, d) or {}).get("plan") or {}
    except sqlite3.OperationalError:
        return {}


# --------------------------------------------------------------------------- piezas de la respuesta
def _cuadro(valor, fuente, unidad=MW, texto=None, **extra) -> dict:
    """Cuadro con el valor tal como está guardado (igual al tablero y al reporte) y «texto» con el
    formato del reporte horario (1,625.7 MW; 66.47 US$/MWh · central)."""
    ok = _num(valor)
    return dict(valor=valor if ok else None, unidad=unidad, texto=texto or ch._mw(valor), fuente=fuente,
                estado="ok" if ok else "pendiente", **extra)


def _umd(db, d, h, v, f, plan_vivo, congelado) -> tuple[dict, str | None]:
    """Cuadro de la UMD. Manda la marca vigente del operador (la del tablero); el valor congelado
    queda como respaldo si la marca ya no corresponde a la lista vigente."""
    vivo, aviso = ch._umd(db, d, h, plan_vivo) if plan_vivo else (None, None)
    archivado = v.get("ultima_maquina_despachada")
    nota = None
    if vivo:
        umd, archivo = vivo, plan_vivo.get("file")
        if congelado and not archivado:
            nota = ("UMD marcada por el operador después del cierre; el reporte archivado la informó "
                    "«pendiente de selección».")
        elif congelado and archivado and archivado.get("nemo") != vivo["nemo"]:
            nota = f"El operador cambió la marca después del cierre; el reporte archivado tiene {archivado.get('nemo')}."
    elif archivado:
        umd, archivo = archivado, (f.get("ultima_maquina_despachada") or {}).get("archivo")
        nota = "UMD tomada del cierre congelado."
    else:
        umd, archivo = None, plan_vivo.get("file") if plan_vivo else (f.get("ultima_maquina_despachada") or {}).get("archivo")
        if aviso:
            nota = f"UMD pendiente de selección: {aviso}."
    if not umd:
        return dict(estado="pendiente de selección", nemo=None, costo=None, unidad=USD_MWH, archivo=archivo,
                    marcada=None, texto="pendiente de selección", fuente="LDM · marca del operador"), nota
    texto = (f"{umd['nemo']} · {umd['planta']} · {umd['potencia_mw']:,.1f} MW · {umd['costo_usd_mwh']:.2f} US$/MWh"
             f" · LDM {umd['lista']}")   # mismo formato que cierre_horario.plantilla
    return dict(estado="marcada", nemo=umd["nemo"], costo=umd["costo_usd_mwh"], unidad=USD_MWH, archivo=archivo, texto=texto,
                marcada=umd.get("marcada"), planta=umd.get("planta"), potencia_mw=umd.get("potencia_mw"),
                lista=umd.get("lista"), posicion=umd.get("posicion"), fuente="LDM · marca del operador"), nota


def _desvio(v, f, congelado) -> dict | None:
    real, prog = v.get("demanda_local_observada"), v.get("demanda_programada")
    if not (_num(real) and _num(prog) and prog > 0):
        return None
    pct = v["desvio_pct"] if congelado and _num(v.get("desvio_pct")) else ch._pct(real, prog)
    alerta = breach(real, prog)
    texto = ch._pct_texto(real, prog)
    prog_f = f.get("demanda_programada") or {}
    return dict(mw=float(round(Decimal(str(real)) - Decimal(str(prog)), 1)), pct=pct, pct_texto=texto,
                alerta=alerta, umbral_pct=ch.UMBRAL,
                resumen=f"{texto} % · " + (f"ALERTA: supera ±{ch.UMBRAL} %" if alerta else f"dentro del margen de ±{ch.UMBRAL} %"),
                referencia=dict(archivo=prog_f.get("archivo"), version=prog_f.get("version"),
                                descripcion="programa del AMM vigente al cierre" if congelado else "programa del AMM vigente"))


def _emitida(issued, ahora) -> bool:
    try:
        return datetime.fromisoformat(issued) <= ahora
    except (TypeError, ValueError):
        return True


def _programa_de_version(payload: dict, version, h):
    """DEM/Local de la hora en el programa de mañana con esa versión (live_run.next_plans), el mismo
    que usa dist/next.js para comparar la emisión; None si no está archivado."""
    plan = next((p for p in payload.get("next_plans") or [] if p.get("version") == version), None)
    programa = (plan or {}).get("program") or []
    return programa[h] if h < len(programa) and _num(programa[h]) else None


def _proyeccion(db, d, h, ahora, prog, archivo=None) -> dict | None:
    """Proyección vigente de la hora con las emisiones archivadas (sin recalcular). Para mañana se
    compara con el programa de la versión que usó la emisión (como el tablero); si el programa
    vigente es otro, se informa con una nota y la diferencia frente al vigente."""
    out = None
    referencia = None
    try:
        filas = db.execute("""SELECT cut,issued,forecast FROM live_issue WHERE day=? AND cut<=?
                              ORDER BY cut DESC, issued DESC, rowid DESC""", (str(d), h)).fetchall()
        for fila in filas:
            if not _emitida(fila["issued"], ahora):
                continue
            curva, i = json.loads(fila["forecast"]), h - fila["cut"]
            if 0 <= i < len(curva) and _num(curva[i]):
                out = dict(valor=curva[i], modelo="Ridge", tipo="curva operativa de hoy", emision=fila["issued"],
                           corte=fila["cut"], dia_corte=str(d), version_programa=None)
            break
        if out is None:
            ayer = d - timedelta(days=1)
            for fila in db.execute("""SELECT cut,issued,event FROM live_issue WHERE day=?
                                      ORDER BY cut DESC, issued DESC, rowid DESC""", (str(ayer),)):
                if not _emitida(fila["issued"], ahora):
                    continue
                ev, cut = json.loads(fila["event"]), fila["cut"]
                base = dict(emision=fila["issued"], corte=cut, dia_corte=str(ayer), version_programa=ev.get("version"))
                corregida = ev.get("corrected") or []
                sarimax = (ev.get("models") or {}).get("SARIMAX") or []
                fila_run = db.execute("SELECT payload FROM live_run WHERE day=?", (str(ayer),)).fetchone()
                payload = json.loads(fila_run[0]) if fila_run else {}
                if h < len(corregida) and _num(corregida[h]):
                    out = dict(base, valor=corregida[h], modelo="Ridge", tipo="mañana con programa")
                    valor_ref = _programa_de_version(payload, ev.get("version"), h)
                    if valor_ref is not None:
                        referencia = (valor_ref, ev.get("version"))
                elif 24 - cut + h < len(sarimax) and _num(sarimax[24 - cut + h]):
                    out = dict(base, valor=sarimax[24 - cut + h], modelo="SARIMAX", tipo="mañana preliminar (sin programa)")
                else:
                    pre = payload.get("preliminary") or []
                    if h < len(pre) and _num(pre[h]):
                        out = dict(base, valor=pre[h], modelo="mediana de 4 semanas", tipo="mañana preliminar (sin programa)")
                break
    except sqlite3.OperationalError:
        return None
    if out is None:
        return None
    out.update(unidad=MW, texto=ch._mw(out["valor"]))
    vigente = prog if _num(prog) and prog > 0 else None
    if referencia and referencia[0] > 0:
        comparado, version = referencia
        out["programa_referencia"] = dict(valor=comparado, archivo=version)
    else:
        comparado, version = vigente, archivo
    if comparado is not None:
        out.update(_diferencia(out["valor"], comparado), programa=comparado)
    if referencia and archivo and version != archivo:
        out["nota"] = (f"Proyección emitida con el programa {version}; el programa vigente es {archivo}"
                       + (f" ({ch._mw(vigente)}, diferencia {ch._pct_texto(out['valor'], vigente)} %)." if vigente else "."))
        if vigente:
            out["frente_al_vigente"] = dict(_diferencia(out["valor"], vigente), programa=vigente, archivo=archivo)
    return out


def _diferencia(valor, prog) -> dict:
    """Diferencia frente a un programa con el mismo texto del reporte (cierre_horario._pct_texto: con
    aviso nunca «+5.00»)."""
    return dict(diferencia_mw=float(round(Decimal(str(valor)) - Decimal(str(prog)), 1)),
                diferencia_pct=ch._pct(valor, prog), diferencia_pct_texto=ch._pct_texto(valor, prog),
                aviso_anticipado=breach(valor, prog))


def _diferencia_precio(poe, umd: dict) -> dict | None:
    """POE programado − costo de mérito de la UMD marcada (US$/MWh), con su signo: positivo si el POE
    programado está por encima del costo de la UMD. Se calcula aquí (no el modelo) con Decimal, como
    _diferencia. None si la UMD está pendiente de selección o falta alguno de los dos valores."""
    costo = umd.get("costo") if isinstance(umd, dict) else None
    if not (isinstance(umd, dict) and umd.get("estado") == "marcada" and _num(costo) and _num(poe)):
        return None
    valor = float(round(Decimal(str(poe)) - Decimal(str(costo)), 2))
    return dict(valor=valor, unidad=USD_MWH, texto=f"{valor:+.2f} {USD_MWH}",
                definicion=("POE programado − costo de mérito de la UMD marcada; no es precio spot ni un margen "
                            "realizado"))


# --------------------------------------------------------------------------- armado de una hora
def _datos_hora(db, d, h, congelados, lectura):
    """(valores, fuentes, congelado, plan_vivo) de la hora: congelados si existen; si no, los ocho
    cuadros de cierre_horario.campos sobre la lectura de Operación."""
    if h in congelados:
        v, f, c = congelados[h]
        # UMD: la lista vigente del tablero (lectura de Operación o, si no hubo, la última guardada).
        return v, f, c, ((lectura or {}).get("plan") or _plan_guardado(db, d))
    data = lectura or {}
    scada = ((data.get("scada") or [{}] * 24)[h]) or {}
    plan = data.get("plan") or {}
    plan_h = ((plan.get("hours") or [{}] * 24)[h]) or {}
    v, f = ch.campos(d, h, data, scada, plan, plan_h, db)
    return v, f, None, plan


def _estado(inicio, ahora, congelado, real) -> str:
    if congelado:
        return "congelada"
    if inicio + timedelta(hours=1) > ahora:
        return "futura"
    return "observada" if _num(real) else "pendiente"


def _armar(db, inicio, ahora, congelados, reportadas, lectura, supuesta=False) -> dict:
    d, h = inicio.date(), inicio.hour
    v, f, congelado, plan_vivo = _datos_hora(db, d, h, congelados, lectura)
    estado = _estado(inicio, ahora, congelado, v.get("demanda_local_observada"))
    if estado == "futura":   # sin medición: solo programados y proyección
        v = dict(v, demanda_local_observada=None, generacion_nacional=None, interconexion_observada=None)
    notas = []
    if supuesta:
        notas.append(f"Se usó la última hora cerrada: {d} {_etiqueta(h)}.")
    if estado == "futura":
        notas.append("Hora futura o en curso: solo programa y proyección; aún no hay medición.")
    elif estado == "pendiente":
        notas.append("DEM SNI pendiente: el AMM aún no publica la medición de esta hora.")
    prog_f = f.get("demanda_programada") or {}
    archivo = prog_f.get("archivo")
    if not _num(v.get("demanda_programada")):
        notas.append("Programa DEM/Local pendiente para esta hora.")
    if congelado and archivo and (plan_vivo or {}).get("file") and plan_vivo["file"] != archivo:
        # El tablero muestra el programa vigente; el desvío del reporte (y de esta consulta) se midió
        # contra el vigente al cierre. Se informa para que no parezca una contradicción.
        vigente_h = ((plan_vivo.get("hours") or [{}] * 24)[h] or {}).get("local")
        notas.append(f"El programa vigente ahora es {plan_vivo['file']}"
                     + (f" ({ch._mw(vigente_h)} para esta hora)" if _num(vigente_h) else "")
                     + f"; el desvío se mide contra el programa vigente al cierre ({archivo}), igual que el reporte horario.")
    umd, nota_umd = _umd(db, d, h, v, f, plan_vivo, congelado)
    if nota_umd:
        notas.append(nota_umd)
    avisos = [] if congelado else (lectura or {}).get("warnings") or []
    if estado == "pendiente":   # causa del faltante tal como la informa la lectura de Operación
        notas.extend(w for w in avisos if w.startswith(("Generación real", "Lectura de Operación")))
    if not _num(v.get("demanda_programada")):
        notas.extend(w for w in avisos if w.startswith(("Programa", "Lectura de Operación")) and w not in notas)
    proyeccion = _proyeccion(db, d, h, ahora, v.get("demanda_programada"), archivo)
    if proyeccion and proyeccion.get("nota"):
        notas.append(proyeccion["nota"])
    poe = v.get("poe_programado")
    cuadros = dict(
        demanda_local_observada=_cuadro(v.get("demanda_local_observada"), FUENTE_DEM_SNI),
        demanda_programada=_cuadro(v.get("demanda_programada"), f"PROGRAMA DEM/Local · {archivo or 'programa pendiente'}"),
        generacion_nacional=_cuadro(v.get("generacion_nacional"), "suma de 7 tecnologías · AMM"),
        interconexion_observada=_cuadro(v.get("interconexion_observada"), "INTERCONEXIÓN · AMM"),
        ser_i_programado=_cuadro(v.get("ser_i_programado"), f"programa diario · SER-I · {archivo or 'programa pendiente'}"),
        mex_i_programado=_cuadro(v.get("mex_i_programado"), f"programa diario · MEX-I · {archivo or 'programa pendiente'}"),
        ultima_maquina_despachada=umd,
        poe_programado=_cuadro(poe, f"hoja POE del programa · {archivo or 'programa pendiente'}", USD_MWH,
                               texto=(f"{poe:.2f} US$/MWh · {v.get('poe_central') or 'Hoja POE'}" if _num(poe)
                                      else "sin dato en el programa"),
                               central=(v.get("poe_central") or "Hoja POE") if _num(poe) else None, tipo="programado"))
    medicion = f.get("demanda_local_observada") or {}
    return dict(
        hora=ch.clave(inicio), dia=str(d), intervalo=_intervalo(h), hora_amm=ch.hora_amm(h), etiqueta=_etiqueta(h),
        supuesta=supuesta,
        nota=" ".join(notas) or None, estado=estado, cuadros=cuadros,
        desvio=_desvio(v, f, congelado),
        proyeccion=proyeccion,
        # Fuera de «cuadros» (que son los del tablero y el reporte): la diferencia que se le pregunta al
        # asistente, calculada por el servicio para que el modelo la cite en vez de restar.
        poe_menos_costo_umd=_diferencia_precio(poe, umd),
        spot=dict(SPOT),
        procedencia=dict(
            dem_sni=dict(fuente=FUENTE_DEM_SNI + " (gráfica pública de operación)", consultado=medicion.get("consultado")),
            programa=dict(archivo=archivo, version=prog_f.get("version"), recibido=prog_f.get("recepcion")),
            congelado=congelado, reporte=h in reportadas, modo="congelado" if congelado else "en vivo"))


def _validar_dia(d: date):
    if not DIA_MIN <= d <= DIA_MAX:
        raise HTTPException(422, f"fecha fuera del rango consultable ({DIA_MIN} a {DIA_MAX})")


def vista_hora(inicio: datetime, ahora: datetime, supuesta: bool = False) -> dict:
    d, h = inicio.date(), inicio.hour
    with _svc().connect() as db:
        congelados, reportadas = _congelados(db, d), _reportadas(db, d)
    # La lectura de Operación (puede salir al AMM) se hace fuera de la conexión de consulta.
    lectura = None if h in congelados else _lectura(d)
    with _svc().connect() as db:
        return _armar(db, inicio, ahora, congelados, reportadas, lectura, supuesta)


def vista_jornada(d: date, ahora: datetime) -> dict:
    with _svc().connect() as db:
        congelados, reportadas = _congelados(db, d), _reportadas(db, d)
    lectura = None if len(congelados) == 24 else _lectura(d)
    inicio0 = datetime.combine(d, datetime.min.time(), ch.GT)
    horas, completas = [], []
    with _svc().connect() as db:
        for h in range(24):
            x = _armar(db, inicio0 + timedelta(hours=h), ahora, congelados, reportadas, lectura)
            completas.append(x)
            dv, pr = x["desvio"], x["proyeccion"]
            horas.append(dict(hora=h, intervalo=x["intervalo"], hora_amm=x["hora_amm"], etiqueta=x["etiqueta"],
                              real=x["cuadros"]["demanda_local_observada"]["valor"],
                              programa=x["cuadros"]["demanda_programada"]["valor"],
                              desvio_pct=dv and dv["pct"], pct_texto=dv and dv["pct_texto"],
                              alerta=bool(dv and dv["alerta"]), proyeccion=pr and pr["valor"],
                              umd=x["cuadros"]["ultima_maquina_despachada"]["estado"], estado=x["estado"]))
    con_desvio = [x for x in horas if x["desvio_pct"] is not None]
    maximo = None
    if con_desvio:
        m = max(con_desvio, key=lambda x: abs(x["desvio_pct"]))
        maximo = {k: m[k] for k in ("hora", "intervalo", "hora_amm", "etiqueta", "real", "programa", "desvio_pct",
                                    "pct_texto", "alerta")}
    # Procedencia: la de la lectura en vivo si la hubo; si todo está congelado, la del último cierre.
    ref = next((x for x in reversed(completas) if x["procedencia"]["modo"] == "en vivo"), None) or completas[-1]
    n = len(congelados)
    return dict(
        dia=str(d), intervalo="00:00–24:00 GT", horas=horas,
        resumen=dict(max_desvio=maximo, horas_con_alerta=[x["hora"] for x in horas if x["alerta"]],
                     pendientes=[x["hora"] for x in horas if x["estado"] == "pendiente"],
                     congeladas=sorted(congelados), observadas=sum(x["estado"] == "observada" for x in horas),
                     futuras=sum(x["estado"] == "futura" for x in horas)),
        procedencia=dict(dem_sni=ref["procedencia"]["dem_sni"], programa=ref["procedencia"]["programa"],
                         congeladas=sorted(congelados), reportadas=sorted(reportadas),
                         modo="congelado" if n == 24 else ("en vivo" if n == 0 else "mixto")))


# --------------------------------------------------------------------------- rutas
def _sin_cache(response: Response):
    response.headers["Cache-Control"] = "no-store"


@router.get("/api/consulta/ahora", summary="Reloj de Guatemala y última hora cerrada (solo lectura)")
def consulta_ahora(response: Response):
    _sin_cache(response)
    ahora = ch._ahora()
    inicio = ch.ultima_cerrada(ahora)
    d, h = inicio.date(), inicio.hour
    with _svc().connect() as db:
        congelados, reportadas = _congelados(db, d), _reportadas(db, d)
    congelado = congelados.get(h, (None, None, None))[2]
    estado = "reportada" if h in reportadas else ("congelada" if congelado else "pendiente")
    return dict(ahora=ch._iso(ahora), dia=str(ahora.date()), ultima_cerrada=ch.clave(inicio), dia_cerrada=str(d),
                hora=h, intervalo=_intervalo(h), hora_amm=ch.hora_amm(h), etiqueta=_etiqueta(h), estado=estado,
                procedencia=dict(reloj="America/Guatemala (UTC-6)", congelado=congelado, reporte=h in reportadas,
                                 modo="congelado" if congelado else "en vivo"))


@router.get("/api/consulta/hora", summary="Los ocho cuadros, desvío y proyección de una hora (solo lectura)")
def consulta_hora(response: Response,
                  hora: str | None = Query(None, description="AAAA-MM-DDTHH, inicio del intervalo en GT; "
                                                             "sin ella, la última hora cerrada")):
    _sin_cache(response)
    ahora = ch._ahora()
    if hora is None:
        return vista_hora(ch.ultima_cerrada(ahora), ahora, supuesta=True)
    try:
        inicio = ch.leer_hora(hora)
    except ch.HoraInvalida as exc:
        raise HTTPException(422, str(exc)) from exc
    _validar_dia(inicio.date())
    return vista_hora(inicio, ahora)


@router.get("/api/consulta/jornada/{dia}", summary="Las 24 horas de una jornada con su resumen (solo lectura)")
def consulta_jornada(dia: date, response: Response):
    _sin_cache(response)
    _validar_dia(dia)
    return vista_jornada(dia, ch._ahora())
