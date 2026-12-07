# Plan de trabajo · Pulso de Carga (Hackathon Product Development)

**Producto:** pronóstico horario y seguimiento de la demanda eléctrica del SNI de Guatemala, con tablero (Pronóstico y Operación), reporte horario por WhatsApp y asistente gerencial.
**Fuente de verdad del alcance:** `docs/referencia/Requisitos_Pulso_para_Claude.md` (prioridad sobre documentos previos) y `docs/referencia/Prompt_maestro_Pulso_Claude.md` (orden de ejecución).
**Entregable del curso (GES):** solo la presentación, con enlace y QR al repositorio público de GitHub. Exposición de 5 min, demo en vivo de 10 min y defensa técnica de cada integrante.
**Rúbrica (40 pts):** presentación 15 (innovación, problema y valor, decisiones técnicas y modelos, claridad) + demo y defensa 25 (funcionamiento real, Docker, uso pertinente de herramientas, respuestas).

Requisitos mínimos del curso: repositorio público con README · API FastAPI documentada · Dockerfile propio · `docker compose up` con un solo comando · secretos en variables de entorno y `.env.example`.

---

## Fases, entregables y criterio de “terminado”

| # | Fase (paso del prompt maestro) | Entregables | Terminado cuando… |
|---|---|---|---|
| **F0** | Preparación | Repo `pulso-de-carga/` con git, entorno Python 3.12 (`uv`), este plan | El repo arranca los tests del prototipo |
| **F1** | Inspección y línea base (paso 1) | `docs/F1_inspeccion.md`: huellas SHA-256, rango horario, dependencias, tests, prueba del prototipo, qué se reutiliza / conecta / falta | 72/72 huellas OK; 8,808 h continuas; tests verdes; API responde en vivo |
| **F2** | **Entrenamiento y evaluación de los 3 modelos** (paso 2, parte ML) | Protocolo único de evaluación, reproducción de Ridge/SARIMAX/LightGBM, mejoras seleccionadas solo con validación, corridas reales en MLflow, prueba Diebold-Mariano, `docs/F2_modelos.md` | Métricas de referencia reproducidas (o diferencias explicadas); mejoras sin fuga de información; pesos compatibles con la inferencia del servicio |
| **F2b** | Ridge v2 como retador en sombra (mejora detectada en F2) | `ridge_v2.py`, `entrenamiento/entrenar_ridge_v2.py`, `models/ridge_v2.json`, `models/feriados.json`, `GET /api/sombra`, `test_ridge_v2.py`, `docs/F2b_ridge_v2.md`, MLflow `Pulso-Ridge-v2@sombra` | La inferencia del servicio reproduce la prueba sin diferencias; lo oficial (tablero, Excel, alertas) no cambia; un fallo de la sombra no detiene la emisión |
| **F2c** | ElasticNet de 2.º grado: comparador a la vista y cuarta familia del reentrenamiento (06/12/2026) | `elastic_net.py`, `entrenamiento/entrenar_elasticnet.py`, `models/elasticnet.json`; curva en `models` de cada emisión (API y jornada en vivo); cuarta curva en «Comparación de modelos» y columna en el Excel; `GET /api/sombra?modelo=ElasticNet` con jornadas en vivo y `criterio_promocion`; papeles en `GET /api/modelos` y línea «Modelo en uso»; **Pulso-ElasticNet** en MLflow y en la release; reentrenamiento mensual con especificación fija; `test_elasticnet.py`, `docs/F2c_elasticnet.md` | La inferencia del servicio (sin scikit-learn) reproduce la prueba sin diferencias; el reentrenamiento reproduce los pesos; la curva oficial (Ridge), las alertas y los reportes no cambian; un fallo del ElasticNet no detiene la emisión |
| **F2d** | Persistencia amortiguada como línea base de la comparación (07/12/2026) | `entrenamiento/persistencia.py`, `entrenamiento/resultados/persistencia.json`, corrida «Persistencia amortiguada (línea base)» en MLflow, columna en las tablas de `docs/F2_modelos.md` §6 y `docs/DECISIONES_TECNICAS.md` §5.1, `test_persistencia.py` | Mismos pares que los demás modelos; controles de producción reproducidos; no reescribe la evidencia de F2 ni toca producción |
| **F3** ✅ | Recuperación autónoma del AMM (paso 3) | Descubridor de enlaces (planificación y resultados), descarga por fecha, validación de libro/hojas/fecha, cola persistente con espera creciente, versiones V/R, conciliación del posdespacho | Arranque con almacenamiento vacío descarga un programa y un posdespacho publicados con evidencia de URL y huella |
|  | *Estado F3 (04/12/2026)* | `amm_fuentes.py`, `amm_recuperacion.py`, `parse_plan` corregido (369/369), `/api/amm/*`, `docs/F3_recuperacion_amm.md` | Aceptación 1 en vivo (02/12) con evidencia; 60 pruebas sin red OK |
| **F4** ✅ | Airflow HH:05 GT, reporte horario y alertas (paso 3) | DAG con reintentos, persistencia y deduplicación; reporte fijo de 8 cuadros; alerta observada (> 5 %); aviso anticipado; WhatsApp **simulado** | Un cierre válido produce su reporte con el navegador cerrado y un segundo intento no duplica |
|  | *Estado F4 (04/12/2026)* | `cierre_horario.py`, `airflow/dags/` (DAG + cliente), servicio `airflow` en compose, webhook de Meta, `docs/F4_airflow_reporte.md` | Jornada simulada de 24 cierres y cierre en vivo con segundo intento sin duplicados; pila Docker completa con run «success»; 123 pruebas sin red OK |
| **F5** ✅ | Asistente gerencial (paso 4) | Servidor MCP de solo lectura, agente LangChain, OpenRouter principal/alterno por variables de entorno, respuesta de plantilla si ambos fallan, evaluación de los 2 LLM en MLflow | Cada respuesta cita intervalo y procedencia; UMD sin marcar ⇒ «pendiente»; cambio a alterno probado |
|  | *Estado F5 (04/12/2026)* | `consulta_api.py`, `pulso_mcp.py` (8 herramientas de solo lectura), `asistente.py` (LangChain + OpenRouter principal/alterno + plantilla), servicio `mcp` en compose, `entrenamiento/evaluar_llm.py`, `docs/F5_asistente_mcp.md` | Criterio verificado por HTTP; mismas cifras que tablero y reporte en hora real; evaluación simulada y **real** en MLflow (línea base gpt 0.6 / haiku 0.8 → final 1.0 / 1.0; control 0.9 / 1.0); pila Docker con clave real; 216 pruebas sin red OK |
| **F6** ✅ | Verificación del tablero (paso 5) | Checklist de Pronóstico y Operación; cotejo tablero = Excel = API = reporte para la misma emisión | Mismo DEM SNI y mismo intervalo en las 4 salidas |
|  | *Estado F6 (04/12/2026)* | Programa congelado al cierre en todas las salidas (`cierres` en `/api/operacion` y `/api/pronostico`), Operación sigue la última hora cerrada con tira de estados, tarjeta de cierre y panel AMM; pestaña Asistente; Excel con referencia del programa; jornadas archivadas; guarda de escritura y `PULSO_OPERADOR_TOKEN`; `cotejo_salidas.py`; `docs/F6_tablero.md` | Cotejo en vivo: 14 horas, 0 diferencias entre Pronóstico, Operación, Excel, cierre, reporte y asistente; verificación en navegador; revisión adversarial con 5 hallazgos corregidos; 268 pruebas sin red OK |
| **F7** | Pruebas (paso 6) | Unitarias, integración, E2E de reproducción, aceptación de recuperación (vacío, pendiente→aparece, libro inválido, revisión, reinicio, posdespacho tardío), Compose desde clon limpio | Evidencia separada: simulada vs. en vivo; métricas reales conservadas |
|  | *Estado F7 (05/12/2026)* | `pruebas.py` (ejecutor único), matriz de aceptación con 51 requisitos, `test_medianoche`, `test_aceptacion_recuperacion`, `test_respaldo_llm`, `test_corredor`, `test_evidencia_scripts`; `pila_desechable.py` (clon limpio con un comando); `entrenamiento/reproducir.py`; evaluaciones LLM importadas al MLflow de Compose; índice de evidencia (`entrenamiento/auditoria/INDICE_EVIDENCIA.md`); `docs/F7_pruebas.md` | 303 pruebas sin red OK, también sobre el commit de F7 (`4eada6e`, 303/303; 287 OK y 16 omitidas con `--sin-node`); reproducción del entrenamiento exacta (29 MAE, 33 Diebold-Mariano), repetida sobre el commit limpio; clon limpio del commit de F7 sano en 39.7 s, con reinicio real, UMD persistente e importación de MLflow; respaldo LLM real 3/3 (US$ 0.016); medianoche tardía diagnosticada (fuente); revisión adversarial con 15 hallazgos corregidos; posdespacho del 04/12 en vivo con código 0 (MAE 6.326 MW, reportes y mensajes del 04/12 sin cambio) |
|  | *F7d · Reentrenamiento (05/12/2026)* | `reentrenamiento.py` (núcleo sin red), servicio `entrenador` (`entrenador.py`, `Dockerfile.entrenador`, compose), `registro_mlflow.py` (`candidato`/`promover`/`revertir`), monitor `GET /api/modelos/deriva`, DAG `pulso_reentrenamiento` (pausado), feriados de `models/feriados.json` en la inferencia, `entrenamiento/auditoria/evidencia_reentrenamiento.py`, `docs/F7d_reentrenamiento.md` | Política: mensual el día 11 (corte día 1) + deriva en días firmes, misma especificación, compuerta en las 2 semanas previas al corte con Diebold-Mariano, promoción manual. Corte 01/12: ningún candidato apto (evidencia H07); núcleo reproduce producción (trees.model byte a byte). Prueba de punta a punta con MLflow local (registrar, promover, revertir). Revisión adversarial: 13 defectos corregidos. 489 pruebas OK (155 nuevas) |
| **F8** | Entrega (paso 7) | README, `.env.example`, `docs/DECISIONES_TECNICAS.md`, guion 5 + 10 min, presentación GES con QR verificado, licencia, GitHub público | El QR abre el repo desde una sesión sin autenticar |
|  | *Estado F8 (05/12/2026)* | `docs/DECISIONES_TECNICAS.md` §4–§6 (almacén del AMM, elección de modelos por calidad, latencia, costo y privacidad, decisiones clave), `latencia_modelos.py` (H08), README de entrega, `docs/GUION_PRESENTACION.md`, presentación de 9 láminas (artefacto de Claude, privado hasta compartirlo), auditoría previa a la publicación (sin secretos, rutas personales ni `.env` en el árbol ni en el historial) | Clon limpio con los 6 servicios sano a los 37.9 s (V19, V20). Publicado el 05/12/2026 en https://github.com/geotectronics-source/pulso-de-carga (público, MIT), tras una auditoría de secretos, datos personales y licencias del árbol y del historial; acceso y clon sin autenticar verificados. QR en `docs/qr_repositorio.png` y en la presentación (dos codificadores independientes dieron la misma matriz). **Pendiente:** nombres del equipo en la portada y escanear el QR con un teléfono |

### Detalle de F2 (esta primera parte)

1. **Protocolo único y reproducible.** Un solo módulo define orígenes de emisión, horizontes 1–48, escenarios (siguiente hora, resto de hoy, mañana con programa, mañana preliminar), bloques de validación con entrenamiento creciente (jun–jul, ago–sep, oct 2026) y la prueba final (modelos fijados al 31/10/2026; emisiones 01/11–01/12; objetivos hasta 02/12). Los tres modelos se miden sobre los **mismos pares emisión–objetivo**.
2. **Reproducción.** Re-ejecutar `compare_boost.py` y `build_historical.py` en copia aislada, comparar huellas de artefactos y métricas con las referencias (Ridge 29.19, SARIMAX 45.90, LightGBM 41.79, AMM 48.89 MW). Escribir el script de evaluación de SARIMAX, que no venía en el paquete.
3. **Mejoras por modelo**, elegidas solo con validación y luego confirmadas una vez en prueba:
   - Ridge: búsqueda de α y del conjunto de variables (hoy fijo en α = 2).
   - SARIMAX: contraste con `statsmodels` y búsqueda de armónicos y órdenes.
   - LightGBM: búsqueda de hiperparámetros más amplia, pérdida L1/Huber (la métrica es MAE) y uso de todos los pares de entrenamiento.
4. **Auditoría de fuga de información**: ninguna demanda, clima ni programa posterior al corte; la selección no mira la prueba.
5. **Significancia**: Diebold-Mariano entre modelos por escenario.
6. **MLflow**: cada corrida registra parámetros, métricas por escenario y bloque, huella del CSV, versión del código y artefactos. Los pesos nuevos se publican solo si mejoran en validación **y** mantienen el contrato de inferencia del servicio.

### Riesgos y mitigación

| Riesgo | Mitigación |
|---|---|
| El portal del AMM cambia el formato o la URL | Validación de hojas y fecha; estado «archivo inválido»; capturas para modo histórico |
| Sin Docker Desktop activo en la máquina de desarrollo | Pruebas locales con `uv`; prueba de Compose antes de la entrega |
| Créditos u OpenRouter no disponibles | Respuesta de plantilla; evaluación marcada como «simulada» |
| Sobreajuste al período de prueba (noviembre ya se miró antes) | Selección solo con validación; reportar prueba una sola vez y declararlo |
| WhatsApp real | Siempre simulado en desarrollo; credenciales solo en `.env` |

### Reparto sugerido para la defensa (3 integrantes)

- **Integrante A (datos y modelos):** F1–F2, MLflow, métricas y elección de modelos.
- **Integrante B (operación y automatización):** F3–F4, Airflow, recuperación del AMM, reporte y alertas.
- **Integrante C (producto e IA generativa):** F5–F6, MCP, LangChain, OpenRouter, tablero y demo.
- Todos: arquitectura, Docker Compose y decisiones técnicas (F7–F8).
