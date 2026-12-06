# Datos y reproducción del entrenamiento

Los dos CSV cubren 367 días consecutivos, desde el 1 de diciembre de 2025 a las 00:00 hasta el 2 de diciembre de 2026 a las 23:00, hora de Guatemala. Una fila identifica un intervalo de una hora.

| Archivo | Uso |
|---|---|
| `datos/Pulso_entrenamiento_2025-12-01_a_2026-12-02.csv` | Histórico base, 8,808 filas y 8 columnas. |
| `proyecto/historico.csv` | Mismas filas y 22 columnas. Es el archivo con variables entregado a los procesos de entrenamiento y evaluación. |
| `datos/ejemplos_AMM/` | WEB28112026V1 y WEB29112026V1 son programas. Los libros con fecha escrita son posdespachos. Sirven para probar los lectores. WEB22112026V1 (MEX-I con «OD», oferta disponible), WEB03012026V1 (listas de mérito sin horario; las horas salen de la columna BANDA de POE) y WEB24082026 (plantilla de ago-sep 2026 con rótulos de LDM sueltos) cubren las variantes que `test_operacion_plan.py` exige aceptar. |
| `datos/clima/` | Libro meteorológico de ejemplo con método y puntos nacionales. Los pesos para inferencia están en `proyecto/models/clima_puntos.json`. |

**Columnas base.** `date` y `hour` identifican el inicio del intervalo (0–23); `program` es DEM/Local del programa en MW; `actual` es Demanda SNI del posdespacho en MW. `temperature` es la temperatura al cierre en °C, `cloud` la nubosidad media en %, `radiation` la radiación media en W/m² y `wind` la velocidad media del viento en m/s. El histórico meteorológico es una estimación nacional ponderada por superficie sobre 55 puntos, calculada a partir de datos de [Open-Meteo.com](https://open-meteo.com/) (licencia [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/); los valores se agregaron y por tanto se modificaron). `program` y `actual` salen de las publicaciones oficiales del AMM. En operación intradiaria ambas pestañas usan DEM SNI publicado por el AMM.

**Columnas derivadas.** Pares seno/coseno para hora (24), mes (12) y día de semana (7); día del mes y del año; indicadores de fin de semana, feriado y pico laboral; franja ordinal valle 0 (00–05), intermedia 1 (06–10 y 20–23) y pico 2 (11–19); estación seca de noviembre a abril y lluviosa de mayo a octubre. Los scripts de entrenamiento seleccionan entradas distintas por modelo y calculan los rezagos con lecturas disponibles al corte.

**Cortes temporales.** La prueba usa modelos ajustados hasta el 31/10/2026 y emisiones del 01/11 al 01/12/2026, con objetivos hasta el 02/12/2026. Las horas de recepción de todas las versiones históricas del programa no están documentadas. La demo marca la recepción simulada. Conserva la separación cronológica al comparar alternativas.

**Reproducción.** En una copia de `proyecto/` con Python 3.12, instala `requirements-comparacion.txt`. Ejecuta primero `python compare_boost.py historico.csv` y después `python build_historical.py historico.csv`. Estos comandos regeneran artefactos. `Comparacion_modelos.md`, `Analisis_variables.md`, `evaluation.json`, `evaluacion_sarimax.csv` y `models/benchmark_mlflow.json` documentan resultados de referencia y trazabilidad. La demo arranca con los pesos incluidos.
