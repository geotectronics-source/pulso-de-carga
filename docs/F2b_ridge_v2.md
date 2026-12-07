# F2b · Ridge v2 como retador en modo sombra

Fecha: 04/12/2026, hora de Guatemala. Continúa F2. En F2, el experimento extendido de Ridge fue la única mejora que se sostuvo tanto en validación como en prueba. Aquí se lleva al servicio **sin cambiar lo que ve el operador**. El objetivo es medirla con datos que ningún modelo ha visto antes de decidir si se promueve.

## 1. Qué es Ridge v2

Es la misma idea de la Ridge operativa: corregir el programa del AMM con una regresión por horizonte. El objetivo es `real/programa − 1`, y el pronóstico se calcula como `max(0, programa · (1 + x·coef))`, redondeado a 0.1 MW. La diferencia está en dos cosas:

1. **Configuración elegida en validación.** Usa la que F2 eligió para cada escenario: ponderación por MW², pérdida de Huber, vida media de 240 días en «mañana» y α por grupo o por horizonte.
2. **Hasta siete variables adicionales**, todas disponibles al momento del corte. La selección hacia adelante en validación eligió cuáles usa cada escenario:

| Variable | Qué mide | Hoy | Mañana |
|---|---|:-:|:-:|
| `desvio_misma_hora` | Desvío real/programa de la misma hora en el último día cerrado | ✓ | ✓ |
| `mediana4s_rel` | Mediana de la misma hora hace 1–4 semanas, relativa al programa | ✓ | ✓ |
| `libre_objetivo` | 1 si la hora objetivo es fin de semana o feriado | ✓ | ✓ |
| `desvio_media3` | Media del desvío de las últimas 3 horas cerradas | — | ✓ |
| `desvio_last-1`, `desvio_last-23`, `libre_last` | Probadas en la selección y no elegidas | — | — |

Lectura de los coeficientes, en su mediana por horizonte:
- Si ayer a la misma hora la demanda real superó el programa, hoy también se corrige hacia arriba.
- Si la mediana de 4 semanas está por encima del programa, la curva sube.
- En fin de semana o feriado la corrección es negativa (≈ −0.7 % en hoy y ≈ −1 % en mañana).

## 2. Paso a paso de lo realizado

**Paso 1. Reconstruir el experimento sin volver a elegir.** `entrenamiento/entrenar_ridge_v2.py` lee la configuración elegida en `resultados/ridge.json` y la reentrena. Volver a elegir con los mismos datos inflaría el resultado. Reproduce los errores de prueba guardados en F2 en sus 27,156 pares, con una diferencia máxima de 1.5 × 10⁻⁵ MW.

**Paso 2. Dos juegos de pesos con el mismo formato.**

| Archivo | Entrenado con objetivos | Uso |
|---|---|---|
| `entrenamiento/candidatos/ridge_v2/ridge_v2_prueba.json` | hasta el 31/10/2026 | El modelo evaluado en la prueba; sirve para auditar la inferencia |
| `models/ridge_v2.json` | hasta el 02/12/2026 (todo el histórico) | El que corre en sombra; incluye el cambio de régimen de noviembre |

**Paso 3. Calendario de feriados explícito (`models/feriados.json`).**
- La variable de feriado se entrenó con la columna `es_feriado` del CSV, pero el servicio necesita saber qué fechas futuras son feriado. Además, el calendario del LightGBM entregado (`holiday_hours`) termina en noviembre de 2026.
- El archivo nuevo copia literalmente el histórico. Agrega 2026-12 y 2027 con el mismo criterio: el 24 y el 31 de diciembre desde las 12 h, y Semana Santa de jueves a sábado.
- Una prueba comprueba que reproduce las 8,808 horas del CSV.
- Pendiente cada año: verificar el traslado del Día del Ejército, que en 2026 el histórico marca el lunes 29 de junio.

**Paso 4. Inferencia del servicio (`ridge_v2.py`).**
- Calcula, en cada emisión horaria, una curva de 48 − corte horas: el resto de hoy más mañana. Mañana solo se corrige si ya llegó su programa; si no, queda en `None`.
- Solo lee horas cerradas. Si se le pide una lectura posterior al corte, falla.
- Se verificó contra el script en **todas las emisiones de la prueba** (01/11 al 01/12, 24 cortes por día): 27,156 de 27,156 valores idénticos, con diferencia máxima de 0.0 MW.

**Paso 5. Modo sombra en el servicio (`service.emit`).**
- La curva se archiva en `next_issues[*].sombra["Ridge v2"]`, **fuera** de `models`. El tablero (`dist/next.js`) y el Excel (`dist/export.js`) recorren `models`, así que no la muestran. Tampoco intervienen en alertas ni en avisos.
- El cálculo va protegido: si falla, se guarda `sombra.error` y la emisión oficial continúa. Una prueba lo verifica simulando pesos ilegibles.
- `engine.py` y `horizon.py` no cambian, y la Ridge en producción produce exactamente lo mismo.

**Paso 6. Evaluación prospectiva (`GET /api/sombra` y `GET /api/sombra?day=AAAA-MM-DD`).**
- En las horas que ya se cerraron, compara el MAE de la sombra con el de la curva oficial de la misma emisión. Para hoy, la oficial es `forecasts[corte]`; para mañana, `corrected`.
- Usa la última emisión de cada corte y reporta tres escenarios: siguiente hora, resto de hoy y mañana con programa.
- Para mañana necesita la jornada siguiente ya cargada.

**Paso 7. Registro en MLflow.**
- `entrenamiento/comparar_y_registrar.py --mlflow URI` registra la corrida «Ridge v2», con el tag `rol = retador en sombra`.
- Crea el modelo registrado `Pulso-Ridge-v2` con alias **`sombra`**. Los artefactos son `ridge_v2.json` y `feriados.json`, con huella SHA-256.
- El alias `operativo` de producción no cambia.

## 3. Resultados de prueba (MAE en MW; misma prueba fija que F2)

| Escenario | AMM | Ridge (producción) | **Ridge v2** | SARIMAX | LightGBM |
|---|---:|---:|---:|---:|---:|
| Siguiente hora | 48.89 | 29.19 | **28.78** | 29.34 | 37.56 |
| Resto de hoy | 50.14 | 43.73 | **41.63** | 45.67 | 43.03 |
| Mañana con programa | 46.91 | 46.34 | 46.00 | 47.82 | **41.79** |

Diebold-Mariano de Ridge v2, sobre pérdida absoluta por jornada de emisión:
- **Resto de hoy:** mejor que Ridge en producción (−2.1 MW, p = 0.045), que SARIMAX (−4.0 MW, p < 0.001) y que el AMM (−8.5 MW, p < 0.001). Frente a LightGBM no hay diferencia significativa (p = 0.18). El sesgo baja de −15.2 a −8.2 MW.
- **Siguiente hora:** ≈ Ridge (p = 0.14); mejor que SARIMAX (p = 0.039).
- **Mañana con programa:** no mejora a Ridge (p = 0.76) ni al AMM (p = 0.46). LightGBM sigue siendo mejor (−4.2 MW, p = 0.012).

Validación agrupada (bloques 0–2): siguiente 31.66, hoy 42.38, mañana 43.05. En hoy mejora a la Ridge en producción en los tres bloques: 41.31 frente a 43.77, 43.37 frente a 45.87 y 42.54 frente a 46.96.

## 4. Por qué sombra y no reemplazo directo

- **La evidencia es buena pero no concluyente.** Un p = 0.045 en una sola prueba de un mes es marginal. Además, las variables se eligieron por selección hacia adelante, que tiende a ser optimista aunque se haga solo en validación.
- **El riesgo es asimétrico.** Si la sombra falla, nadie lo ve. Si falla la curva oficial, el operador recibe una mala señal.
- **Para promover se exige evidencia nueva.** Propuesta de criterio, para que el equipo lo apruebe:
  1. Al menos 14 jornadas completas evaluadas por `/api/sombra` (18 cortes o más con su hora siguiente ya cerrada).
  2. MAE de «resto de hoy» menor que el oficial, con una prueba Diebold-Mariano unilateral con p < 0.05 sobre esas jornadas.
  3. Ningún escenario peor por más de 1 MW.

  Promover significa cambiar el modelo que usan `engine.predict` y `horizon.issue_next`, registrarlo con alias `operativo` y conservar el anterior para revertir.

## 5. Limitaciones conocidas

- Las variables de días anteriores (misma hora y mediana de 4 semanas) necesitan las jornadas previas. Hasta el 02/12/2026 vienen del archivo histórico; después, de las jornadas que el servicio guarde. Si falta alguna, el valor sale como `None` y no se inventa. La cola de recuperación del AMM (F3) cierra ese hueco.
- El calendario de feriados futuro se mantiene a mano una vez al año.
- Ridge v2 no resuelve «mañana con programa». Para ese escenario la mejor evidencia sigue siendo LightGBM (decisión pendiente del equipo, F2 §7.3).

## 6. Reproducir

```powershell
.venv\Scripts\python.exe entrenamiento\entrenar_ridge_v2.py
```

```powershell
.venv\Scripts\python.exe -m unittest test_ridge_v2 test_pulso test_registro
```

```powershell
.venv\Scripts\python.exe entrenamiento\comparar_y_registrar.py --mlflow sqlite:///mlflow.db
```

El primer comando tarda unos 5 segundos y requiere `entrenamiento/resultados/ridge.json` y `ridge_errores_prueba.npz`, que genera `entrenamiento/ridge.py`.

## 7. Respuestas para la defensa

- **¿Por qué no reemplazaron Ridge por Ridge v2 si es mejor?** Porque el margen en prueba es marginal (p = 0.045) y la promoción debe apoyarse en datos nuevos. El modo sombra los genera sin riesgo para el operador.
- **¿Cómo saben que el servicio calcula lo mismo que se evaluó?** La inferencia se ejecutó en las 744 emisiones de la prueba y dio los mismos 27,156 valores que el script de entrenamiento. Una prueba unitaria fija un caso.
- **¿Puede la sombra romper la operación?** No. Va en una clave aparte, protegida con captura de errores, y una prueba simula su fallo.
- **¿Hay fuga de información?** Las variables nuevas solo usan horas anteriores al corte. La mediana de 4 semanas usa horas de hace 7, 14, 21 y 28 días, siempre cerradas. El programa usado es el ya recibido. Una prueba exige que la inferencia falle si falta el último cierre.
