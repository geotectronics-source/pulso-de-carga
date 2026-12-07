# F7 · Pruebas y evidencia de aceptación

Fecha: 05/12/2026, hora de Guatemala. Corresponde al paso 6 del prompt maestro y a la «Entrega y aceptación» (§7) de los requisitos. Base: F7 se trabajó sobre el commit `a537acb` con sus cambios aún sin commit y quedó en el commit `4eada6e`. La evidencia de F7 que declara `"commit": "a537acb"` (V04–V08 y V18, este con `sin_commit` de 30 archivos) no fue generada por ese commit: los scripts que la produjeron no existen en él o difieren, y el índice lo dice fila por fila. Después del commit se repitieron con el árbol limpio la suite completa (S04), la jornada simulada (S01), la reproducción del entrenamiento (H01) y el clon limpio (V09 y V10); los JSON de S01, H01, V09 y V10 declaran `4eada6e` y `sin_commit: []`. Desde la revisión final cada script de evidencia registra además `sin_commit`, la lista de archivos con cambios sin commit al generarla (`[]` = árbol limpio). El índice de toda la evidencia, con el modo, la fecha, el commit y el comando de cada archivo, está en [`entrenamiento/auditoria/INDICE_EVIDENCIA.md`](../entrenamiento/auditoria/INDICE_EVIDENCIA.md) y en [`indice_evidencia.json`](../entrenamiento/auditoria/indice_evidencia.json). Los identificadores de evidencia de este documento (T01, V05, X01…) son los de ese índice.

## 1. La idea en una frase

Cada requisito de aceptación tiene una prueba sin red que lo fija y, cuando se puede, evidencia en vivo fechada y rotulada con su `modo`. Lo que no se pudo probar en vivo queda escrito como pendiente, con su comando, o como limitación conocida.

Hay tres clases de evidencia y nunca se mezclan:

- **Simulado (sin red):** AMM, clima, LLM y WhatsApp falsos. Son 23 módulos con 334 pruebas desde F7b (327 en `7bc4022`, 334 desde `e6d2a76`; 22 módulos y 303 pruebas al cerrar F7), más la jornada simulada y la evaluación simulada del asistente.
- **Datos reales sin red:** el histórico real del AMM (`historico.csv`, 8,808 h). Cubre el reentrenamiento y las auditorías de los modelos.
- **En vivo:** AMM, Open-Meteo u OpenRouter reales, la pila principal (solo GET) o una pila desechable levantada desde un clon limpio. El texto de `modo` dice cuál de ellas.

## 2. Matriz de aceptación

Estados posibles:
- **ambos:** hay prueba sin red y evidencia en vivo.
- **simulado:** solo hay prueba sin red.
- **parcial:** falta una parte.
- **pendiente:** falta generar la evidencia; el comando está en el índice.

La matriz parte de la investigación de la fase A. Incluye las correcciones de la revisión crítica:
- La evidencia de MLflow no existía en un clon. P4 y P5 eran parciales; ahora la importa `registro_mlflow.py`.
- O8 ya estaba cubierto en parte por la fórmula `48 − corte`.
- R6 sí tenía caso en vivo.
- R2 y A6 se podían probar en una pila desechable sin tocar la principal.
- La interconexión 0.0 se investigó junto con la medianoche.
- Se agregaron los requisitos del §3 que faltaban (M1–M3).
- La prueba del clon limpio se repitió en una carpeta nueva.

### 2.1 Requisitos §7: lista principal

| id | Requisito | Estado | Evidencia |
|---|---|---|---|
| A1 | Jornada con cambio de programa | ambos | **Sin red:** T11 (`test_c`: V0 a las 11:05, V1 a las 16:05, ambas conservadas) y T16 (V0 en horas cerradas, V1 en abiertas). **En vivo:** V05, el 05/12 tuvo V0 a las 18:42 y V1 a las 20:12, y el corte 20 se conserva bajo las dos versiones |
| A2 | Medianoche | **parcial** | **Sin red:** T08, T10, T11 y el nuevo T09 (medianoche con la fuente tardía y el DAG real). **En vivo:** V04 cotejó el cambio de jornada con 0 diferencias. V08 muestra que el cierre de 23:00 del 04/12 llegó a las 02:05 por la fuente y que no hubo emisión del corte 0 el 05/12. Falta la decisión del equipo (§5) |
| A3 | Fuentes tardías | ambos | **Sin red:** T09, T11 (`test_b`, `test_b2`) y T08. Desde F7b `observar` reintenta cada minuto: en T11 el DEM SNI de la hora 07 se publica a las 08:07 y `observar` lo toma al tercer intento (08:05, 08:06, 08:07), con el reporte a las 08:07; en T09 la medianoche tardía da 31 intentos de 00:05 a 00:35 y 33 en total con los barridos de 01:05 y 02:05. **En vivo:** V08 (00:05→02:05), V04 (horas 07 y 23 tardías) y V10, donde en el cierre de las 10:05 (hora 09) observar necesitó 2 intentos y terminó a las 10:10 |
| A4 | Umbral exacto y superado | **superado:** ambos. **exacto:** simulado | **Sin red:** T08 (1.05 y 0.95 no alertan; 1.0501 da +5.01 %), T11, T01 y T12. **En vivo:** V04 tiene alertas a las 13:00 (+5.34 %), 22:00 (+9.49 %) y 23:00 (+7.13 %), y V10 una en la pila desechable a las 09:00 del 05/12 (+5.88 %, con mensajes de alerta simulados). El ±5.00 % exacto no se puede forzar en vivo |
| A5 | Segundo intento del mismo cierre | ambos | **Sin red:** T08 (`test_b`, todo `ya_hecho`) y T11 (`test_g`). **En vivo:** V02, con el proceso reiniciado y cinco `ya_hecho`, sin duplicados |
| A6 | Persistencia de UMD | ambos | **Sin red:** T11 (`test_i`), T16 y T20. **En vivo:** V10. En la pila desechable se marcaron las horas 08 y 09 con el PUT del operador; un Host ajeno recibió 403. La 08 ya estaba cerrada: la consulta la muestra marcada después del cierre y su reporte archivado conserva «pendiente de selección». Tras un reinicio real las marcas siguen iguales, y el reporte de las 09:00 lleva «7) Última máquina despachada: MAG-B1» |
| A7 | Excel | ambos | **Sin red:** T11 (`test_j` y el nuevo `test_j2`, que se omite con aviso si no hay Node), T18 y T19. Desde F7b T18 y T19 comprueban también la columna «Hora AMM» (entero 1..24, con formato entero), y T17 que la copia portátil la incluye. **En vivo:** V04, con la columna Excel generada por el `export.js` que sirve la pila |
| A8 | Operación sin pestaña abierta | ambos | **Sin red:** T11 (24 runs del DAG real) y T10. **En vivo:** V02, V09 y V10. En la pila desechable Airflow cerró las horas 08 y 09 sin navegador; el historial de los runs está exportado |
| A9 | Fallo del LLM principal | **cubierto** (sin red y en vivo) | **Sin red:** T13 (429, timeout, 5xx/404, 401/402), T14 y T15. **En vivo:** V18, fallo real ante OpenRouter: id inexistente y espera agotada pasan al alterno claude-haiku-4.5; 3 de 3 casos correctos, US$ 0.016 |
| A10 | Documentar qué requiere conectividad o credenciales | cubierto | §6 de este documento y la columna «conectividad · credenciales» del índice |
| A11 | Modo histórico explícito sin credenciales | simulado | T01 (`test_full_day`), T17 y T20 (copia portátil sin servicio) |

### 2.2 Pruebas de aceptación de recuperación (§7) y requisitos del §2

| id | Requisito | Estado | Evidencia |
|---|---|---|---|
| R1 | (1) Arranque vacío: programa y posdespacho publicados, origen, huellas y 24 h | ambos | **Sin red:** T06 (`test_1`). **En vivo:** V01 (02/12). V09 repitió el caso desde almacenamiento vacío: `origen: arranque`, 1 completo, 3 pendientes, 2 vigilando |
| R2 | (2) Archivo aún no publicado, DEM SNI en vivo, reinicio y búsqueda pendiente | ambos | **Sin red:** T06 (`test_2`) y T07, con reinicio dentro del mismo proceso. **En vivo:** V10 hizo un reinicio real de `pulso` en la pila desechable. El programa del 06/12 siguió pendiente con los mismos intentos y origen, y Operación siguió mostrando 9 horas de DEM SNI. V05 aporta un caso indirecto en la pila principal: el PD del 03/12 siguió pendiente a través de la recreación de las 09:49 |
| R3 | (3) Archivo que aparece, conciliación repetida, una copia por versión, un reporte por destinatario | ambos | **Sin red:** T07, con cierres reales de F4, un reinicio, el posdespacho que aparece y tres ciclos. Las tablas `cierre`, `reporte`, `mensajes`, `aviso` y `cierre_etapa` quedan iguales fila por fila. T06 (`test_3`) compara ahora también las tablas de F4. **En vivo:** V05, pasada final de la espera (`--esperar`, solo GET sobre la pila principal; cerró X01). PD20261204.zip se recibió a las 12:19 del 05/12 con una sola fila (versión 1); la conciliación de 24 h dio MAE 6.326 MW (máx. 46.88 MW); las huellas de los 17 reportes, 44 mensajes y 17 cierres del 04/12 no cambiaron después de dos cierres posteriores, que no volvieron a descargar el archivo. Código 0, 117 consultas GET |
| R4 | (4) Revisión: versión anterior y sus emisiones consultables | ambos | **Sin red:** T06 (`test_4`) y T11 (`test_c`). **En vivo:** V05 (`version_anterior_consultable`) y V01 (tres versiones del 02/12) |
| R5 | (5) Mismo DEM SNI en ambas pestañas, API, Excel y reporte, con cambio de jornada y cierre tardío | ambos | **Sin red:** T11 (`test_j`) y T19. **En vivo:** V04 cubre 17 horas sin diferencias, incluidas las 07 y 23 tardías y la columna del día anterior (`pron_prev`) |
| R6 | Portal con fecha errónea o sin hoja conserva el pendiente | ambos | **Sin red:** T05, T04 y T06 (`test_5`), más el caso de T07. **En vivo:** V06. El AMM sirve `WEB04122026.xlsx` con contenido del 05/12; el archivo queda `pendiente/archivo_invalido` y no hay programa vigente |
| R7 | Distinguir sin publicación, error de acceso y archivo inválido | ambos | **Sin red:** T05. **En vivo:** V05 (404 → `sin_publicacion`), V07 (`error_acceso` con la red bloqueada) y V06 (`archivo_invalido`) |
| R8 | Posdespacho republicado = versión nueva | simulado | T06 (`test_6`: versiones [1, 2], 48 filas de conciliación) |
| R9 | Cola persistente con espera creciente | ambos | **Sin red:** T06. **En vivo:** V07, con intentos 1, 2 y 3 y esperas de ≈263 s, 581 s y 1182 s. V10: la cola sobrevive al reinicio |

### 2.3 Paso 6 del prompt maestro

| id | Requisito | Estado | Evidencia |
|---|---|---|---|
| P1 | Pruebas unitarias y de integración | cubierto | Sobre `b6a6c26` (main con los PR #2–#6 fusionados), `python pruebas.py` descubre 31 módulos y 549 pruebas; los módulos nuevos de las lecturas de detalle y la demo guiada del tablero ([F6b](F6b_lecturas_de_detalle.md), 07/12/2026) son `test_panel_api` (21) y `test_guia` (6). Corrida completa en Windows 11 el 07/12/2026: 549 pruebas en 31 módulos, 549 OK, 229.6 s (S05). En GitHub Actions (Linux), el trabajo «pruebas» terminó en verde en la corrida 47905663520. La auditoría de los PR #2–#6 (rama `auditoria/correcciones`, sobre `b6a6c26`) lleva la suite a 32 módulos y 564 pruebas: el módulo nuevo es `test_panel_front` (2); `test_guia` suma 6, `test_panel_api` y `test_elasticnet` 2 cada uno, y `test_entrenador`, `test_reentrenamiento` y `test_registro` 1 cada uno. Corrida completa de esa rama en Windows 11 el 07/12/2026: 564 pruebas en 32 módulos, 564 OK, 0 fallos, 0 omitidas, 211.2 s. **Historia anterior al PR #1:** las corridas en macOS de F2c y F6b, hechas sobre árboles anteriores a `53587f3` (#1), dieron 2 fallos de `models/trees.model` (520 OK con F2c y 547 OK con F6b). El PR #1 ya normalizaba esa comparación (`bytes_modelo()` en `test_reentrenamiento`, que quita la diferencia CRLF/LF), así que en `b6a6c26` no ocurren. Desde la persistencia amortiguada ([F2](F2_modelos.md) §6, 07/12/2026) eran 29 módulos y 522 pruebas: el módulo nuevo es `test_persistencia` (6) y `test_registro` suma 1. Desde F2c ([F2c](F2c_elasticnet.md), 06/12/2026) eran 28 módulos y 515 pruebas: el módulo nuevo es `test_elasticnet` (17); `test_reentrenamiento` suma 6, `test_registro` 2 y `test_entrenador` 1. Corrida en macOS sobre `fa25477` con estos cambios sin commit: 520 OK y 2 fallos, los dos de `test_reentrenamiento` que comparan `models/trees.model` byte a byte (el archivo versionado termina en CRLF y LightGBM escribe LF en esa plataforma; fallaban igual antes de F2c y los corrigió el PR #1). Desde F7d ([F7d](F7d_reentrenamiento.md)), `python pruebas.py` descubre 27 módulos y 489 pruebas: 489 OK, 0 fallos, 0 omitidas en 171.6 s (05/12/2026, árbol sin commit); los 4 módulos nuevos son `test_reentrenamiento` (52), `test_entrenador` (31), `test_deriva` (34) y `test_dag_reentrenamiento` (38). Desde F7b, `python pruebas.py` descubre 23 módulos y 327 pruebas: 327 OK, 0 fallos (05/12/2026, árbol sin commit, después de la revisión de F7b); con `--sin-node`, 308 OK y 19 omitidas por Node. Las 24 nuevas están en `test_cierre_horario` (+5), `test_cotejo_salidas` (+4), `test_asistente` (+3), `test_operacion_js` (+1), `test_tablero_html` (+2) y el módulo nuevo `test_operacion_amm` (9) ([F7b](F7b_hora_amm_y_cierre_al_minuto.md)). Al cerrar F7, `python pruebas.py` descubría 22 módulos y 303 pruebas. Corrida completa sobre el commit de F7 (`4eada6e`, árbol limpio; S04): 303 OK, 0 fallos, 0 errores, 0 omitidas en 99.8 s, código 0. Con `--sin-node`: 287 OK y 16 omitidas por Node en 66.7 s, código 0. Antes, sobre el árbol integrado sin commit (revisión final), la suite dio 303 OK en 89.1 s con la salida redirigida a un archivo en cp1252, y con `--sin-node` 287 OK y 16 omitidas en 66.4 s; ninguna de esas dos corridas reescribió evidencia (`git status` y las huellas de `entrenamiento/auditoria/*.json` iguales antes y después) |
| P2 | Reproducción de extremo a extremo | ambos | **Producto:** T11 y S01 (jornada simulada, regenerada sobre `4eada6e` sin cambiar sus datos). **Entrenamiento:** H01, sobre `4eada6e` con el árbol limpio: el completo APROBADO en 651.2 s y el rápido en 8.8 s |
| P3 | Arranque documentado de Compose desde un clon limpio | en vivo | V09 (§4): clon limpio del commit de F7 (`4eada6e`, 182 archivos versionados, sin `.env`) con un solo comando; todo sano a los 39.7 s. **F8:** V19 lo repitió con los 6 servicios (incluido `entrenador`) desde un clon limpio de `b81b223`: todo sano a los 37.9 s |
| P4 | Tres predictores por separado en MLflow | ambos | H05 en el `mlflow.db` local y H06 en el MLflow de Compose, que incluye la línea base AMM / mediana. Lo comprueba T02. En el clon limpio de `4eada6e` el registro del servicio `modelos` dice «AMM / mediana: importada» (registro de servicios de la corrida, no versionado) |
| P5 | Dos LLM por separado; simulado aparte de real | ambos | S02, S03, V12–V17 y T02/T14. El clon limpio de `4eada6e` importó las 12 corridas en «Pulso-Asistente» («12 corridas de evaluación (12 nuevas)» en el registro del servicio `modelos`, no versionado), con los tags `modo`, `ronda` y `conjunto` |
| P6 | Descarga real con fecha publicada y almacenamiento vacío | en vivo | Igual que R1 (V01 y V09) |
| P7 | Archivo pendiente que luego aparece | ambos | Igual que R2 y R3. **En vivo (V05):** el PD del 03/12 apareció a las 12:26 con MAE de conciliación 7.645 MW, y el del 04/12 a las 12:19 del 05/12 con MAE 6.326 MW (antes, 404 en las pasadas de 08:24 y 08:31) |
| P8 | Libro inválido | ambos | Igual que R6 |
| P9 | Revisión | ambos | Igual que R4 |
| P10 | Reinicio | ambos | **Sin red:** T07 y T11. **En vivo:** V02 (proceso nuevo) y V10 (reinicio de contenedor) |
| P11 | Posdespacho tardío completa el histórico y preserva el reporte enviado | ambos | **Sin red:** T07: `real_horario(D)` es igual al posdespacho y el pronóstico preliminar de D+7 pasa de `None` a 24 valores, con los reportes intactos. **En vivo:** el 03/12 completó el histórico, pero ese día no tenía reportes. El 04/12 sí tenía 17 reportes: su PD completó las 24 horas del histórico sin nulos y los reportes, mensajes y cierres quedaron iguales (V05, cierra X01) |
| P12 | Fuente inaccesible: limitación y reintento pendiente | ambos | **Sin red:** T05, T12 y T13. **En vivo:** V07. Limitaciones en el §7 |
| P13 | Simulado separado de la evidencia en vivo | cubierto | El índice y el campo `modo`, ahora también en `lightgbm_auditoria.json`, `sarimax_auditoria.json` y `openrouter_modelos.json`. Excepción: V03, el cotejo de F6 que se conserva sin reescribir. S01 ya lleva `generado`, `commit`, `sin_commit` y `comando`: se regeneró sobre `4eada6e` y `git diff` muestra solo esas 4 líneas agregadas |
| P14 | Conservar las métricas realmente obtenidas | cubierto | H01 obtiene diferencia 0.0000 en los 29 MAE. Se conservan las rondas v1 y v2 del asistente (V12–V14). `test_e2e_cierre` ya no reescribe su evidencia salvo con `PULSO_EVIDENCIA=1`, y los scripts en vivo aceptan `--salida` con archivos fechados |

### 2.4 Otros requisitos (§2–§6)

| id | Requisito | Estado | Evidencia |
|---|---|---|---|
| M1 | Sin información posterior al corte | parcial | T01 (corte 14), T03 (sombra) y H02. Los modelos operativos en los cortes 0, 19 y 23 no tienen prueba propia (§7) |
| M2 | Integridad del histórico (8,808 h) | cubierto | H01 guarda el sha256 y las 8,808 horas de `historico.csv`; T03 |
| M3 | MAE de referencia | cubierto | H01: AMM 48.8936 (48.89), Ridge 29.1853 (29.19), SARIMAX preliminar 45.8981 (45.90) y LightGBM mañana con programa 41.7862 (41.79) |
| M4 | Reentrenamiento: periodicidad, datos firmes, compuerta y promoción manual (F7d, decisión del equipo) | cubierto (sin red) | H07: reentrenamiento mensual simulado con corte 01/12/2026, ningún candidato apto (Ridge +0.005 MW en la hora siguiente, LightGBM +0.506 MW mañana con programa, sin diferencias significativas); el núcleo reproduce producción con el corte 01/11. T24–T27 (`test_reentrenamiento`, `test_entrenador`, `test_deriva`, `test_dag_reentrenamiento`), con promoción y reversión en un MLflow local. En vivo, pendiente de reconstruir la pila (servicio `entrenador`) y despausar el DAG |
| O1 | La conciliación no dispara otro WhatsApp | ambos | T07, que controla además el máximo de un mensaje por (tipo, día, hora, destinatario), y T06 (`test_3`). En vivo (V05), los 44 mensajes del 04/12 siguen iguales después de conciliar su PD y de dos cierres más |
| O3 / O4 | Aviso anticipado; reporte dentro del margen; «pendiente de selección» | ambos | T08, T11 y los reportes en vivo de V04 |
| O5 | WhatsApp: simulación, aceptación y entrega | simulado | T08 (`aceptado`, 429→`pendiente`, webhook firmado→`entregado`/`leido`). En vivo solo hay envío simulado (§7) |
| O6 | Reintento por etapa sin duplicar | ambos | T10, T11 y V02 |
| O7 | Recalcular con versión nueva de mañana | ambos | T11 (`test_c`). **En vivo:** V05, el corte 20 se reemitió con V1 63 s después de recibirla |
| O8 | 00:00 → 48 objetivos; 19:00 → 29 | **19:00:** ambos. **00:00:** simulado | **Sin red:** T09 (`Objetivos`: corte 0 con 48 y corte 19 con 29, por nombre). **En vivo:** V08, el corte 19 del 04/12 tuvo 29 objetivos (Ridge 5 + 24). El corte 0 del 05/12 no existe por la medianoche tardía (§5) |
| O9 | Asistente: última hora cerrada, intervalo, fuente, mismas cifras | ambos | T12, T14 y la columna «consulta» de V04. Desde F7b T12–T14 exigen además `hora_amm` y `etiqueta` («Hora 10 · 09:00–10:00 GT») junto al `intervalo` sin cambios; V04 es anterior y no los trae |
| O10 | Disponibilidad y herramientas de los modelos | en vivo | V11 (lista pública) y V12–V16 (llamadas reales con herramientas) |
| O11 | Registro de modelo, motivo, latencia y costo | ambos | T13 y V12–V16 |
| O12 | Ambos LLM caídos → plantilla con datos | **cubierto** (sin red y en vivo) | T13 y T15. **En vivo:** V10, donde sin clave el asistente respondió en `plantilla` con `cifras_verificadas`, y V18 caso 3: con clave real y los dos ids inválidos responde la plantilla con 1,440.8 MW de la hora 09:00–10:00 GT y la línea `Fuente:` |
| O13 | Tablero y cierre siguen sin LLM | en vivo | V10: sin clave, `/api/operacion` y el cierre de las 10:05 (hora 09) siguieron funcionando. No hay prueba sin red explícita (§7) |
| O14 | Captura guardada separada de datos del servicio | simulado | T17 y T20 |
| O15 | Un dato ausente queda pendiente | ambos | **Sin red:** T09 (`Interconexion`: una interconexión nula o ausente queda `None` y no se guarda 0; una hora pasada sin DEM SNI queda vacía aunque el AMM rellene las demás con 0.0) y T08. **En vivo:** V08, donde el 0.0 de las 23:00 del 04/12 es un valor publicado por el AMM |

## 3. Qué hizo cada línea de trabajo

F7 se repartió en nueve líneas (A–I). Cada una tenía archivos propios y ninguna tocó la pila principal salvo con GET.

**Línea A · Medianoche, fuente tardía y datos ausentes.**
1. Investigó en vivo, solo con GET y `docker logs`, el cierre tardío de las 23:00 del 04/12 y su interconexión 0.0.
2. Concluyó que Pulso no tiene error (§5) y no cambió código del producto.
3. Escribió `test_medianoche.py` (5 pruebas, 4.4 s), que ejecuta el DAG real con módulos falsos:
   - medianoche con la fuente tardía, con observar en 409 siete veces de 00:05 a 00:35 (31 veces desde F7b, que reintenta cada minuto), dos incidencias y cierre tardío a las 02:05 con mensajes `omitido_tardio`;
   - interconexión nula o ausente queda `None`;
   - corte 0 sin programa de mañana;
   - corte 0 con 48 objetivos y corte 19 con 29.
4. Comprobó las pruebas con mutaciones en memoria: si `parse_scada` guarda un faltante como 0.0, si `es_tardio` se fuerza a falso o si la hora 24 se corre de día, alguna prueba falla. La revisión final encontró que quitar la regla «sin DEM SNI → hora vacía» no hacía fallar nada (la consulta de la prueba era anterior a esas horas); ahora la prueba consulta después de ellas y cubre la hora 24 del día anterior consultada a las 00:35, y esa mutación falla.
5. Evidencia: V08.

**Línea B · Aceptación (2) y (3) sin red sobre las tablas de F4.**
1. Escribió `test_aceptacion_recuperacion.py`:
   - cierra las horas 13, 14 y 15 con las cinco etapas reales;
   - deja el posdespacho pendiente (404) y reinicia (`service.setup()` y `ar.arranque()`);
   - prueba dos respuestas inválidas del portal;
   - publica el posdespacho y corre tres ciclos.
2. Las tablas de F4 quedan iguales fila por fila, hay una sola fila por versión y 24 de conciliación, y el histórico se completa.
3. Amplió `test_amm_recuperacion::test_3` a las tablas de F4.
4. Detectaron un mensaje duplicado, una cola borrada al reiniciar y un `cierre_etapa` modificado por la conciliación, introducidos a propósito como mutaciones.
5. Resultado: 50 pruebas OK en los tres módulos que tocan esto.

**Línea C · Evidencia en vivo con GET sobre la pila principal.**
1. Agregó `--salida` y los campos `modo`/`generado`/`commit`/`comando` a `cotejo_salidas.py`, `aceptacion_recuperacion_vivo.py` y `cierre_vivo.py`, con 3 pruebas nuevas en `test_cotejo_salidas.py`.
2. Escribió `aceptacion_recuperacion_vivo_2a5.py`, que:
   - incrusta la línea base de los reportes, mensajes y cierres del 04/12;
   - espera el PD del 04/12;
   - comprueba las aceptaciones (2) a (5).
3. Generó V04, V05 (parcial hasta la pasada final de las 14:06 del 05/12, que cerró X01), V06 y V07.

**Línea D · Pila desechable desde un clon limpio.**
1. Escribió `pila_desechable.py`. El script:
   - clona el commit;
   - levanta el proyecto `pulso-f7` en los puertos 52xx con un override fuera del repositorio;
   - rechaza el proyecto `pulso-de-carga` y los puertos ocupados.
2. En esa pila hizo:
   - el humo de API, tablero, MLflow y Airflow;
   - la espera de un cierre real;
   - la marca de la UMD;
   - un reinicio real de `pulso`;
   - el asistente sin clave;
   - el desmontaje.
3. Comprobó que la pila principal siguió intacta: mismos contenedores, misma imagen y ningún reinicio.
4. Generó V09 y V10 sobre `a537acb`. Después del commit de F7 la corrida se repitió sobre `4eada6e` con el árbol limpio y reemplazó los dos archivos; esa es la evidencia vigente (§4).

**Línea E · Documentación y Compose para el clon limpio.**
1. En `compose.yaml`:
   - hosts con comodín de puerto en MLflow (`localhost:*,127.0.0.1:*`) y MCP;
   - imagen `${COMPOSE_PROJECT_NAME:-pulso-de-carga}-servicio`, para que otra copia no pise la imagen de la pila principal.
2. En `.dockerignore`: `mlflow.db`, `mlruns`, `mlartifacts`, `**/*.npz`, `docs` y `test_*.py`.
3. En `airflow/README.md`: `.env` opcional y el primer cierre al arrancar.
4. En `README.md`: nuevas secciones «Inicio rápido» y «Pruebas».
5. Verificó los hosts con las bibliotecas y con contenedores desechables. Un host ajeno recibe 403 en MLflow y 421 en MCP.

**Línea F · Índice de evidencia y este documento.**
1. Escribió `INDICE_EVIDENCIA.md` e `indice_evidencia.json` con 52 filas (54 y 22 módulos después de la revisión final):
   - 20 módulos de prueba;
   - 21 JSON de evidencia;
   - 5 grupos de resultados o experimentos de MLflow;
   - 6 pendientes.
2. Comprobó que cada archivo existe y que su `modo` coincide con el índice.
3. Después del commit de F7 el índice se regeneró con 52 filas: 22 módulos, 22 JSON, 5 grupos de resultados o experimentos de MLflow, la corrida completa de la suite (S04, antes la pendiente X04) y 2 pendientes (X01 y X05). Las pendientes X03 y X06 pasaron a S01, V09 y V10; sus ids no se reutilizan. El 05/12 a las 15:14, con la pasada final de la espera, X01 pasó a V05 y quedó una sola pendiente (X05).
4. Agregó `modo` a `lightgbm_auditoria.json`, `sarimax_auditoria.json` y `openrouter_modelos.json` y a sus generadores, sin cambiar ninguna cifra.

**Línea G · Corredor único e higiene de la prueba de extremo a extremo.**
1. `pruebas.py` corre todos los `test_*.py`, módulo por módulo, con un resumen y tiempos.
2. Sin Node se detiene con código 2, salvo con `--sin-node`.
3. No escribe `.pyc` en el repositorio.
4. `test_e2e_cierre.py` escribe su evidencia en el repositorio solo con `PULSO_EVIDENCIA=1`.
5. La comprobación del Excel ya no se apaga en silencio: sin Node se omite con aviso.
6. Después del commit de F7, `PULSO_EVIDENCIA=1 python pruebas.py test_e2e_cierre -q` regeneró S01 con el árbol limpio: agregó `generado`, `commit`, `sin_commit` y `comando`, y los datos de F4 quedaron iguales.

**Línea H · MLflow desde un clon limpio y reproducción del entrenamiento.**
1. `registro_mlflow.py inicializar` importa en «Pulso-Asistente» las 12 evaluaciones versionadas, con los tags `modo`, `ronda` y `conjunto`, y la línea base AMM / mediana en «Pulso - Demanda SNI». La importación es idempotente.
2. `entrenamiento/reproducir.py` reentrena sin red en una carpeta temporal y compara contra lo versionado (H01).
3. Lo verificó en un MLflow desechable: la primera corrida creó 12 corridas nuevas y la segunda, 0.
4. El clon limpio de `4eada6e` lo confirmó: el registro del servicio `modelos` dice «AMM / mediana: importada» y «Pulso-Asistente: 12 corridas de evaluación (12 nuevas)». Ese registro de servicios no se versiona; V09 guarda solo el conteo de líneas y trazas por servicio.
5. Después del commit, `reproducir.py` completo y `--rapido` se repitieron sobre `4eada6e` con el árbol limpio, con las mismas cifras (H01).

**Revisión final (reparación).** Una revisión de todas las líneas encontró y corrigió, cada cosa con su prueba:
1. `pruebas.py` terminaba con código 1 por `UnicodeEncodeError` al imprimir «→» cuando la salida no era UTF-8 (tubería, archivo, CI, Git Bash), aunque todo pasara; además repetía el `tearDownClass` de la última clase de cada módulo al empezar el siguiente. Nuevo `test_corredor.py`.
2. `registro_mlflow.py inicializar` fallaba (y con él `modelos`, `pulso`, `mcp` y `airflow` en Compose) si alguien borraba en la interfaz de MLflow la corrida de origen de un modelo registrado: el etiquetado nuevo de F7 llamaba a `set_tag` sobre una corrida borrada. Ahora se omite con un aviso. Nueva prueba en `test_registro.py`.
3. `aceptacion_recuperacion_vivo.py` copiaba `HTTPS_PROXY`/`HTTP_PROXY` tal cual (con usuario y contraseña, si los hubiera) a la evidencia; ahora guarda solo `esquema://servidor:puerto`.
4. `aceptacion_recuperacion_vivo.py`, `cotejo_salidas.py --guardar` y `cierre_vivo.py` reescribían sin aviso la evidencia de F3, F6 y F4 al correrse sin `--salida`; ahora salen con código 2 antes de consultar nada, salvo con `--sobrescribir`. `cierre_vivo.py`, `lightgbm_auditoria.py`, `sarimax_auditoria.py` y `openrouter_modelos.py` registran ahora `commit` y `comando` (y `generado` los que no lo tenían). Nuevo `test_evidencia_scripts.py` y una prueba más en `test_cotejo_salidas.py`.
5. `test_respaldo_llm` no podía ver la clave en los registros (silenciaba el registro y el manejador escribía en el stderr real); ahora captura el registro y comprueba que la advertencia con la clave sale enmascarada. `test_medianoche` comprueba la regla de disparo de las cinco tareas del DAG (también `entregar`). `test_tablero_html` separa en una prueba propia, omitida y listada sin Node, la comprobación con Node que antes se saltaba en silencio.
6. V08 lleva `correccion_posterior`: dos conclusiones pasaron de hecho a hipótesis (§5). Se borraron tres volúmenes que había dejado el proyecto desechable `pulso-f7e` de la línea E.

**Línea I · Respaldo real del LLM.**
1. `respaldo_llm_vivo.py` prueba tres casos con OpenRouter real sobre una base temporal:
   - principal inexistente;
   - espera agotada de 0.05 s en el principal;
   - ambos ids inválidos.
2. Tiene un tope de costo previo (US$ 0.032 estimado, límite 0.05) y enmascara la clave.
3. `test_respaldo_llm.py` (8 pruebas) la verifica con un OpenRouter falso.
4. Corrida real del 05/12 a las 09:52 GT (V18): los tres casos correctos. El id inexistente llega como HTTP 400 y se clasifica «error» (no «indisponible»); el cambio al alterno ocurre igual. Latencias 3.5 s y 2.1 s con el alterno; gastado US$ 0.0158. La clave no aparece en la evidencia.

## 4. Clon limpio: un solo comando

**Fase A (investigación).**
- Un clon de `a537acb` sin `.env` arrancó con `docker compose up -d --build` en 19 s, con capas en caché, y todos los servicios quedaron sanos a los 38 s.
- Airflow corrió el primer cierre 44 s después de `up`.
- La construcción en frío tomó 42 s para `Dockerfile` y 62 s para `Dockerfile.mlflow`. Un recién llegado descarga además la imagen de Airflow, unos 639 MB comprimidos.
- La carpeta de esa prueba fue reescrita por otro paso mientras corría, así que la prueba se repitió.

**Corrida vigente: clon limpio del commit de F7 (evidencia V09 y V10, 05/12/2026 09:55–10:10 GT, código de salida 0).** Los dos archivos declaran `"commit": "4eada6e"`, `sin_commit: []` y `completo: true`, sin errores ni `correccion_posterior`.

| Paso | Resultado |
|---|---|
| Clon | 182 archivos versionados de `4eada6e`, sin `.env` y sin cambios sin commit, en 0.5 s |
| `up -d --build` | Código 0 en 23.9 s. mlflow, modelos y pulso sanos a los 24.5 s, mcp a los 29.5 s y airflow a los 39.7 s |
| Humo | `/docs` responde 200. `/openapi.json` tiene 27 rutas y 29 operaciones. `/api/days` devuelve `[]`. El tablero tiene la pestaña Asistente y `Cache-Control: no-cache`. Operación del 05/12 usa `WEB05122026V1.xlsx` con 9 horas de DEM SNI. El pronóstico tiene `source=amm`, el asistente `clave: false` y MLflow los tres modelos `operativo`. Airflow da token 201 y 401 con clave errónea; el DAG está activo, con `5 * * * *` y 0 errores de importación |
| MLflow | El registro del servicio `modelos` dice «AMM / mediana: importada» y «Pulso-Asistente: 12 corridas de evaluación (12 nuevas)»: la importación de la línea H funciona desde un clon limpio. Es el registro de servicios de la corrida, que no se versiona; V09 guarda solo el conteo de líneas y trazas por servicio |
| Cierres | El cierre de arranque (hora 08, DEM SNI 1727.31, desvío +3.76 %) y el real de las 10:05 (hora 09, observar con 2 intentos, desvío +5.88 % con alerta simulada) terminaron con las cinco etapas ok |
| Reinicio (V10) | `restart pulso` con código 0 en 1.7 s, sano a los 7.2 s. La cola, el origen, el programa del 06/12 pendiente y las marcas de UMD de las horas 08 y 09 quedaron iguales |
| Desmontaje | `down` en 6.1 s, sin contenedores, volúmenes, redes ni imágenes del proyecto |
| Pila principal | Mismos contenedores y arranques, misma imagen, `RestartCount` 0 |

**Corrida anterior (historial): clon de `a537acb`, 05/12/2026 08:26–09:10 GT.** 159 archivos versionados; `up` en 21.4 s y todo sano a los 37.1 s; cierres de las horas 07 y 08; `down` en 5.8 s. Construyó solo `a537acb`, sin los cambios de F7 en `compose.yaml`, `.dockerignore`, `Dockerfile.mlflow` y `registro_mlflow.py` (verificados entonces por separado en contenedores desechables, líneas E y H), y su V09 llevaba `correccion_posterior`. La corrida sobre `4eada6e` reemplazó los dos archivos.

## 5. Medianoche: hallazgo y decisión del equipo

**Qué pasó el 04→05/12.**
- El cierre de las 23:00 del 04/12 necesitó 9 intentos de observar. Los 7 intentos de 00:05 a 00:35 recibieron 409 en 2.2–2.4 s, muy por debajo del límite de 18 s, lo que descarta un tiempo de espera agotado. Es compatible con que el AMM respondiera sin DEM SNI en la hora 24, pero no lo prueba: un fallo rápido de la conexión (rechazo, reinicio, DNS) deja la gráfica en `None` con el aviso «Generación real: sin conexión con el AMM» y da el mismo 409 en el mismo tiempo. El detalle del 409 (`avisos`) no quedó registrado.
- El barrido de las 01:05 siguió sin dato y el de las 02:05 lo encontró. El cierre quedó como tardío, con sus mensajes `omitido_tardio`.
- A las 00:35 salieron dos incidencias, una por observar y otra por reportar.
- No hubo emisión del corte 0 del 05/12: `forecasts[0]` quedó vacío.

**Causa más probable: la fuente, no Pulso.**
- El AMM publica en tiempo real con 5 decimales y más tarde lo reemplaza por el dato consolidado con 2.
- En las consultas de Pulso (00:05–00:35 y 01:05) la hora 24 del 04/12 no tenía DEM SNI, y a las 02:05 ya estaba consolidada. Como no hubo consultas entre 00:35 y 01:05 ni entre 01:05 y 02:05, no se puede descartar que un valor en tiempo real apareciera y se reemplazara en esos huecos.
- Pulso lee bien la hora 24 (la hora N es el intervalo (N−1):00–N:00 del mismo día). Consulta sin caché y no borra horas de días pasados.
- Es una sola medianoche observada; repetir la observación, guardando cada respuesta de la gráfica y los `avisos` del 409, es X05.

**La interconexión 0.0 es un dato publicado.**
- En el dato consolidado sigue en 0.0, con INTER NETO −6.91 (DEM = generación − 6.91), lo que indica exportación neta. El 03/12 a las 23:00 tiene el mismo patrón.
- Las horas sin publicar traen 0.0 de relleno, pero sin DEM SNI, y Pulso las descarta.
- `test_medianoche` asegura que un faltante nunca se guarda como 0.

**Decisión 1 · Corte 0 cuando el cierre de las 23:00 llega tarde** (texto de la línea A para el equipo):

> Hoy (cierre_horario.pronosticar) no se fabrica la emisión del corte 0: el 05/12 el tablero mostró a las 00:xx «proyección pendiente; sin emisión válida anterior en esta jornada», el corte 0 quedó vacío y el día nuevo solo lo cubre la curva «mañana» del corte 23 del día anterior (24 valores Ridge). Si el AMM publica siempre la hora 24 consolidada después de la 01:05, el requisito «a las 00:00 se emiten 48 objetivos» nunca se cumplirá en vivo.
> (a) Mantener: honesto y sin cambios de código; se pierde la emisión de 48 objetivos y la hora 00 no tiene proyección propia.
> (b) Emitir el corte 0 tarde, cuando llegue el dato de las 23:00, con su hora real de emisión y marcado «tardía»: usa el cierre correcto y es trazable; pero llega con las horas 00–01 ya vencidas y exige cambiar pronosticar, el barrido y el tablero.
> (c) Emitir a las 00:05 con la hora 22:00 como base y etiquetarla: llega a tiempo; pero rompe «el corte H usa el cierre H−1», usa pesos de otro horizonte (más error) y repite en la práctica lo que ya da el corte 23 del día anterior.
> Recomendación: (a) para esta entrega, documentada y con el texto del tablero remitiendo a la curva «mañana» del corte 23 anterior; si otra medianoche confirma que el retraso es estructural, adoptar (b), la única que respeta el cierre de las 23:00 sin inventar la hora de emisión.

**Decisión 2 · Incidencias duplicadas a las 00:35.**
- Es el diseño actual. Reportar (`all_done`) falla a propósito para que la hora quede registrada sin reporte (`airflow/dags/pulso_cierre_horario.py:105-108`), y F4 deduplica por etapa.
- Por eso los coordinadores reciben 2 mensajes por una sola causa.
- Opción: omitir la incidencia de reportar cuando observar ya tiene una para la misma hora.

**Decisión 3 · Horas de exportación neta.**
- «Interconexión observada» muestra el campo INTERCONEXIÓN del AMM, que vale 0.0 en esas horas.
- Hay que decidir si se muestra el neto (INTERCONEXIÓN + INTER NETO). Es una decisión de producto; no se cambió.

## 6. Qué necesita cada prueba

| Prueba o script | Red | Clave | Docker | Node | Costo |
|---|---|---|---|---|---|
| `python pruebas.py` (23 módulos, 327 pruebas; requiere `pip install -r requirements-comparacion.txt`, que agrega MLflow a `requirements.txt`) | no | no | no | sí, para 19 pruebas de 5 módulos (`--sin-node` las omite y las lista) | — |
| `PULSO_EVIDENCIA=1 python pruebas.py test_e2e_cierre -q` (regenera S01) | no | no | no | obligatorio | — |
| `python entrenamiento/reproducir.py [--rapido]` | no (sockets bloqueados) | no | no | no | ≈10 min o ≈10 s de CPU |
| `lightgbm_auditoria.py`, `sarimax_auditoria.py` | no | no | no | no | — |
| `python entrenamiento/evaluar_llm.py --modo simulado` | no | no | no | no | — |
| `aceptacion_recuperacion_vivo.py [fecha]` | AMM | no | no | no | — |
| `aceptacion_recuperacion_vivo.py` con `HTTPS_PROXY=http://127.0.0.1:9` | bloqueada a propósito | no | no | no | — |
| `cierre_vivo.py` | AMM y Open-Meteo | no | no | no | — |
| `openrouter_modelos.py` | openrouter.ai (lista pública) | no | no | no | — |
| `cotejo_salidas.py --dia … --guardar --salida …` | pila en marcha (solo GET) | no | sí (pila) | sí | — |
| `aceptacion_recuperacion_vivo_2a5.py` | pila principal (solo GET) | no | sí (pila; `docker ps` opcional) | no | — |
| `pila_desechable.py` | AMM, Open-Meteo y descargas de imágenes | no | sí | no | ≈45 min si espera un cierre |
| `evaluar_llm.py --modo real` | OpenRouter | `OPENROUTER_API_KEY` | no | no | centavos |
| `respaldo_llm_vivo.py` | OpenRouter | `OPENROUTER_API_KEY` | no | no | ≈US$ 0.02 (tope 0.05) |
| `docker compose up -d --build` | descargas de imágenes; AMM y Open-Meteo para operar | no (`.env` opcional) | sí | no | — |
| WhatsApp real | Meta | `WA_*` y webhook HTTPS público | sí | no | no se ejecutó: requiere configuración explícita del responsable |

## 7. Limitaciones conocidas

**Fuente y operación**
- **Estados de WhatsApp de Meta no verificados en vivo.** Toda la evidencia usa destinatarios simulados. `aceptado`, `entregado` y `leido` solo están probados con el webhook firmado simulado (T08).
- **±5 % exacto solo simulado.** En vivo no se puede forzar una hora con desvío exacto de 5.00 %.
- **Anomalía del AMM del 04/12.** `WEB04122026.xlsx` sirve hoy el programa del 05/12. Pulso lo rechaza bien (V06). El tamaño que sirve hoy, 7,708,614 bytes (Last-Modified 05/12 00:38:54 GMT), es una observación por HEAD de la línea C, confirmada en la revisión final, y no está en ningún archivo de evidencia; el original de 1,712,107 bytes está en V05. Un recién llegado ya no puede reconstruir el programa del 04/12, y V06 solo se reproduce mientras el AMM sirva ese archivo.
- **Medianoche.**
  - Hay una sola observación, y el corte 0 falta cuando la hora 23 llega tarde (§5).
  - `pronosticar` de una hora tardía queda `sin_ejecutar` para siempre, porque el barrido no lo marca `omitido`. Es cosmético.
  - El detalle del 409 (incluidos los `avisos`) se sobrescribe en cada intento.
- **Reinicio de la pila principal.** La evidencia es indirecta: horas de creación de contenedores y la emisión de las 09:49:53. El reinicio real se hizo solo en la pila desechable (V10).
- **UMD de prueba.** MAG-B1, en la posición 163 (341.40 US$/MWh), la eligió el script para ejercitar la marca; no es una UMD realista.

**Asistente**
- **Disponibilidad de modelos por cuenta.** La lista pública (V11) no prueba que una cuenta concreta pueda usar un modelo. Las evaluaciones reales (V12–V16) sí llamaron a ambos.
- **Fallo real del principal (V18).** OpenRouter responde 400 a un id inválido, y `asistente.clasificar` lo clasifica como «error», no como «indisponible»; el cambio al alterno es el mismo. `LLM_TIMEOUT` es común a los dos modelos, así que el caso de espera agotada fija los 0.05 s solo en el cliente del principal.
- **Ruido del MCP.** El contenedor registra un `ClosedResourceError` por consulta al cerrar la sesión (`DELETE /mcp` 200). No afecta las respuestas.

**MLflow**
- La pila principal verá las corridas importadas solo cuando se reconstruya el servicio `modelos`. En el clon limpio de `4eada6e` ya se importaron (§4).
- Las corridas duplicadas «sin-commit» siguen en el `mlflow.db` local, que git ignora.
- `entrenamiento/evaluar_llm.py` ya no puede correr dentro de la imagen, porque `.dockerignore` excluye las pruebas. Se corre localmente.

**Cobertura de pruebas**
- «Sin información posterior al corte» solo se prueba en el corte 14 y en la sombra.
- O13 («el tablero sigue sin LLM») tiene evidencia en vivo sin clave, pero no una prueba sin red explícita.
- Las comprobaciones de entrega (licencia, `.env.example` sin secretos) son de F8.
- En T07 los tres ciclos de recuperación llaman a `ar.ciclo` directamente, no por la etapa `recuperar`, y el reinicio ocurre dentro del mismo proceso.

**Evidencia**
- **Evidencia anterior a F7b.** `evidencia_cierre_simulado.json` (S01) y los archivos en vivo (V02, V04, V08, V09, V10 y los del cotejo) conservan los textos y la cadencia anteriores: encabezado «Jornada … · intervalo HH:00–HH:00 GT», alerta e incidencia sin «Hora N», `observar` cada 5 min y la fuente tardía tomada a las 08:10. No se regeneraron: S01 solo se reescribe con `PULSO_EVIDENCIA=1` y la evidencia en vivo depende del estado de la pila de esos días. Las pruebas sin red sí usan los textos y la cadencia nuevos ([F7b](F7b_hora_amm_y_cierre_al_minuto.md)).
- V08 lleva `correccion_posterior`: dos conclusiones reescritas como hipótesis, sin cambiar datos. La V09 vigente, sobre `4eada6e`, ya no lleva ninguna (la de `a537acb` sí la llevaba).
- V04–V08 declaran `commit` `a537acb`, pero se generaron con scripts que no están en ese commit o que difieren. El índice las marca fila por fila. V18 también declara `a537acb`, con 30 archivos en `sin_commit`, entre ellos su propio script. V04, V05 y V08 no se pueden repetir igual, porque dependen del estado de la pila principal del 04–05/12. V06 depende de que el AMM siga sirviendo `WEB04122026.xlsx` con el programa de otro día; a las 09:55 del 05/12 aún lo servía, según la cola de V09. V06, V07 (proxy muerto y base temporal, sin la pila principal) y V18 (necesita la clave y cuesta ≈US$ 0.016) se podían regenerar sobre `4eada6e`, pero no se regeneraron. H01, V09 y V10, que tenían la misma marca, ya se regeneraron sobre `4eada6e` con `sin_commit: []`.
- V03 (F6) no tiene `modo`.
- `aceptacion_recuperacion_vivo.py` escribe su JSON con fin de línea CRLF.
- Algunos `modo` en vivo son descriptivos y no siguen la lista corta: V06, V11 y V18.

## 8. Cómo reproducir

Desde la raíz del repositorio, con el entorno virtual del proyecto (`.venv/Scripts/python.exe` en Windows; en PowerShell, `$env:VAR="valor"` en lugar de `VAR=valor`):

```bash
# Pruebas sin red (Node en el PATH; o --sin-node)
python pruebas.py
python pruebas.py --sin-node
python pruebas.py test_medianoche test_aceptacion_recuperacion

# Evidencia simulada de la jornada (solo cuando se quiera reescribir el archivo versionado; S01 se regeneró así sobre 4eada6e)
PULSO_EVIDENCIA=1 python pruebas.py test_e2e_cierre -q

# Reproducción del entrenamiento sin red (≈10 min; --rapido ≈10 s)
python entrenamiento/reproducir.py
python entrenamiento/reproducir.py --rapido
```

```bash
# En vivo, solo GET sobre la pila en marcha (127.0.0.1:8000)
python entrenamiento/auditoria/cotejo_salidas.py --dia 2026-12-04 --guardar --salida entrenamiento/auditoria/evidencia_cotejo_salidas_20261204.json
# V05 (cerró X01): espera el PD del 04/12 y escribe la pasada final; el 05/12 terminó a las 14:06 con código 0
python entrenamiento/auditoria/aceptacion_recuperacion_vivo_2a5.py --esperar --hasta 20:00 --cada 300

# En vivo con base temporal (no toca la pila)
python entrenamiento/auditoria/aceptacion_recuperacion_vivo.py 2026-12-02
HTTPS_PROXY=http://127.0.0.1:9 HTTP_PROXY=http://127.0.0.1:9 python entrenamiento/auditoria/aceptacion_recuperacion_vivo.py 2026-12-04 --repeticiones 3 --salida <archivo nuevo> --modo "en vivo (red bloqueada a propósito)"

# Pila desechable desde un clon limpio del último commit (Docker; no toca la pila principal).
# El mismo día reemplaza V09/V10 solo con --sobrescribir; otro día genera archivos con otra fecha.
python entrenamiento/auditoria/pila_desechable.py --carpeta <carpeta nueva fuera del repo> --proyecto pulso-f7 --puertos 200 --esperar-cierre auto

# Con clave de OpenRouter (cuesta centavos)
python entrenamiento/auditoria/respaldo_llm_vivo.py
```

Para comprobar el índice (que cada archivo existe y que su `modo` coincide), use el comando que aparece al inicio de `entrenamiento/auditoria/INDICE_EVIDENCIA.md`.

## 9. Respuestas para la defensa

- **¿Cómo distinguen lo simulado de lo real?**
  - Cada JSON de evidencia lleva `modo`; las nuevas llevan también `generado`, `commit` y `comando`, y desde la revisión final `sin_commit`, que dice si el árbol de trabajo tenía cambios sin commit al generarla.
  - El índice separa simulado, datos reales sin red y en vivo, y comprueba que el `modo` de cada archivo coincida.
  - En MLflow, las corridas del asistente llevan el tag `modo=simulado|real`.
- **¿Por qué no hubo emisión a las 00:00 del 05/12?**
  - El DEM SNI de las 23:00 no estaba en ninguna consulta de 00:05 a 01:05 y a las 02:05 ya llegó consolidado. Todo indica que el retraso fue del AMM, aunque con una sola medianoche y sin el detalle del 409 no queda probado (X05).
  - Pulso no fabrica el corte 0 sin el cierre de las 23:00. El día lo cubría la curva «mañana» del corte 23 del día anterior.
  - Lo probamos sin red con `test_medianoche` y la decisión está escrita (§5).
- **¿Cómo saben que conciliar el posdespacho no cambia lo que ya se envió?**
  - `test_aceptacion_recuperacion` cierra horas reales, reinicia, publica el posdespacho y corre tres ciclos. Las tablas de cierre, reporte, mensajes y avisos quedan iguales fila por fila, con un solo mensaje por destinatario.
  - Las mutaciones a propósito (un mensaje duplicado, una cola borrada) hacen fallar la prueba.
  - En vivo, cuando el AMM publicó el PD del 04/12 (recibido a las 12:19 del 05/12), las huellas de los 17 reportes, 44 mensajes y 17 cierres de ese día quedaron iguales tras la conciliación de 24 h (MAE 6.326 MW) y dos cierres más (V05).
- **¿Arranca desde un clon limpio?**
  - Sí: `docker compose up -d --build`, sin `.env`. En el clon limpio del commit de F7 (`4eada6e`) todo quedó sano a los 39.7 s con imágenes en caché, el primer cierre corrió al arrancar y MLflow importó la línea base AMM y las 12 evaluaciones del asistente.
  - Lo probamos en una pila desechable con otro nombre de proyecto y otros puertos, y la pila principal no se tocó.
- **¿Qué pasa si el AMM está caído?**
  - La fecha queda `pendiente` con `error_acceso`, y los reintentos se espacian: 263 s, 581 s, 1182 s.
  - Operación y el asistente muestran lo disponible y marcan lo pendiente. Nunca se inventa un dato: un faltante queda `None`.
- **¿Los MAE del informe se pueden volver a obtener?**
  - Sí, sin red: `python entrenamiento/reproducir.py` reentrena los tres modelos y obtiene los 29 MAE con diferencia 0.0000, 33 de 33 Diebold-Mariano iguales y `trees.model` idéntico byte a byte.

## 10. Decisiones abiertas para el equipo

1. Corte 0 con la hora 23 tardía: (a), (b) o (c) (§5, decisión 1). La recomendación es (a) ahora y (b) si se repite.
2. Incidencias duplicadas a las 00:35 (§5, decisión 2).
3. Mostrar la interconexión neta en las horas de exportación (§5, decisión 3).
4. Aceptar los `modo` descriptivos fuera de la lista corta, o renombrarlos:
   - «en vivo (AMM real, base temporal desechable; sin tocar la pila principal)»;
   - «en vivo (lista pública de OpenRouter, sin clave)»;
   - el del respaldo LLM.
5. Si `--sin-node` debe seguir ocultando Node aunque esté instalado.
6. Si el script del respaldo LLM debe leer `.env` como respaldo o solo el entorno.
7. Si un id de modelo inválido (HTTP 400) debe clasificarse como «indisponible» en lugar de «error».
8. Si el ruido `ClosedResourceError` del MCP se acepta documentado o se silencia.
9. Cuándo reconstruir la pila principal para aplicar los cambios de F7: `compose.yaml`, la imagen de MLflow y la importación de evidencia. Recrea `mlflow` y `mcp`. Es decisión del equipo; el clon limpio de `4eada6e` ya mostró que esos cambios arrancan.

Resueltas después del commit de F7 (`4eada6e`, árbol limpio):
- `evidencia_cierre_simulado.json` ya lleva `generado`, `commit`, `sin_commit` y `comando` (antes X03; ahora S01).
- El clon limpio se repitió sobre el commit de F7 y V09 ya no lleva `correccion_posterior` (antes X06).
- H01, V09 y V10, que declaraban `a537acb` sin serlo, se regeneraron con `sin_commit: []`. V04, V05 y V08 dependen del estado de la pila principal del 04–05/12 y no se pueden repetir igual. V06 (mientras el AMM siga sirviendo `WEB04122026.xlsx` con el programa de otro día), V07 (proxy muerto y base temporal) y V18 (necesita la clave y cuesta ≈US$ 0.016) se podían repetir sobre `4eada6e`, pero no se repitieron. Todas quedan marcadas en el índice.
- La suite completa se repitió sobre el commit (antes X04; ahora S04).
