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
| **FastAPI** | Sí | API REST del servicio `pulso` (30 rutas) y servidor del tablero web |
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

- **API REST de 30 rutas**, organizada por routers:
  - jornadas y pronóstico (`/api/days`, `/api/pronostico`);
  - operación y UMD (`/api/operacion`);
  - recuperación del AMM (`/api/amm/*`);
  - cierre horario (`/api/cierre/*`, que es lo que llama Airflow);
  - reportes y mensajes;
  - consultas del asistente (`/api/consulta/*`, `/api/asistente`);
  - modelos y deriva (`/api/modelos`, `/api/modelos/deriva`);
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
