# Selección del tercer modelo de Pulso

**LightGBM** obtuvo el menor MAE medio de validación entre las tres familias de árboles. El tablero conserva Ridge con el programa del AMM, usa SARIMAX para la preliminar de mañana y muestra LightGBM para comparar en cada emisión. Al recibir la versión de mañana se recalculan las curvas con ese programa. Antes de recibirlo, Ridge queda pendiente para esos objetivos. Cuando falta historial para SARIMAX, se usa la mediana de cuatro semanas si está disponible.

## Qué se comparó

Se usaron 8.808 horas del SNI del 1 de diciembre de 2025 al 2 de diciembre de 2026. Los tres modelos de árboles estiman el desvío de la demanda respecto al programa disponible o a la mediana de cuatro semanas. Reciben las mismas variables: horizonte, presencia de programa, valor de referencia, mediana semanal menos referencia, demanda del último cierre, desvío real menos programado del cierre, referencia menos programa del cierre, hora, día de semana y feriado del objetivo, más temperatura, nubosidad, radiación y viento al cierre. La mediana utiliza la hora objetivo de hace 7, 14, 21 y 28 días. Cada predicción es directa.

Cada familia compitió con dos configuraciones (profundidad 4 y 64 árboles, o profundidad 6 y 128 árboles), tasa de aprendizaje 0,06, pérdida cuadrática y semilla 42. Se entrenó cada configuración sobre la misma muestra aleatoria de hasta 90.000 pares de emisión y objetivo por bloque, con etiquetas cerradas antes del corte. Se eligió por el promedio simple de tres MAE: resto de hoy, mañana con programa y mañana preliminar. La siguiente hora ya participa en el primero. Los bloques de validación fueron junio–julio, agosto–septiembre y octubre de 2026 con entrenamiento creciente. Se dejó libre el último día de emisión de cada bloque para completar todos los objetivos. La configuración y la familia se seleccionaron antes de calcular la prueba final.

| Familia | Profundidad | Árboles | Puntaje de validación, MW |
|---|---:|---:|---:|
| LightGBM | 6 | 128 | 46.21 |
| XGBoost | 4 | 64 | 46.43 |
| CatBoost | 6 | 128 | 46.47 |

## Validación acumulada · MAE en MW

| Modelo | Siguiente hora | Resto de hoy | Mañana con programa | Mañana preliminar |
|---|---:|---:|---:|---:|
| AMM | 46.15 | 47.79 | 45.75 | — |
| Mediana 4 semanas | — | — | — | 50.15 |
| Ridge | 32.09 | 45.25 | 45.03 | — |
| SARIMAX | 32.32 | 45.04 | 45.17 | 48.18 |
| LightGBM | 37.07 | 44.02 | 43.89 | 50.72 |
| XGBoost | 37.58 | 44.49 | 44.39 | 50.42 |
| CatBoost | 37.97 | 44.47 | 44.29 | 50.67 |

## Prueba final · MAE en MW

| Modelo | Siguiente hora | Resto de hoy | Mañana con programa | Mañana preliminar |
|---|---:|---:|---:|---:|
| AMM | 48.89 | 50.14 | 46.91 | — |
| Mediana 4 semanas | — | — | — | 50.25 |
| Ridge | 29.19 | 43.73 | 46.34 | — |
| SARIMAX | 29.34 | 45.67 | 47.82 | 45.90 |
| LightGBM | 37.56 | 43.03 | 41.79 | 46.48 |
| XGBoost | 39.02 | 44.35 | 42.62 | 46.52 |
| CatBoost | 39.22 | 44.17 | 42.48 | 46.98 |

Los modelos se entrenaron hasta el 31 de octubre. La prueba comprende 31 jornadas de emisión del 1 de noviembre al 1 de diciembre de 2026, con objetivos hasta el 2 de diciembre. Se evaluaron 744 pronósticos de la siguiente hora, 9.300 de lo que resta de hoy y 17.856 por escenario de mañana. Una hora objetivo aparece en varias emisiones. Los escenarios de mañana se comparan sobre los mismos pares de emisión y objetivo.

## Recomendación operativa

Ridge sigue siendo la referencia para la siguiente hora. SARIMAX corrige la mediana de cuatro semanas con el patrón diario y los últimos errores cerrados. LightGBM merece seguimiento especialmente para mañana con programa: en la prueba redujo el MAE de Ridge en 4,55 MW, y en la validación también obtuvo menor MAE en ese escenario. El margen de selección entre las tres familias fue inferior a 0,3 MW. Se recomienda verificar el orden en nuevas semanas y registrar la hora real de recepción de cada versión antes de cambiar la proyección oficial. El tablero y los Excel conservan el valor de cada modelo para esta revisión.

Los programas históricos corresponden a las versiones archivadas. Su hora de recepción no está completa; el escenario con programa supone que la versión utilizada estaba disponible. El clima corresponde a la última hora cerrada y se supone disponible al emitir. Noviembre ya participó en análisis anteriores del proyecto. Los resultados describen este período y estas configuraciones. La comparación entre modelos no altera el aviso observado que se activa si el valor absoluto del desvío real frente al programa original supera el 5 %.
