"""DAG pulso_reentrenamiento: política de reentrenamiento de los modelos de Pulso (03:30 GT diario).

Dos tareas que llaman a servicios HTTP (toda la lógica vive en reentrenamiento_cliente.py, probado
sin el orquestador):

- evaluar: lee el monitor de deriva del servicio operativo y el estado del entrenador, y decide.
  Toca el reentrenamiento **mensual** desde el día 11 (corte el día 1 del mes: los posdespachos del
  mes anterior ya son firmes) si aún no hay una corrida mensual terminada de ese mes; si no, toca
  uno **por deriva** si el monitor da alarma en los 7 días firmes anteriores al corte (corte = hoy − 11)
  y no hubo ninguna corrida en los últimos 14 días. Si no
  toca nada, la tarea se omite y el run termina sin reentrenar.
- reentrenar: POST al entrenador. Reajusta la misma especificación con los datos firmes, compara el
  candidato con el modelo operativo y, si no es peor, lo registra en MLflow con alias «candidato».
  Si faltan datos firmes o hay otro entrenamiento en curso (409) o el servicio falla, reintenta cada
  30 min (6 veces); una solicitud rechazada (4xx) falla sin reintento.

El paso a «operativo» nunca lo hace este DAG: lo decide una persona con
`python registro_mlflow.py promover --modelos ...`.

Nace **pausado**: hay que despausarlo a propósito cuando el entrenador esté desplegado.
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
    from airflow.sdk.exceptions import AirflowFailException, AirflowSkipException
except ImportError:  # Airflow 2.x
    from airflow.decorators import dag, task
    from airflow.exceptions import AirflowFailException, AirflowSkipException

from reentrenamiento_cliente import (Rechazado, corte_deriva, decidir, dia_programado, estado_entrenador,
                                     obtener_deriva, reentrenar)

log = logging.getLogger(__name__)
ZONA = "America/Guatemala"
REINTENTOS_REENTRENAR = 6
ESPERA_REENTRENAR = timedelta(minutes=30)
LIMITE_REENTRENAR = timedelta(minutes=70)  # el POST espera hasta 60 min al entrenador


def _evaluar(contexto):
    hoy = dia_programado(contexto)
    try:
        deriva = obtener_deriva(hasta=corte_deriva(hoy))   # días que el reentrenamiento sí ve
    except Exception as e:  # sin monitor de deriva el mensual sigue su curso
        log.warning("Monitor de deriva no disponible (%s): solo se evalúa el reentrenamiento mensual", e)
        deriva = None
    estado = estado_entrenador()  # sin estado no se puede decidir: el error se propaga y se reintenta
    decision = decidir(hoy, deriva, estado.get("corridas", []))
    if decision is None:
        motivos = "; ".join(map(str, (deriva or {}).get("motivos") or [])) or "sin alarma"
        raise AirflowSkipException(f"{hoy}: no toca reentrenar (deriva: {motivos})")
    log.info("%s: toca reentrenar · %s", hoy, decision)
    return decision


def _reentrenar(contexto):
    ti = contexto.get("task_instance") or contexto.get("ti")
    decision = ti.xcom_pull(task_ids="evaluar")
    if not isinstance(decision, dict) or not decision.get("motivo"):
        raise AirflowFailException(f"evaluar no dejó una decisión válida: {decision!r}")
    try:
        resultado = reentrenar(decision["motivo"], decision.get("corte"))
    except Rechazado as e:  # 4xx: reintentar no cambia nada
        raise AirflowFailException(str(e)) from e
    # Pendiente (409: datos no firmes o entrenamiento en curso) y Transitorio (5xx/red) se
    # propagan: el orquestador reintenta.
    log.info("Reentrenamiento %s: %s · decisiones %s", decision, resultado.get("estado"),
             resultado.get("decisiones"))
    return resultado


@dag(
    dag_id="pulso_reentrenamiento",
    schedule="30 3 * * *",
    start_date=pendulum.datetime(2026, 12, 1, tz=ZONA),
    catchup=False,
    max_active_runs=1,
    is_paused_upon_creation=True,
    default_args={"owner": "pulso", "retries": 0},
    tags=["pulso", "modelos"],
    doc_md=__doc__,
)
def pulso_reentrenamiento():
    # Reintentos cortos solo para fallos de red al leer el estado del entrenador.
    @task(task_id="evaluar", retries=3, retry_delay=timedelta(minutes=10),
          execution_timeout=timedelta(minutes=5))
    def evaluar(**contexto):
        return _evaluar(contexto)

    @task(task_id="reentrenar", retries=REINTENTOS_REENTRENAR, retry_delay=ESPERA_REENTRENAR,
          execution_timeout=LIMITE_REENTRENAR)
    def reentrenar_modelos(**contexto):
        return _reentrenar(contexto)

    evaluar() >> reentrenar_modelos()


pulso_reentrenamiento()
