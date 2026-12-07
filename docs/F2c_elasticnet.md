# F2c · ElasticNet de 2.º grado: comparador a la vista y candidato a curva oficial

Fecha: 06/12/2026, hora de Guatemala. Continúa F2 y F2b. Es un modelo lineal distinto de la Ridge operativa en tres cosas: más variables, términos de 2.º grado y una penalización que descarta lo que no aporta.

**Papel actual: comparador.** Se calcula en cada emisión, también en la jornada en vivo del AMM, y se muestra junto a SARIMAX y LightGBM en el tablero y en el Excel. **La curva oficial sigue siendo la Ridge**: es la única que alerta y la que va en los reportes. El ElasticNet entra en el reentrenamiento mensual. Pasará a ser la curva oficial solo si cumple el criterio de la sección 5.

| Papel | Modelos | Dónde se ve |
|---|---|---|
| Oficial | Ridge | Curva de «Demanda de hoy» y de mañana, alertas, reportes |
| Comparadores | SARIMAX, LightGBM, **ElasticNet** | «Comparación de modelos» y Excel |
| Retador en sombra | Ridge v2 | Solo `GET /api/sombra` |

## 1. Qué es

Conserva la idea de la Ridge operativa: una regresión por horizonte que corrige el programa del AMM. El objetivo es `real/programa − 1` y el pronóstico es `max(0, programa · (1 + ajuste))`, redondeado a 0.1 MW. Cambia lo siguiente:

1. **23 variables disponibles al corte** (`elastic_net.VARIABLES`): las 8 de la Ridge operativa y 15 más.

| Variable nueva | Qué mide |
|---|---|
| `desvio_misma_hora` | Desvío real/programa de la misma hora en el último día cerrado |
| `sesgo_7d` | Media de ese desvío en los 7 últimos días cerrados, a la misma hora |
| `mediana4s_rel` | Mediana de la misma hora hace 1–4 semanas, relativa al programa |
| `desvio_media3` | Media del desvío de las 3 últimas horas cerradas |
| `libre_objetivo` | 1 si la hora objetivo es fin de semana o feriado |
| `dia_sin`, `dia_cos` | Ciclo semanal de la hora objetivo |
| `es_05h`, `es_06h`, `es_17h`, `es_18h` | Indicadores de las horas en que amanece o atardece |
| `luz_05h` … `luz_18h` | Fracción de esa hora con sol sobre el horizonte, menos 0.5 |

2. **Términos de 2.º grado.** Cada variable se estandariza y se añaden sus cuadrados y productos: unos 206 términos candidatos por horizonte, después de quitar los constantes y los duplicados.
3. **Penalización ElasticNet (L1 + L2).** Deja en cero los términos que no aportan. Conserva una mediana de 114 términos en «hoy» y 64 en «mañana».

La luz del día se calcula con la fórmula astronómica de NOAA para Ciudad de Guatemala (`elastic_net.sol`). En el año, la salida del sol se mueve entre las 05:32 y las 06:31, y la puesta entre las 17:30 y las 18:36.

## 2. Paso a paso de lo realizado

**Paso 1. Selección solo con validación (`entrenamiento/entrenar_elasticnet.py`).** Prueba 21 combinaciones (`l1_ratio` 0.1, 0.5 y 0.9; `alpha` de 0.03 a 0.00003) en los bloques de validación 0–2 del protocolo, por separado para «hoy» y «mañana con programa». Elegido: `l1_ratio` 0.5 en ambos, con `alpha` 0.0003 en hoy y 0.001 en mañana. La prueba se calcula después, con lo elegido.

**Paso 2. Controles.** El mismo script reproduce la Ridge de producción (29.19 / 43.73 / 46.34) y el LightGBM de producción (41.79 en mañana con programa) sobre los mismos pares, y se detiene si no coinciden.

**Paso 3. Dos juegos de pesos con el mismo formato.**

| Archivo | Entrenado con objetivos | Uso |
|---|---|---|
| `entrenamiento/candidatos/elasticnet/elasticnet_prueba.json` | hasta el 31/10/2026 | El modelo evaluado en la prueba; sirve para auditar la inferencia |
| `models/elasticnet.json` | hasta el 02/12/2026 (todo el histórico) | El que usa el servicio |

Los MAE de la prueba (25.31 / 37.42 / 41.56) son del primero. El segundo ya vio la prueba de noviembre, así que en MLflow esas cifras van rotuladas como del método, no del artefacto (Paso 8).

**Paso 4. Inferencia del servicio (`elastic_net.py`).**
- Solo usa la biblioteca estándar: el servicio no instala scikit-learn.
- `elastic_net.curva` tiene la misma firma y las mismas reglas que `ridge_v2.sombra`: curva de 48 − corte horas, mañana solo con programa recibido y solo lee horas cerradas. Si falta demasiada historia deja la hora en `None` (ver §6).
- Se verificó contra el script en todas las emisiones de la prueba (01/11 al 01/12, 24 cortes por día): 27,156 de 27,156 valores idénticos.

**Paso 5. Primero en sombra, después comparador.**
- Al principio se archivó en `next_issues[*].sombra`, como Ridge v2, sin mostrarse.
- Ese mismo día pasó a **comparador**: `elastic_net.comparador` añade su curva a `next_issues[*].models`, junto a SARIMAX y LightGBM. Lo hacen las dos rutas de emisión: las jornadas ingresadas por la API (`service.emit`) y la jornada en vivo del AMM (`pronostico_vivo.make_live`, la que usa el cierre horario).
- El tablero y el Excel leen `models`, así que lo muestran sin más cambios: cuarta curva (azul) en «Comparación de modelos» y columna «ElasticNet (MW)» en el Excel.
- Un fallo del ElasticNet se registra en el log `pulso.elasticnet` y la emisión sale sin esa curva. No detiene la emisión oficial ni afecta a los otros modelos. Una prueba lo verifica.
- `engine.py` y `horizon.py` no cambian. Las alertas, los avisos anticipados y los reportes siguen usando solo la Ridge.

**Paso 6. Evaluación prospectiva (`GET /api/sombra?modelo=ElasticNet`).**
- Compara su MAE con el de la curva oficial en las horas ya cerradas, por jornada y acumulado. Sin `modelo`, la ruta responde por Ridge v2.
- Antes solo leía las jornadas ingresadas por la API. Ahora lee también las **jornadas en vivo**: toma las emisiones de `live_issue` y el DEM SNI congelado por el cierre horario (tabla `cierre`). La respuesta las lista en `jornadas_en_vivo`.
- Si hay una jornada ingresada por la API para el día siguiente a una jornada en vivo, se conserva: sigue en `por_dia` y en `acumulado`, y el real de «mañana» de la jornada en vivo se toma de ella.
- De paso, Ridge v2 también se calcula y se mide en la ruta en vivo. Antes no se calculaba ahí, así que en operación real no acumulaba evidencia.

**Paso 7. Reentrenamiento mensual (F7d).**
- El ElasticNet es la cuarta familia de `reentrenamiento.py`. Se reajusta con la **misma especificación fija** (`reentrenamiento.ELASTICNET`: `l1_ratio` 0.5; `alpha` 0.0003 en hoy y 0.001 en mañana). No se vuelve a buscar.
- El ajuste es el mismo código que usa `entrenamiento/entrenar_elasticnet.py`. Con todo el histórico devuelve los pesos de `models/elasticnet.json` (diferencia máxima de coeficientes: 1e-13). Tarda unos 2 s.
- `reentrenamiento.entrenar_elasticnet` ajusta con un solo hilo de BLAS (`threadpoolctl.threadpool_limits(1)`). Así el candidato sale idéntico byte a byte con cualquier límite de CPU y un reintento reutiliza la versión ya registrada por su huella. La rejilla de `entrenamiento/entrenar_elasticnet.py` no cambia, para no alterar `models/elasticnet.json` ni la candidata auditada.
- La compuerta es la de las otras familias: el candidato se compara con el ElasticNet vigente en la ventana de 14 días y es apto si no es peor.
- **Promoverlo cambia los pesos del comparador, no la curva oficial:** `docker compose run --rm modelos python registro_mlflow.py promover --modelos ElasticNet`.
- El informe de cada reentrenamiento trae además `elasticnet_vs_oficial`: el ElasticNet y la Ridge de evaluación, **entrenados con los mismos datos**, medidos en la misma ventana. Es la comparación más limpia entre los dos.

**Paso 8. Registro en MLflow.**
- `registro_mlflow.py inicializar` publica `models/elasticnet.json` como **Pulso-ElasticNet v1** con el alias `operativo` y lo incluye en la release que lee el servicio (`models/elasticnet.json` dentro de la release).
- Como en las otras familias, el sha256 del archivo está fijado en el catálogo: `models/benchmark_mlflow.json` → `modelos.ElasticNet.sha256` (`2e80cbfc…28bf`). Si el archivo no coincide, o el catálogo no fija la huella, el ElasticNet no se publica: se avisa y la publicación sigue con las tres obligatorias.
- Es una familia **opcional**: una release sin ElasticNet sigue siendo válida y el servicio usa entonces los pesos de su imagen.
  - Si su versión `operativo` no pasa la verificación, `activar` e `inicializar` la dejan fuera con una ADVERTENCIA y arman la release con Ridge, SARIMAX y LightGBM: Pulso arranca igual. Promover o revertir el propio ElasticNet dañado sí falla, sin mover alias.
  - Para retirarlo basta con quitarle el alias `operativo` en MLflow, y dura entre arranques: cuando `inicializar` le pone el alias a una familia opcional marca el modelo registrado con el tag `alias_puesto`, y a uno marcado que ya no lo tiene no se lo repone (avisa «no se repone»). Un primer arranque que se corta antes de poner el alias no cuenta como retiro: el siguiente lo pone. Una instalación que ya lo había retirado antes de esta versión debe ponerle a mano el tag `alias_puesto=si` al modelo registrado Pulso-ElasticNet (o arrancar una vez con el alias puesto antes de quitarlo); si no, el siguiente arranque se lo repone. Para volver a usarlo hay que poner el alias a mano.
- La corrida de Pulso-ElasticNet en «Pulso - Demanda SNI» trae 12 métricas, como la de Pulso-Ridge, pero la prueba va rotulada `metodo.prueba.mae_mw.*` y `metodo.prueba.n.*` (siguiente 25.3136, hoy 37.4173, mañana con programa 41.559; n = 744 / 9,300 / 17,856). Son del mismo método entrenado hasta el 31/10 (`entrenamiento/candidatos/elasticnet/elasticnet_prueba.json`), no del archivo versionado, que se entrenó hasta el 02/12 y ya vio noviembre. Por eso en la ficha y en los parámetros `fin_entrenamiento` es 2026-12-02 (la Ridge sigue en 2026-10-31), la ficha trae `metricas_de` y la corrida el tag `metricas_prueba_de`. La validación (`validacion.*`) sale de la evidencia de esta fase y se añade sin cambiar la huella de la versión.
- `registro_mlflow.py candidatos` muestra para el ElasticNet esas mismas `metodo.prueba.mae_mw.*`.
- La evidencia de esta fase (`entrenamiento/resultados/elasticnet.json`: validación y Diebold-Mariano) va además como corrida propia «ElasticNet (comparador · evidencia F2c)» en el mismo experimento.
- Cada reentrenamiento guarda en su corrida de «Pulso - Reentrenamiento» las métricas `eval.ElasticNet.*` (candidato frente al ElasticNet vigente) y `vs_oficial.ElasticNet.<escenario>.mae_elasticnet|mae_ridge|diferencia_mae|dm_p|n` (ElasticNet frente a la Ridge con el mismo corte). Así la evidencia para una eventual promoción a curva oficial se acumula mes a mes en MLflow.

**Paso 8b. Airflow.** No hizo falta tocar los DAG. El cierre horario (`pulso_cierre_horario`) calcula el ElasticNet en cada emisión de la etapa `pronosticar`. El DAG `pulso_reentrenamiento` pide el reentrenamiento al entrenador, que ya incluye la cuarta familia.

Comprobado el 07/12/2026 en una pila local (evidencia V21, `entrenamiento/auditoria/evidencia_reentrenamiento_vivo_elasticnet_20261207.json`):

- El DAG `pulso_reentrenamiento`, despausado, se omite ese día: no es día 11 ni hay alarma de deriva.
- La solicitud se hizo desde el contenedor de Airflow con el cliente del DAG, con motivo `manual` y corte 01/12/2026, para no gastar la corrida mensual. Tardó 6.8 s.
- El entrenador respondió `no_apto`: Ridge no apto, SARIMAX apto, LightGBM no apto, ElasticNet no apto. El «no apto» del ElasticNet es el aviso `operativo_en_muestra`: el vigente, entrenado hasta el 02/12, ya había visto la ventana.
- MLflow guardó la corrida con 71 métricas. Frente a la Ridge con el mismo corte, el ElasticNet dio −3.71 / −4.22 / −3.01 MW (p < 0.001 / 0.067 / 0.37).
- Ningún alias cambió y la release activa es la misma.

**Paso 9. Modelo en uso a la vista.** `GET /api/modelos` dice el papel de cada modelo (`oficial`, `comparadores`, `retadores`) y la pestaña Pronóstico lo muestra bajo el estado de conexión: «Modelo en uso: Ridge v1 · registro MLflow, alias operativo · Comparadores: SARIMAX v1, LightGBM v1 y ElasticNet v1 · En sombra, sin mostrarse: Ridge v2».

## 3. Resultados (MAE en MW)

| Escenario | Ridge (producción) | LightGBM (producción) | ElasticNet sin interacciones | **ElasticNet de 2.º grado** |
|---|---:|---:|---:|---:|
| Siguiente hora · validación | 32.09 | 37.07 | 31.50 | **29.82** |
| Resto de hoy · validación | 45.25 | 44.02 | 42.39 | **41.19** |
| Mañana con programa · validación | 45.03 | 43.89 | 43.12 | **42.54** |
| Siguiente hora · prueba | 29.19 | 37.56 | 27.91 | **25.31** |
| Resto de hoy · prueba | 43.73 | 43.03 | 40.71 | **37.42** |
| Mañana con programa · prueba | 46.34 | 41.79 | 44.42 | **41.56** |

La validación de LightGBM es la de `Comparacion_modelos.md`. Diebold-Mariano en la prueba, sobre pérdida absoluta por jornada de emisión; entre paréntesis, el valor p con la corrección de muestra pequeña de Harvey-Leybourne-Newbold (31 jornadas):

- **Frente a Ridge en producción:** siguiente −3.9 MW (p < 0.001), hoy −6.3 MW (p < 0.001), mañana −4.8 MW (p = 0.018).
- **Frente a LightGBM en producción:** hoy −5.6 MW (p = 0.001); en mañana no hay diferencia (−0.2 MW, p = 0.83).
- **Aporte de las interacciones** (2.º grado frente a lineal, mismas 23 variables): hoy −3.3 MW (p < 0.001), mañana −2.9 MW (p = 0.016).

En validación mejora a la Ridge en producción en los tres bloques: en hoy, 40.82 frente a 43.77, 40.70 frente a 45.87 y 42.89 frente a 46.96.

## 4. Por qué todavía no es la curva oficial

- **La prueba de noviembre ya estaba usada.** Con ella se eligieron los modelos de producción y Ridge v2, así que estos valores p son optimistas.
- **La ganancia de las interacciones es menor en validación** (−1.2 MW en hoy) que en prueba (−3.3 MW). La cifra de validación es la esperable.
- **Hay horizontes con pocas filas.** Con un objetivo por día, algunos leads entrenan con 150 a 300 filas para unos 206 términos. La penalización lo sostiene, pero es el punto más frágil.
- **Con los mismos datos de entrenamiento, la ventaja se mantiene pero aún no es concluyente.** Reentrenamiento simulado con corte 01/12/2026: ElasticNet y Ridge entrenados hasta el 16/11 y medidos en las 13 jornadas del 17/11 al 29/11.

| Escenario | ElasticNet | Ridge | Diferencia | p (Diebold-Mariano) |
|---|---:|---:|---:|---:|
| Siguiente hora | 23.32 | 27.02 | −3.71 | < 0.001 |
| Resto de hoy | 34.55 | 38.76 | −4.22 | 0.067 |
| Mañana con programa | 36.76 | 39.77 | −3.01 | 0.37 |

- **Cambiar la curva oficial cambia las alertas.** El operador recibiría avisos distintos. Ese cambio pide evidencia con datos que ningún modelo haya visto.

## 5. Criterio para promoverlo a curva oficial

Es el mismo de Ridge v2 (`docs/F2b_ridge_v2.md` §4). `GET /api/sombra?modelo=ElasticNet` lo calcula en el bloque `criterio_promocion`, solo con jornadas en vivo, y responde `cumple: true` cuando se dan los tres puntos:

1. Al menos **14 jornadas en vivo completas**: 18 cortes o más con su hora siguiente ya cerrada, la misma regla de día completo que usa `deriva.py`. No se piden los 24 porque en vivo el corte de las 00:00 no se emite (el real de las 23:00–24:00 de la víspera llega pasada la 01:00) y un cierre horario perdido no debe anular el día. Las dos curvas se miden en los mismos pares, así que un hueco no favorece a ninguna.
2. MAE de «resto de hoy» **menor que el de la curva oficial, con p < 0.05**: Diebold-Mariano unilateral sobre la pérdida por jornada, con la corrección de muestra pequeña de Harvey-Leybourne-Newbold.
3. **Ningún escenario peor por más de 1 MW.**

Notas para leer esa evidencia:

- El ElasticNet del servicio se entrenó hasta el 02/12 y la Ridge oficial hasta el 31/10. En vivo, el ElasticNet lleva un mes de ventaja en datos. El bloque `elasticnet_vs_oficial` de cada reentrenamiento mensual corrige eso: compara los dos con el mismo corte.
- Las primeras jornadas en vivo son las posteriores al 06/12/2026. Con el cierre horario activo sin interrupciones, las 14 jornadas se completan alrededor del 20/12/2026; un equipo que se suspende deja jornadas con menos de 18 cortes, que no cuentan.
- La decisión la toma una persona. Ni el reentrenamiento ni MLflow cambian la curva oficial.

**Qué haría falta para promoverlo** (no está hecho, a propósito): que `engine.predict` y `horizon.issue_next` tomen la curva del ElasticNet, que el monitor de deriva y los avisos anticipados la usen, repetir las pruebas de cotejo de salidas y regenerar `Demo_Pulso.html`.

## 6. Limitaciones conocidas

- Necesita 4 semanas de demanda y los desvíos de los 7 días anteriores al corte. Tolera huecos parciales, que en vivo ocurren cuando falta el programa o el real de un día: el sesgo de 7 días se promedia con los días conocidos (mínimo 4), el desvío de la misma hora de ayer se sustituye por ese sesgo y la media de las 3 últimas horas usa las que haya. Con menos historia el valor sale como `None`. Con la historia completa la cuenta es idéntica a la del entrenamiento (27,156 de 27,156).
- Las variables de luz usan las coordenadas de la capital; entre el oriente y el occidente del país hay unos 16 minutos de diferencia.
- Incluye viento y radiación del último cierre. En un análisis de ablación no mostraron efecto propio; queda pendiente probar el modelo sin ellas.
- No cubre «mañana preliminar»: depende del programa.
- En el primer reentrenamiento mensual el ElasticNet vigente (entrenado hasta el 02/12) ya vio la ventana de evaluación. El informe lo avisa (`operativo_en_muestra`) y la comparación lo favorece, así que el candidato saldrá probablemente «no apto». Desde el segundo mes la comparación es limpia.
- Las emisiones anteriores a este cambio no traen la curva del ElasticNet. Cuentan solo las emitidas desde el 06/12/2026.
- `Demo_Pulso.html` se regeneró en la auditoría de los PR #2–#6, pero conserva sus datos incrustados (Demostración y capturas del 29/11 y del 3 y 4/12), anteriores al ElasticNet: al abrir el tablero sin servidor no aparecen la línea «Modelo en uso» ni la cuarta curva.
- Una instalación que ya tenía un `mlflow.db` con Pulso-ElasticNet v1 recibe, en el siguiente `inicializar`, una v2 con las métricas rotuladas y sin alias, porque la ficha cambió. La v1 conserva `operativo` y sus rótulos antiguos (MLflow no borra métricas); para usar la v2 hay que mover el alias a mano. Una instalación limpia no tiene este problema.

## 7. Cómo reproducir

```bash
python entrenamiento/entrenar_elasticnet.py     # ~45 s; reescribe solo los archivos de este modelo
python pruebas.py test_elasticnet test_registro test_reentrenamiento test_entrenador
```

El sha256 de `models/elasticnet.json` está fijado en `models/benchmark_mlflow.json` (`modelos.ElasticNet.sha256`); si no coincide, el comparador no se publica. `entrenamiento/entrenar_elasticnet.py` lo actualiza al regenerar el archivo, y `preparar_catalogo.py` lo conserva al reescribir el catálogo (reproduce el catálogo versionado byte a byte).

Archivos propios: `elastic_net.py`, `entrenamiento/entrenar_elasticnet.py`, `models/elasticnet.json`, `entrenamiento/candidatos/elasticnet/elasticnet_prueba.json`, `entrenamiento/resultados/elasticnet.json`, `entrenamiento/resultados/elasticnet_caso.json`, `test_elasticnet.py`.

Archivos que cambian por él: `service.py`, `pronostico_vivo.py`, `ridge_v2.py` (evaluación), `reentrenamiento.py`, `registro_mlflow.py`, `entrenador.py`, `Dockerfile.mlflow`, `Dockerfile.entrenador`, `dist/next.js`, `dist/app.js`, `dist/index.html`.
