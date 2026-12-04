# Pulso de Carga | Ridge, SARIMAX y LightGBM

## Pronóstico de hoy

La opción inicial **Hoy · AMM** usa el día civil de Guatemala. FastAPI expone `GET /api/pronostico/{fecha}` y reutiliza el mismo DEM SNI y DEM/Local de Operación. Calcula Ridge para el resto de hoy y la proyección de mañana con las versiones operativas, guarda las emisiones en SQLite y recoge el programa de mañana cuando aparece. Las observaciones anteriores al primer arranque se muestran sin inventar pronósticos pasados. La comparación del modo vivo usa el programa vigente publicado en Operación. La API de jornadas ingresadas conserva su programa original y el flujo de avisos.
    
El clima del último cierre se estima con los 55 puntos y pesos territoriales del histórico, mediante Open-Meteo Forecast. Se utiliza temperatura y radiación al cierre y el promedio de los extremos de hora de nubosidad y viento. Solo se usan horas cerradas. Un insumo pendiente deja visibles los valores AMM disponibles e identifica el pronóstico pendiente.

El tablero comprueba la jornada cerca de HH:05 y reintenta cada minuto mientras Pronóstico está visible. El HTML descargado busca el servicio local al abrirse desde disco; la captura incluida solo se muestra si coincide con la fecha de hoy y se identifica como guardada. Para datos nuevos se necesita el servicio e Internet. “Demostración” permite reproducir la jornada histórica anterior.

## Pestaña Operación

Seleccione fecha y hora de Guatemala. El mix muestra las siete tecnologías nacionales; el cubrimiento agrega INTERCONEXIÓN con su signo y superpone DEM SNI y DEM Local programada en MW. Un clic sobre la gráfica selecciona la hora. Los períodos pendientes aparecen vacíos hasta que existe DEM SNI y ha cerrado el intervalo. El programa puede estar disponible para horas futuras.

La API lee la gráfica pública del AMM y el informe de despacho diario de la fecha elegida. Utiliza el original o la versión V de mayor número del programa diario. SER-I y MEX-I se presentan con el signo publicado y se ponderan por la duración de los intervalos. El selector de UMD se construye con los encabezados horarios de LDM. Se conserva el orden, la potencia disponible y el costo publicado de cada fila. La marca identifica la última unidad indicada por el operador para esa fecha, hora y archivo.

Con el servicio iniciado, abra http://localhost:8000, entre en Operación y pulse **Actualizar AMM**. La vista de hoy también consulta al cruzar el minuto 05 de cada hora mientras la pestaña está abierta. Una misma fecha tiene un caché de 60 segundos. Una interrupción de la fuente deja visibles la última lectura disponible y su fecha. La UMD en el tablero servido se guarda en SQLite. Para levantar el tablero sin MLflow puede usar `python -m pip install -r requirements.txt` y `python -m uvicorn service:app --port 8000` desde esta carpeta.

**Demo_Pulso.html** incluye capturas del 29 de noviembre y del 3 y 4 de diciembre de 2026. El 4 de diciembre se capturó por adelantado y sólo contiene programa. El archivo portátil abre la captura de la jornada en modo demostración y guarda las marcas en ese navegador. El botón **Consultar en vivo** intenta conectar con Pulso (al abrir el archivo desde disco, usa el servicio local en http://127.0.0.1:8000). Para compartir marcas entre operadores, abra el tablero servido por la API.

## Administrar los modelos en MLflow

Desde esta carpeta ejecute `docker compose up --build`. Abra Pulso en **http://localhost:8000** y MLflow en **http://localhost:5000**. En *Experiments*, seleccione **Pulso - Demanda SNI** y compare las tres ejecuciones. Por ejemplo, `prueba.mae_mw.siguiente` mide el error de la siguiente hora en MW y `prueba.n.siguiente` indica cuántos pronósticos se evaluaron. En *Models* encontrará **Pulso-Ridge**, **Pulso-SARIMAX** y **Pulso-LightGBM**, cada uno con sus versiones, ejecución de origen, parámetros y artefactos. El registro inicial importa los pesos ya entrenados y las métricas de sus evaluaciones históricas.

El servicio `modelos` registra cada combinación de pesos y evaluación una vez y materializa las versiones del alias **operativo** para la API. El alias elige la versión de cada familia. La regla de pronóstico vigente sigue usando Ridge cuando hay programa, SARIMAX para la preliminar de mañana y LightGBM para comparación. Una jornada nueva fija las tres versiones al abrirse. Consulte `GET /api/modelos` para las siguientes aperturas y `GET /api/days/{fecha}` → `model_release.versions` para una jornada abierta con el registro. Los datos de MLflow, las copias activas de los modelos y las mediciones tienen volúmenes persistentes. El HTML portátil reproduce los valores históricos incluidos en la demo.

Para activar una revisión ya registrada, cambie **operativo** en *Models* y ejecute `docker compose run --rm modelos python registro_mlflow.py activar`. Para volver a una versión anterior, asígnele el alias y ejecute el mismo comando. Si falla la descarga o la verificación de un modelo, la selección previa sigue vigente. Un cambio de versión se aplica a nuevas jornadas. La inferencia horaria lee los pesos fijados localmente y funciona aunque el servidor MLflow esté temporalmente fuera de línea.

**Publicar nuevos pesos.** Evalúe los tres modelos con los cortes del estudio y prepare la ficha con `python preparar_catalogo.py historico.csv evaluacion_sarimax.csv`. El CSV SARIMAX incluido corresponde exclusivamente al ajuste de esta entrega. Para pesos nuevos use los resultados de su propia evaluación. El catálogo relaciona los archivos con sus huellas SHA-256, la fecha límite de entrenamiento y los errores por escenario. Para un nuevo período actualice también las fechas de evaluación y el constructor del estudio. Reconstruya el servicio con `docker compose build modelos` y ejecute `docker compose run --rm modelos`. Una versión nueva queda disponible para revisión y se conserva el alias existente. Los artefactos registrados usan el formato nativo de Pulso, que carga los coeficientes y el archivo de árboles con su propio motor de predicción.

Abra **Demo_Pulso.html** y consulte «Comparación de los tres modelos». Cada emisión conserva las proyecciones disponibles para el resto de hoy y las 24 horas de mañana. El Excel incluye las columnas de cada modelo en MW. Ridge se calcula cuando existe programa. Antes de recibir el programa de mañana, la proyección vigente es SARIMAX sobre la mediana de cuatro semanas, con respaldo de esa mediana. Después de la recepción, la curva vigente pasa a Ridge. LightGBM está disponible en la gráfica y en Excel para comparar ambas situaciones.

Los árboles estiman directamente el error en MW de la referencia que se conoce al emitir. SARIMAX ajusta el error con términos autorregresivos de 1 y 24 horas, ciclos diarios y semanales y el indicador de feriado del CSV. Los parámetros están entrenados al 31 de octubre de 2026. Las emisiones anteriores a la fecha de vigencia del ajuste conservan el comportamiento histórico. SARIMAX necesita las últimas 25 desviaciones cerradas y, para la preliminar, sus referencias de cuatro semanas. Los valores pendientes por falta de historia aparecen vacíos. Para extender el calendario de feriados más allá de los datos, actualice las horas marcadas en la configuración del modelo.

**Reproducción del experimento.** Desde la carpeta del proyecto, instale `pip install -r requirements-comparacion.txt`. Ejecute primero `python compare_boost.py historico.csv` y luego `python build_historical.py historico.csv`. El primer paso compara las tres familias, guarda el ganador y los parámetros SARIMAX. El segundo reconstruye la demo con los tres modelos. Lea **Comparacion_modelos.md** para las métricas y los límites de esta prueba. En Docker sólo se instala el motor de inferencia elegido para esta edición.

## Demostración del 29 de noviembre de 2026

Abra Demo_Pulso.html en su navegador. En cada corte se ven las horas pendientes de hoy y las 24 de mañana. A las 00:00 se emiten 48 valores; a las 19:00 se emiten 29. El cierre de las 24:00 archiva la jornada. Para emitir después de medianoche se abre la nueva jornada.

La preliminar del 30 se construye con los reales horarios del 2, 9, 16 y 23 de noviembre. Seleccione el corte 14:00; en «Emisión del corte» puede alternar entre la emisión de las 14:00 y la recepción SIMULADA de las 14:30, V1. En el corte 19:00 seleccione 14:30 en «Comparar con otra emisión». Descargue el Excel para recuperar los valores exactos. Los archivos del AMM confirman la versión V1 del día 30; no incluyen una hora verificada de recepción.

## Ejecutar con API

Con Docker Compose, ejecute `docker compose up --build` y abra http://localhost:8000. En otra terminal, `docker compose exec pulso python replay.py --seconds 2` reproduce la jornada y su recepción. El selector «Jornada» permite ver los datos ingresados por API. En la jornada activa puede registrar una versión con el formulario «Registrar el programa de mañana». La demo portátil reproduce un evento predefinido; el formulario de ingreso requiere la API.

1. PUT /api/days/{fecha} recibe program (24 MW), previous (program, actual, temperature, cloud, radiation, wind del último intervalo del día anterior) y simulated.
2. PUT /api/days/{fecha}/hours/{hora} cierra los intervalos en orden con actual, temperature, cloud, radiation y wind. GET /api/days/{fecha} devuelve las curvas y sus emisiones archivadas.
3. PUT /api/days/{fecha}/next-program recibe version (texto) y program (24 números positivos). La fecha objetivo es fecha + 1. La API registra la hora de recepción de Guatemala y recalcula enseguida. Una repetición idéntica es idempotente; un cambio requiere una versión nueva. En simulación puede enviarse received_at (ISO con zona horaria) para el corte activo. En vivo el reloj del servidor fija la recepción.
4. Los avisos anticipados comparan preliminar y Ridge con el programa de mañana, con umbral absoluto estrictamente mayor al 5 %. Aparecen en tablero y Excel. El flujo de WhatsApp corresponde al aviso observado al cierre de hoy.

La mediana requiere cuatro jornadas históricas completas. La API consulta los cierres en SQLite y después el histórico incluido para esas cuatro fechas. Si falta una semana, la preliminar aparece como pendiente de historia. Una recepción válida permite calcular Ridge con independencia de esa mediana. Las jornadas antiguas conservan las emisiones originales. Los nuevos cortes se registran al avanzar la jornada.

## Entrenamiento y reproducción

El conjunto preparado en historico.csv contiene 8,808 horas del SNI (Guatemala). Campos base: date, hour, program y actual en MW, temperature en °C, cloud en %, radiation en W/m² y wind en m/s. El conjunto contiene las variables derivadas de calendario. build_historical.py calcula los atributos usados por el modelo a partir de los ocho campos base.

Con Python 3.12 y las dependencias de requirements.txt, ejecute `python build_historical.py historico.csv` para reproducir la comparación, los pesos, el histórico de demanda para la mediana y la demo. Este constructor reproduce el período de estudio y sus cortes de evaluación de 2026. Para verificar la API, ejecute `python -m unittest test_pulso`. Los pesos entregados se fijaron al 31 de octubre para mantener la independencia de la demostración. evaluación completa en evaluation.json y lectura de resultados en Analisis_variables.md. El script train.py conserva el entrenamiento intradiario original como experimento separado.

## Excel

Proyección incluye fecha y hora de emisión y objetivo, preliminar, programa, versión y recepción, Ridge, proyección vigente y aviso anticipado. Jornada incluye los reales ya cerrados, el pronóstico emitido a una hora y el aviso observado. Los dos tipos de aviso se conservan por separado. Si ingresa una revisión dentro de una hora, el Excel identifica la emisión original de hoy y la nueva emisión para mañana.

## WhatsApp
Al cierre se calcula 100 × (real − programa original) / programa original. Se genera un evento por hora si el valor absoluto supera 5 %. Una diferencia de exactamente ±5 % queda fuera de la regla. Las jornadas de práctica siempre simulan los avisos.

Para una jornada real, copie `.env.example` a `.env`. Configure `WA_ENABLED=true`, una versión Graph vigente en su cuenta (`WA_VERSION` con formato vXX.X), el ID de número emisor, el token, el nombre y el idioma exacto de una plantilla aprobada con **un parámetro de texto en el cuerpo**, y los teléfonos autorizados con código de país separados por comas. Ejemplo de cuerpo para solicitar aprobación: «Alerta de demanda eléctrica. Detalle del evento: {{1}}. Revise el tablero de operación». Reinicie Compose. Un trabajador envía los avisos desde el servidor, independientemente de si el navegador está abierto. El tablero muestra la aceptación de Meta. La confirmación de entrega al teléfono requiere implementar webhooks. Respuestas ambiguas, fallos de autenticación o interrupciones a mitad de un envío quedan en revisión para evitar duplicados. Un 429 permite hasta cuatro reintentos con espera creciente.

