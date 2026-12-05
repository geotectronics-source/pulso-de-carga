# F7b · Hora del AMM, cierre al minuto y gráfica alineada con el AMM

Fecha: 05/12/2026, hora de Guatemala (UTC-6). Es una revisión pedida antes de F8. Se revisaron dos cosas: si la gráfica «Cubrimiento de la demanda» de Operación coincide con la gráfica «Generación Real» del AMM, y si Pulso numera las horas igual que el despacho diario del AMM (períodos 00:01–01:00, 01:01–02:00…). También se revisó con qué retraso sale el reporte. El objetivo es reportar en cuanto el AMM publica el dato real, actualizar el tablero antes y mandar el reporte después.

## 1. La idea en una frase

La numeración de Pulso ya era correcta. Lo que confundía era el rótulo y la gráfica. Ahora cada hora se nombra con el número del AMM y con el intervalo del requisito («Hora 10 · 09:00–10:00 GT»), la gráfica dibuja cada valor donde lo dibuja el AMM, y `observar` reintenta cada minuto en lugar de cada 5. Los cierres y los reportes siguen congelados.

## 2. Qué se comprobó

### 2.1 La hora N del AMM es el período (N−1):01–N:00

- La gráfica SCADA del AMM (`https://wl12.amm.org.gt/GraficaPW/graficaAreaScada?dt=DD/MM/AAAA`) devuelve filas `{hora: "1".."24", tipo, potencia}`.
- La «hora N» del AMM es el período (N−1):01–N:00 del despacho diario: la hora 1 es 00:01–01:00 y la hora 24 es 23:01–24:00. Es la misma numeración del archivo de despacho.
- Pulso guarda la hora por el **inicio** del intervalo, como pide el requisito («A las 07:05 corresponde procesar 06:00–07:00»). El índice `h` de Pulso (0..23) es la hora `h + 1` del AMM, y su intervalo es `h:00–(h+1):00 GT`.
- Comprobación con los datos del 05/12/2026:

| AMM | Pulso | Programada | Real (DEM SNI) |
|---|---|---|---|
| Hora 1 (00:01–01:00) | `h = 0`, 00:00–01:00 | AMM 1539.169 · Pulso 1539.17 | AMM consolidado 1534.04 · Pulso congelado 1534.10 |

La programada coincide al redondeo. La diferencia de 0.06 MW en el real es la consolidación del AMM (§5), no un corrimiento de hora: con un corrimiento, Pulso mostraría la hora 2 del AMM (programada 1446.2, real 1497.33).

**Conclusión:** el mapeo no tenía error y no se cambió. Lo que sí faltaba era decir el número del AMM: la tira de horas de Operación decía «09» para el intervalo que el AMM llama «hora 10».

### 2.2 La gráfica «Generación Real» del AMM

- La página `wl12.amm.org.gt/GraficaPW/` (script `graph.js`) apila la generación por tecnología y traza la línea «DEMANDA LOCAL PROG». El eje x son las horas 1..24 del AMM, es decir, cada valor se dibuja **al final** de su hora.
- Dibuja también la **hora en curso** con la generación parcial. Por ejemplo, a las 10:35 ya muestra la hora 11, sin DEM SNI.
- Su botón **Exportar** descarga un Excel con la misma tabla: HORA × DEMANDA LOCAL PROG, EÓLICO, FOTOVOLTAICA, GEOTÉRMICA, HIDROELÉCTRICA, INTERCONEXIÓN, MOTOR RECIPROCANTE, TURBINA DE GAS y TURBINA DE VAPOR.
- **El DEM SNI no está en la gráfica del AMM.** Pulso lo lee de la misma respuesta SCADA y lo superpone.

Antes, Pulso dibujaba cada valor en el centro de su intervalo (`h + 0.5`) y no mostraba la hora en curso. Por eso las dos curvas parecían corridas media hora y a Pulso le faltaba la última barra.

### 2.3 Con qué retraso salía el reporte

- El DAG corre a las HH:05 GT (`5 * * * *`), como pide el requisito.
- `observar` responde 409 hasta que el AMM publica el DEM SNI de la hora cerrada. Antes, Airflow reintentaba cada 5 min (6 reintentos, hasta HH:35).
- En 25 cierres normales en vivo, el intento de las HH:05 **siempre** recibió 409 y el reintento de las HH:10 salió bien. El reporte salía en promedio **10.2 min** después del fin de la hora.
- El AMM publica el DEM SNI de la hora N entre las N:05 y las N:10. Con reintentos de 5 min, cualquier publicación posterior a las HH:05 esperaba hasta las HH:10.

## 3. Decisiones del equipo (05/12/2026)

1. **Rótulos «Ambas».** Todo lugar que nombra **una** hora a una persona muestra el número del AMM y el intervalo del requisito: «Hora 10 · 09:00–10:00», con «GT» donde el contexto ya lo usa. La hora 23 de Pulso es «Hora 24 · 23:00–24:00» del mismo día.
2. **Cierre «HH:05 y cada minuto».** El DAG sigue a las HH:05. Solo `observar` pasa a reintentar cada minuto (30 reintentos, el último hacia las HH:35); las demás etapas conservan 6 reintentos cada 5 min. El orden no cambia: `observar` → `pronosticar` (datos del tablero) → `reportar` → `entregar`. El tablero se actualiza antes de mandar el reporte.
3. **Hora en curso «marcada en curso».** La gráfica de cubrimiento muestra la generación parcial del AMM de la hora que aún no cierra, atenuada y con el rótulo «en curso · parcial AMM». Nunca entra en cierres, reportes, desvíos, alertas, el Excel ni las cifras del asistente.
4. **Consolidado «aparte».** Los cierres y los reportes siguen congelados. `/api/operacion/{día}` expone además el valor actual del AMM para las horas cerradas, y Operación lo muestra como nota cuando difiere.
5. **Gráfica alineada con el AMM.** Cada valor horario se dibuja al final de su hora, en la posición de la hora N del AMM.
6. **Opción A: también en Pronóstico.** La gráfica «Demanda de hoy» de Pronóstico (y las de mañana y de los tres modelos) dibuja cada valor al final de su hora, igual que el cubrimiento de Operación. El corte sigue siendo hora de reloj (§4.7). Una jornada archivada abre en «24:00 · cierre» cuando su Hora 24 se congeló después del último guardado, y la Hora 24 del día anterior se dibuja en 00:00 (§4.7).

## 4. Contratos

### 4.1 Rótulo

- Python (`cierre_horario.py`):
  - `hora_amm(h) = h + 1`;
  - `etiqueta(h, gt=True)` devuelve `f"Hora {hora_amm(h)} · {intervalo(h)}"` más « GT».
- Ejemplos: `etiqueta(9) == "Hora 10 · 09:00–10:00 GT"` y `etiqueta(23) == "Hora 24 · 23:00–24:00 GT"`.
- El guion es la raya corta U+2013 y el punto medio es U+00B7.
- `intervalo(h)` y todos los campos `"intervalo"` existentes **no cambian** ni en un byte. Los lee el cotejo (`cotejo_salidas.intervalo_de_texto`) y los clientes anteriores.
- JavaScript (`dist/next.js`):
  - `ammHour(h)` devuelve `h % 24 + 1`;
  - `hourLabel(h)` devuelve «Hora N · HH:00–HH:00»; quien lo llama agrega « GT».
- `dist/operacion.js` se carga solo en sus pruebas, así que define su propio `label(h)` con el mismo texto.

### 4.2 Campos nuevos en JSON

`"hora_amm"` (entero 1..24) y `"etiqueta"` (texto) van siempre junto al `"intervalo"` sin cambios en:
- `GET /api/consulta/ahora` y `GET /api/consulta/hora`;
- cada fila de `horas[]` y `resumen.max_desvio` de `GET /api/consulta/jornada/{fecha}`;
- `GET /api/cierre/{hora}`;
- los resultados de las herramientas MCP (`fecha_hora_actual` los pasa tal cual).

El intervalo de jornada «00:00–24:00 GT» no lleva etiqueta.

### 4.3 Textos del reporte y de los avisos

Solo los reportes nuevos usan el formato nuevo. Las filas ya guardadas conservan su texto, y el cotejo lee los dos formatos.

| Texto | Antes | Ahora |
|---|---|---|
| Encabezado del reporte | `Jornada 05/12/2026 · intervalo 09:00–10:00 GT` | `Jornada 05/12/2026 · Hora 10 · 09:00–10:00 GT` (+ « · cierre tardío») |
| Alerta | `Pulso · ALERTA de desvío · 05/12/2026 09:00–10:00 GT` | `Pulso · ALERTA de desvío · 05/12/2026 · Hora 10 · 09:00–10:00 GT` |
| Incidencia | `Pulso · Incidencia del cierre 05/12/2026 09:00–10:00 GT` | `Pulso · Incidencia del cierre 05/12/2026 · Hora 10 · 09:00–10:00 GT` |
| Aviso anticipado, por hora | `18:00–19:00 GT: Pulso …` | `Hora 19 · 18:00–19:00 GT: Pulso …` |
| Aviso anticipado, tramo agrupado | `00:00–24:00 GT (24 h): …` | `Horas 1–24 · 00:00–24:00 GT (24 h): …` |

### 4.4 `GET /api/operacion/{día}`: `en_curso` y `consolidado`

`scada`, `cierres` y `plan` conservan su significado. Se agregan dos claves:

- **`en_curso`:** `null` o `{hora, hora_amm, etiqueta, consultado, parcial: true, vapor, geo, viento, solar, hidro, gas, motores, inter, programada}`.
  - Solo aparece si el día es hoy en Guatemala y `hora` es la hora actual de GT.
  - Es `null` mientras las siete tecnologías no sumen generación positiva. El AMM no deja en nulo las horas que aún no llena: manda 0.0 en todas las tecnologías (se comprobó en la lectura del 05/12 a las 11:26 GT, con las horas 13 a 24 en 0.0). Sin este filtro, la gráfica dibujaba una caída de toda la generación a 0 MW rotulada «en curso». Un 0.0 suelto dentro de una hora con generación se respeta, porque las turbinas de gas o la solar de noche valen 0 de verdad.
  - Es la generación parcial que el AMM ya publicó de la hora que aún no cierra. No trae DEM SNI.
  - `scada[hora]` sigue vacío: la hora en curso nunca entra en `scada`.
  - El caché de 60 s podría llevar un `en_curso` viejo al cruzar la hora; `operation()` lo filtra.
- **`consolidado`:** `{"<h>": {real, inter, vapor, geo, viento, solar, hidro, gas, motores, generacion, consultado, dif_real}}`.
  - Las claves son `str(h)` sin ceros a la izquierda, como en `cierres`.
  - Hay una entrada por cada hora **congelada** cuya lectura actual del AMM trae DEM SNI.
  - `dif_real = round(real actual del AMM − real congelado, 2)`.

### 4.5 Gráfica de cubrimiento

- El índice `h` de Pulso se dibuja en `x(h + 1)`, la convención del AMM (fin de hora).
- El eje va de 0 a 24, con marcas en 1 y 3, 6, …, 24 rotuladas con el número de hora del AMM.
- La banda de la hora elegida y las zonas de clic siguen cubriendo el intervalo completo, `x(h)..x(h + 1)`.
- La hora en curso se dibuja atenuada y rayada, con el rótulo «en curso · parcial AMM».
- El consolidado se muestra solo si `|dif| ≥ 0.05 MW`. Así el redondeo del AMM de 5 a 2 decimales nunca aparece como diferencia.

### 4.6 Reintentos

- El DAG sigue en `5 * * * *`.
- Solo la tarea `observar` cambia, a `retries=30` y `retry_delay=timedelta(minutes=1)`. `default_args` sigue en 6 reintentos cada 5 min para las demás tareas (`recuperar` conserva sus 2 reintentos y `pronosticar` su corte a las HH:20).
- El planificador interno (`PULSO_CIERRE_INTERNO=true`) hace lo mismo: `observar` cada 60 s hasta las HH:35 y el resto cada 5 min (`pronosticar`, hasta las HH:20).
- El significado de las incidencias no cambia: `on_failure_callback`, `reportar` con `all_done`, el barrido de `recuperar` y la marca de cierre tardío funcionan igual.

### 4.7 Gráfica «Demanda de hoy» de Pronóstico (Opción A)

- El eje es la hora de reloj de 0 a 24 (`x(t) = 64 + 964·t/24` en el `viewBox` de 1060 × 280), con marcas 01:00, 03:00, 06:00, …, 24:00, las mismas posiciones que las horas 1, 3, 6, …, 24 del cubrimiento de Operación.
- El índice `h` se dibuja en `x(h + 1)`: la real, la programada, la proyección del corte y la última emisión válida. Con los datos del 05/12, la Hora 1 · 00:00–01:00 (real 1534.04 frente a programada 1539.17 en el AMM) queda en «01:00» y la Hora 24 · 23:00–24:00 en el borde derecho, «24:00».
- El corte sigue en hora de reloj: la línea «Emisión HH:00» va en `x(HH)`. La hora que termina en el corte, (HH−1):00–HH:00, cae exactamente sobre la línea en cuanto tiene medición, y el primer objetivo, HH:00–(HH+1):00, en `x(HH + 1)`. La zona sombreada de la proyección empieza en la línea de corte. En el corte 24:00 (jornada cerrada) no hay línea.
- **Medición pendiente.** Entre las HH:00 y la publicación del DEM SNI (unos minutos) la última lectura del corte llega sin real. El deslizador no la da por cerrada: «13:00 · Hora 13 · 12:00–13:00 pendiente de DEM SNI» (o «pendiente de medición» fuera del AMM), y su `aria-valuetext` agrega «última medida: Hora 12 · 11:00–12:00 GT». Las tarjetas siguen en la Hora 12 y su punto queda una hora antes de la línea hasta que llega el DEM SNI.
- **Proyección pendiente.** Si el corte aún no tiene emisión, la gráfica dice cuál dibuja: el rótulo de la línea es «Corte 13:00 pendiente · se muestra la emisión de las 12:08 (corte 12:00)», la leyenda cambia a «Última emisión válida (corte 12:00)», cada punto se describe como «Última emisión válida (12:08, corte 12:00) · Hora 14 · 13:00–14:00 GT · … MW» y el `<title>` del SVG lo repite. Sin ninguna emisión válida anterior queda «Corte HH:00 · proyección pendiente». El rótulo pasa al lado izquierdo de la línea cuando no cabe a la derecha.
- **Día anterior en 00:00.** La Hora 24 · 23:00–24:00 del día anterior termina a las 00:00 de hoy: su real y su programa se dibujan en `x(0)`, con la descripción «… · Hora 24 · 23:00–24:00 GT del día anterior · … MW». Es la hora que nombran las tarjetas en el corte 00:00, así que también cae sobre su línea.
- El selector «Corte de emisión» conserva los rótulos de reloj («14:00 · actual»; «24:00 · cierre» al final de una jornada completa). El deslizador se rotula «Corte» y muestra «14:00 · hasta la Hora 14 · 13:00–14:00» («00:00 · sin horas cerradas» en el corte 0); su `aria-valuetext` agrega «siguiente: Hora 15 · 14:00–15:00».
- Cada punto lleva en su descripción emergente la serie, «Hora N · HH:00–HH:00 GT» y el valor en MW. Las cuatro tarjetas nombran la hora medida con el mismo rótulo; la de desviación lo agrega desde este cambio («Hora 14 · 13:00–14:00 GT · real frente al programa al cierre · reporte 14:05 GT»).
- «Demanda de mañana» (`nextChart`) usa el mismo eje: la Hora 1 de mañana en 01:00 y la Hora 24 en 24:00. «Comparación de los tres modelos» va del corte (t = 0) a las 24:00 de mañana; el valor `i` (hora `corte + i`) se dibuja en `x(i + 1)`, y la línea «Mañana» queda en la medianoche, el fin de la Hora 24 de hoy.
- Funciona igual con la fuente «Demostración» y con las jornadas ingresadas por API.
- **Jornadas archivadas.** La Hora 24 cierra a las 00:05 del día siguiente, después del último guardado (`readings` trae 23 horas). La pestaña toma como fin de la jornada las horas que de verdad muestra (`dayEnd`: lecturas más horas congeladas), así que el selector y el deslizador llegan a «24:00 · cierre» y la jornada abre ahí: sin línea de corte, la Hora 24 medida en el borde derecho, «Pronóstico de la siguiente hora» en «Jornada cerrada» y la Hora 24 en las alertas observadas. `knownReadings` solo agrega una hora congelada si es anterior al corte: en el corte 23:00 la Hora 24 vuelve a ser el objetivo siguiente (su pronóstico y su aviso anticipado) y no se dibuja ni se cuenta como medida. El Excel se descarga desde un corte con emisión (23:00 o anterior) y su hoja «Jornada» sigue incluyendo todas las horas congeladas tras el último guardado, como antes.
- No cambia ningún dato: solo la posición en x, los rótulos y la leyenda. El servicio y los valores del Excel quedan igual.

### 4.8 Otros rótulos revisados con la Opción A

- **Operación, lista de mérito.** El encabezado del bloque usa los números del AMM: «Demanda máxima · Horas 19–21 · 18:00–21:00» (antes «18:00–20:59», el formato del libro del AMM); un bloque de una sola hora usa «Hora N · HH:00–HH:00». El texto del reporte y del WhatsApp no cambia.
- **Operación, Hora 24 abierta.** La nota de la UMD dice «Se reporta con el cierre de las 00:05 GT del día siguiente.», como la tarjeta del cierre.
- **Operación, copias sin cierres.** En una captura que no trae `cierres` (p. ej. 2026-12-03 y 2026-11-29 en `Demo_Pulso.html`), la cinta de 24 horas ya no afirma «sin cierre congelado»: dice «cierre no incluido en la copia» (o «estado del cierre no disponible» si el servicio no lo devolvió). La leyenda de «medida» pasa a «medición de la captura; la captura no registra su cierre».
- **Programa de mañana.** El formulario pide «24 valores en MW, de la Hora 1 · 00:00–01:00 a la Hora 24 · 23:00–24:00» (antes «de 00 a 23 h»).

## 5. Hora en curso y consolidado

**Hora en curso.** Entre las HH:00 y el cierre, el AMM ya publica generación parcial de la hora que corre. Pulso la muestra igual que el AMM, pero rotulada y aparte (`en_curso`). No tiene DEM SNI, así que no se puede medir un desvío, y su generación aún va a cambiar. Por eso nunca entra en `scada`, en el cierre, en el reporte, en las alertas, en el Excel ni en el asistente.

**Consolidado.** El AMM publica en tiempo real con 5 decimales y más tarde reemplaza el dato por el consolidado con 2. A veces la revisión es grande:

| Jornada | Hora | Congelado en el cierre | Consolidado del AMM | Diferencia |
|---|---|---|---|---|
| 04/12/2026 | Hora 11 · 10:00–11:00 GT (`h = 10`), DEM SNI | 1892.38 MW | 1953.76 MW | +61.38 MW |
| 04/12/2026 | Horas 19–21 (`h = 18..20`), hidroeléctrica | — | — | hasta 107 MW |
| 05/12/2026 | Todas las horas revisadas | — | — | ≤ 7.4 MW |

El reporte de esa hora ya salió con 1892.38 MW. Cambiarlo haría que el tablero dijera algo distinto de lo que recibieron los coordinadores. Por eso el cierre sigue congelado (decisión F6) y el consolidado se muestra **aparte**: en Operación, para la hora cerrada elegida, «AMM consolidado: X MW (dif ±Y MW frente al cierre)», y en la gráfica como marcas finas. Pronóstico sigue mostrando el valor congelado.

## 6. Límites conocidos

- **Hueco entre las HH:00 y la publicación del DEM SNI.** La hora que acaba de terminar ya tiene generación en el AMM, pero aún no tiene DEM SNI. `parse_scada` la deja vacía y `en_curso` solo cubre la hora actual. Durante esos minutos (hasta las HH:10, aproximadamente) Pulso muestra un hueco donde el AMM ya muestra una barra. En Pronóstico el deslizador ya la nombra «pendiente de DEM SNI» (§4.7); en Operación sigue siendo un hueco, y marcarla allí es una extensión posible que aún no se decidió.
- **Reintentos de Airflow 3.** `retry_delay` se cuenta desde el final de cada intento fallido, y se suman el arranque de la tarea (LocalExecutor) y la latencia del scheduler. Treinta reintentos de 1 min pueden pasar de las HH:35: entre las HH:37 y las HH:45 en el peor caso, por ejemplo con tiempos de espera del AMM de 18 s. Se aceptó así para conservar el mensaje de incidencia; un plazo fijo lo cambiaría. Cada run puede mostrar hasta 30 intentos fallidos en la interfaz de Airflow. `execution_timeout` sigue en 10 min.
- **Otras fuentes de retraso que no cambian.** `recuperar` corre antes de `observar` (un ciclo del AMM de hasta 240 s, más el barrido de huecos de hasta 6 horas). `pronosticar` conserva reintentos de 5 min hasta las HH:20: un 409 por clima faltante puede retener `reportar` hasta 5 min más, porque `reportar` espera a `pronosticar` con `all_done`. En esos casos el reporte puede salir más tarde que la publicación del AMM. Hay que medirlo en cierres en vivo después de reconstruir la pila.
- **«La hora 10» en una pregunta.** Desde la revisión de F7b, el asistente lee «la hora N» o «Hora N» (de 1 a 24, sin minutos ni am/pm) con el número del AMM, el mismo de los rótulos: «la hora 10» es la «Hora 10 · 09:00–10:00 GT», «la hora 1» es 00:00–01:00 y «la hora 24» es 23:00–24:00 del mismo día (antes no se reconocía). «A las 10», «10:00», «10 pm» y «de 10 a 11» siguen siendo hora de reloj, el intervalo que empieza a las 10:00. La regla 2 del prompt le da la misma lectura al modelo. Las respuestas citan la etiqueta completa, así que la hora usada siempre queda escrita. Si el equipo prefiere otra lectura, se cambia en `_HORA_AMM` y en la regla 2.
- **Medianoche.** De 00:00 a 00:59 Operación sigue la Hora 24 del día anterior, y la hora en curso (Hora 1 de la jornada nueva) solo se dibuja en la jornada de hoy. La leyenda del cubrimiento lo avisa: «La Hora 1 · 00:00–01:00 GT del AAAA-MM-DD está en curso: elige esa fecha para ver su generación parcial».
- **Pronóstico ya no dibuja al inicio del intervalo.** Hasta la primera versión de F7b, «Demanda de hoy» dibujaba cada valor al inicio de su intervalo (00:00 = Hora 1 del AMM) y la leyenda lo advertía. Con la Opción A (decisión 6, §4.7) se dibuja al final de su hora, como el cubrimiento de Operación y la gráfica del AMM; el corte sigue siendo hora de reloj, así que la hora que termina en el corte cae sobre su línea en cuanto tiene medición.
- **Consolidado y ruido.** Sin el umbral de 0.05 MW, cada hora mostraría diferencias de unos 0.004 MW por el redondeo. Las revisiones grandes (+61.38 MW en la hora 11 del 04/12) quedan ahora a la vista junto al valor congelado. Es a propósito.
- **Capturas sin los campos nuevos.** `dist/op_snapshot.js` y `dist/live_snapshot.js` se generaron antes de este cambio y no traen `en_curso`, `consolidado`, `hora_amm` ni `etiqueta`. No hay generador de capturas en el repositorio, así que no se regeneraron. El JavaScript trata la falta de esos campos como ausencia. `Demo_Pulso.html` se regeneró con `train.write_portable()` y usa el código nuevo con las capturas anteriores.
- **Evidencia versionada.** `entrenamiento/auditoria/evidencia_cierre_simulado.json` y los archivos de evidencia en vivo conservan los textos y la cadencia anteriores (encabezado «· intervalo …», reintentos de 5 min). No se regeneraron. `evidencia_cierre_simulado.json` solo se reescribe con `PULSO_EVIDENCIA=1`.
- **Excel.** La hoja agrega la columna «Hora AMM» junto a la columna de la hora. Todos los lectores encontrados usan el nombre del encabezado, no la letra de columna.
- **Aviso anticipado más largo.** Los rótulos más largos acercan antes el texto al límite `MAX_PARAMETRO = 900`, así que los tramos agrupados aparecen antes.
- **La pila en marcha.** `./airflow/dags` está montado en el contenedor de Airflow: el cambio de reintentos del DAG se aplica sin reiniciar. Todo lo demás (servicio, `dist/`, MCP) va en la imagen `pulso` y solo se ve después de que el equipo reconstruya o reinicie la pila.

## 7. Cómo reproducir

**Resultado (05/12/2026, árbol sin commit, después de la revisión).** `python pruebas.py`: 327 pruebas en 23 módulos, 0 fallos (eran 303 en 22). Las 24 nuevas están en `test_cierre_horario` (+5), `test_cotejo_salidas` (+4), `test_asistente` (+3), `test_operacion_js` (+1), `test_tablero_html` (+2) y el módulo nuevo `test_operacion_amm` (9). Con `--sin-node`: 308 OK y 19 omitidas por Node. `Demo_Pulso.html` se regeneró con `train.write_portable()` y es idéntico byte a byte a una corrida temporal de `write_portable(out=…)`.

**Opción A (05/12/2026, árbol sin commit).** `python pruebas.py`: 332 pruebas en 23 módulos, 0 fallos (eran 327). Las 5 nuevas: `test_tablero_front` +4 (`test_e_grafica_de_hoy_al_final_de_cada_hora_como_el_amm`, `test_f_grafica_con_proyeccion_pendiente` y la clase `GraficaDemostracion` con 2; `test_d` suma la Hora 24 archivada en el borde derecho) y `test_tablero_html` +1 (`test_leyenda_de_la_grafica_de_hoy`). Ejecutan `app.js` y `next.js` reales con Node y fallan con la colocación anterior (Hora 1 en x = 64, sin marcas «01:00» ni «24:00»). `Demo_Pulso.html` se regeneró con `train.write_portable()`.

**Revisión de la Opción A (05/12/2026, árbol sin commit).** `python pruebas.py`: 334 pruebas en 23 módulos, 0 fallos (eran 332). Nuevas: `test_g_medicion_pendiente_en_el_corte` (`test_tablero_front`) y `test_programa_de_manana_con_las_horas_del_amm` (`test_tablero_html`). Ampliadas: `test_d` (la jornada archivada abre en «24:00 · cierre», sin línea ni «siguiente hora»; en el corte 23:00 la Hora 24 no se dibuja ni se cuenta como medida), `test_e` (Hora 24 del día anterior en 00:00), `test_f` (rótulo, leyenda, `<title>` y puntos con la emisión que se muestra), `GraficaDemostracion` (corte 00:00 con la hora del día anterior sobre la línea) y los escenarios `vivo` y `portable` de `test_operacion_js` (§4.8). `test_leyenda_de_la_grafica_de_hoy` pasó a `IndexHtml`: solo lee `index.html` y ahora corre también con `--sin-node` (310 OK y 24 omitidas por Node). `Demo_Pulso.html` se regeneró con `train.write_portable()`.

Desde la raíz del repositorio, con el entorno virtual del proyecto:

```bash
# Suite completa sin red (Node en el PATH)
python pruebas.py

# Solo lo que toca este cambio
python pruebas.py test_cierre_horario test_dag_airflow test_medianoche test_e2e_cierre test_cotejo_salidas test_consulta_mcp test_asistente test_asistente_integracion test_operacion_amm test_operacion_js test_tablero_front test_tablero_html

# Regenerar la copia portátil después de cambiar dist/
python -c "import train; train.write_portable()"
```

Para comparar a mano con el AMM:

1. Abra `https://wl12.amm.org.gt/GraficaPW/` y pulse **Exportar**: el Excel trae una fila por hora 1..24.
2. Con la pila en marcha, abra `http://127.0.0.1:8000/api/operacion/AAAA-MM-DD` (solo GET).
3. La fila «HORA = N» del Excel corresponde a `scada[N−1]`, a `cierres["N−1"]` y a la marca «N» del eje de la gráfica de cubrimiento.
4. Para una hora cerrada, `consolidado["N−1"].real` es el DEM SNI actual del AMM, y `cierres["N−1"].real` es el valor congelado del reporte.

## 8. Respuestas para la defensa

- **¿Pulso estaba corrido una hora?** No. La hora N del AMM es el período (N−1):01–N:00, y Pulso la guarda por su inicio, (N−1):00, como pide el requisito. Se comprobó con la hora 1 del 05/12. Lo que faltaba era nombrarla con el número del AMM.
- **¿Por qué no basta con «Hora 10»?** El requisito habla de intervalos («06:00–07:00»), y el AMM y el despacho diario hablan de números de hora. El rótulo muestra los dos para que un operador de cualquiera de los dos lados lo lea sin traducir.
- **¿Por qué no cambiar el DAG a las HH:10?** El requisito fija las HH:05, y el AMM a veces publica antes de las HH:10. Reintentar cada minuto toma el dato en cuanto aparece.
- **¿Por qué no se corrige el reporte con el consolidado?** El reporte ya salió. Si cambiara, el tablero diría algo distinto de lo que recibieron los coordinadores. El consolidado se ve aparte y con su diferencia.
- **¿La hora en curso puede disparar una alerta?** No. No tiene DEM SNI, va en una clave aparte (`en_curso`) y las pruebas verifican que `scada` de esa hora sigue vacío.

## 9. Decisiones abiertas para el equipo

1. Confirmar la lectura de «la hora N» en las preguntas al asistente. Se implementó como el número del AMM, igual que los rótulos (§6); «a las N» sigue siendo hora de reloj.
2. Si la hora que acaba de terminar, sin DEM SNI todavía, se muestra «pendiente de DEM SNI» con su generación.
3. ~~Cuándo reconstruir la pila principal~~. Se reconstruyó el 05/12 a las 14:11 GT, después del posdespacho del 04/12 (§10).
4. Qué programa dibuja «Demanda programada» en las horas en que el archivo de despacho trae cuartos de hora (§10.3): Pulso usa el promedio ponderado por duración (el método de F2, con el que se entrenó y se calcula el desvío); la gráfica del AMM muestra el cuarto de hora máximo. Como mínimo, conviene explicarlo en la leyenda.
5. Si el cierre al minuto debe seguir congelando el primer DEM SNI que publica el AMM, que luego revisa entre +14 y +24 MW en algunas horas (§10.2), o esperar unos minutos más a cambio de reportar más tarde.

## 10. Verificación en vivo después de reconstruir (05/12/2026)

La pila principal se reconstruyó con `docker compose up -d --build` a las 14:11 GT, después del cierre de la Hora 14 y de la pasada final del posdespacho del 04/12 (V05). Se conservaron los volúmenes. Tres verificadores de solo lectura (GET, Airflow y MLflow) cotejaron la pila contra el AMM, y otros agentes intentaron refutar cada hallazgo. Ninguno resultó ser un defecto.

### 10.1 Qué se comprobó

- **Datos (15 horas cerradas).** `cierres[h].real` es el primer DEM SNI publicado de la Hora h+1. Se vio en vivo en la Hora 14 (1792.56882, que el AMM revisó a 1793.64 hacia las 14:40) y en la Hora 15 (1882.15184, publicado a las 15:09:57 y congelado a las 15:10:19). `consolidado[h].real` es el valor actual del AMM y `dif_real` = consolidado − congelado, con su signo, en las 15 horas.
- **Hora en curso.** `en_curso` solo aparece para la hora del reloj, con la generación parcial del AMM y sin DEM SNI. Las horas futuras que el AMM llena con 0.0 no aparecen como cierre.
- **Excel, consulta y MCP.** El libro, generado con los JS servidos (iguales byte a byte a `dist/`), trae «Hora AMM» = h+1 en Jornada y Proyección, con 0 diferencias frente a los cierres. `/api/cierre`, `/api/consulta/*` y las herramientas MCP traen `hora_amm` y `etiqueta` correctos.
- **Reportes.** Los 14 reportes del 05/12 anteriores a la reconstrucción conservan «· intervalo HH:00–HH:00 GT» (§6, evidencia versionada). El primero con el código nuevo (Hora 15, 15:10:23) dice «Jornada 05/12/2026 · Hora 15 · 14:00–15:00 GT», igual que sus dos mensajes simulados.
- **MLflow.** «Pulso-Asistente» tiene 12 corridas de evaluación; «Pulso - Demanda SNI» conserva Ridge, SARIMAX, LightGBM y la línea base AMM, y los tres modelos registrados siguen con el alias «operativo».
- **Tablero en el navegador.** Las tarjetas y los rótulos usan «Hora N · …». «Demanda de hoy» pone la Hora 14 en 14:00 y la proyección empieza en 15:00. El cubrimiento dibuja la hora en curso rayada y marcada «en curso · parcial AMM», con los círculos del consolidado aparte.

### 10.2 Retraso real del reporte

Hora de salida del reporte del 05/12 e intentos de `observar` (logs de Airflow):

| Cierre | Reintentos | Reporte | Intentos |
|---|---|---|---|
| Horas 2–5 y 7–10 | cada 5 min | HH:10 | 2 |
| Hora 11 · 10:00–11:00 | cada minuto | 11:07:13 | 3 |
| Hora 12 · 11:00–12:00 | cada minuto | 12:08:20 | 4 |
| Hora 13 · 12:00–13:00 | cada minuto | 13:09:20 | 5 |
| Hora 14 · 13:00–14:00 | cada minuto | 14:10:26 | 6 |
| Hora 15 · 14:00–15:00 | cada minuto | 15:10:23 | 6 |

Con los reintentos de 1 minuto el reporte sale entre 20 y 60 s después de que el AMM publica el DEM SNI: la Hora 11 se publicó a las 11:06:49 y la Hora 15 a las 15:09:57. Ese día el AMM publicó cada hora un poco más tarde (de HH:07 a HH:10). A las 14:09:19 el AMM todavía no tenía el DEM SNI de la Hora 14. Por eso las últimas horas salieron cerca de HH:10: el retraso es del AMM, no del sondeo.

El costo del cierre al minuto es que congela el primer valor publicado. El AMM revisó después las Horas 11, 12 y 13 en +24.18, +24.38 y +14.9 MW (las demás en menos de 7 MW). Ninguna alerta cambió. El tablero muestra la revisión aparte como «AMM consolidado» (decisión 5 de §9).

### 10.3 Programa del archivo frente al programa que grafica el AMM

En 18 horas la «Demanda programada» de Pulso coincide con la DEMANDA LOCAL PROG del AMM con menos de 0.003 MW de diferencia. En las Horas 11, 12, 13, 19, 20 y 21 del 05/12 difiere hasta en 39 MW. El motivo es que en esas horas la hoja PROGRAMA de `WEB05122026V1.xlsx` viene en cuartos de hora:

- el AMM grafica el cuarto de hora máximo de la hora (Hora 11: 1718.82, el de 10:31–10:45);
- Pulso usa el promedio ponderado por duración (1702.04), como en F2 y en el entrenamiento.

No hay redespacho ni error de lectura. El desvío y las alertas se calculan contra el promedio. Con el máximo, la Hora 13 daría +6.4 % en vez de +5.85 %; seguiría siendo alerta. Queda como decisión 4 de §9.
