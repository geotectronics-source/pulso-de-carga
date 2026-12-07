# F2 · Entrenamiento, evaluación y decisión sobre los tres modelos

Todo lo que sigue se regenera con el código de `entrenamiento/` (Python 3.12, `pip install -r requirements-comparacion.txt`). Las cifras son las que se obtuvieron realmente el 03/12/2026 sobre el histórico de la AMM. No hay datos simulados.

```sh
python entrenamiento/protocolo.py              # control: conteos y MAE del AMM
python entrenamiento/verificar_datos_amm.py    # procedencia contra los libros crudos del AMM (~20 s)
python entrenamiento/ridge.py                  # ~150 s
python entrenamiento/sarimax.py                # ~130 s
python entrenamiento/lightgbm_busqueda.py      # búsqueda de hiperparámetros
python entrenamiento/comparar_y_registrar.py --mlflow sqlite:///mlflow.db
mlflow ui --backend-store-uri sqlite:///mlflow.db   # experimento «Pulso - Entrenamiento de modelos»
```

## 1. Qué problema resuelve cada modelo

Pulso emite en cada cierre horario un pronóstico para lo que queda de hoy y para las 24 horas de mañana. Hay cuatro escenarios:

| Escenario | Qué se sabe al emitir | Modelo vigente (requisitos) |
|---|---|---|
| Siguiente hora | Último cierre real + programa de hoy | Ridge |
| Resto de hoy | Igual | Ridge |
| Mañana con programa | Programa de mañana ya publicado | Ridge (LightGBM como comparador) |
| Mañana preliminar | Sin programa de mañana: mediana de la misma hora de hace 7, 14, 21 y 28 días | SARIMAX sobre la mediana |

- **Ridge**: corrige el programa del AMM en porcentaje. Usa el desvío real/programa del último cierre, el clima del cierre, el ciclo horario y el cambio del programa. Hay una regresión por horizonte (1–48 h).
- **SARIMAX**: regresión con errores estacionales (1,0,0)×(1,0,0,24) sobre el residuo real − referencia, con 4 armónicos diarios, 3 semanales y feriado. Propaga hacia adelante el desvío reciente.
- **LightGBM**: un solo modelo de árboles para todos los horizontes. Estima directamente el error en MW de la referencia. Usa 14 variables conocidas al corte.

## 2. Protocolo de evaluación (`entrenamiento/protocolo.py`)

Antes había tres scripts que evaluaban cada uno a su manera, y el de SARIMAX ni siquiera venía en el paquete. Ahora un solo módulo fija:

- **Pares emisión–objetivo**: 491,076 pares. Origen = primera hora abierta; último cierre = origen − 1.
- **Validación con entrenamiento creciente**: jun–jul, ago–sep y oct 2026. Cada bloque entrena solo con objetivos anteriores a su inicio.
- **Prueba final**: modelos fijados al 31/10/2026, 31 jornadas de emisión (01/11–01/12/2026), 744 / 9,300 / 17,856 / 17,856 pares por escenario.
- **Regla de selección**: hiperparámetros y variables se eligen **solo** con la validación. La prueba se calcula una vez.
- **Significancia**: prueba Diebold-Mariano sobre la pérdida absoluta promediada por jornada de emisión, con varianza Newey-West, porque los pares de una misma jornada se solapan.

Control: el protocolo reproduce exactamente el MAE del programa AMM en prueba (48.89 MW en la siguiente hora) y todos los conteos de los requisitos.

## 3. Procedencia de los datos (`entrenamiento/verificar_datos_amm.py`)

`historico.csv` se cotejó contra los ~780 libros crudos del AMM de la carpeta *Datos Programados y Datos Reales*:

- **Programa** (PROGRAMA → DEM/Local, ponderado por duración, original o mayor versión V): **367/367 jornadas coinciden**, con diferencia máxima de 3 × 10⁻⁹ MW. Se eligieron 140 originales, 204 V1 y 23 V2.
- **Real** (Carga Horaria → Demanda SNI, cuartos de hora promediados por duración): **367/367 jornadas coinciden**, con diferencia máxima de 5 × 10⁻¹³ MW.
- No hay archivos inválidos ni jornadas faltantes. El manifiesto con la huella SHA-256 de cada libro está en `entrenamiento/resultados/manifiesto_amm.csv`.

**Hallazgo para F3.** El lector de producción `operacion.parse_plan` falla en **204 de 369** programas históricos:

- 153 libros tienen listas LDM rotuladas «DEMANDA MÍNIMA/MEDIA/MÁXIMA» sin el sufijo horario.
- 51 libros tienen el texto `OD` en la columna MEX-I. Uno de ellos es `WEB22112026V1`, dentro del período de prueba.

Esto rompería la recuperación de fechas históricas. Se corrige en F3. Los valores DEM/Local que sí lee son correctos (0 diferencias).

La auditoría añadió dos observaciones:

- La regla «mayor V» solo pudo contrastarse con alternativas reales el 02/12/2026; las tres versiones de ese día son idénticas.
- El total diario impreso en el posdespacho del 30/04/2026 omite la hora 11. No afecta al CSV, porque este usa los valores horarios.

## 4. Reproducción exacta del entrenamiento entregado

| Modelo | Evidencia de reproducción | Prueba reproducida (MW) |
|---|---|---|
| Ridge | Coeficientes iguales a `weights.json` / `next_weights.json` (dif. ≤ 1 × 10⁻¹⁴) | siguiente 29.19 · hoy 43.73 · mañana 46.34 |
| SARIMAX | **Se escribió el script que faltaba.** `evaluacion_sarimax.csv` reproducido en 724/724 filas (error relativo 1 × 10⁻¹³) y `config.json` reajustado (dif. 5 × 10⁻¹³) | 29.34 · 45.67 · 47.82 · preliminar 45.90 |
| LightGBM | `trees.model` idéntico byte a byte | 37.56 · 43.03 · 41.79 · 46.48 |

**¿Es un SARIMAX de verdad?** El ajuste propio, por mínimos cuadrados generalizados iterativos, se contrastó con `statsmodels.SARIMAX(order=(1,0,0), seasonal_order=(1,0,0,24))` por máxima verosimilitud exacta con los mismos datos. Los parámetros coinciden dentro de 0.33 errores estándar (modo programa: u = 0.7206 frente a 0.7203; v = 0.0458 frente a 0.0458). El pronóstico del filtro de Kalman es idéntico a la recursión que usa el servicio (diferencia de 3 × 10⁻¹⁴ MW).

## 5. Búsqueda de mejoras (solo con validación) y resultado en prueba

| Modelo | Qué se probó | Elegido por validación | Validación base → elegido | Prueba base → elegido | Diebold-Mariano en prueba |
|---|---|---|---|---|---|
| Ridge | 6,725 configuraciones: α (0–1000), 256 subconjuntos de variables, ponderación por recencia y por MW², Huber, α por grupo de horizonte o por horizonte | Huber + MW², α por grupo (hoy) y por horizonte (mañana), sin radiación ni viento | hoy 45.25 → 44.51; mañana 45.03 → 44.62 | hoy 43.73 → **44.19**; mañana 46.34 → **46.63** (peor) | p = 0.34–0.49 (sin diferencia) |
| SARIMAX | Ventanas de 60–180 días; estimador «multipaso» que elige (u, v) minimizando el MAE de 1 a 48 h | Modo programa: multipaso (u = 0.743, v = 0.209); modo mediana sin cambio | puntaje 45.11 → 44.95 | hoy 45.67 → **44.38**; mañana 47.82 → 47.25; preliminar 45.90 = | hoy p = 0.012; resto no significativo |
| LightGBM | Todos los pares en lugar de 90,000; pérdidas L2/L1/Huber; 36 configuraciones aleatorias; parada temprana | 15 hojas, `min_child_samples` = 500, bagging 0.71, `feature_fraction` 0.67, 300 árboles | puntaje 46.21 → 45.98 | siguiente 37.56 → 36.51; mañana 41.79 → 41.65; preliminar 46.48 → 46.17 | p = 0.14–0.85 (sin diferencia) |

**Lectura honesta de la auditoría adversarial** (las 4 auditorías: «aprobado con observaciones», **sin fugas de información**; cada una verificó los números con un script independiente):

- **Ridge.** La mejora de validación está inflada por el sesgo de selección: se eligió la mejor de 6,725 configuraciones sobre los mismos bloques. Los α por horizonte saltan de 0 a 1000, señal de sobreajuste. La prueba lo confirma.
- **SARIMAX.** La ganancia en validación es marginal (0.15 MW) y desigual: mejora hoy y empeora la siguiente hora. Los (u, v) del multipaso cambian mucho entre bloques: u entre 0.72 y 0.88, v entre 0.13 y 0.24. La ganancia de hoy en prueba (p = 0.012) deja de ser significativa con la corrección de Holm por comparaciones múltiples.
- **LightGBM.** La ventaja se concentra en el bloque 0; en octubre, el bloque más reciente, el candidato es peor. Es **equivalente** a la base, no mejor.

### Experimentos extendidos (requieren cambiar la inferencia del servicio)

| Experimento | Validación | Prueba | Conclusión |
|---|---|---|---|
| **Ridge + 4 variables**: desvío de la misma hora del último día cerrado, mediana de 4 semanas relativa al programa, indicador de fin de semana o feriado del objetivo, media del desvío de 3 h | siguiente 31.66 · hoy 42.38 · mañana 43.05 | siguiente 28.78 · **hoy 41.63** · mañana 46.00 | **Única mejora que se sostiene en validación y en prueba.** Hoy: −2.10 MW frente a la base (p = 0.045). El sesgo de hoy baja de −15.2 a −8.2 MW |
| SARIMAX con MA estacional (1,0,0)×(1,0,1,24) y 2 armónicos diarios | preliminar 48.18 → 45.37 | preliminar 45.90 → 46.35 | No se confirma (p ≥ 0.31) |
| LightGBM + desvíos recientes + mes/estación | puntaje 44.50 | mucho peor (sesgo de −30 MW) | Rechazado: el mes extrapola mal porque noviembre no aparece en el entrenamiento |

## 6. Comparación entre modelos (prueba, pesos en producción)

| Escenario | AMM / mediana | Persistencia amortiguada | Ridge | SARIMAX | LightGBM | Diferencias significativas (Diebold-Mariano) |
|---|---:|---:|---:|---:|---:|---|
| Siguiente hora | 48.89 | 29.25 | **29.19** | 29.34 | 37.56 | Ridge ≈ SARIMAX; ambos mejores que LightGBM (−8.4 MW, p < 0.001) y que el AMM (−19.7 MW, p < 0.001) |
| Resto de hoy | 50.14 | 43.99 | 43.73 | 45.67 | **43.03** | Los tres mejores que el AMM (p < 0.001); sin diferencia significativa entre ellos (p ≥ 0.06) |
| Mañana con programa | 46.91 | 46.22 | 46.34 | 47.82 | **41.79** | **Solo LightGBM supera al AMM** (−5.1 MW, p < 0.001) y a Ridge (−4.6 MW, p = 0.033). Ridge ≈ AMM (p = 0.64) |
| Mañana preliminar | 50.25 | — | — | **45.90** | 46.48 | SARIMAX mejor que la mediana (−4.4 MW, p < 0.001); SARIMAX ≈ LightGBM |

Diebold-Mariano sobre los mismos pares, con los pesos en producción (`entrenamiento/comparar_y_registrar.py`, variante `base`). **Corrección del 04/12/2026:** la primera versión del script comparaba por defecto los candidatos (`mejor`) aunque esta tabla muestra los pesos en producción. Al corregirlo cambian algunas cifras (por ejemplo, LightGBM frente a Ridge en mañana pasa de −5.0 a −4.6 MW), pero ninguna conclusión.

**Ridge v2 (retador en sombra, sección 7 y `docs/F2b_ridge_v2.md`):** siguiente 28.78 · hoy **41.63** · mañana 46.00. En «resto de hoy» supera a Ridge (−2.1 MW, p = 0.045), a SARIMAX (−4.0 MW, p < 0.001) y al AMM; frente a LightGBM no hay diferencia significativa (p = 0.18). En mañana con programa no supera al AMM (p = 0.46) y LightGBM sigue siendo mejor (−4.2 MW, p = 0.012).

**Persistencia amortiguada (línea base, 07/12/2026, `entrenamiento/persistencia.py` → `entrenamiento/resultados/persistencia.json`):** programa + φ(lead) · desvío del último cierre, con un coeficiente por horizonte y sin clima, hora ni calendario (φ = 0.74 a una hora, 0.31 a seis, 0.17 a doce). Es la referencia ingenua que faltaba, y se mide con los mismos pares:

- **Ridge no la supera.** La diferencia es de 0.07 MW en la siguiente hora, 0.26 en el resto de hoy y −0.12 en mañana (p ≥ 0.66 en los tres, con la corrección de muestra pequeña). En validación pasa lo mismo: 32.43 / 45.21 / 45.81 frente a 32.09 / 45.25 / 45.03 de Ridge. Las otras siete variables de Ridge (clima, hora del día y programa relativo) casi no aportan.
- **La mejora frente al AMM viene del dato real a tiempo.** El error del programa se arrastra de una hora a la siguiente (autocorrelación 0.74), y con solo arrastrarlo el error baja de 48.89 a 29.25 MW (p < 0.001). En mañana con programa la persistencia no supera al AMM (−0.7 MW, p = 0.19).
- **Quién sí aporta sobre ella.** LightGBM en mañana con programa (−4.4 MW, p = 0.022) y el ElasticNet de F2c en los tres escenarios por MAE (25.31 / 37.42 / 41.56, [F2c](F2c_elasticnet.md)). En la siguiente hora LightGBM queda 8.3 MW peor (p < 0.001).
- No reescribe la evidencia de F2: `comparacion_prueba.json` y `diebold_mariano.json` quedan como estaban. El script reproduce los controles (AMM 48.89, Ridge 29.19, SARIMAX 45.90 en preliminar, LightGBM 41.79) antes de comparar. El JSON no guarda el escenario preliminar: el SARIMAX 45.90 lo verifican el script y `test_persistencia`, que en la suite repite los controles y compara todo `persistencia.json` con el recálculo. `python entrenamiento/persistencia.py` (también con `--mlflow` o `--no-guardar`) tarda unos 5 s y funciona en Windows; antes fallaba al borrar su carpeta temporal (`PermissionError`, WinError 32) porque dejaba abiertos los `.npz` de los controles. Las cifras no cambiaron.

En noviembre todos los modelos subestiman la demanda: el sesgo de Ridge va de −15 a −18 MW, mientras que en validación era cercano a 0. Es un cambio de régimen que conviene vigilar.

## 7. Decisiones

1. **Producción sin cambios: se conservan los pesos entregados de los tres modelos** (alias `operativo` en MLflow). Ningún candidato compatible fue significativamente mejor en prueba y las auditorías marcaron fragilidad en los tres. Cambiar pesos sin evidencia sería sobreajustar al pasado.
2. **Candidatos como retadores.** Quedan en `entrenamiento/candidatos/` y en MLflow para seguirlos con datos nuevos, desde el 03/12/2026, que ningún modelo ha visto.
3. **Para decidir con el equipo: curva vigente de «mañana con programa».** La evidencia favorece a LightGBM:
   - validación agrupada 43.89 frente a 45.03 de Ridge, mejor en 2 de 3 bloques;
   - prueba 41.79 frente a 46.34 (−4.6 MW, p = 0.033) y frente al AMM 46.91 (p < 0.001).

   Los requisitos aprobados fijan Ridge, por lo que el cambio no se aplicó sin esa aprobación. LightGBM ya se calcula en cada emisión, así que el cambio no necesita reentrenar.
4. **Ridge v2 (extendido)** es la mejora con mejor respaldo. **Implementado como retador en modo sombra** (`ridge_v2.py`, `docs/F2b_ridge_v2.md`): se calcula en cada emisión y se archiva aparte, sin tocar `engine.py`, `horizon.py` ni lo que ven el tablero y las alertas. `GET /api/sombra` compara su error con el de la curva oficial en las horas que se van cerrando. Se promueve solo si esa evaluación prospectiva lo confirma. Desde el 06/12/2026 hay además un ElasticNet con 23 variables y términos de 2.º grado (`elastic_net.py`, `docs/F2c_elasticnet.md`; prueba 25.31 / 37.42 / 41.56). Es **comparador a la vista**, como SARIMAX y LightGBM, y entra en el reentrenamiento mensual; la curva oficial sigue siendo la Ridge hasta que cumpla el criterio de promoción con jornadas en vivo.
5. **Corregir `operacion.parse_plan`** (204 libros históricos fallan) al inicio de F3.

## 8. Respuestas para la defensa

- **¿Por qué tres modelos y no uno?** Se eligieron con la prueba limpia de noviembre, escenario por escenario: Ridge para hoy (en la siguiente hora empata con SARIMAX y con la persistencia amortiguada), SARIMAX antes del programa y LightGBM para mañana con programa. El ElasticNet de F2c tiene el menor MAE en los tres escenarios con programa, pero en esa misma prueba, ya usada; por eso se mide en vivo antes de reemplazar nada. Mañana preliminar sigue necesitando SARIMAX.
- **¿Cómo evitan la fuga de información?** Protocolo único con entrenamiento creciente, variables solo hasta el último cierre, selección solo con validación y auditoría adversarial independiente que verificó con datos truncados (NaN en horas ≥ origen) que los números no cambian.
- **¿Por qué no usar el modelo «mejorado»?** Porque no mejoró fuera de la muestra. Elegir el mejor de miles de configuraciones produce un optimismo que la prueba desmiente; se documentó y se decidió no desplegarlo.
- **¿Los datos son confiables?** Las 8,808 horas coinciden con los libros oficiales del AMM, con huella SHA-256 por archivo.
