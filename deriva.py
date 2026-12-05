"""Monitor de deriva del pronóstico oficial (F7d): GET /api/modelos/deriva?dias=7[&hasta=AAAA-MM-DD].

Compara, para los ``dias`` días anteriores a ``hasta`` (por omisión hoy: de ayer hacia atrás, hora de
Guatemala; el DAG de reentrenamiento pide hasta = hoy − 11 para mirar solo días firmes), la curva
Ridge oficial emitida en cada corte (tabla live_issue) con el DEM SNI congelado por el cierre horario
(tabla cierre, vía operacion_api.cierres_de). Solo lee la base: no consulta el AMM ni la red.

Por día:
- «siguiente»: para cada hora h con cierre y con emisión del corte h, el pronóstico es forecast[0]
  (la curva del corte h empieza en la hora h) y el error = pronóstico − real.
- «hoy»: todos los pares (corte c, hora h >= c) con cierre de h; error = forecast[h−c] − real.
- «programa»: |programa al cierre − real| en las mismas horas de «siguiente» (referencia del AMM).
Si un corte tiene varias emisiones (revisiones del programa) se usa la última (ORDER BY issued, rowid).
Un día es completo si tiene al menos MIN_HORAS_DIA horas de «siguiente».

La alarma exige la ventana entera completa (un día con huecos no alarma) y que el sesgo de «hoy»
supere UMBRAL_SESGO_MW en valor absoluto o que el pronóstico de la hora siguiente sea peor que el
programa. Además avisa si el calendario de feriados (models/feriados.json) se está acabando."""
from datetime import date, datetime, timedelta
import json
import math

from fastapi import APIRouter, HTTPException, Query

from engine import ROOT
from horizon import GT

DIAS_DERIVA = 7
UMBRAL_SESGO_MW = 15.0
MIN_HORAS_DIA = 18
AVISO_CALENDARIO_DIAS = 60
MAX_DIAS = 90

router = APIRouter()


def _ahora():
    return datetime.now(GT)


def _num(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


def _media(xs):
    return sum(xs) / len(xs) if xs else None


def _r(v):
    return None if v is None else round(v, 3)


def emisiones(db, dia):
    """{corte: curva} con la última emisión de cada corte del día (orden de emisión y rowid)."""
    out = {}
    for cut, curva in db.execute("SELECT cut,forecast FROM live_issue WHERE day=? ORDER BY issued,rowid", (str(dia),)):
        try:
            out[int(cut)] = json.loads(curva)
        except (TypeError, ValueError):
            continue
    return out


def errores_dia(db, dia):
    """Errores crudos del día: listas de «siguiente», «programa» (absoluto) y «hoy»."""
    from operacion_api import cierres_de
    cierres = cierres_de(db, dia, plan={})   # plan={} evita leer el programa vigente: no se usa aquí
    reales = {int(h): c["real"] for h, c in cierres.items() if _num(c.get("real"))}
    programas = {int(h): (c.get("programa") or {}).get("local") for h, c in cierres.items()}
    curvas = emisiones(db, dia)
    siguiente, programa, hoy = [], [], []
    for h in sorted(reales):
        curva = curvas.get(h)
        if curva and _num(curva[0]) and _num(programas.get(h)):
            siguiente.append(curva[0] - reales[h])
            programa.append(abs(programas[h] - reales[h]))
    for c, curva in sorted(curvas.items()):
        for k, v in enumerate(curva or []):
            h = c + k
            if h in reales and _num(v):
                hoy.append(v - reales[h])
    return siguiente, programa, hoy


def resumen_dia(dia, siguiente, programa, hoy):
    return dict(dia=str(dia), horas=len(siguiente),
                mae_siguiente=_r(_media([abs(e) for e in siguiente])), sesgo_siguiente=_r(_media(siguiente)),
                mae_programa=_r(_media(programa)), n_hoy=len(hoy),
                mae_hoy=_r(_media([abs(e) for e in hoy])), sesgo_hoy=_r(_media(hoy)),
                completo=len(siguiente) >= MIN_HORAS_DIA)


def calendario(hoy):
    """Última fecha del calendario de feriados y aviso si quedan menos de AVISO_CALENDARIO_DIAS días."""
    try:
        dias = json.loads((ROOT / "models" / "feriados.json").read_text(encoding="utf8"))["dias"]
        ultima = max(date.fromisoformat(d) for d in dias)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        return dict(ultima_fecha=None, dias_restantes=None,
                    aviso=f"No se pudo leer el calendario de feriados (models/feriados.json): {exc}")
    restantes = (ultima - hoy).days
    aviso = None
    if restantes < AVISO_CALENDARIO_DIAS:
        aviso = (f"El calendario de feriados termina el {ultima.isoformat()} (quedan {restantes} días): "
                 "agregue el año siguiente en models/feriados.json.")
    return dict(ultima_fecha=ultima.isoformat(), dias_restantes=restantes, aviso=aviso)


def deriva(db, hoy, dias=DIAS_DERIVA, hoy_real=None):
    """Informe de deriva de la ventana [hoy − dias, hoy − 1] leyendo solo la base ``db``. ``hoy`` es el fin
    exclusivo de la ventana; el aviso del calendario se mide desde ``hoy_real`` (por omisión, ``hoy``)."""
    fechas = [hoy - timedelta(days=k) for k in range(dias, 0, -1)]   # cronológico, termina ayer
    por_dia, sig, prog, hy = [], [], [], []
    for d in fechas:
        s, p, h = errores_dia(db, d)
        fila = resumen_dia(d, s, p, h)
        por_dia.append(fila)
        if fila["completo"]:
            sig += s
            prog += p
            hy += h
    completos = sum(f["completo"] for f in por_dia)
    resumen = dict(dias_completos=completos, horas_siguiente=len(sig), n_hoy=len(hy),
                   sesgo_hoy=_r(_media(hy)), mae_hoy=_r(_media([abs(e) for e in hy])),
                   mae_siguiente=_r(_media([abs(e) for e in sig])), mae_programa=_r(_media(prog)))
    motivos = []
    # Sin la ventana entera completa no se juzga: un hueco de datos no es deriva.
    if completos == dias:
        sesgo, mae_s, mae_p = _media(hy), _media([abs(e) for e in sig]), _media(prog)
        if sesgo is not None and abs(sesgo) > UMBRAL_SESGO_MW:
            signo = "sobrestima" if sesgo > 0 else "subestima"
            motivos.append(f"Sesgo sostenido: en {dias} días el pronóstico del día {signo} la demanda en "
                           f"{abs(sesgo):.1f} MW en promedio (umbral {UMBRAL_SESGO_MW:.0f} MW).")
        if mae_s is not None and mae_p is not None and mae_s > mae_p:
            motivos.append(f"El pronóstico de la hora siguiente (MAE {mae_s:.1f} MW) es peor que el programa "
                           f"del AMM (MAE {mae_p:.1f} MW) en {dias} días.")
    return dict(
        ventana=dict(desde=str(fechas[0]), hasta=str(fechas[-1]), dias=dias),
        umbrales=dict(sesgo_mw=UMBRAL_SESGO_MW, min_horas_dia=MIN_HORAS_DIA,
                      aviso_calendario_dias=AVISO_CALENDARIO_DIAS),
        dias=por_dia, resumen=resumen, alarma=bool(motivos), motivos=motivos, calendario=calendario(hoy_real or hoy))


@router.get("/api/modelos/deriva", summary="Monitor de deriva del pronóstico oficial frente al cierre horario")
def api_deriva(dias: int = Query(DIAS_DERIVA, ge=1, le=MAX_DIAS,
                                 description="Días completos a evaluar, del día anterior a «hasta» hacia atrás"),
               hasta: date | None = Query(None, description="Fin exclusivo de la ventana (por omisión, hoy en "
                                                            "Guatemala)")):
    hoy = _ahora().date()
    if hasta is not None and hasta > hoy:
        raise HTTPException(422, f"hasta={hasta} es futuro (hoy {hoy} en Guatemala)")
    from service import connect
    with connect() as db:
        return deriva(db, hasta or hoy, dias, hoy_real=hoy)
