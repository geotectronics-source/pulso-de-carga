# Requisitos de Pulso de Carga para revisión

Este borrador define lo que Claude construirá para la hackathon de Product Development. El prototipo existente es el punto de partida. La entrega integrará el pronóstico, el tablero de operación, el reporte horario y la consulta gerencial en una aplicación reproducible.

## 1. Usuarios y tiempo operativo

El operador valida los datos y marca la última máquina despachada (UMD). Coordinadores y gerentes reciben el reporte de la última hora cerrada y pueden consultar una jornada en español. Todas las fechas operativas usan America/Guatemala. A las 07:05 corresponde procesar 06:00–07:00. El intervalo 23:00–24:00 pertenece al día anterior cuando el proceso corre a las 00:05.

## 2. Datos y procedencia

- Obtener de la gráfica pública del AMM las siete tecnologías nacionales: vapor, gas, motores reciprocantes, hidroeléctrica, geotérmica, fotovoltaica y eólica. Guardar la generación total y sumar INTERCONEXIÓN con el signo publicado para reconstruir la demanda. Usar DEM SNI publicado como demanda local observada tanto en Pronóstico como en Operación. La suma de tecnologías e interconexión sirve para contrastar esa lectura. Un dato ausente permanece pendiente. En reproducción histórica, el real de referencia proviene de Carga Horaria → Demanda SNI del posdespacho.
- Consultar cada hora el programa de despacho diario del AMM. Conservar el original recibido y las revisiones con archivo, versión, fecha objetivo, hora de recepción y huella. Aplicar la regla de los archivos depurados: original o mayor versión V publicada para el día, con redespachos identificados por separado. Leer DEM/Local, SER-I y MEX-I de PROGRAMA, respetar el signo y ponderar intervalos por duración.
- Leer las listas horarias de LDM y el precio más central de la hoja POE. Diferenciar costo de mérito de la máquina marcada, POE programado y precio spot realizado. Este último necesita una fuente observada verificable; si falta, informar «no disponible».
- Usar temperatura (°C), nubosidad media (%), radiación solar media (W/m²) y velocidad media del viento (m/s) del último intervalo cerrado. Documentar fuente y agregación nacional. Si el clima en vivo llega tarde, registrar el atraso y conservar la última emisión válida con su hora. El histórico meteorológico está incluido para la demo.

### Recuperación automática del AMM

**Disparadores.** Al arrancar con almacenamiento vacío, tras una interrupción y en cada ejecución de Airflow a las HH:05 GT, revisar qué jornadas, horas, programas y posdespachos faltan. Buscar el programa de hoy, el de mañana cuando esté publicado y los archivos necesarios para cierres previos y rezagos de los modelos. Conservar una cola persistente de fechas pendientes. Un usuario puede solicitar una fecha histórica y el sistema deberá buscar sus insumos si faltan localmente.

| Insumo | Qué hará Pulso cuando falte | Qué se muestra mientras tanto |
|---|---|---|
| Programa diario | Consultar las publicaciones oficiales de planificación por fecha. Descargar el original y las revisiones disponibles, validar que el libro y sus hojas correspondan al día, y seleccionar la versión vigente. Una revisión nueva genera otra emisión con su hora de recepción. | Hoy: demanda observada y estado «programa pendiente». Mañana: preliminar SARIMAX o mediana cuando exista historia suficiente. |
| Posdespacho diario | Consultar los resultados oficiales de operación para cada fecha pendiente. Descargar el archivo publicado, verificar la jornada y las 24 horas de «Carga Horaria → Demanda SNI». Recuperar huecos y conservar el archivo y la versión. | La medición intradía sigue llegando de la gráfica del AMM. Un posdespacho pendiente permite continuar el cierre en vivo cuando sus demás insumos estén completos. |
| Medición o clima del cierre | Reconsultar la gráfica y el proveedor meteorológico. Registrar la hora faltante y volver a procesarla al recibirse. A medianoche, buscar también el cierre de las 23:00 de la jornada anterior. | Publicar los campos disponibles, la fuente y la marca de tiempo. Si faltan entradas del modelo, mostrar «proyección pendiente» y la última emisión válida con su fecha. |

**Descarga y conciliación.** Resolver los enlaces desde el índice oficial del AMM. Validar contenido, fecha, estructura y unidades antes de guardar; distinguir «aún sin publicación», «error de acceso» y «archivo inválido». Registrar URL, fecha de operación, versión, huella, hora de consulta y primera recepción. Persistir con escritura atómica y reintentos espaciados. Cuando llegue un posdespacho, completar el histórico, comparar con el DEM SNI observado y registrar diferencias por hora. Conservar la observación, el pronóstico y el reporte tal como se conocían en el cierre. La conciliación posterior no dispara otro WhatsApp horario.

**Puntos de consulta.** Usar el [portal del AMM](https://www.amm.org.gt/portal/), sus [publicaciones de planificación](https://www.amm.org.gt/ultpub/ultimas_pub_plani.php) y sus [resultados de operación](https://www.amm.org.gt/ultpub/ultimas_pub_resul.php). Claude deberá documentar y probar el recorrido efectivo de descarga por jornada para ambos libros. Si el AMM aún no ofrece un archivo, la fecha seguirá en la cola hasta una descarga válida.

## 3. Pronóstico y validación

- A cada cierre producir una emisión nueva para lo que falta de hoy y las 24 horas de mañana. A las 00:00 se utiliza el cierre de ayer a las 23:00 y se emiten 48 objetivos. Al corte de las 19:00 se parte del intervalo de las 18:00 y se emiten 29 objetivos. Archivar emisión, objetivo, modelo, versión de programa y unidades.
- Con programa, mantener Ridge como curva operativa. Antes del programa de mañana, usar SARIMAX sobre la referencia de la misma hora y día de semana de hace 7, 14, 21 y 28 días; adoptar la mediana como respaldo cuando esté disponible. Conservar LightGBM como tercer modelo de comparación. Recalcular inmediatamente al recibir una versión de mañana y conservar la preliminar.
- Reproducir la ingeniería de variables y las entradas específicas de cada modelo a partir del código entregado. Evitar que demanda, clima o programas posteriores al corte se usen como información disponible al emitir.
- Histórico verificado: 8,808 horas del 01/12/2025 al 02/12/2026. Validación temporal creciente y prueba con entrenamiento hasta 31/10/2026. Emisiones de prueba del 01/11 al 01/12 con objetivos hasta el 02/12. Documentar los supuestos de disponibilidad de versiones históricas y clima.
- Mantener MLflow para parámetros, métricas y versiones. Comparar por separado siguiente hora, resto de hoy, mañana con programa y preliminar. Referencias históricas de MAE: siguiente hora AMM 48.89 MW y Ridge 29.19 MW; mañana preliminar SARIMAX 45.90 MW; mañana con programa LightGBM 41.79 MW. Si varían al reproducirlos, identificar datos, entorno o configuración que explican la diferencia.

## 4. Tablero y exportación

- **Modo inicial en vivo.** Pronóstico y Operación abren en la fecha actual de Guatemala y comparten la misma lectura DEM SNI y el mismo intervalo. La API, el Excel, WhatsApp y las consultas por MCP usan el mismo cierre persistido. La fecha cambia a medianoche. Toda captura de respaldo indica fecha, hora y fuente; la reproducción histórica requiere selección explícita.
- Preservar las pestañas Pronóstico y Operación y el HTML portátil de referencia en español. Mostrar curvas real, programada y nueva; emisiones anteriores; selector de fecha/hora y descarga Excel con valores, versión, emisión y objetivo.
- Mantener los ocho cuadros en el orden del HTML: demanda local observada, demanda programada, generación nacional, interconexión observada, SER-I programado, MEX-I programado, última máquina despachada con costo y POE programado con central.
- Mantener el mix horario y el cubrimiento suavizado por tecnología en MW o porcentaje. Preservar los valores horarios y las horas sin medición. Mostrar la lista aplicable según los encabezados de LDM (siete listas en los archivos de referencia). Al marcar la UMD, actualizar el cuadro y guardar fecha, hora, archivo y selección. Diferenciar captura guardada de consulta al servicio.

## 5. Airflow y WhatsApp

Airflow orquestará desde el servidor a las HH:05 GT: recuperar programa y mediciones, validar cierre y clima, guardar lecturas, recalcular pronósticos, preparar reporte y registrar entrega o incidencia. Cada etapa puede reintentarse sin duplicar cierres, emisiones ni mensajes. Si la fuente se retrasa, distinguir lo disponible de lo pendiente. Un cierre válido debe producir su reporte aunque el navegador esté cerrado.

**Reporte horario.** A coordinadores y gerentes, enviar los ocho campos del tablero de la última hora cerrada, con fecha, intervalo GT, unidades y fuente. Enviar también dentro del margen del 5 %. Si la UMD sigue sin marcar, informar «pendiente de selección». Generar el texto con una plantilla a partir de los valores almacenados.

**Alerta adicional.** Disparar cuando el valor absoluto de 100 × (real − programa original) / programa original supere 5 %. Exactamente +5 % o −5 % queda fuera. Para horas futuras señalar «aviso anticipado» y conservar la referencia de comparación. Usar destinatarios y credenciales fuera del repositorio. Diferenciar simulación, aceptación por el proveedor y entrega confirmada cuando exista evidencia.

## 6. Asistente gerencial y dos modelos de OpenRouter

LangChain interpretará preguntas en español. MCP expondrá herramientas de solo lectura para consultar fecha/hora, demanda, proyección, desvío, UMD, costo y POE. Si falta la fecha u hora y la pregunta se refiere al presente, usar la última hora cerrada e indicarla. Los cálculos se obtienen del servicio y las cifras deben coincidir con el tablero. Solo el operador puede marcar la UMD.

Configurar dos identificadores distintos de OpenRouter mediante variables de entorno. **Propuesta para revisar:** principal openai/gpt-4.1-mini y alterno anthropic/claude-haiku-4.5. Verificar disponibilidad y soporte efectivo de herramientas en la cuenta al integrar. Pasar al alterno ante indisponibilidad, límite temporal o espera agotada. Registrar modelo efectivo, motivo del cambio, latencia y costo disponible. Si fallan ambos, entregar los datos disponibles del servicio con una respuesta predefinida o informar indisponibilidad. El tablero, el pronóstico y el reporte horario siguen funcionando independientemente.

Evaluar los dos LLM sobre las mismas preguntas con respuestas conocidas: hora correcta, valores y unidades, UMD pendiente, diferencia entre costo y POE, solicitud de spot sin fuente, datos atrasados y cambio al alterno. Registrar en MLflow exactitud, latencia y costo por consulta; distinguir evaluaciones simuladas de llamadas reales.

## 7. Entrega y aceptación

FastAPI, Dockerfile propio y Docker Compose. Arranque desde un clon limpio con un comando documentado. Incluir licencia, README, .env.example sin secretos, decisiones técnicas, pruebas, documentación de API y evidencia reproducible. GitHub público y enlace o QR en la presentación. Para GES se entrega únicamente la presentación: cinco minutos de exposición y diez de demostración. DVC queda como mejora opcional.

La aceptación principal exige operar con las fuentes reales y con el navegador cerrado. Para ensayar, ofrecer además un modo histórico explícito con capturas y sin credenciales externas. Validar una jornada con cambio de programa, medianoche, fuentes tardías, umbral exacto y superado, un segundo intento del mismo cierre, persistencia de UMD, Excel, operación sin pestaña abierta y fallo del LLM principal. Documentar qué pruebas requieren conectividad o credenciales. Para la demo usar destinatarios simulados; el envío real requiere configuración explícita del responsable.

**Pruebas de aceptación de recuperación.** (1) Arrancar sin archivos locales y obtener del AMM un programa y un posdespacho ya publicados para una fecha verificable. Guardar evidencia de origen, huellas y lectura de las 24 horas. (2) Si un archivo todavía no aparece, seguir mostrando DEM SNI en vivo, reiniciar el servicio y comprobar que la búsqueda sigue pendiente. (3) Al aparecer el archivo, descargarlo, conciliar y repetir el proceso dos veces: una sola copia por versión y un solo reporte horario por destinatario. (4) Con una revisión del programa, verificar que la versión anterior y sus emisiones siguen consultables. (5) Para la misma hora, cotejar DEM SNI entre ambas pestañas, API, Excel y reporte, incluidos el cambio de jornada y un cierre tardío. Comprobar que una respuesta del portal con fecha errónea o sin la hoja esperada conserva el estado pendiente.

## 8. Contenido previsto del ZIP para Claude

1. Estos requisitos aprobados, el prompt maestro y una guía para comenzar.
2. Código fuente de referencia, pruebas, Docker/Compose, configuración de ejemplo, scripts de entrenamiento, pesos, métricas y documentación comparativa de los tres modelos.
3. Histórico base de 8 columnas y versión de 22 columnas con variables derivadas. Esta última coincide byte por byte con el historico.csv del paquete de modelos. Incluir diccionario, cortes temporales y huellas SHA-256 de los archivos entregados.
4. HTML portátil vigente y recursos editables. Incluir ejemplos de programa y posdespacho del 28 y 29 de noviembre de 2026 para validar los lectores con archivos reales.
5. Guías académicas, resumen del proyecto y reglas de entrega. Las decisiones aprobadas en estos requisitos actualizan las partes de documentos previos que describían MCP, LangChain, Airflow o los LLM como opciones.
