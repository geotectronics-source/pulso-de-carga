# F6 · Verificación y cierre del tablero

> Las lecturas de detalle añadidas el 07/12/2026 (banda de incertidumbre, desempeño de los modelos, mapa de desvíos y otras) están en [F6b](F6b_lecturas_de_detalle.md).

## 1. La idea en una frase

Todas las salidas de una misma hora cerrada (Pronóstico, Operación, Excel, reporte, WhatsApp y asistente) leen el mismo cierre persistido y muestran las mismas cifras. Un script lo comprueba cada vez que se necesite.

## 2. Punto de partida: la auditoría

Antes de programar se auditó la pila en vivo del 4 de diciembre de 2026. En 13 horas cerradas, el DEM SNI y el programa coincidían en `/api/pronostico`, `/api/operacion`, el cierre congelado, el reporte y el Excel: 0 diferencias. La coincidencia era en parte suerte. El programa vigente seguía siendo el mismo que el congelado, y bastaba una revisión del AMM para que el tablero y el reporte se separaran.

La auditoría encontró 15 huecos (G01–G15). Los principales:

| Hueco | Problema |
|---|---|
| G01 | Operación abría en las 00:00, no seguía la última hora cerrada y no cambiaba de día a medianoche |
| G02 | No se veía si una hora estaba congelada o reportada, ni el estado de los mensajes; las horas que nunca se cerraron aparecían como alertas |
| G03 | El Excel rotulaba las filas de hoy con la primera emisión del corte y no con la última |
| G04 | Sin emisión en el corte, el tablero quedaba en blanco |
| G05 | No había pestaña para el asistente |
| G06 | Horas cerradas comparadas con el programa vigente y no con el congelado |
| G07 | Sin panel de la recuperación del AMM |
| G08 | Una respuesta en vivo con avisos se rotulaba como captura |
| G09 | Sin jornadas anteriores; el selector de corte estaba desactivado en vivo |
| G10 | Faltaban columnas en el Excel (archivo, versión, referencia, estado del reporte) |
| G11 | El tablero mostraba como alerta el ±5 % exacto |
| G12 | Bastaba un clic en cualquier parte de la fila para marcar la UMD, sin confirmación |
| G13 | Las escrituras (marcar la UMD, solicitar fechas al AMM) aceptaban cualquier origen |

## 3. Decisiones del equipo

1. **Programa congelado al cierre.** Una hora cerrada usa en todas las salidas el programa vigente cuando se cerró, y su desvío es el del reporte. Las horas futuras usan el programa vigente. Cada valor lleva su etiqueta: «Programa al cierre» o «Programa vigente».
2. **Asistente como tercera pestaña.** El chat gerencial vive en el mismo tablero y no en una página aparte.

## 4. Paso a paso de lo realizado

### 4.1 Backend (`operacion_api.py`, `pronostico_vivo.py`, `amm_recuperacion.py`, `service.py`)

- **`GET /api/operacion/{día}`:**
  - Para las horas congeladas, `plan.hours[h]` lleva ahora el programa al cierre.
  - Una clave nueva, `cierres`, trae por hora: el programa al cierre, el archivo y su versión, el real, el desvío del reporte, la alerta, la UMD reportada, el estado del reporte y los mensajes, y si el programa cambió después del cierre.
  - El caché interno sigue con el programa vigente. Lo necesitan las etapas del cierre y la nota «El programa vigente ahora es …» del asistente.
  - Desde F7b trae dos claves más, sin cambiar `scada`, `cierres` ni `plan` ([F7b](F7b_hora_amm_y_cierre_al_minuto.md)):
    - `en_curso`: la generación parcial que el AMM ya publicó de la hora actual, solo para hoy y solo si las tecnologías suman generación positiva, con `hora`, `hora_amm`, `etiqueta`, `consultado`, `parcial: true`, las tecnologías, la interconexión y la programada. No trae DEM SNI y nunca entra en `scada`;
    - `consolidado`: por cada hora congelada, el valor actual del AMM (real, tecnologías, generación, hora de consulta) y `dif_real`, la diferencia del real frente al congelado.
- **Pronóstico:**
  - Cada lectura lleva `program_ref` («cierre» o «vigente») y el desvío del reporte.
  - El modelo y la firma de emisión siguen usando el programa vigente. La superposición nunca provoca una emisión nueva; una prueba lo comprueba.
- **Jornadas anteriores:**
  - `GET /api/pronostico/dias` lista las jornadas guardadas.
  - `GET /api/pronostico/{día pasado}` devuelve la corrida archivada en solo lectura: no recalcula ni consulta al AMM, y vuelve a aplicar los cierres congelados después del último guardado.
  - Un día futuro devuelve 422.
- **Guarda de escritura (`autorizar_operador`):**
  - Protege marcar la UMD, `PUT /api/days/*` y `POST /api/amm/solicitar/*`.
  - Una petición de navegador se rechaza con 403 si viene de otro sitio, si su Origin no coincide con el Host o si el Host no está en `PULSO_HOSTS` (defensa contra *DNS rebinding*).
  - Con `PULSO_OPERADOR_TOKEN` definida, toda escritura exige además `X-Pulso-Token`.
  - Los clientes que no son navegador (Airflow, `replay.py`, curl) pasan; `replay.py` envía el token si está definido.
- **Errores de entrada:** una hora sin lista de mérito devolvía un 500 y ahora devuelve 409.

### 4.2 Pronóstico y Excel (`app.js`, `next.js`, `export.js`)

- **KPI de la hora:** muestran «Programa al cierre», con archivo y versión, y el desvío del reporte. Si el programa se revisó después, lo indican.
- **Alertas en tres grupos:**
  - alertas observadas en el reporte del cierre, con el estado de los mensajes;
  - horas sin cierre comparadas con el programa vigente, en un estilo neutro porque no generaron aviso;
  - aviso anticipado de la emisión mostrada.
- **Texto del desvío:** `pctText` es una copia de `_pct_texto` de Python. Se comparó en 20,012 valores sin diferencias, y ±5 % exacto no es alerta.
- **Excel:**
  - Las filas de hoy llevan la última emisión del corte, igual que el tablero y el reporte.
  - Si el corte aún no tiene emisión, usan la última válida y lo dicen en «Estado de la proyección».
  - La hoja Jornada suma la referencia del programa, el archivo, la versión, el desvío del reporte, la alerta del cierre y el estado del reporte y los mensajes.
- **Navegación y estados:**
  - El selector de corte funciona en vivo.
  - Las jornadas archivadas se abren en solo lectura.
  - La medición en vivo y la captura guardada tienen rótulos distintos.
- **Una sola lista de lecturas:** la pestaña y el Excel usan la misma función, `knownReadings`, para no volver a separarse (hallazgo 1 de la revisión).
- **Nombre de la hora (F7b):**
  - las tarjetas, la «siguiente hora» del pronóstico y las alertas nombran cada hora como «Hora 10 · 09:00–10:00 GT»: el número del AMM y el intervalo del requisito. La hora 23 es «Hora 24 · 23:00–24:00»;
  - las funciones `ammHour` y `hourLabel` viven en `next.js`, porque las pruebas con Node cargan ese archivo entero;
  - el Excel agrega la columna «Hora AMM» (entero 1..24) junto a la de la hora. Los lectores del Excel usan el nombre del encabezado, no la letra de la columna;
  - Pronóstico sigue mostrando el valor congelado de cada hora cerrada;
  - bajo el estado de conexión, la línea «Modelo en uso» (F2c, 06/12/2026) lee `GET /api/modelos` y nombra el modelo oficial con su versión, los comparadores y los retadores en sombra. Al abrir el tablero sin servidor no aparece;
  - «Comparación de modelos» (antes «Comparación de los tres modelos») dibuja una curva por cada modelo que traiga la emisión: Ridge (naranja), SARIMAX (verde), LightGBM (violeta) y, desde F2c, ElasticNet (azul). La tabla y el Excel suman la columna correspondiente. Solo la Ridge genera avisos;
  - la gráfica «Demanda de hoy» dibuja cada valor (real, programada, proyección o última emisión válida) al final de su hora, como la gráfica del AMM y el cubrimiento de Operación (Opción A, 05/12/2026): el índice `h` va en x = h + 1 sobre un eje de reloj 0..24 con marcas 01:00, 03:00, …, 24:00. El corte sigue siendo hora de reloj: la línea «Emisión 14:00» queda en las 14:00, donde cae la hora que termina en el corte (Hora 14 · 13:00–14:00) en cuanto tiene medición, y el primer objetivo (Hora 15) en las 15:00. La Hora 24 · 23:00–24:00 cae en el borde derecho, y la Hora 24 del día anterior en 00:00. Con la proyección pendiente, el rótulo de la línea, la leyenda y cada punto dicen qué emisión se dibuja («Corte 14:00 pendiente · se muestra la emisión de las 13:20 (corte 13:00)»). Las gráficas «Demanda de mañana» y «Comparación de los tres modelos» usan la misma convención (la medianoche que separa hoy de mañana es el fin de la Hora 24 de hoy). La leyenda y el `<title>` del SVG lo dicen;
  - el deslizador se rotula «Corte» y muestra la hora de reloj con la hora que termina en el corte («14:00 · hasta la Hora 14 · 13:00–14:00», o «14:00 · Hora 14 · 13:00–14:00 pendiente de DEM SNI» mientras el AMM no la publica); su `aria-valuetext` agrega la última medida y la siguiente hora. Una jornada archivada abre en «24:00 · cierre» cuando su Hora 24 se congeló tras el último guardado; en el corte 23:00 esa hora vuelve a ser el objetivo siguiente (F7b §4.7). Las cuatro tarjetas nombran la hora medida con «Hora N · HH:00–HH:00 GT» (la de desviación también, desde la Opción A), y cada punto de la gráfica lleva ese rótulo en su descripción emergente.

### 4.3 Operación (`operacion.js`, `operacion.css`)

- **Seguimiento de la hora:** usa el reloj del servicio (`/api/consulta/ahora`) para seguir la última hora cerrada. A las 00:xx muestra las 23:00 del día anterior. Se actualiza cada minuto mientras está visible, y elegir otra hora detiene el seguimiento.
- **Tira de 24 horas:** cada hora muestra su estado (sin medición, en vivo, congelada, reportada, alerta o tardía) y funciona con teclado.
- **Tarjeta «Cierre de la hora»:** muestra el programa al cierre, el real frente al programa, el desvío del reporte, la UMD reportada y los mensajes por grupo con su estado (SIMULADO, entregado, leído, fallido…), y el texto del reporte.
- **Panel «Recuperación del AMM»:** de solo lectura, con los archivos de la jornada (original, versiones, redespachos), los cierres que usaron cada archivo, la cola, la conciliación del posdespacho y los últimos intentos.
- **UMD:**
  - Solo se marca con el botón **Marcar**.
  - Pide confirmación si la hora ya fue reportada o si reemplaza una marca.
  - Muestra un mensaje distinto para cada error (401, 403, 404, 409 y 422).
  - Pide el token en un campo enmascarado y lo guarda solo en `sessionStorage`.
- **Construcción segura:** todo el contenido que viene del servidor se arma con `textContent`, no con `innerHTML`.
- **Alineada con el AMM (F7b):**
  - el selector de hora, el título del mix, la tarjeta de cierre y los mensajes de la UMD nombran la hora como «Hora 10 · 09:00–10:00»; cada chip de la tira de 24 horas muestra el número del AMM (1..24) y lleva el rótulo completo en su descripción (`title` y `aria-label`);
  - el «Cubrimiento de la demanda» dibuja cada valor al final de su hora, como la gráfica «Generación Real» del AMM: la hora N del AMM en x = N, con el eje rotulado 1, 3, 6, …, 24 y el título «Hora AMM (fin del intervalo)». Antes lo dibujaba en el centro del intervalo y las dos curvas parecían corridas media hora. La banda de la hora elegida sigue cubriendo el intervalo completo;
  - la hora en curso se dibuja atenuada y rayada, rotulada «en curso · parcial AMM», con la generación parcial de `en_curso`. No cuenta para el desvío, las alertas, el Excel ni el asistente. Si las siete tecnologías no suman generación positiva (el AMM manda 0.0 en las horas que aún no llena), no se dibuja: ni el servicio ni el tablero la toman como hora en curso;
  - de 00:00 a 00:59 la vista sigue la Hora 24 del día anterior; la leyenda del cubrimiento avisa que la Hora 1 de la jornada nueva está en curso y que se ve al elegir esa fecha;
  - para una hora cerrada, si el AMM consolidó después otro DEM SNI, la tarjeta dice «AMM consolidado: X MW (dif ±Y MW frente al cierre)» y la gráfica lo marca. Solo aparece con una diferencia de 0.05 MW o más, para que el redondeo del AMM de 5 a 2 decimales no se vea como diferencia. El cierre y el reporte no cambian.

### 4.4 Pestaña Asistente (`index.html`, `asistente.js`, `asistente.css`)

- **Consulta:** un formulario de hasta 500 caracteres con cinco preguntas de ejemplo envía a `POST /api/asistente` con un tiempo máximo de 120 s.
- **Tarjeta de respuesta:** la línea «Fuente:» va aparte, junto con el modo (real, simulado o plantilla), el modelo efectivo, el cambio al alterno, la latencia, el costo y las herramientas usadas. Si `verificar()` encontró cifras sin respaldo, la tarjeta lo advierte.
- **Historial:** «Consultas de hoy» lee `GET /api/asistente/consultas`.
- **Copia portátil:** la pestaña queda desactivada y no hace ninguna petición.

### 4.5 Cotejo permanente (`entrenamiento/auditoria/cotejo_salidas.py`)

- **Qué hace:** solo GET. Para cada hora congelada lee Pronóstico, Operación, el Excel, el cierre, el reporte y el asistente. El Excel se genera con el `export.js` que sirve la pila, ejecutado en Node.
- **Qué compara:** 20 campos, entre ellos DEM SNI, programa, referencia, archivo, versión, desvío (valor y texto), alerta, generación, interconexión, SER-I, MEX-I, UMD y POE.
- **Cómo compara:** los valores guardados se comparan exactos. Los textos se comparan con el redondeo real de cada salida: `Intl` en JS, `toFixed` y Python.
- **Resultado:** sale con 0 si todo coincide. Con `--guardar` escribe `evidencia_cotejo_salidas.json`.

### 4.6 Ajustes de la verificación final

- `service.py` sirve `dist/` con `Cache-Control: no-cache` (revalida con ETag y responde 304). Sin esto, después del rebuild el navegador siguió mostrando el tablero anterior, sin la pestaña Asistente: un riesgo real el día de la demo.
- Un tiempo de espera del AMM se mostraba en inglés («The read operation timed out»). Ahora se muestra en español.
- `PULSO_OPERADOR_TOKEN` se documentó en `.env.example`.
- `Demo_Pulso.html` se regeneró con las capturas del 4 de diciembre, que incluyen sus cierres y reportes. `write_portable` incrusta ahora todos los CSS y JS del índice y escapa `</script` sin importar mayúsculas.

## 5. Evidencia

| Comprobación | Resultado |
|---|---|
| Suite sin red (17 módulos) | 268 pruebas OK. Eran 216 al cerrar F5; las 52 nuevas están en `test_tablero_api`, `test_tablero_html`, `test_tablero_front`, `test_cotejo_salidas` y `test_operacion_js` |
| Revisión del programa en la prueba | Horas 09–13 cerradas con V0 y luego revisadas por V1: todas las salidas muestran V0 en las cerradas y V1 en las abiertas |
| Cotejo en vivo (04/12/2026, 21:58 GT) | 14 horas, 0 diferencias, en `entrenamiento/auditoria/evidencia_cotejo_salidas.json` |
| Navegador, pila Docker reconstruida | Pronóstico: «Programa al cierre · WEB04122026.xlsx · v0», DEM SNI congelado 21:10, +3.83 %; alerta observada solo a las 13:00 (+5.34 %, 4 mensajes simulados) |
| | Operación: sigue la hora 20; tira con 07 tardía, 13 alerta y 08–20 reportadas; tarjeta de cierre y panel AMM correctos |
| | Asistente, modo real: «2,229.5 MW… +3.83 %», fuente con cierre congelado 21:10, gpt-4.1-mini, US$ 0.00148 |
| | Consola sin errores; al cambiar de pestaña se restauran la insignia y la navegación |
| Copia portátil | Abre sin red con la captura y los cierres; el Asistente queda desactivado; 9 `<script>` y 9 cierres, sin bytes NUL |

## 6. Revisión adversarial

Tres revisores independientes revisaron el trabajo desde tres ángulos: consistencia, seguridad y regresiones. Encontraron 5 problemas reales, y los 5 se corrigieron con prueba:

1. **Excel de una jornada archivada:** dejaba vacíos el real y el desvío de las horas cerradas después del último guardado; la hora 23 siempre caía en este caso. Se corrigió con una función común para la pestaña y el Excel.
2. **Copia portátil:** solo escapaba `</script` en minúsculas, así que un nombre hostil del AMM podía inyectar HTML. Ahora escapa en cualquier combinación de mayúsculas y también `<!--`.
3. **Token del operador en Operación:** se pedía con `prompt()`, que no oculta lo escrito. Ahora usa un campo de contraseña.
4. **`asistente.css`:** tenía dos bytes NUL en lugar de escapes CSS. Una prueba nueva rechaza bytes de control en `dist/`.
5. **Excel con una emisión anterior elegida:** mezclaba dos horas de emisión. Ahora el estado de la proyección lo indica con las dos horas.

## 7. Límites conocidos

- **Avisos anticipados en Pronóstico:** se calculan en el navegador contra el programa vigente. Son informativos y llevan su rótulo; no son los avisos enviados.
- **Emisiones anteriores de un corte:** solo la última emisión de cada corte guarda la curva de hoy, así que de una emisión anterior se ve solo su parte de mañana.
- **Jornadas archivadas:** existen desde el 4 de diciembre, cuando empezó a guardarse `live_run`. Antes de esa fecha, un día pasado devuelve 404.
- **Formato visible del Excel:** el cotejo compara los valores de las celdas, no el formato `#,##0.00` con que se muestran.
- **Capturas sin los campos de F7b:** `dist/op_snapshot.js` y `dist/live_snapshot.js` son anteriores a F7b y no traen `en_curso`, `consolidado`, `hora_amm` ni `etiqueta`. El repositorio no tiene generador de capturas, así que no se regeneraron. El tablero trata la falta de esos campos como ausencia: en la copia portátil no hay hora en curso ni nota de consolidado. `Demo_Pulso.html` se regeneró con `train.write_portable()`.
- **Consolidado a la vista:** las revisiones grandes del AMM quedan visibles junto al valor congelado; por ejemplo, el DEM SNI de la «Hora 11» del 04/12 se congeló en 1892.38 MW y el AMM lo consolidó en 1953.76 MW. Es a propósito: el cierre y el reporte siguen congelados.

## 8. Decisiones abiertas para el equipo

- **Token del operador para la demo:** definir `PULSO_OPERADOR_TOKEN` protege las escrituras, pero obliga a escribir el token una vez por sesión del navegador. Sin él, igual se rechazan otros orígenes.
- **Plan del día de la demo (G14):**
  - levantar la pila al menos una hora antes, para tener horas congeladas y reportes;
  - correr `cotejo_salidas.py` antes de presentar;
  - tener `Demo_Pulso.html` como respaldo sin red.

## 9. Reproducir

```powershell
.venv\Scripts\python.exe -m unittest test_pulso test_registro test_ridge_v2 test_operacion_plan test_amm_fuentes test_amm_recuperacion test_cierre_horario test_dag_airflow test_e2e_cierre test_consulta_mcp test_asistente test_asistente_integracion test_tablero_api test_tablero_html test_tablero_front test_cotejo_salidas test_operacion_js
```

```powershell
docker compose up -d --build pulso mcp
```

```powershell
.venv\Scripts\python.exe entrenamiento\auditoria\cotejo_salidas.py --guardar
```

## 10. Respuestas para la defensa

- **¿Por qué el programa congelado y no el vigente?** El reporte y el WhatsApp ya salieron con el programa del cierre. Si el tablero mostrara otro, el operador vería un desvío que nadie recibió. El programa vigente sigue visible como referencia («vigente ahora X MW») cuando cambió.
- **¿La superposición cambia el pronóstico?** No. El modelo y la firma de emisión usan el programa vigente; la superposición solo cambia lo que se muestra de las horas cerradas, y una prueba verifica que no crea emisiones.
- **¿Cómo saben que todas las salidas dicen lo mismo?** Con un script que las lee todas por HTTP, genera el Excel con el mismo JavaScript que descarga el usuario y compara valores exactos y textos con el redondeo de cada salida. En vivo: 14 horas, 0 diferencias.
- **¿Por qué ±5 % exacto no es alerta?** La regla es estrictamente mayor que 5 %. El texto del desvío usa más decimales cerca del umbral («+5.004») para que nadie vea «+5.00» en una hora con alerta.
- **¿Qué impide que una página externa marque la UMD?** La guarda rechaza peticiones de navegador de otro origen o con un Host no admitido. Con `PULSO_OPERADOR_TOKEN`, además exige el token.
