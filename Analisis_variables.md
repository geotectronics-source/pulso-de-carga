# Variables para Pulso de Carga

## Recomendación por etapa

- Antes de recibir el programa de mañana: fecha, hora y demanda real (MW). Para cada objetivo se toma la mediana de la misma hora 7, 14, 21 y 28 días antes de la fecha objetivo. El calendario alinea esas cuatro observaciones. La preliminar permanece disponible después de la recepción.
- Para hoy y mañana con programa: date y hour identifican la emisión y el objetivo. program es la referencia de la hora objetivo. Con program y actual del último intervalo cerrado se obtiene el último desvío real/programado. Se calcula el cambio relativo entre el programa objetivo y el del último cierre, y se emplean hora_sin/hora_cos del objetivo. La corrección se aprende sobre actual_objetivo / program_objetivo − 1. Se aplica sobre el programa para obtener MW.
- temperature (°C), cloud (%), radiation (W/m²) y wind (m/s) pertenecen al último intervalo cerrado. El modelo implementado los incluye por su resultado de validación; la contribución en prueba es pequeña. No se usa clima realizado futuro. La fecha y la demanda real futura identifican el objetivo y su etiqueta de entrenamiento.
- Conservar feriados, días de semana, franjas y estación en el CSV para futuros experimentos. El análisis previo del modelo intradiario no mostró una ganancia estable al agregarlos todos. En este experimento de mañana se compararon tres conjuntos Ridge; no se revaluó individualmente cada variable de calendario para ese horizonte.
- Registrar versión, recepción y hora de emisión como metadatos que determinan qué programa estaba disponible. No se introducen como predictores numéricos.

## Comparación temporal

MAE en MW; menor es mejor. Validación con entrenamiento creciente: junio–julio, agosto–septiembre y octubre de 2026. Se excluye la última jornada de emisión de cada bloque para que hoy y mañana estén completos. La prueba usa 31 jornadas de emisión, del 1 de noviembre al 1 de diciembre. Se entrenó hasta el 31 de octubre. En prueba hay 744 predicciones de la próxima hora, 9,300 de hoy y 17,856 de mañana; una hora objetivo puede aparecer en distintas emisiones.

| Método | Próxima hora · valid. | Próxima hora · prueba | Hoy · valid. | Hoy · prueba | Mañana · valid. | Mañana · prueba |
|---|---:|---:|---:|---:|---:|---:|
| Programa AMM | 46.15 | 48.89 | 47.79 | 50.14 | 45.75 | 46.91 |
| Ridge · ciclo horario | 45.87 | 49.22 | 47.67 | 50.04 | 45.46 | 47.39 |
| Ridge · ciclo horario, desvío previo y cambio del programa | 32.22 | 29.23 | 45.35 | 43.62 | 45.17 | 46.34 |
| Ridge operativa con clima | 32.09 | 29.19 | 45.25 | 43.73 | 45.03 | 46.34 |

### Antes de la recepción

Sin el programa objetivo, la mediana de cuatro semanas registró MAE de 50.15 MW en validación y 50.25 MW en prueba; usar solo la semana previa dio 55.32 y 54.19 MW. La Ridge independiente del análisis previo produjo 58.79 y 44.56 MW respectivamente. La mediana se eligió por su comportamiento entre períodos y su trazabilidad.

### Alcance y trazabilidad

El escenario con programa usa archivos históricos seleccionados, sin registro completo de cuándo se publicó cada versión. La recepción del 29 de noviembre a las 14:30 es un supuesto visible de la demo. Los avisos anticipados utilizan tanto preliminar/programa como Ridge/programa, con umbral absoluto >5 %. La comparación entre emisiones permite revisar su evolución.

Datos: AMM (DEM Local y Demanda SNI) y archivo meteorológico nacional ponderado por superficie; 55 puntos, 8,808 horas, del 01/12/2025 al 02/12/2026. La disponibilidad del clima al cierre también es un supuesto de la simulación.
