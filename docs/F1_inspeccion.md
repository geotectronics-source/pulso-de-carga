# F1 · Inspección y línea base

Fecha de ejecución: 03/12/2026, hora de Guatemala. Corresponde al paso 1 del prompt maestro: inspeccionar datos, contratos, HTML, modelos y pruebas; verificar huellas, rango horario y dependencias antes de entrenar, y hacer una prueba de referencia del prototipo.

## 1. Huellas (SHA-256)

`sha256sum -c SHA256SUMS.txt` sobre el paquete `Pulso_para_Claude/`: **72 de 72 archivos OK**. Ese paquete de entrada del curso no se distribuye en este repositorio: `docs/referencia/SHA256SUMS.txt` sirve para verificarlo fuera de él, y aquí solo están versionados los archivos que el proyecto usa (por ejemplo `historico.csv` y `datos/`). Ningún archivo fue alterado después del manifiesto.

Huella del conjunto de entrenamiento `historico.csv`: `1e4f38fa7f34eded0e02ed410486b15b406b138caace142a30188181a8c929d9`. Es la misma que registra `models/benchmark_mlflow.json` → `datos.sha256_csv`, así que los pesos entregados corresponden a este CSV.

## 2. Rango horario y calidad

| Verificación | Resultado |
|---|---|
| Filas | 8,808 = 367 días × 24 h |
| Rango | 2025-12-01 00:00 → 2026-12-02 23:00 (America/Guatemala) |
| Horas duplicadas o faltantes | 0 (todas las diferencias consecutivas son de 1 h) |
| Nulos | 0 |
| CSV base (8 col.) vs. `historico.csv` (22 col.) | Mismas fechas, horas y valores en las 6 columnas base |
| Demanda real | 891 – 2,387 MW (media 1,737) |
| Programa | 837 – 2,426 MW (media 1,742) |
| MAE del programa AMM, todo el año | 46.18 MW; 13.6 % de las horas superan ±5 % |
| Feriados marcados | 12 jornadas (24–25/12, 31/12, 01/01, Semana Santa 02–04/04, 01/05, 29/06, 15/09, 20/10, 01/11) |

La procedencia de cada valor se coteja contra los ~780 libros crudos del AMM en `entrenamiento/verificar_datos_amm.py` (ver F2).

## 3. Dependencias y entorno

| Elemento | Estado | Acción |
|---|---|---|
| Python | No estaba en el PATH; el de Anaconda es 3.13 | Entorno `.venv` con Python 3.12.13 creado con `uv` (igual a la imagen `python:3.12-slim`) |
| `requirements.txt` (servicio) | Instala sin conflicto | — |
| `requirements-comparacion.txt` | Instala sin conflicto | Se agregan `statsmodels` y `pandas` solo para la validación de SARIMAX |
| MLflow 3.8.1 fuera de Docker | Falla con SQLAlchemy 2.1 (`FallbackAsyncAdaptedQueuePool`) | Fijar `SQLAlchemy==2.0.45`, igual que `Dockerfile.mlflow` |
| Docker Desktop | Instalado (29.9.1), servicio detenido | Encenderlo antes de la prueba de Compose (F7) |

## 4. Prueba de referencia del prototipo

- `python -m unittest test_pulso test_registro`: **4/4 OK** (incluye registro en MLflow, alias `operativo` y reversión de versión).
- `uvicorn service:app` y consultas en vivo:
  - `GET /api/modelos` → archivos locales, sin selección de MLflow (correcto fuera de Compose).
  - `GET /api/pronostico/2026-12-03` → programa del AMM y lecturas reales del día (p. ej. 00:00–01:00: real 1,499.32 MW, programa 1,505.47 MW, clima nacional estimado).
  - `GET /api/operacion/2026-12-03` → `WEB03122026V1.xlsx`, listas LDM con sus unidades.
- La ruta principal en vivo del prototipo **ya funciona con el AMM y Open-Meteo**.

## 5. Reproducción del entrenamiento entregado

Se ejecutaron `compare_boost.py` y `build_historical.py` en una copia aislada y se compararon los artefactos con los entregados:

| Artefacto | Resultado |
|---|---|
| `models/trees.model` (LightGBM) | **Idéntico byte a byte** |
| `evaluation.json` (métricas Ridge) | **Idéntico byte a byte** |
| `history_actual.json`, `models/program_history.json` | Idénticos |
| `weights.json`, `next_weights.json`, `models/config.json`, `models/comparison.json` | Diferencia relativa máxima de 2.3 × 10⁻¹⁴. Es aritmética de punto flotante (BLAS en Windows frente a Linux), no un cambio de modelo |

Métricas de prueba reproducidas: AMM siguiente hora 48.89, Ridge 29.19 / 43.73 / 46.34 MW. Coinciden con los requisitos.

## 6. Qué se reutiliza, qué se conecta y qué falta

| Reutilizar tal cual | Conectar | Falta implementar |
|---|---|---|
| FastAPI (`service.py`), SQLite, tablero `dist/`, `Demo_Pulso.html` | Airflow → mismas funciones de cierre que hoy dispara el navegador | DAG HH:05 GT con reintentos y deduplicación |
| Lectores AMM (`operacion.py`: programa, LDM, POE, SCADA) | Lectores → cola persistente por fecha | Descubridor de enlaces del posdespacho y conciliación |
| Clima Open-Meteo de 55 puntos (`pronostico_vivo.py`) | Reporte → plantilla de 8 cuadros | Reporte horario fijo y simulación de WhatsApp con evidencia |
| Ridge, SARIMAX y LightGBM, registro MLflow | MCP de solo lectura → API existente | Servidor MCP, agente LangChain, OpenRouter principal/alterno |
| Pruebas `test_pulso`, `test_registro` | — | Script de evaluación de SARIMAX (no venía en el paquete) |

## 7. Hallazgos que se corrigen

1. **`.gitignore` excluía `*.csv`.** El repositorio público quedaría sin `historico.csv` y el entrenamiento no sería reproducible desde un clon. Ahora los CSV se versionan.
2. **Falta el generador de `evaluacion_sarimax.csv`.** Las métricas de SARIMAX en MLflow no se podían regenerar. Se escribe `entrenamiento/sarimax.py`.
3. **Los tres modelos se evaluaban con scripts distintos.** Se crea `entrenamiento/protocolo.py`, que fija pares, escenarios y bloques comunes. Reproduce exactamente los conteos (744 / 9,300 / 17,856) y el MAE del AMM (48.89 MW).
4. **MLflow solo importaba métricas precalculadas.** Ahora las corridas de entrenamiento y búsqueda se registran directamente (F2).
