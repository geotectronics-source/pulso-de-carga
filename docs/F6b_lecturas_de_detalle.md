# F6b · Lecturas de detalle en la pestaña Pronóstico

Fecha: 07/12/2026, hora de Guatemala. Continúa [F6](F6_tablero.md). Añade siete lecturas a la pestaña Pronóstico para que el operador vea más contexto y decida qué mirar.

**Todo es de solo lectura.** Ninguna de estas lecturas cambia la curva oficial, los cierres, la alerta de ±5 %, los reportes ni el WhatsApp. El cotejo de F6 (tablero = Excel = API = reporte) sigue igual.

## 1. Qué se añadió

| Lectura | Dónde está | Qué responde | De dónde sale |
|---|---|---|---|
| Franja de estado | Arriba, bajo el título | ¿Cuándo fue el último cierre, con qué programa, cómo va la recuperación del AMM y la deriva? | `cierres` y `today_version` de `/api/pronostico`, `/api/amm/estado`, `/api/modelos/deriva` |
| Banda de incertidumbre | «Demanda de hoy», tarjeta de la siguiente hora y «Demanda de mañana» | ¿Cuánto suele equivocarse la curva oficial a esa distancia? | `GET /api/modelos/banda` |
| Preguntar por una hora | Bajo la gráfica de hoy | Lleva una hora cerrada a la pestaña Asistente | Arma la pregunta; no la envía |
| Umbral de la vista | Tarjeta de avisos | ¿Qué horas pasarían de 3, 4, 6, 7 o 10 %? | Calculado en el navegador |
| Desempeño de los modelos | Tarjeta nueva | ¿Qué modelo se equivoca menos que la oficial y cuánto falta para proponerlo? | `GET /api/modelos/desempeno` |
| Desvío por día y hora | Tarjeta nueva | ¿A qué horas y qué días se aleja la demanda del programa? | `GET /api/desvios/mapa` |
| Curvas a la vista | «Comparación de modelos» | Ocultar o mostrar cada modelo | Botones de la leyenda |

## 2. Cada lectura

### 2.1 Franja de estado

Cuatro fichas: último cierre (hora, cuándo se congeló y cuándo salió el reporte), programa de hoy (archivo vigente y el del cierre, con aviso si el AMM lo revisó después), recuperación del AMM (activa o detenida y el resumen de la cola) y deriva del pronóstico.

La deriva se muestra como dato **informativo**: dice cuántos días completos tiene la ventana y si hay aviso. No es una alarma del tablero ni dispara nada.

Solo aparece en la jornada de hoy con el servicio conectado. En una jornada archivada, en la reproducción y en la copia portátil no se muestra.

### 2.2 Banda de incertidumbre

La curva oficial es un solo valor por hora. La banda dice cuánto se ha equivocado esa curva según lo lejos que está la hora objetivo:

```
error = pronóstico − real (MW)
real esperado entre pronóstico − p90 y pronóstico − p10
```

- **Calibración:** errores fuera de muestra de la Ridge de producción en los tres bloques de validación (01/06 a 31/10/2026). Hay un juego de percentiles por escenario y por horizonte: `hoy` (1 a 24 horas) y `manana` con programa (2 a 48 horas).
- **Verificación:** la prueba de noviembre no participa en la calibración. La cobertura se guarda tal como salió. `test_panel_api` lo comprueba: recalcula `models/banda_error.json` con el script y exige el mismo archivo, y si se suman 500 MW al real desde el 01/11 los percentiles no cambian y la cobertura sí.

| Escenario | Pares de la prueba | Reales dentro de la banda |
|---|---|---|
| Resto de hoy | 9,300 | 81.4 % |
| Mañana con programa | 17,856 | 78.1 % |
| Siguiente hora | 744 | 82.4 % |

El objetivo es 80 %. Mañana queda 1.9 puntos por debajo y se informa así.

La banda se ensancha con el horizonte. Alrededor del pronóstico, a 1 hora va de −50.8 a +50.2 MW y a 13 horas, de −80.4 a +79.8 MW. Son los percentiles del error con el signo cambiado: en `models/banda_error.json`, `hoy` a 1 hora trae p10 = −50.2 y p90 = +50.8, y a 13 horas, p10 = −79.8 y p90 = +80.4.

La calcula `entrenamiento/banda_error.py` y la guarda en `models/banda_error.json`. Antes de medir comprueba que reproduce los MAE de referencia de la Ridge. No toca los artefactos de los modelos ni la evidencia de F2.

La casilla «Banda de incertidumbre» la apaga. La proyección preliminar de mañana (sin programa) no lleva banda: la banda se calibró con la Ridge, no con la mediana de cuatro semanas ni con SARIMAX.

### 2.3 Preguntar al asistente por una hora

El selector lista las horas con demanda real. Al pulsar un punto de la gráfica de hoy se elige esa hora. El botón escribe en la pestaña Asistente una pregunta como:

> ¿Cuál fue la demanda real y cuánto se desvió frente al programa en la hora 4 del 2026-12-07?

y cambia de pestaña. **No la envía**: el usuario la revisa y decide. Así no se gasta una consulta al LLM por un clic accidental.

### 2.4 Umbral de la vista

Un selector (3, 4, 5, 6, 7 o 10 %) cambia qué se resalta en esta pantalla:

- un grupo aparte en los avisos, rotulado «Vista con umbral de ±N % · la alerta oficial sigue en 5 %»;
- la celda de desvío en el registro de las 24 horas;
- el borde de las celdas del mapa de desvíos.

La alerta oficial no cambia: `exceeded` sigue fijo en 5 %, y también los cierres, los reportes y el Excel. La comparación es estricta, igual que la oficial: exactamente N % no se resalta. El valor no se guarda; al recargar vuelve a 5 %.

### 2.5 Desempeño de los modelos frente a la curva oficial

Una fila por comparador (SARIMAX, LightGBM, ElasticNet) y por retador en sombra (Ridge v2), con tres escenarios: siguiente hora, resto de hoy y mañana con programa. Cada celda muestra la diferencia de MAE frente a la Ridge, los dos MAE y el número de pares.

- Los dos modelos se miden en los **mismos pares**: horas ya cerradas de las jornadas en vivo que tienen las dos curvas.
- Diferencia negativa: menos error que la oficial.
- Una píldora marca el mejor valor de cada escenario: la diferencia más baja. La Ridge entra como referencia (0); si ningún modelo la mejora, la píldora queda en su fila.
- Debajo, el avance del criterio de promoción de cada candidato (`ridge_v2.criterio`): jornadas completas de 14, valor p de la prueba y si algún escenario empeora más de 1 MW.

Es evidencia para decidir. Nada se promueve solo: la promoción la decide una persona.

### 2.6 Desvío por día y hora

Mapa de calor con una fila por día (el más reciente arriba) y una columna por hora del AMM (1 a 24). El periodo es de 14, 28 o 56 días.

- **Color:** escala divergente por tramos. Azul: la demanda real quedó por debajo del programa. Rojo: por encima. Gris: menos de 1 %. Los tramos son 1, 3, 5 y 8 %.
- **Fuente de cada día,** rotulada a la derecha: `cierre` usa el programa congelado al cierre y el desvío del reporte; `histórico` usa el real y el programa del histórico; `mixto` combina los dos; `sin datos` deja la fila vacía.
- Una hora con cierre manda sobre el histórico, porque es la cifra que salió en el reporte.
- La última fila es la media por hora. La tabla desplegable da, por hora, el desvío medio, el desvío absoluto medio y cuántas horas superan el umbral de la vista.
- En esa tabla una píldora marca la mejor hora de cada columna, y «mejor» depende de la métrica: el desvío medio más cercano a cero, el desvío absoluto medio más bajo y menos horas sobre el umbral. Los empates se marcan todos; si todas las horas empatan, no se marca ninguna.
- Cada celda trae su fecha, hora, desvío, real y programa al pasar el cursor.

### 2.7 Curvas a la vista

Los nombres de la leyenda de «Comparación de modelos» son botones. Ocultar una curva la saca de la gráfica y del cálculo del eje, así las demás se leen mejor. La tabla y el Excel conservan todos los modelos.

Los botones se crean solo cuando cambia el juego de curvas; en cada repintado se actualizan `aria-pressed` y el título. Así el foco del teclado y el estado que anuncia el lector de pantalla se mantienen al pulsarlos, con el refresco en vivo, en la reproducción y al cambiar de corte.

## 3. Cómo está hecho

| Archivo | Qué hace |
|---|---|
| `panel_api.py` | Rutas `GET /api/modelos/desempeno`, `GET /api/modelos/banda` y `GET /api/desvios/mapa`. Las funciones `desempeno` y `mapa_desvios` son puras y se prueban sin servicio |
| `entrenamiento/banda_error.py` | Calcula y verifica la banda; escribe `models/banda_error.json` |
| `dist/panel.js`, `dist/panel.css` | Las lecturas nuevas. Se cargan al final, después de `asistente.js` |
| `dist/app.js`, `dist/next.js` | Dibujan la banda, el grupo del umbral de la vista y los botones de la leyenda |
| `service.py` | Registra el enrutador |

`app.js` y `next.js` leen tres valores opcionales que publica `panel.js`: `window.PULSO_BANDA`, `window.PULSO_UMBRAL` y `window.PULSO_OCULTOS`. Sin ellos el tablero se dibuja como antes de F6b. Lo comprueban `test_panel_api` y `test_panel_front`, que dibuja el tablero real (`render`, `renderAlerts` y el registro) sin `panel.js` y con el umbral de la vista en 3 y 10 %. `app.js` avisa cada vez que repinta con el evento `pulso-render`.

`panel.js` escribe el texto del servidor con `textContent`; no usa `innerHTML` ni `localStorage`.

`GET /api/desvios/mapa` acepta `dias` (1 a 92, por omisión 28) y `hasta` (por omisión, hoy en Guatemala). Una fecha futura responde 422. También responde 422, y no 500, si `hasta` y `dias` harían empezar el mapa antes del 0001-01-01 («Con dias=10, el mapa hasta 0001-01-05 empezaría antes del 0001-01-01»). Una fecha pasada normal, por ejemplo de 1990, responde 200 con días «sin datos».

## 4. Evidencia

| Comprobación | Resultado |
|---|---|
| `test_panel_api` (módulo nuevo, 21 pruebas, sin red) | Desempeño con jornadas sintéticas, mapa con cierres e histórico, rutas con una base temporal, integridad de la banda y, con Node, el `next.js` real: banda, umbral de la vista y curvas ocultas; también la regla del mejor valor de `panel.js` |
| Suite sin red | 31 módulos y 549 pruebas |
| Auditoría de los PR #2–#6 (rama `auditoria/correcciones`) | `test_panel_api` pasa a 23 pruebas: el archivo de la banda es el que da el script y noviembre no mueve los percentiles. Módulo nuevo `test_panel_front` (2): sin `panel.js` y con el umbral en 3 y 10 %, las alertas oficiales y las clases `warn`/`warnOpen` del registro no cambian; pulsar una curva de la leyenda conserva el foco |
| Cobertura de la banda en la prueba | 81.4 % (hoy), 78.1 % (mañana con programa), 82.4 % (siguiente hora) |
| Navegador, pila Docker reconstruida (07/12/2026, 09:21 GT) | Franja: último cierre «Hora 9 · 08:00–09:00», congelado 09:07, programa `WEB07122026.xlsx`. Siguiente hora: 1,896.1 MW, banda 1,845.3–1,946.3 MW |
| | Desempeño con 3 jornadas en vivo (05 a 07/12): ElasticNet −1.96 / −4.05 / −2.19 MW frente a la Ridge; 0 de 14 jornadas completas, así que ningún candidato cumple todavía |
| | Mapa de 28 días: 657 celdas con dato; 04/12 sin datos |
| | Umbral de la vista en 3 %: tres horas resaltadas (2, 3 y 6) y la alerta oficial sin cambios |
| | Ocultar SARIMAX: de 4 curvas a 3. Punto de la hora 4 y botón: la pregunta queda escrita en el Asistente, sin enviarse |
| | Consola sin errores, salvo el `favicon.ico` que el servicio no sirve |

## 5. Límites conocidos

- **La banda es de la curva oficial.** Los comparadores no tienen banda.
- **La banda describe el error histórico; no es un intervalo garantizado.** En mañana con programa cubrió el 78.1 %, no el 80 %.
- **Pocas jornadas en vivo.** El desempeño lleva 3 jornadas y ninguna completa: las diferencias todavía no dicen nada concluyente.
- **Días anteriores al cierre horario.** El mapa los llena con el histórico, que trae el programa vigente y no el del cierre. La columna de fuente lo dice.
- **Copia portátil.** `Demo_Pulso.html` se regeneró en la auditoría de los PR #2–#6, con los mismos datos incrustados (capturas del 29/11 y del 3 y 4/12), y trae la demo guiada. Sin servicio solo funcionan el umbral de la vista, los botones de las curvas y la demo guiada.
- **El umbral de la vista no se guarda** entre visitas, a propósito: nadie debería abrir el tablero con un umbral que no es el oficial sin haberlo elegido.

## 6. Reproducir

```powershell
.venv\Scripts\python.exe pruebas.py test_panel_api
```

```powershell
.venv\Scripts\python.exe entrenamiento\banda_error.py --no-guardar
```

```powershell
docker compose up -d --build pulso
```

Con la pila arriba: `GET http://localhost:8000/api/modelos/desempeno`, `GET http://localhost:8000/api/modelos/banda` y `GET http://localhost:8000/api/desvios/mapa?dias=14`.

## 7. Respuestas para la defensa

- **¿El umbral de la vista cambia las alertas?** No. Solo cambia lo que se resalta en la pantalla. La alerta oficial, los reportes y el WhatsApp siguen en más de 5 %. Lo comprueban `test_panel_api` y `test_panel_front`, que dibuja el tablero real con el umbral en 3 y 10 % y exige las mismas alertas oficiales.
- **¿De dónde sale la banda?** De los errores de la Ridge en la validación, por horizonte. Se verificó en noviembre, que no participó en la calibración: contuvo el 81.4 % de los reales de hoy.
- **¿Por qué no es exactamente 80 %?** Porque se informa la cobertura medida, no la deseada. Ajustarla con noviembre habría usado la prueba para calibrar.
- **¿El panel de desempeño promueve un modelo?** No. Muestra la evidencia y el avance del criterio. La decisión es de una persona.
- **¿Por qué la pregunta al asistente no se envía sola?** Cada consulta puede costar una llamada al LLM. El usuario la ve escrita y decide.

## 8. Demo guiada (F6c)

Un recorrido de diez pasos por el tablero, pensado para quien no conoce el tema: explica qué es la demanda, el programa del AMM, el corte, la alerta de 5 %, los modelos y las tres pestañas.

**Cómo se usa**

- Botón **«▶ Demo guiada»** en el encabezado, disponible en cualquier pestaña y en cualquier momento. A 480 px de ancho o menos muestra solo «▶» (su nombre accesible sigue siendo «Demo guiada»), así que a 375 px el encabezado cabe y la insignia de estado no se corta. Las gráficas conservan su ancho mínimo y se desplazan aparte.
- Flechas **← →** para moverse. También RePág y AvPág, que es lo que envía un puntero de presentación. Inicio y Fin van al primer y al último paso; Esc sale. En el último paso, avanzar una vez más termina la demo.
- Las rayitas de la tarjeta saltan a un paso. Las inactivas son contornos con contraste de 3.7:1 sobre la tarjeta y la del paso actual va rellena en verde. ↑ ↓ y la rueda siguen desplazando la página, útil en las zonas altas.
- Abrir el tablero con `?demo` en la dirección (`http://localhost:8000/?demo`) arranca la demo sola.

**Los diez pasos**

| # | Tema | Zona resaltada |
|---|---|---|
| 1 | Qué es Pulso de Carga: demanda, MW, AMM y programa | Ninguna; tarjeta al centro |
| 2 | La jornada y el corte | Título y controles de Pronóstico |
| 3 | Las cifras de la última hora cerrada | Franja de estado y las cuatro tarjetas |
| 4 | La demanda de hoy: real, programa, proyección y banda | Gráfica de hoy |
| 5 | Alertas de desviación: la regla de 5 %, el reporte y el WhatsApp | Tarjeta de avisos |
| 6 | Los modelos y cuál se equivoca menos: SARIMAX y LightGBM se muestran para comparar (en la jornada de hoy, también ElasticNet) | Tabla de desempeño |
| 7 | Dónde se repite el desvío | Mapa de calor |
| 8 | Mañana y la comparación de modelos | Sección de mañana |
| 9 | Operación: mix, lista de mérito y UMD | Pestaña Operación |
| 10 | Asistente: preguntar en español | Formulario del Asistente |

**Cómo está hecho**

- `dist/guia.js` y `dist/guia.css`, cargados al final. El texto de cada paso está en la lista `PASOS` del script; `**así**` marca un término en negrita.
- Solo lee la página. Cambia de pestaña pulsando los mismos botones que el usuario y, al salir, lo deja en la pestaña y la altura donde estaba. No hace peticiones ni guarda nada.
- Mientras la demo está abierta, un velo impide pulsar el tablero por accidente y el foco queda en la tarjeta. Al volver al paso 1 con «← Anterior», que se deshabilita, el foco pasa a «Siguiente →» y no sale del diálogo.
- Si la zona de un paso no está a la vista o no tiene tamaño (por ejemplo, el desempeño en la copia portátil, o `#modelStatus` vacío sin servicio), la tarjeta va al centro y lo dice.
- La tarjeta se coloca debajo de la zona cuando las dos caben en la pantalla. Si la zona es más alta, queda fija abajo y la página se puede desplazar.
- La tarjeta nunca sale de la pantalla: se mide contra la parte visible (`visualViewport`), no contra el marco de la página, así que también queda dentro con zoom de pellizco. En una ventana muy baja limita su alto y el texto se desplaza dentro, con los botones siempre a la vista.

**Evidencia**

| Comprobación | Resultado |
|---|---|
| `test_guia` (módulo nuevo, 6 pruebas, sin red) | Entre 8 y 10 pasos, las tres pestañas, cada zona existe en el HTML, texto breve, botón en el encabezado, arranque con `?demo` y solo lectura |
| `test_guia` tras la auditoría de los PR #2–#6 (12 pruebas) | Cada zona se busca evaluando el selector completo sobre el árbol de `index.html`, como `querySelectorAll`; los modelos que el paso 6 da como comparados están en toda jornada; el botón cabe en un teléfono; los puntos de paso tienen contraste de 3:1; el paso 6 sin servicio va al centro; volver al paso 1 deja el foco en la tarjeta |
| Navegador a 1280×720 y 1280×1100 (07/12/2026) | Los diez pasos con flechas y AvPág; la tarjeta siempre dentro de la pantalla; al salir vuelve a la pestaña y la altura iniciales; → en el último paso cierra la demo |
| Navegador con zoom de pellizco de 1.05 y 1.3, y ventana de 900×420 | La tarjeta completa dentro de lo visible en los diez pasos; en 900×420 el texto del paso 1 se desplaza dentro de la tarjeta |

**Límites**

- En pantallas de 720 px de alto, los pasos 6 a 9 resaltan zonas más altas que la pantalla: la tarjeta tapa su parte baja hasta que se desplaza la página.
- El texto está en el script, no en un archivo aparte: cambiarlo requiere reconstruir la imagen del servicio.
