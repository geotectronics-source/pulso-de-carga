"""DAG pulso_cierre_horario: cierre de cada hora del SNI a las HH:05 de Guatemala.

Cinco etapas en cadena que llaman al servicio Pulso (POST /api/cierre/{etapa}?hora=...):
recuperar -> observar -> pronosticar -> reportar -> entregar. Toda la lógica HTTP y el
cálculo de la hora viven en pulso_cliente.py (probado sin el orquestador). Cada etapa es
idempotente en el servicio: un reintento o un segundo run del mismo cierre no duplica.

observar reintenta cada minuto (de HH:05 a HH:35): el AMM publica el DEM SNI de la hora cerrada
entre HH:05 y HH:10, y el reporte debe salir en cuanto esté. El tablero se actualiza antes del
reporte: pronosticar (emisión del corte para la pestaña Pronóstico) corre antes de reportar y
entregar.
"""
import logging
import os
import sys
from datetime import timedelta

import pendulum

# El cliente vive junto al DAG; se asegura su importación aunque el proceso que parsea o
# ejecuta la tarea no haya puesto la carpeta de DAGs en sys.path.
_AQUI = os.path.dirname(os.path.abspath(__file__))
if _AQUI not in sys.path:
    sys.path.insert(0, _AQUI)

try:  # Airflow 3.x
    from airflow.sdk import dag, task
    from airflow.sdk.exceptions import AirflowFailException
except ImportError:  # Airflow 2.x
    from airflow.decorators import dag, task
    from airflow.exceptions import AirflowFailException

from pulso_cliente import (Pendiente, Rechazado, ejecutar_etapa, hora_de_cierre, instante_programado,
                           registrar_incidencia, reloj)

log = logging.getLogger(__name__)
ZONA = "America/Guatemala"
# pronosticar deja de reintentar 15 min después del instante programado (HH:20): reportar espera a
# pronosticar (necesita su emisión para el aviso anticipado) y no debe quedar retenido hasta HH+1.
PLAZO_PRONOSTICO = timedelta(minutes=15)
# observar reintenta cada minuto: el AMM publica el DEM SNI de la hora cerrada entre HH:05 y HH:10 y
# así el reporte sale al minuto siguiente. 30 reintentos dejan el último intento hacia HH:35, como
# antes con 6 × 5 min (la incidencia y el barrido de huecos conservan su significado).
REINTENTOS_OBSERVAR = 30
ESPERA_OBSERVAR = timedelta(minutes=1)


def _hora(contexto):
    # Derivada del instante programado del run, nunca del reloj: los reintentos van al mismo cierre.
    return hora_de_cierre(instante_programado(contexto))


def _incidencia(contexto):
    """on_failure_callback: solo se invoca al agotar los reintentos (o ante un 422)."""
    ti = contexto.get("task_instance") or contexto.get("ti")
    etapa = getattr(ti, "task_id", "desconocida")
    try:
        hora = _hora(contexto)
    except Exception:
        hora = ""
    mensaje = str(contexto.get("exception") or "Falló tras agotar los reintentos")
    if not registrar_incidencia(etapa, hora, mensaje):
        log.error("No se pudo registrar la incidencia de %s %s: %s", etapa, hora, mensaje)


def _etapa(etapa, contexto, plazo=None):
    hora = _hora(contexto)
    try:
        resultado = ejecutar_etapa(etapa, hora)
    except Rechazado as e:  # 422/4xx: reintentar no cambia nada
        raise AirflowFailException(str(e)) from e
    except Pendiente as e:
        limite = instante_programado(contexto) + plazo if plazo else None
        if limite is not None and reloj() >= limite:
            raise AirflowFailException(f"{e} · sin más reintentos: el plazo de {etapa} venció a las "
                                       f"{limite.astimezone(reloj().tzinfo):%H:%M} GT") from e
        raise
    # Pendiente (409) y Transitorio (5xx/red) se propagan: el orquestador reintenta.
    log.info("Cierre %s · %s: %s", hora, etapa, resultado.get("estado"))
    return resultado


@dag(
    dag_id="pulso_cierre_horario",
    schedule="5 * * * *",
    start_date=pendulum.datetime(2026, 12, 1, tz=ZONA),
    catchup=False,
    max_active_runs=1,
    default_args={
        "owner": "pulso",
        "retries": 6,  # 6 × 5 min para las demás etapas (observar: 30 × 1 min); último intento hacia HH:35
        "retry_delay": timedelta(minutes=5),
        "execution_timeout": timedelta(minutes=10),
        "on_failure_callback": _incidencia,
    },
    tags=["pulso", "cierre"],
    doc_md=__doc__,
)
def pulso_cierre_horario():
    # recuperar tiene su propia cola persistente que reintenta cada 300 s; aquí bastan
    # 2 reintentos para no retrasar el reporte, que no depende del posdespacho.
    @task(task_id="recuperar", retries=2)
    def recuperar(**contexto):
        return _etapa("recuperar", contexto)

    # all_done: corre aunque recuperar haya fallado (la medición en vivo no depende de él).
    # Reintenta cada minuto hasta HH:35; sin plazo propio (la incidencia sale al agotar reintentos).
    @task(task_id="observar", trigger_rule="all_done", retries=REINTENTOS_OBSERVAR, retry_delay=ESPERA_OBSERVAR)
    def observar(**contexto):
        return _etapa("observar", contexto)

    @task(task_id="pronosticar")
    def pronosticar(**contexto):
        return _etapa("pronosticar", contexto, plazo=PLAZO_PRONOSTICO)

    # all_done + comprobación explícita: el reporte exige observar, pero no que pronosticar
    # haya salido bien (un cierre válido debe producir su reporte). Si observar no terminó,
    # reportar falla sin llamar al servicio: el run queda fallido (no «exitoso» con hojas
    # omitidas) y la incidencia deja constancia de que esa hora no tuvo reporte.
    @task(task_id="reportar", trigger_rule="all_done")
    def reportar(**contexto):
        ti = contexto.get("task_instance") or contexto.get("ti")
        if not ti.xcom_pull(task_ids="observar"):
            raise AirflowFailException(f"Sin reporte del cierre {_hora(contexto)}: observar no terminó")
        return _etapa("reportar", contexto)

    @task(task_id="entregar")
    def entregar(**contexto):
        return _etapa("entregar", contexto)

    r, o, p, rep, e = recuperar(), observar(), pronosticar(), reportar(), entregar()
    r >> o >> p >> rep >> e
    o >> rep


pulso_cierre_horario()
