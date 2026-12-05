# F4 · Cierre horario con Airflow, reporte de 8 cuadros, alertas y WhatsApp simulado

Fecha: 04/12/2026, hora de Guatemala (UTC-6). Continúa F3: la cola de recuperación del AMM ya trae los archivos sola. F4 cumple el paso 3 de los requisitos: **cada hora, con el navegador cerrado, el sistema cierra la hora anterior, la congela, emite el pronóstico, escribe un reporte fijo y lo entrega**. Repetir cualquier paso no puede duplicar nada.

## 1. La idea en una frase

Airflow decide **cuándo** (HH:05 GT, con reintentos), y el servicio Pulso decide **qué** (validar, congelar, calcular, escribir). Entre ambos hay un contrato HTTP pequeño e idempotente. Airflow no toca la base y el servicio no depende de Airflow: sin Airflow, el planificador interno opcional ejecuta las mismas etapas.

```
Airflow (5 * * * *, America/Guatemala)
   │  POST /api/cierre/{etapa}?hora=AAAA-MM-DDTHH
   ▼
recuperar ─► observar ─► pronosticar ─► reportar ─► entregar
 (cola AMM)  (congela)   (emisión del   (8 cuadros, (WhatsApp
                          corte h+1)    alerta, aviso) simulado)
```

## 2. Contrato HTTP

| Llamada | Respuesta |
|---|---|
| `POST /api/cierre/{etapa}?hora=` | `200 {estado: ok \| ya_hecho \| omitido}`; `409 pendiente` con `faltan` (Airflow reintenta); `422` hora mal formada o intervalo aún abierto (no se reintenta); `403` sin token u origen ajeno |
| `POST /api/cierre/incidencia?hora=&etapa=&mensaje=` | La registra Airflow al agotar reintentos |
| `GET /api/cierre/{hora}` | Etapas, cierre congelado, reporte, avisos, mensajes e incidencias |
| `GET /api/reportes/{dia}`, `GET /api/mensajes?dia=` | Archivo del día |
| `GET/POST /api/whatsapp/webhook` | Verificación y estados de entrega de Meta (firma HMAC obligatoria) |

`hora` es el **inicio del intervalo cerrado**: la ejecución de las 08:05 cierra `T07` (07:00–08:00), y la de las 00:05 cierra el `T23` del día anterior. El AMM numera esa misma hora por su final: `T07` es su «hora 8» (período 07:01–08:00 del despacho diario). Desde F7b los textos para personas muestran las dos cosas, «Hora 8 · 07:00–08:00 GT», y `GET /api/cierre/{hora}` agrega `hora_amm` y `etiqueta` junto a `intervalo`, que no cambia ([F7b](F7b_hora_amm_y_cierre_al_minuto.md)).

## 3. Paso a paso de lo realizado

**Paso 1. Las cinco etapas (`cierre_horario.py`).**

| Etapa | Qué hace | Si falta algo |
|---|---|---|
| `recuperar` | Un ciclo de la cola del AMM (F3) y un barrido de horas sin reporte de las últimas 24 h | Nunca bloquea; su incidencia no impide reportar |
| `observar` | Lee el DEM SNI, las 7 tecnologías, la interconexión y el programa DEM/Local, y **congela** la hora en la tabla `cierre` con fuente, archivo, versión y huella | 409 hasta que el AMM publique; Airflow reintenta cada minuto hasta HH:35 (F7b); el clima no bloquea |
| `pronosticar` | Si es el corte h+1, ejecuta `make_live` con el mismo candado de la vista en vivo | Deja de reintentar a las HH:20; si el corte ya pasó, queda `omitido` con motivo y no inventa una emisión |
| `reportar` | Congela los 8 cuadros en el orden del tablero, calcula la alerta y el aviso anticipado y escribe el texto | Requiere `observar` |
| `entregar` | Crea un mensaje por (tipo, hora, destinatario): `simulado` si no hay WhatsApp configurado | Si Meta rechaza, registra una incidencia; nunca reenvía a ciegas |

**Paso 2. Idempotencia en tres capas.**
- Cada etapa terminada responde `ya_hecho`, guardado en la tabla `cierre_etapa`.
- Un candado por (hora, etapa) impide que Airflow y el planificador interno ejecuten la misma etapa a la vez.
- Claves únicas en la base: `UNIQUE(tipo, dia, hora, etapa, destinatario)` en `mensajes` y `(día, hora objetivo, tipo)` en `aviso`, con `INSERT OR IGNORE`. Unos triggers abortan cualquier `UPDATE` o `DELETE` sobre `cierre` y `reporte`: lo congelado es inmutable.

**Paso 3. El reporte fijo de 8 cuadros.** Lo genera una plantilla, sin LLM, a partir de los valores congelados:

```
Pulso · Reporte horario del SNI
Jornada 04/12/2026 · Hora 9 · 08:00–09:00 GT
1) Demanda local observada: 1,876.7 MW · DEM SNI · AMM
2) Demanda programada: 1,865.9 MW · PROGRAMA DEM/Local · WEB04122026.xlsx
3) Generación nacional: 1,845.1 MW · suma de 7 tecnologías · AMM
4) Interconexión observada: 31.6 MW · INTERCONEXIÓN · AMM
5) SER-I programado: 81.5 MW · programa diario
6) MEX-I programado: -120.0 MW · programa diario
7) Última máquina despachada: pendiente de selección
8) POE programado: 166.96 US$/MWh · LAS PALMAS 5
Desvío real vs programa: +0.58 % · dentro del margen de ±5 %
```

Este es el reporte real del cierre `2026-12-04T08`, con el encabezado que usan los reportes nuevos desde F7b. El reporte archivado ese día conserva el encabezado anterior, «Jornada 04/12/2026 · intervalo 08:00–09:00 GT»: las filas de `reporte` no se reescriben. La generación nacional se suma en el mismo orden que `dist/operacion.js`, así que coincide al decimal con el tablero.

**Paso 4. Alerta observada y aviso anticipado.**
- **Alerta:** usa `engine.breach`, la misma función del tablero, contra el programa vigente al cierre. Exige **superar** el 5 %: ±5.00 % exacto no alerta y ±5.01 % sí. El texto nunca imprime «+5.00 %» junto a una alerta; añade decimales hasta que el valor mostrado supere 5.
- **Aviso anticipado:** compara la última emisión del corte con el programa en las horas futuras de hoy. Envía un solo mensaje por cierre, con **solo las horas que no se habían avisado**. Si el texto aplanado pasa de 900 caracteres, agrupa horas consecutivas en tramos (Meta limita el parámetro a 1024).
- **Rótulos (F7b):** la alerta dice «Pulso · ALERTA de desvío · 04/12/2026 · Hora 9 · 08:00–09:00 GT», la incidencia «Pulso · Incidencia del cierre 04/12/2026 · Hora 9 · 08:00–09:00 GT», cada hora del aviso «Hora 19 · 18:00–19:00 GT: Pulso …» y un tramo agrupado «Horas 1–24 · 00:00–24:00 GT (24 h): …». Los rótulos más largos hacen que los tramos aparezcan antes.

**Paso 5. Una sola verdad.** `operacion_api.congelados()` superpone las horas congeladas a la lectura viva. Así `/api/operacion`, el tablero, `live_run`, el Excel y WhatsApp muestran el mismo DEM SNI aunque el AMM revise después la gráfica. La prueba e2e lo fuerza: el AMM sube 37 MW la hora 09 después del cierre, y las cinco vistas siguen mostrando el valor congelado.

**Paso 6. WhatsApp simulado con estados reales.**
- Sin `WA_ENABLED=true`, los mensajes quedan `simulado` para `simulado:coordinadores` y `simulado:gerentes`, y nada sale a la red.
- Con envío real, cada mensaje se reclama como `en_proceso` antes de llamar a Meta y luego pasa a `aceptado` (con su wamid), `entregado` o `leido` por el webhook (sin retroceder), `fallido` (4xx, o 429 tras 4 intentos) o `revisar` (5xx o tiempo agotado; nunca se reenvía solo).
- Hay plantilla por tipo (`WA_TEMPLATE_REPORTE`, `_ALERTA`, `_ANTICIPADO`, `_INCIDENCIA`). El webhook exige `WA_APP_SECRET` y valida `X-Hub-Signature-256` en tiempo constante.

**Paso 7. El DAG (`airflow/dags/`).**
- `pulso_cliente.py` guarda toda la lógica (hora de cierre, clasificación 200/409/422/5xx, incidencias) solo con la biblioteca estándar, para probarla sin Airflow.
- `pulso_cierre_horario.py`: cron `5 * * * *` en America/Guatemala, `catchup=False`, `max_active_runs=1` y `on_failure_callback` que registra la incidencia. Reintentos: `observar`, 30 reintentos cada minuto (hasta HH:35); el resto, 6 cada 5 min (`recuperar`, 2; `pronosticar` corta a las HH:20). Antes de F7b, `observar` también reintentaba cada 5 min, y en 25 cierres en vivo el reporte salía 10.2 min después del fin de la hora: el intento de las HH:05 siempre recibía 409 y el de las HH:10 salía bien.
- Reglas de disparo: `observar` y `reportar` usan `all_done`, para que un fallo de `recuperar` o `pronosticar` no impida el reporte; `entregar` exige `reportar`.
- **Tardío** se decide por el run, no por el reloj: una hora es tardía solo si ya empezó el run de la hora siguiente. Sus mensajes se archivan como `omitido_tardio` y no se envían.

**Paso 8. Compose.** Servicio `airflow` (imagen `apache/airflow:3.3.2-python3.12`, standalone, `127.0.0.1:8080`, DAGs montados de solo lectura) que depende de `pulso` sano. `restart: unless-stopped` y un healthcheck que falla si el scheduler cae. `PULSO_CIERRE_TOKEN`, opcional, protege los POST con la cabecera `X-Pulso-Token`.

## 4. Evidencia

| Prueba | Resultado |
|---|---|
| Suite completa (`test_e2e_cierre`, `test_cierre_horario`, `test_dag_airflow` y las anteriores) | **123 pruebas OK**, con red y con la red externa bloqueada |
| Jornada simulada 29/11 (`test_e2e_cierre`, DAG real + cliente real + servicio por HTTP) | 24 reportes, ninguno tardío; 60 mensajes únicos; 23 emisiones (el corte 05 no, por clima tardío); 2 incidencias esperadas; el mismo DEM SNI en cierre, reporte, WhatsApp, `/api/operacion`, `live_run`, `/api/pronostico` y el Excel generado con `dist/export.js` → `entrenamiento/auditoria/evidencia_cierre_simulado.json` |
| Escenarios de la simulación | Fuente tardía (409 a las 08:05, ok a las 08:10); versión V1 del programa de mañana reemitida a las 16:05; umbral ±5.00 / ±5.01 %; `recuperar` con 500 en sus tres intentos; reinicio del servicio a las 12:50; segundo intento completo «ya_hecho»; medianoche |
| Cierre en vivo `2026-12-04T08` (`entrenamiento/auditoria/cierre_vivo.py`) | Cinco etapas «ok» al primer intento con 14 consultas externas; reinicio y segundo intento: cinco «ya_hecho», sin duplicados → `evidencia_cierre_vivo.json` |
| Pila Docker completa (`docker compose up -d --build`: mlflow → modelos → pulso → airflow) | Todo sano; run de Airflow «success» con las cinco etapas en «ok», emisión del corte 9 y dos mensajes simulados |
| Run **programado** de las 10:05 GT (cierre `2026-12-04T09`) | A las 10:05 el AMM aún no publicaba la hora: `observar` respondió 409. Airflow reintentó y a las 10:10 todo salió «ok», sin incidencias. Desvío +3.09 % y dos mensajes simulados. Es el primer 409 real resuelto solo |

## 5. Revisión adversarial

Tres revisores independientes (requisitos, corrección y robustez) encontraron 24 hallazgos, que se reducen a 16 problemas distintos. Todos quedaron corregidos, cada uno con su prueba. Los más importantes:

1. **Un clima tardío dejaba el reporte como tardío y sin enviar.** `reportar` esperaba a que `pronosticar` agotara sus reintentos. Se corrigió de dos formas: `pronosticar` deja de reintentar a las HH:20, y «tardío» se mide por el run.
2. **El POST de incidencia aceptaba peticiones de cualquier sitio (CSRF).** Ahora se valida el `Origin` y un token opcional.
3. **Una hora sin reporte quedaba perdida para siempre.** Pasaba si la fuente llegaba después de HH:35 o si el servicio estaba caído. Ahora el barrido de `recuperar` la procesa en el siguiente run.
4. **El tablero y el Excel podían mostrar un valor distinto al congelado.** Se corrigió con `congelados()`.
5. **El trabajador de WhatsApp moría ante cualquier excepción.**

## 6. Decisiones abiertas para el equipo

- **Horas rescatadas por el barrido:** hoy se archivan como tardías y no se envían. La alternativa es un único mensaje de recuperación.
- **Reporte parcial con campos «pendiente»:** no se implementó, porque el cierre es inmutable y congelaría para siempre un DEM SNI ausente.
- **Aviso de incidencia en etapas que no bloquean** (`recuperar`, `pronosticar`): hoy se envía uno por etapa y hora. Conviene confirmar si se quiere.
- **Estado de los mensajes en la vista Operación:** pendiente para F6. Hoy se consulta en `/api/cierre/{hora}` y `/api/mensajes`.
- **Sin verificar en entorno real:** la respuesta de Meta (no hay credenciales) y el disparo manual en Airflow 2.x (se usa Airflow 3.3).
- **Reintentos de `observar` cada minuto (F7b):** en Airflow 3 la espera cuenta desde el final de cada intento, más el arranque de la tarea y la latencia del scheduler, así que el último de los 30 reintentos puede caer entre las HH:37 y las HH:45 en el peor caso. Se aceptó para no cambiar el mensaje de incidencia. Falta medir en vivo el retraso real del reporte después de reconstruir la pila.

## 7. Reproducir

```powershell
.venv\Scripts\python.exe -m unittest test_e2e_cierre test_cierre_horario test_dag_airflow
```

```powershell
.venv\Scripts\python.exe entrenamiento\auditoria\cierre_vivo.py
```

```powershell
docker compose up -d --build
```

Airflow queda en http://127.0.0.1:8080, con el usuario `AIRFLOW_ADMIN_USUARIO` y la clave `AIRFLOW_ADMIN_CLAVE` del `.env` (valores de desarrollo en `.env.example`). Para demostrar sin Airflow: `PULSO_CIERRE_INTERNO=true`.

## 8. Respuestas para la defensa

- **¿Por qué Airflow y no un cron dentro del servicio?** Airflow da reintentos, historial por run, estado visible e incidencias al agotar los intentos sin escribir esa lógica. Aun así, el servicio no depende de él: el contrato HTTP es idempotente y el planificador interno sirve para la demo.
- **¿Qué pasa si Airflow ejecuta dos veces la misma hora?** La segunda responde `ya_hecho` en cada etapa. Además, la base tiene claves únicas y triggers de inmutabilidad, así que aunque falle la primera capa no se duplica nada. Está probado en la simulación y en vivo.
- **¿Por qué el reporte no lo escribe un LLM?** Es un registro operativo: tiene que ser exacto, reproducible y auditable. El LLM (F5) responde preguntas sobre estos mismos datos, pero no los redacta.
- **¿Cómo garantizan que el tablero, el Excel y WhatsApp dicen lo mismo?** Todos leen el cierre congelado. La prueba e2e revisa el AMM después del cierre y verifica las cinco vistas.
- **¿Cuándo sale el reporte?** En cuanto el AMM publica el DEM SNI de la hora cerrada, que llega entre las HH:05 y las HH:10. El DAG arranca a las HH:05, como pide el requisito, y `observar` reintenta cada minuto. Antes, con reintentos de 5 min, salía en promedio a las HH:10. El tablero se actualiza antes que el reporte: `observar` congela la hora y `pronosticar` emite el corte antes de `reportar` y `entregar`.
- **¿La «hora 9» del reporte es la misma del AMM?** Sí. El rótulo «Hora 9 · 08:00–09:00 GT» dice el número del AMM y el intervalo del requisito. El AMM llama hora 9 al período 08:01–09:00 del despacho diario.
- **¿Por qué «> 5 %» y no «≥ 5 %»?** Así lo definen los requisitos, y es la misma función (`engine.breach`) que usa el tablero. La prueba fija los dos bordes.
- **¿Cómo evitan enviar un mensaje dos veces a un gerente?** Hay una fila única por (tipo, hora, etapa, destinatario). Se reclama antes de salir a la red, y un resultado dudoso (5xx o tiempo agotado) pasa a `revisar`: nunca se reenvía automáticamente.
