# Airflow: cierre horario de Pulso (F4)

El DAG `pulso_cierre_horario` cierra cada hora del SNI a las **HH:05 de Guatemala** (GT, UTC-6
fija). No contiene lógica de negocio: llama, en orden, a cinco etapas idempotentes del servicio
Pulso y deja que el servicio persista, deduplique y genere el reporte. Por eso un cierre válido
produce su reporte aunque nadie tenga el tablero abierto, y repetir un run no duplica nada.

```
recuperar ──(all_done)──> observar ──> pronosticar ──> reportar ──> entregar
                              └──────────────(all_done + exige observar)──┘
```

| Archivo | Contenido |
|---|---|
| `dags/pulso_cierre_horario.py` | DAG (Airflow 3.x; compatible con 2.x por import alternativo) |
| `dags/pulso_cliente.py` | HTTP con `urllib` y cálculo de la hora; no importa Airflow (probado en `test_dag_airflow.py`) |
| `dags/.airflowignore` | Evita que el procesador de DAGs parsee el cliente como DAG |
| `dags/pulso_reentrenamiento.py` | DAG de reentrenamiento (F7d): 03:30 GT, **nace pausado**; decide si toca el reentrenamiento mensual (día 11) o por deriva y llama al servicio `entrenador` (`http://entrenador:8002`). Detalle en [docs/F7d_reentrenamiento.md](../docs/F7d_reentrenamiento.md) |
| `dags/reentrenamiento_cliente.py` | Cliente HTTP de ese DAG y regla de decisión; no importa Airflow (probado en `test_dag_reentrenamiento.py`) |

## Arranque

```bash
cp .env.example .env              # opcional: solo para WhatsApp, OpenRouter, tokens o cambiar el usuario
docker compose up -d --build      # mlflow -> modelos -> pulso (healthcheck) -> airflow
docker compose ps                 # airflow debe quedar "healthy"
```

- Interfaz: <http://localhost:8080> (solo escucha en 127.0.0.1). Usuario y clave: los de `.env`
  (por defecto de desarrollo `admin` / `pulso-dev`, documentados en `.env.example`; no son secretos).
- Imagen fijada: `apache/airflow:3.3.2-python3.12`, `airflow standalone` (api-server, scheduler,
  dag-processor y triggerer en un contenedor) con SQLite y `LocalExecutor`. El estado vive en el
  volumen `airflow`; la carpeta `airflow/dags` se monta de solo lectura.
- El DAG se activa al crearse (`AIRFLOW__CORE__DAGS_ARE_PAUSED_AT_CREATION=false`) y tiene
  `catchup=False`: al arrancar no recorre todas las horas pasadas, pero Airflow 3 sí crea el run
  del último intervalo ya vencido: el primer cierre (la hora anterior al último HH:05) corre en
  cuanto Airflow queda listo, unos 40 s después del `up` con las imágenes ya construidas (44 s en
  la prueba de clon limpio de F7). Desde ahí corre cada HH:05.
- `.env` es opcional: sin él, Compose arranca igual (`env_file` con `required: false`) y el
  usuario de Airflow queda en `admin` / `pulso-dev`.
- El servicio `pulso` corre con `PULSO_CIERRE_INTERNO=false`: el cierre lo dispara Airflow y no
  el planificador interno (evita dos disparadores para el mismo cierre).

Comprobaciones útiles:

```bash
docker compose exec airflow airflow dags list
docker compose exec airflow airflow dags list-import-errors
docker compose exec airflow airflow tasks states-for-dag-run pulso_cierre_horario <run_id>
# Ejecutar un cierre concreto sin esperar al planificador (08:05 GT -> cierre de la hora 07):
docker compose exec airflow airflow dags test pulso_cierre_horario 2026-12-04T08:05:00-06:00
```

## Qué hora cierra cada run

La hora es el **inicio del intervalo cerrado en GT**, formato `AAAA-MM-DDTHH`, y se deriva del
instante programado del run (nunca del reloj de la tarea): se lleva a GT, se trunca a la hora y
se resta 1 h. El run de las 08:05 cierra `2026-12-04T07`; el de las 00:05 del 05/12 cierra
`2026-12-04T23`. Un reintento a las 08:40 pertenece al mismo run y apunta al mismo cierre.
En Airflow 3 (`CronTriggerTimetable`) el instante es `data_interval_end` = `logical_date` =
`run_after`; en 2.x es `data_interval_end` (allí `logical_date` es el inicio del intervalo).

## Etapas

Cada tarea hace `POST {PULSO_URL}/api/cierre/{etapa}?hora=AAAA-MM-DDTHH` (`PULSO_URL`, por
defecto `http://pulso:8000`; tiempo límite `PULSO_TIMEOUT`, 240 s).

| Tarea | Qué pide al servicio | Si falla tras reintentos |
|---|---|---|
| `recuperar` | Un ciclo de recuperación del AMM (programa y posdespacho faltantes) | No bloquea: `observar` corre igual (`all_done`), porque la medición en vivo no depende del posdespacho |
| `observar` | DEM SNI de la hora y programa vigente (refresca aunque haya caché); registra el clima del cierre sin exigirlo | Bloquea `pronosticar` y `reportar` |
| `pronosticar` | Emisión en vivo del corte hora+1; 409 mientras falte el clima del cierre (si ya pasó ese corte responde `omitido`) | No impide el reporte: `reportar` usa `all_done` y solo exige `observar`. Desde HH:20 un 409 falla sin más reintentos, para que `reportar` no espere hasta HH+1 |
| `reportar` | Congela el cierre en tabla inmutable y genera reporte, alerta observada y aviso anticipado | `entregar` no corre |
| `entregar` | Encola o envía los mensajes, deduplicados por (tipo, día, hora, destinatario) | Queda la incidencia; el reporte ya está guardado |

Si `observar` no terminó, `reportar` falla sin llamar al servicio y el run queda **fallido**
(no «exitoso» con tareas omitidas), con una incidencia que dice que esa hora no tuvo reporte.

## Reintentos e incidencias

| Respuesta del servicio | Resultado de la tarea |
|---|---|
| 200 `ok` / `ya_hecho` / `omitido` | Éxito (repetirla no duplica nada) |
| 409 `pendiente` (`faltan: [...]`) | Excepción → reintento: el AMM aún no publica la hora o falta otro insumo |
| 422 (hora mal formada o futura) u otro 4xx | `AirflowFailException`: falla sin reintentar |
| 5xx, 408/429, red, tiempo agotado o 200 sin estado terminal | Excepción → reintento |

- `observar`: 30 reintentos cada minuto (`retries=30`, `retry_delay=1 min`), para reportar en cuanto
  el AMM publica el DEM SNI de la hora cerrada; el último intento ocurre hacia HH:35 (hasta cerca de
  HH:45 si antes `recuperar` agotó sus reintentos). Las demás etapas: `retries=6`, `retry_delay=5 min`
  (último intento hacia HH:35; `recuperar`, 2). Detalle y medición previa en
  [F7b](../docs/F7b_hora_amm_y_cierre_al_minuto.md). `pronosticar` tiene además un plazo: desde
  HH:20 un 409 termina la tarea con `AirflowFailException` (incidencia) y `reportar` sale enseguida;
  el aviso anticipado de esas horas lo cubre la emisión del corte siguiente. Un reporte es tardío
  (mensajes `omitido_tardio`) solo si se genera desde HH+1:05 del run siguiente. `recuperar` usa 2
  reintentos porque `amm_recuperacion` ya mantiene su propia cola persistente (reintenta cada
  300 s) y esperar más solo retrasaría el reporte.
- `max_active_runs=1` y `execution_timeout=10 min` por intento.
- Al agotar los reintentos (o ante un 422), `on_failure_callback` llama
  `POST /api/cierre/incidencia?hora=…&etapa=…&mensaje=…`. Si el servicio no responde, la
  incidencia queda en el log de la tarea.
- Para repetir un cierre a mano: «Clear» de la tarea o del run en la interfaz; el servicio
  responde `ya_hecho` en lo ya resuelto y continúa lo pendiente. Una hora que quedó sin reporte
  la retoma sola la etapa `recuperar` de los runs siguientes (barrido de las últimas 24 h).
- En un run manual («Trigger DAG») la hora se toma del instante del disparo (`run_after` o
  `logical_date`), no de `data_interval_end`, que en 2.x se alinea al cron anterior.
- Si `PULSO_CIERRE_TOKEN` está definido (en `.env`; Compose lo pasa a ambos contenedores), cada
  POST lleva la cabecera `X-Pulso-Token`.

## Sin Docker: planificador interno

Sin Airflow, el propio servicio puede disparar el cierre a las HH:05 GT con el mismo código de
etapas:

```bash
# .env (o variables de entorno)
PULSO_CIERRE_INTERNO=true
.venv/Scripts/python.exe -m uvicorn service:app --port 8000
```

No actives a la vez el planificador interno y Airflow sobre la misma base: sería redundante
(las etapas son idempotentes, pero habría dos disparadores e incidencias duplicadas).
Las etapas también se pueden invocar a mano, por ejemplo:

```bash
curl -X POST "http://localhost:8000/api/cierre/observar?hora=2026-12-04T07"   # con token: -H "X-Pulso-Token: …"
curl "http://localhost:8000/api/cierre/2026-12-04T07"
```

## Pruebas

```bash
.venv/Scripts/python.exe -m unittest test_dag_airflow   # sin Airflow instalado y sin red
```

Validan `hora_de_cierre` (08:05 → T07, medianoche → día anterior T23, reintento del mismo run),
la clasificación de respuestas 200/409/422/500/red con `urlopen` parcheado y, con módulos
`airflow`/`pendulum` falsos, el `dag_id`, el cron, la zona, `catchup`, los reintentos, el orden
de tareas, las reglas de disparo, el plazo de `pronosticar`, los runs manuales y la cabecera
`X-Pulso-Token`.
