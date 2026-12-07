# Decisiones técnicas de Pulso de Carga

Este documento justifica las herramientas que usa el proyecto. Las decisiones de detalle de cada fase están en `docs/F1_inspeccion.md` … `docs/F7d_reentrenamiento.md`; aquí se resume qué herramienta se usó, para qué y por qué.

## 1. Herramientas del stack: ¿se usaron y para qué?

| Herramienta | ¿Se usa? | Para qué la usa Pulso |
|---|---|---|
| **Git** | Sí | Control de versiones del código, los datos de entrenamiento, los pesos de los modelos y la evidencia de pruebas |
| **DVC** | **No** | Los requisitos la dejan como mejora opcional; la trazabilidad de datos se resolvió con Git + huellas SHA-256 (§2.2) |
| **Apache Airflow** | Sí | Orquesta el cierre horario (HH:05) y la política de reentrenamiento (03:30) |
| **MLflow** | Sí | Registro de experimentos y de modelos: los 3 predictores, la línea base del AMM, la evaluación de los 2 LLM y los reentrenamientos; alias `operativo` / `candidato` / `anterior` |
| **Docker** (y Docker Compose) | Sí | Empaqueta y levanta los 6 servicios con un solo comando desde un clon limpio |
| **FastAPI** | Sí | API REST del servicio `pulso` (31 rutas, 33 operaciones) y servidor del tablero web |
| **LangChain** | Sí | Agente del asistente gerencial: llama a las herramientas MCP y cambia de LLM principal a alterno si falla |
| **MCP** (Model Context Protocol) | Sí | Servidor de 8 herramientas de **solo lectura** que expone los datos de Pulso al asistente |

## 2. Detalle por herramienta

### 2.1 Git — sí

**Para qué se usa.**
- Versiona todo lo necesario para reproducir el proyecto desde un clon limpio:
  - el código;
  - el histórico de entrenamiento (`historico.csv`, 8,808 horas, unos 1.2 MB);
  - los pesos de los modelos (`weights.json`, `next_weights.json`, `models/config.json`, `models/trees.model`);
  - el calendario de feriados (`models/feriados.json`);
  - los resultados de F2 (`entrenamiento/resultados/*.json`);
  - la evidencia de pruebas (`entrenamiento/auditoria/*.json`, con su índice en `INDICE_EVIDENCIA.md`).
- Cada fase del plan (F1–F7d) quedó en uno o más commits, y la evidencia registra el commit con que se generó (campos `commit` y `sin_commit`).

**Decisiones.**
- `.gitattributes` tiene `* -text`: Git no convierte los finales de línea, así que los bytes de los pesos y los datos se conservan exactos. Esto importa porque se verifican por SHA-256.
- `.gitignore` deja fuera los secretos (`.env`), los datos de ejecución (`data/`, con los libros descargados del AMM) y los registros locales de MLflow (`mlflow.db`, `mlruns/`). Las credenciales y los destinatarios reales solo viven en `.env`; el repositorio trae `.env.example` sin secretos.
- El repositorio se publicará en GitHub, con licencia (`LICENSE`), en la fase de entrega (F8).

### 2.2 DVC — no se usó

**Por qué no.**
- Los requisitos dicen: «DVC queda como mejora opcional».
- Los datos versionados son pequeños (≈1.2 MB de CSV más los pesos) y caben en Git sin problema.
- La trazabilidad que daría DVC se cubrió de otra forma:
  - **Huellas SHA-256:** el histórico, cada libro del AMM descargado (`amm_archivo.sha256`), cada artefacto registrado en MLflow (`huella` en la ficha de cada versión) y los datos de cada reentrenamiento (`sha256_datos`) llevan su huella.
  - **Reproducción comprobada:** `entrenamiento/reproducir.py` vuelve a entrenar los tres modelos desde el clon y obtiene diferencia 0.0000 en los 29 MAE de referencia (evidencia H01).
  - **Versiones de datos de origen:** cada versión del programa y del posdespacho del AMM se guarda una vez con su URL, hora de consulta y huella, y nunca se sobrescribe.

**Dónde aportaría DVC (mejora futura).**
- Hay datos que crecen fuera de Git: `ampliado.csv`, los días firmes que agrega cada reentrenamiento (volumen `reentrenamiento`), y los libros crudos del AMM (volumen `mediciones`).
- Versionarlos con DVC y un remoto (S3, Azure Blob, Google Drive…) permitiría reconstruir exactamente los datos de cualquier reentrenamiento futuro en otra máquina.

### 2.3 Apache Airflow — sí

**Para qué se usa.** Airflow 3.3.2 (servicio `airflow`, interfaz en `127.0.0.1:8080`) corre dos DAG.

**`pulso_cierre_horario`.**
- Corre cada hora en el minuto 05, hora de Guatemala, con cinco tareas:
  1. `recuperar`: busca en el AMM el programa y el posdespacho que falten.
  2. `observar`: lee el DEM SNI real y el clima; reintenta cada minuto hasta que el AMM publica.
  3. `pronosticar`: emite el pronóstico del corte.
  4. `reportar`: congela el cierre y arma el reporte horario de 8 cuadros con su alerta (±5 %).
  5. `entregar`: manda el WhatsApp, simulado en la demo.
- Así el cierre ocurre **con el navegador cerrado**, como exige la aceptación.
- Cada etapa es idempotente: un segundo intento responde `ya_hecho` y no duplica cierres, reportes ni mensajes.

**`pulso_reentrenamiento`.**
- Corre a diario a las 03:30 y decide si toca un reentrenamiento: el mensual el día 11, o uno por deriva.
- Llama al servicio `entrenador`. Nace pausado.

**Decisiones.**
- Toda la lógica vive en clientes HTTP sin dependencia de Airflow (`airflow/dags/pulso_cliente.py`, `reentrenamiento_cliente.py`). Por eso se prueba sin el orquestador instalado (`test_dag_airflow`, `test_dag_reentrenamiento`).
- Airflow solo agenda, reintenta y registra.
- Se usa en modo `standalone` con SQLite y LocalExecutor: suficiente para un DAG horario de un solo nodo. En producción se usaría PostgreSQL y un ejecutor distribuido.

### 2.4 MLflow — sí

**Para qué se usa.** MLflow 3.8.1 (servicio `mlflow`, `127.0.0.1:5000`, backend SQLite y artefactos en el volumen `registro`):

| Experimento | Contenido |
|---|---|
| Pulso - Demanda SNI | Una corrida por modelo (Ridge, SARIMAX, LightGBM) con MAE por escenario y Diebold-Mariano, más la línea base «AMM / mediana» como corrida propia |
| Pulso-Asistente | Evaluación de los 2 LLM (principal `openai/gpt-4.1-mini` y alterno `anthropic/claude-haiku-4.5`), con corridas simuladas y reales separadas por etiqueta |
| Pulso - Reentrenamiento | Cada reentrenamiento: métricas candidato frente a operativo y decisión por familia |

**Registro de modelos.**
- `Pulso-Ridge`, `Pulso-SARIMAX` y `Pulso-LightGBM`, con alias:
  - `operativo`: la versión que sirve Pulso;
  - `candidato`: la que el último reentrenamiento declaró apta;
  - `anterior`: la operativa previa, para revertir.
- El servicio `modelos` materializa las versiones `operativo` en una «release» local con huellas verificadas.
- Cada jornada fija su release al abrirse. Así la inferencia horaria **no depende de que MLflow esté en línea**, y un cambio de versión solo afecta a jornadas nuevas.

**Decisiones.**
- El paso de `candidato` a `operativo` lo decide una persona (`registro_mlflow.py promover`) y se puede revertir (`revertir`).
- Los artefactos usan el formato nativo de Pulso (coeficientes y archivo de árboles con su ficha y huella), no `pyfunc`, porque el motor de inferencia es propio.

### 2.5 Docker y Docker Compose — sí

**Para qué se usan.** `compose.yaml` levanta 6 servicios con `docker compose up -d --build`:

| Servicio | Imagen | Función |
|---|---|---|
| `mlflow` | `Dockerfile.mlflow` | Servidor de seguimiento y registro de modelos |
| `modelos` | `Dockerfile.mlflow` | Trabajo de un solo uso: registra los modelos y materializa la release `operativo` |
| `pulso` | `Dockerfile` | API FastAPI + tablero + recuperación del AMM + cierre (puerto 8000) |
| `mcp` | `Dockerfile` (misma imagen) | Servidor MCP de solo lectura (puerto 8001) |
| `entrenador` | `Dockerfile.entrenador` | Reentrenamiento en su propio contenedor (puerto 8002), para no competir por CPU con `pulso` |
| `airflow` | `apache/airflow:3.3.2-python3.12` | Orquestación (puerto 8080) |

**Decisiones.**
- Hay 5 volúmenes persistentes (`mediciones`, `registro`, `modelos`, `airflow`, `reentrenamiento`): las mediciones, el registro de MLflow y los modelos activos sobreviven a reinicios y reconstrucciones.
- Cada servicio tiene chequeo de salud, y el orden de arranque respeta las dependencias: `pulso` espera a que `modelos` termine bien.
- Los puertos se publican solo en `127.0.0.1`.
- Se comprobó el arranque desde un clon limpio con un solo comando (evidencia V09: todo sano en 39.7 s).

### 2.6 FastAPI — sí

**Para qué se usa.** `service.py` (FastAPI 0.115, servido con Uvicorn) es el servicio central `pulso`:

- **API REST de 31 rutas (33 operaciones)**, organizada por routers:
  - jornadas y pronóstico (`/api/days`, `/api/pronostico`);
  - operación y UMD (`/api/operacion`);
  - recuperación del AMM (`/api/amm/*`);
  - cierre horario (`/api/cierre/*`, que es lo que llama Airflow);
  - reportes y mensajes;
  - consultas del asistente (`/api/consulta/*`, `/api/asistente`);
  - modelos, deriva y evaluación en sombra (`/api/modelos`, `/api/modelos/deriva`, `/api/sombra`);
  - lecturas de detalle del tablero (`/api/modelos/desempeno`, `/api/modelos/banda`, `/api/desvios/mapa`);
  - el webhook de WhatsApp.
- **Documentación automática** de la API en `http://localhost:8000/docs` (OpenAPI), que es un requisito de entrega.
- **Sirve el tablero web** (`dist/`, pestañas Pronóstico, Operación y Asistente) en la misma dirección, con `Cache-Control: no-cache`.
- Validación de tipos de entrada (fechas, horas) con 422 automático, y guarda de escritura con `PULSO_OPERADOR_TOKEN` para las rutas que modifican datos.

**Decisión.** El servicio `entrenador` no usa FastAPI sino el servidor HTTP de la biblioteca estándar. Tiene solo 3 rutas internas (`/salud`, `/estado`, `/reentrenar`), y así su imagen se mantiene mínima.

### 2.7 LangChain — sí

**Para qué se usa.** `asistente.py` arma el **asistente gerencial** (pestaña Asistente y `POST /api/asistente`):

- `langchain.agents.create_agent` crea un agente que responde preguntas en lenguaje natural («¿cuál fue el desvío de la hora 14?»). Para obtener los datos, el agente llama a las herramientas MCP de Pulso, cargadas con `langchain-mcp-adapters`.
- `langchain-openai` (`ChatOpenAI`) conecta con OpenRouter. El agente intenta primero el LLM **principal** y, ante 429, tiempo agotado, 5xx o error de autenticación, cambia al **alterno**.
- Si ambos fallan, una **plantilla** responde con los datos del servicio sin LLM. Cada respuesta registra el modelo efectivo, el motivo del cambio, la latencia y el costo.

**Decisión.** Se usa LangChain como capa de agente y no un cliente directo del proveedor por tres motivos: la integración nativa con MCP, poder cambiar de modelo por variables de entorno (`LLM_PRINCIPAL`, `LLM_ALTERNO`) y poder probar el agente con modelos simulados (`test_asistente`, `test_asistente_integracion`).

### 2.8 MCP (Model Context Protocol) — sí

**Para qué se usa.** `pulso_mcp.py` es un servidor MCP (SDK oficial `mcp`, `FastMCP`). Corre como servicio `mcp` con transporte *streamable-http* en `127.0.0.1:8001/mcp`, o por `stdio`. Expone 8 herramientas de **solo lectura**:

- `fecha_hora_actual`
- `demanda`
- `proyeccion`
- `desvio`
- `ultima_maquina_despachada`
- `costo_y_poe`
- `resumen_jornada`
- `reporte_hora`

**Decisiones.**
- Las herramientas solo hacen GET a la API de Pulso. Por eso el asistente da las **mismas cifras** que el tablero y el reporte, y no puede modificar nada.
- Cada respuesta cita el intervalo («Hora 18 · 17:00–18:00 GT») y la fuente del dato. Un dato ausente queda «pendiente» en lugar de inventarse.
- Como MCP es un estándar abierto, las mismas herramientas sirven al agente LangChain de Pulso y a cualquier otro cliente MCP (por ejemplo, un asistente de escritorio), sin código adicional.
- El servidor HTTP activa la protección contra *DNS rebinding*.

## 3. Cómo se conectan

```
                 ┌──────────── Airflow (8080) ────────────┐
                 │ pulso_cierre_horario (HH:05)            │ pulso_reentrenamiento (03:30)
                 ▼                                          ▼
Usuario ──► FastAPI «pulso» (8000) ◄── GET ── MCP (8001) ◄── LangChain (asistente) ──► OpenRouter (LLM principal / alterno)
             │  tablero + API + AMM + cierre                          ▲
             │                                                        │ POST /api/asistente
             ├── release local de modelos ◄── «modelos» ◄── MLflow (5000) ◄── entrenador (8002)
             └── SQLite (volumen mediciones)
Todo empaquetado con Docker Compose; código, datos de entrenamiento, pesos y evidencia versionados con Git.
```

## 4. Dónde se guardan los datos del AMM (programa y posdespacho)

Pulso guarda **cada versión publicada** del programa de despacho diario y del posdespacho, y nunca sobrescribe una anterior. Lo hace `amm_recuperacion.py` (F3), y todo vive en el volumen Docker `mediciones`, montado en `/app/data`, así que sobrevive a reinicios y reconstrucciones.

| Qué | Dónde | Contenido |
|---|---|---|
| Archivo original, byte a byte | `data/amm/<tipo>/<fecha>/<huella>_<nombre>` (p. ej. `data/amm/programa/2026-12-05/d3b5f424e0c1_WEB05122026V1.xlsx`, `data/amm/posdespacho/2026-12-04/6f104bd05161_PD20261204.zip`) | El libro `.xlsx` del programa (original, V y R) o el `.zip` del posdespacho, tal como lo sirvió el AMM |
| Catálogo de versiones | Tabla `amm_archivo` de `data/pulso.db` (SQLite) | Una fila por versión: tipo, fecha, nombre, clase (`original`, `V`, `R`) y número; URL de origen; huella **SHA-256**; tamaño, `Last-Modified` y `ETag`; hora de consulta y de **primera recepción**; lectura ya procesada (24 h de DEM/Local del programa o Demanda SNI del posdespacho). Clave única (tipo, fecha, sha256): una misma versión se guarda una sola vez |
| Cola de búsqueda | Tabla `amm_cola` | Estado por (tipo, fecha): pendiente, vigilando o completo, con intentos y próximo intento; persiste entre reinicios |
| Bitácora de intentos | Tabla `amm_intento` | Cada consulta al AMM con su URL, resultado y código HTTP |
| Conciliación | Tabla `amm_conciliacion` | Cada versión del posdespacho frente al DEM SNI observado, hora por hora (diferencia = posdespacho − observado) |
| Programa con que se evaluó cada hora | Tabla `cierre` | Al cerrar la hora se congelan el archivo, la versión y los valores del programa (y el DEM SNI real). Un disparador de SQLite impide modificarlo o borrarlo |

**Reglas.**

- **Programa vigente** de un día = el original o la V más alta. Los redespachos R se guardan aparte y no cambian el vigente.
- **Posdespacho:** el AMM lo publica hacia el mediodía de D+1 y puede republicarlo hasta D+10. Una republicación con otra huella es una versión nueva, y se usa la más reciente. La cola deja de vigilar un día en su consulta de D+11.
- **Una versión nueva no reescribe el pasado:** los cierres, reportes y mensajes ya enviados conservan el programa con que se evaluaron; la versión anterior y sus emisiones siguen consultables.

**Consulta (solo lectura).**

- `GET /api/amm/archivos/{fecha}`: todas las versiones del día, cuál es la vigente y el estado de la cola.
- `GET /api/amm/archivo/{id}`: el archivo crudo.
- `GET /api/amm/conciliacion/{fecha}`: el posdespacho frente al DEM SNI.
- El panel «Recuperación del AMM» de la pestaña Operación muestra lo mismo.

**Límites y relación con Git y DVC.**

- El almacén empieza cuando arranca la recuperación en vivo; en esta instalación, el 03/12/2026.
- Los días anteriores están consolidados en `historico.csv` (programa vigente y posdespacho hora por hora), que sí está en Git. Sus libros originales del AMM no están en el almacén.
- `data/` queda fuera de Git a propósito: son datos de operación que crecen cada día, y los libros pesan varios MB cada uno.
- Su integridad la dan las huellas SHA-256 del catálogo. Versionarlos con DVC y un remoto es la mejora futura señalada en §2.2.
- Para reproducir desde un clon limpio no hacen falta: con el almacén vacío, Pulso vuelve a descargar del AMM los últimos 35 días publicados (aceptación R1, evidencia V01).

## 5. Elección de modelos con evidencia

Los requisitos piden justificar cada modelo por **calidad, latencia, costo y privacidad**, con la evidencia en MLflow. Aquí está el resumen; el detalle y la discusión estadística están en [F2_modelos.md](F2_modelos.md), [F2b_ridge_v2.md](F2b_ridge_v2.md), [F5_asistente_mcp.md](F5_asistente_mcp.md) y [F7d_reentrenamiento.md](F7d_reentrenamiento.md).

### 5.1 Predictores de demanda: Ridge, SARIMAX y LightGBM

**Calidad.** Se usó un protocolo único (`entrenamiento/protocolo.py`):
- entrenamiento creciente con validación en tres bloques (jun–jul, ago–sep y oct 2026);
- una sola prueba final con los modelos fijados al 31/10/2026 (emisiones del 01/11 al 01/12);
- los tres modelos se miden sobre los **mismos pares emisión–objetivo** y se comparan con Diebold-Mariano.

MAE en MW en prueba, con los pesos en producción:

| Escenario | AMM / mediana | Persistencia amortiguada | Ridge | SARIMAX | LightGBM | Curva oficial y por qué |
|---|---:|---:|---:|---:|---:|---|
| Siguiente hora | 48.89 | 29.25 | **29.19** | 29.34 | 37.56 | **Ridge**: −19.7 MW frente al AMM y −8.4 MW frente a LightGBM (p < 0.001); ≈ SARIMAX |
| Resto de hoy | 50.14 | 43.99 | 43.73 | 45.67 | 43.03 | **Ridge**: los tres superan al AMM (p < 0.001) y entre ellos no hay diferencia significativa; se queda el que fijan los requisitos |
| Mañana con programa | 46.91 | 46.22 | 46.34 | 47.82 | **41.79** | **Ridge** (requisito). LightGBM es mejor (−4.6 MW, p = 0.033) y se calcula en cada emisión; cambiar la curva oficial es una **decisión del equipo** (F2 §7.3) |
| Mañana preliminar | 50.25 | — | — | **45.90** | 46.48 | **SARIMAX**: −4.4 MW frente a la mediana de 4 semanas (p < 0.001) |

- **Por qué tres modelos y no uno:** se eligieron con la prueba limpia de noviembre, escenario por escenario: Ridge para hoy (la fijan los requisitos), LightGBM a la vista en mañana con programa (−4.6 MW frente a Ridge, p = 0.033) y SARIMAX en mañana preliminar, el único escenario sin programa (−4.4 MW frente a la mediana, p < 0.001). El ElasticNet, que llegó después, tiene el menor MAE en los tres escenarios con programa, pero en esa misma prueba, ya usada; por eso se mide en vivo antes de reemplazar nada. Aunque se promueva, mañana preliminar sigue necesitando SARIMAX.
- **Por qué no los candidatos «mejorados»:** se probaron 6,725 configuraciones de Ridge, búsquedas de SARIMAX y 36 de LightGBM, todas elegidas solo con validación. En prueba ninguna mejoró de forma significativa, así que producción conserva los pesos entregados (alias `operativo`).
- **Retador en sombra:** Ridge v2 sí mejoró «resto de hoy» en validación y en prueba (41.63, −2.1 MW, p = 0.045). Corre en sombra y solo se promueve con evidencia nueva (`GET /api/sombra`).
- **ElasticNet de 2.º grado, comparador a la vista (06/12/2026):** 23 variables al corte y sus términos de 2.º grado. En la prueba da 25.31 / 37.42 / 41.56 y mejora a Ridge en «resto de hoy» (−6.3 MW, p < 0.001); frente a LightGBM empata en «mañana». Se muestra junto a SARIMAX y LightGBM, también en la jornada en vivo, y se reentrena cada mes con la especificación fija. **No es la curva oficial:** la prueba ya estaba usada y, con los mismos datos de entrenamiento que la Ridge, la ventaja en «resto de hoy» aún no es concluyente (−4.2 MW, p = 0.07 en 13 jornadas). Se promoverá si `GET /api/sombra?modelo=ElasticNet` marca `criterio_promocion.cumple` (14 jornadas en vivo, p < 0.05, ningún escenario peor por más de 1 MW). Detalle: `docs/F2c_elasticnet.md`.
- **Persistencia amortiguada, la referencia ingenua (07/12/2026):** programa + φ(lead) · desvío del último cierre, un coeficiente por horizonte. Da 29.25 / 43.99 / 46.22 y Ridge no la supera (diferencias de 0.07 a 0.26 MW, p ≥ 0.66). La lectura honesta es que la mejora frente al AMM viene de tener el dato real a tiempo, no de las variables de Ridge; por eso el producto invierte en el cierre horario y en la recuperación del AMM. Sobre ella sí aportan LightGBM en mañana con programa (−4.4 MW, p = 0.022) y el ElasticNet. Va como segunda línea base en MLflow. Detalle: [F2_modelos.md](F2_modelos.md) §6.
- **Sin fuga de información:** cuatro auditorías adversariales lo confirmaron, cada una con un script independiente.

**Latencia.** Se mide con `entrenamiento/auditoria/latencia_modelos.py` → `evidencia_latencia_modelos.json`, en el equipo de desarrollo, con la jornada del 29/11 y el corte de las 14:00. Los tiempos se cuentan con el modelo ya cargado:

| Paso | Mediana | p95 |
|---|---:|---:|
| Ridge, resto de hoy (10 h) | 0.015 ms | 0.016 ms |
| Ridge, mañana con programa (24 h) | 0.039 ms | 0.046 ms |
| SARIMAX + LightGBM (34 h) | 0.55 ms | 0.62 ms |
| Carga única de `trees.model` (importar LightGBM y leer el archivo; una vez por proceso, `lru_cache`) | ≈ 2.9 s | — |

Pronosticar cuesta menos de 1 ms por emisión, así que la latencia no decide entre los tres modelos: lo que domina el cierre horario es esperar al AMM y a Open-Meteo. Para el pronóstico no hacía falta un modelo más pesado (redes neuronales, ensambles grandes), porque no mostraría ventaja de calidad sobre estos datos.

**Costo.** Los tres corren en la CPU del contenedor `pulso`: no usan GPU ni servicios de pago. Reentrenarlos cuesta unos minutos de CPU al mes en el contenedor `entrenador` (F7d).

**Privacidad.** Usan solo datos públicos del AMM (demanda, programa y posdespacho) y clima de Open-Meteo. No hay datos personales, y nada sale de la máquina para pronosticar.

**Evidencia en MLflow.**
- El experimento «Pulso - Entrenamiento de modelos» tiene parámetros, MAE por escenario y bloque, huella del CSV, versión del código y artefactos.
- El registro de modelos tiene los alias `operativo`, `candidato` y `anterior`.
- La línea base «AMM / mediana» se importa en el arranque de Compose.

### 5.2 Asistente: `openai/gpt-4.1-mini` (principal) y `anthropic/claude-haiku-4.5` (alterno)

**Calidad.**
- `entrenamiento/evaluar_llm.py` le hace a cada modelo, por separado, las mismas 11 preguntas del requisito, más 10 de control redactadas por otro agente.
- La calificación es determinista (cifras, palabras obligatorias, intervalo, cita); no se usa un LLM como juez.
- Todo queda en MLflow, experimento «Pulso-Asistente», con el tag `modo=real`.
- Se conservan las tres rondas, también la línea base que salió mal.

| Ronda final (v3) | gpt-4.1-mini | claude-haiku-4.5 |
|---|---:|---:|
| Exactitud, 11 preguntas | 1.000 | 1.000 |
| Exactitud, control (10 nuevas) | 0.900 | 1.000 |
| Latencia media (p95) | 2.6 s (3.8 s) | 2.2 s (2.8 s) |
| Costo real de la corrida de 11 (`usage.cost`) | 0.0063 US$ | 0.0769 US$ |
| Costo por consulta | ≈ 0.0006 US$ | ≈ 0.007 US$ |

**Por qué este reparto:**
- **gpt-4.1-mini es el principal:** iguala en exactitud en el conjunto principal y cuesta unas **12 veces menos** por consulta. Para un asistente que se consulta muchas veces al día, el costo pesa más que 0.4 s de latencia.
- **Haiku es el alterno:** es de otro proveedor, así que una caída de OpenAI no deja al asistente sin modelo. Además es algo más rápido y fue el más robusto en el conjunto de control.
- **Sin clave o con ambos modelos caídos,** el asistente responde con una **plantilla**: mismas cifras, mismas herramientas MCP, sin LLM. La caída de ambos se evalúa aparte (`respaldo_exactitud` = 1.0).

**Calidad que no depende del modelo.**
- El código calcula las cifras y el LLM solo redacta. Por ejemplo, el servicio entrega `poe_menos_costo_umd`.
- `verificar()` marca cualquier cifra que no venga de una herramienta.
- Dos requisitos los garantiza el código, aunque el modelo los omita: «última hora cerrada» y «spot no disponible».

**Privacidad.**
- A OpenRouter solo viajan la pregunta del gerente y los resultados de las 8 herramientas MCP de **solo lectura**: demanda, programa, costos y POE, todos públicos del AMM.
- No viajan teléfonos, destinatarios de WhatsApp ni tokens: ninguna herramienta los expone.
- La clave `OPENROUTER_API_KEY` vive solo en `.env`, que no se versiona.
- Sin clave, no sale nada a la red.

## 6. Otras decisiones clave

| Decisión | Por qué |
|---|---|
| **Convención horaria del AMM:** «Hora N · (N−1):00–N:00 GT», con cada valor dibujado al final de su hora | Es como publica el AMM su gráfica y su despacho. Así el operador ve en Pulso la misma hora que en el portal (F7b) |
| **Un cierre persistido como única fuente:** al cerrar la hora se congelan el DEM SNI y el programa vigente | El tablero, el Excel, el reporte, el WhatsApp y el asistente muestran las mismas cifras. Si después se publica una versión nueva, no reescribe lo ya reportado (disparadores de SQLite) |
| **SQLite y no un servidor de base de datos** | Un solo escritor (`pulso`) y volumen moderado (24 cierres al día). Se respalda copiando un archivo. Un servidor aparte complicaría el arranque de un solo comando sin beneficio para la demo |
| **WhatsApp simulado por defecto** (`WA_ENABLED=false`) | El requisito pide no enviar mensajes reales durante el desarrollo. Los mensajes se archivan con su estado y los destinatarios reales viven solo en `.env` |
| **Promoción humana de modelos:** el reentrenamiento solo registra `candidato` | Un modelo peor en producción le da al operador una mala señal, así que el riesgo es asimétrico. La compuerta Diebold-Mariano filtra, y la persona decide y puede revertir (F7d) |
| **Retador en sombra** (Ridge v2) y **comparador candidato** (ElasticNet de 2.º grado) | Se miden con datos nuevos frente a la curva oficial sin cambiar las alertas ni los reportes |
| **Puertos solo en 127.0.0.1, sin token por defecto** | La demo corre en una sola máquina. Al exponerla, los tokens (`PULSO_*_TOKEN`) protegen las escrituras y el gasto del asistente |
| **Licencia MIT** | Repositorio público para la evaluación; permite reutilizar el código citando la fuente |
