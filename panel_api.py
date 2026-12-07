"""Lecturas de detalle para el tablero (F6b). Todas son de solo lectura: no cambian la curva oficial,
los cierres, las alertas ni los reportes.

* ``GET /api/modelos/desempeno``: error de cada comparador y retador frente a la curva oficial en las
  horas ya cerradas de las jornadas en vivo, con el avance del criterio de promoción.
* ``GET /api/modelos/banda``: percentiles del error de la Ridge por horizonte
  (``models/banda_error.json``, de ``entrenamiento/banda_error.py``) para dibujar la banda del 80 %.
* ``GET /api/desvios/mapa``: desvío real frente al programa por día y hora. Las horas congeladas usan el
  programa al cierre (la cifra del reporte); las anteriores al cierre horario, el histórico.
"""
from __future__ import annotations

import json
import math
from datetime import date, timedelta

from fastapi import APIRouter, HTTPException, Query

import ridge_v2
from engine import ROOT

router = APIRouter()
BANDA = ROOT / "models" / "banda_error.json"
ESCENARIOS = {"siguiente": "Siguiente hora", "hoy": "Resto de hoy", "manana_programa": "Mañana con programa"}
UMBRAL_OFICIAL_PCT = 5.0
DIAS_MAPA, MAX_DIAS_MAPA = 28, 92
DIAS_SEMANA = ("lunes", "martes", "miércoles", "jueves", "viernes", "sábado", "domingo")


def _num(v) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


def _resumen(sumas: dict) -> dict:
    """Como ``ridge_v2.resumen``, con el nombre neutro ``mae_modelo_mw`` (no todos están en sombra)."""
    out = {}
    for scope, s in sumas.items():
        n = s["n"]
        out[scope] = dict(n=n, mae_oficial_mw=round(s["oficial"] / n, 2) if n else None,
                          mae_modelo_mw=round(s["sombra"] / n, 2) if n else None,
                          diferencia_mw=round((s["sombra"] - s["oficial"]) / n, 2) if n else None)
    return out


def desempeno(states: dict, vivos: list, papeles: dict, candidatos=()) -> list:
    """Una fila por modelo de ``papeles`` ({nombre: papel}) con su error frente a la curva oficial en las
    jornadas de ``vivos``. Los dos se miden en los mismos pares: horas ya cerradas con las dos curvas.
    ``criterio`` solo para los ``candidatos`` a curva oficial (``ridge_v2.criterio``)."""
    filas = []
    for nombre, papel in papeles.items():
        total = {s: dict(n=0, oficial=0.0, sombra=0.0) for s in ESCENARIOS}
        crudas, por_dia = {}, {}
        for dia in vivos:
            # En vivo, el real de mañana es el congelado del AMM (service.siguiente_de), no una jornada API.
            siguiente = states[dia].get("siguiente_amm") or states.get(str(date.fromisoformat(dia) + timedelta(days=1)))
            sumas = crudas[dia] = ridge_v2.evaluar(states[dia], siguiente, nombre)
            if any(s["n"] for s in sumas.values()):
                por_dia[dia] = _resumen(sumas)
            for scope, s in sumas.items():
                for k in total[scope]:
                    total[scope][k] += s[k]
        filas.append(dict(nombre=nombre, papel=papel, acumulado=_resumen(total), por_dia=por_dia,
                          criterio=ridge_v2.criterio(crudas) if nombre in candidatos else None))
    return filas


def mapa_desvios(cierres_del_dia, historico, hasta: date, dias: int) -> dict:
    """Desvío (real − programa) / programa en % por día y hora, de ``hasta`` hacia atrás.

    ``cierres_del_dia(d)`` devuelve las horas congeladas ({"H": {"real", "programa": {"local"},
    "desvio_pct", "alerta"}}) e ``historico(d)`` un par (reales, programas) de 24 valores o ``None``.
    Una hora congelada manda sobre el histórico: es la cifra que salió en el reporte."""
    filas = []
    for k in range(dias - 1, -1, -1):
        d = hasta - timedelta(days=k)
        cierres = cierres_del_dia(d) or {}
        reales, programas = historico(d) or (None, None)
        real, programa, desvio, cerrada, alerta = ([None] * 24 for _ in range(5))
        for h in range(24):
            c = cierres.get(str(h))
            if c and _num(c.get("real")) and _num((c.get("programa") or {}).get("local")) and c["programa"]["local"] > 0:
                real[h], programa[h], cerrada[h] = c["real"], c["programa"]["local"], True
                desvio[h] = c["desvio_pct"] if _num(c.get("desvio_pct")) else None
                alerta[h] = bool(c.get("alerta"))
            elif reales and programas and _num(reales[h]) and _num(programas[h]) and programas[h] > 0:
                real[h], programa[h], cerrada[h] = reales[h], programas[h], False
            if real[h] is not None and desvio[h] is None:
                desvio[h] = round((real[h] - programa[h]) * 100 / programa[h], 2)
            if real[h] is not None and alerta[h] is None:
                alerta[h] = abs(real[h] - programa[h]) * 100 - programa[h] * UMBRAL_OFICIAL_PCT > 1e-7
        con_dato = [c for c, r in zip(cerrada, real) if r is not None]
        fuente = "sin datos" if not con_dato else "cierre" if all(con_dato) else "histórico" if not any(con_dato) else "mixto"
        filas.append(dict(dia=str(d), dia_semana=DIAS_SEMANA[d.weekday()], fuente=fuente, horas=len(con_dato),
                          desvio_pct=desvio, real=real, programa=programa, cerrada=cerrada, alerta=alerta))
    return dict(desde=filas[0]["dia"], hasta=str(hasta), umbral_oficial_pct=UMBRAL_OFICIAL_PCT, dias=filas,
                nota="Horas con cierre: programa al cierre y desvío del reporte. Las demás: real y programa del "
                     "histórico. El aviso oficial es de más de 5 %.")


@router.get("/api/modelos/desempeno", summary="Error en vivo de cada modelo frente a la curva oficial")
def api_desempeno():
    """Solo jornadas en vivo del AMM. Es evidencia para decidir, no una decisión: nada se promueve solo."""
    import service
    with service.connect() as db:
        states, vivos = service.jornadas_evaluables(db)
    modelos = service.versiones()
    papeles = {n: "comparador a la vista" for n in modelos["comparadores"]}
    papeles.update({n: "retador en sombra" for n in modelos["retadores"]})
    return dict(oficial=modelos["oficial"], escenarios=ESCENARIOS, jornadas_en_vivo=vivos,
                minimo_jornadas=ridge_v2.MIN_JORNADAS, minimo_cortes_por_jornada=ridge_v2.MIN_CORTES_JORNADA,
                modelos=desempeno(states, vivos, papeles, service.EVALUABLES),
                nota="Diferencia negativa: el modelo tuvo menos error que la curva oficial en las mismas horas.")


@router.get("/api/modelos/banda", summary="Percentiles del error del pronóstico oficial por horizonte")
def api_banda():
    """``{"disponible": false}`` si el archivo no está: el tablero dibuja la curva sin banda."""
    try:
        return dict(json.loads(BANDA.read_text(encoding="utf8")), disponible=True)
    except (OSError, ValueError):
        return dict(disponible=False)


@router.get("/api/desvios/mapa", summary="Desvío real frente al programa por día y hora")
def api_mapa(dias: int = Query(DIAS_MAPA, ge=1, le=MAX_DIAS_MAPA, description="Días a mostrar, contando «hasta»"),
             hasta: date | None = Query(None, description="Último día (por omisión, hoy en Guatemala)")):
    import service
    from amm_recuperacion import programa_amm, real_amm
    from deriva import _ahora
    from operacion_api import cierres_de
    hoy = _ahora().date()
    if hasta is not None and hasta > hoy:
        raise HTTPException(422, f"hasta={hasta} es futuro (hoy {hoy} en Guatemala)")
    if (hasta or hoy).toordinal() < dias:                 # el primer día del mapa caería antes del 0001-01-01
        raise HTTPException(422, f"Con dias={dias}, el mapa hasta {hasta or hoy} empezaría antes del 0001-01-01")
    with service.connect() as db:
        def historico(d):
            try:
                reales = service.archive().get(str(d)) or real_amm(d, db)
                programas = service.program_archive().get(str(d)) or programa_amm(d, db)
            except Exception:                      # una fecha sin respaldo no tumba el mapa
                return None
            return (reales, programas) if reales and programas else None
        return mapa_desvios(lambda d: cierres_de(db, d, plan={}), historico, hasta or hoy, dias)
