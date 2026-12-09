# Guion de la presentación (5 min) y de la demo en vivo (10 min)

Formato de la hackathon: 5 minutos de presentación (concepto, herramientas y decisiones clave), 10 minutos de demo en vivo y defensa técnica de cada integrante. La rúbrica suma 40 puntos: 15 la presentación y 25 la demo y la defensa. Las cifras de este guion salen de la evidencia del repositorio; entre corchetes va el identificador del [índice de evidencia](../entrenamiento/auditoria/INDICE_EVIDENCIA.md).

Reparto sugerido (ver [PLAN_DE_TRABAJO.md](PLAN_DE_TRABAJO.md)):
- **A (datos y modelos):** F1, F2, F7d, MLflow y la elección de modelos.
- **B (operación y automatización):** F3, F4, Airflow, recuperación del AMM, reporte y alertas.
- **C (producto e IA generativa):** F5, F6, MCP, LangChain, OpenRouter y el tablero.

## 0. Antes de entrar (30–60 min antes)

1. Levantar la pila con anticipación, porque la primera construcción tarda varios minutos: `docker compose up -d --build` y luego `docker compose ps`. Cinco servicios deben quedar `healthy` (`mlflow`, `pulso`, `mcp`, `entrenador` y `airflow`) y `modelos` debe aparecer terminado con código 0 en `docker compose ps -a`.
2. Abrir en pestañas:
   - http://localhost:8000 (tablero);
   - http://localhost:8000/docs (Swagger);
   - http://localhost:5000 (MLflow);
   - http://localhost:8080 (Airflow, usuario `admin`, clave `pulso-dev`).
3. Si la demo puede caer cerca de un **HH:05**, conviene: así se ve en vivo cómo Airflow cierra la hora y emite el reporte (1–3 min si el AMM ya publicó la hora).
4. Tener a mano el respaldo (sección 3).
5. Escanear con un teléfono el QR de la presentación (también en [`docs/qr_repositorio.png`](qr_repositorio.png)): debe abrir https://github.com/geotectronics-source/pulso-de-carga sin iniciar sesión.

**Quién:** A = Mario (datos y modelos), B = Mynor (operación y automatización), C = Robinson (producto e IA generativa). Detalle en [PLAN_DE_TRABAJO.md](PLAN_DE_TRABAJO.md#reparto-para-la-defensa).

## 1. Presentación: 5 minutos

| Tiempo | Lámina | Quién | Qué decir (idea central) |
|---|---|---|---|
| 0:00–0:20 | **Título y QR** | C | «Pulso de Carga pronostica y vigila, hora por hora, la demanda del SNI de Guatemala.» Equipo y QR al repositorio. |
| 0:20–1:10 | **Problema y valor** | C | El programa del AMM falla entre 47 y 50 MW por hora en promedio. Hoy se compara a mano real contra programa, se avisa a mano si el desvío pasa del 5 % y se anota a mano la UMD. Pulso lo hace solo a las HH:05, y el tablero, el Excel, el WhatsApp y el asistente dan **la misma cifra**. |
| 1:10–1:50 | **Qué pasa cada hora** | B | A las HH:05, Airflow corre **recuperar → observar → pronosticar → reportar → entregar**: baja del AMM el programa y el posdespacho (cada versión con su huella SHA-256), congela el cierre, pronostica el resto de hoy y mañana, y envía el reporte y las alertas. Todo esto sin que nadie abra el navegador. |
| 1:50–2:40 | **Arquitectura y herramientas** | B | Hay 6 servicios en Docker Compose y se levantan con **un solo comando** (desde un clon limpio, sanos a los 38 s [V19]). FastAPI sirve la API y el tablero; Airflow orquesta; MLflow guarda experimentos y versiones; MCP expone 8 herramientas de solo lectura; LangChain mueve el asistente. DVC no se usó: Git y las huellas SHA-256 bastan para un histórico de 1.2 MB. |
| 2:40–3:50 | **Modelos y evidencia** | A | Todos se miden sobre los mismos pares [H04]. Siguiente hora: Ridge 29.2 MW frente a 48.9 del AMM. La referencia ingenua, la persistencia amortiguada, da 29.3: la mejora viene de tener el dato real a tiempo [H10]. Mañana preliminar: SARIMAX 45.9 frente a 50.3. Mañana con programa: LightGBM 41.8 frente a 46.9. El ElasticNet de 2.º grado es el que mejora con claridad a la persistencia (resto de hoy 37.4 frente a 44.0), pero esa prueba ya estaba usada: se muestra como comparador y solo pasa a oficial con 14 jornadas en vivo y p < 0.05 [H09]. Se probaron 6,725 variantes de Ridge y ninguna mejoró fuera de la muestra. Ridge, SARIMAX y LightGBM responden en menos de 1 ms [H08]. |
| 3:50–4:30 | **IA generativa con control** | C | El asistente usa gpt-4.1-mini como principal y Claude Haiku 4.5 como alterno, ambos por OpenRouter. Los dos sacaron 1.0 en la evaluación final, pero gpt cuesta 12 veces menos [V15]. **El código calcula y el LLM solo redacta**: si un modelo inventa una cifra, el verificador la marca. Si los dos fallan, responde una plantilla con las mismas cifras. |
| 4:30–5:00 | **Calidad y cierre** | A | 564 pruebas automatizadas en 32 módulos; la evidencia simulada va aparte de la evidencia en vivo. El reentrenamiento es mensual y pasa por una compuerta estadística; un humano decide la promoción. «Ahora, en vivo.» |

**Láminas: menos texto, una cifra por idea.** La tabla de MAE (lámina 5) y el diagrama de arquitectura (lámina 4) son las dos que más preguntas generan; conviene que se lean de lejos.

## 2. Demo en vivo: 10 minutos

| Tiempo | Dónde | Quién | Qué mostrar | Qué decir |
|---|---|---|---|---|
| 0:00–0:45 | Terminal | B | `docker compose ps -a`: cinco servicios `healthy` y `modelos` terminado con código 0 | «Es lo que levanta `docker compose up -d --build` desde un clon limpio.» |
| 0:45–2:45 | Tablero → **Pronóstico** («Hoy · AMM») | A | Curvas real, programada y proyección de hoy. Las tarjetas «Hora N · inicio–fin». La línea del corte. Mañana preliminar (SARIMAX) o con programa (Ridge, y LightGBM como comparador). Descargar el Excel | «Cada valor se dibuja al final de su hora, como el AMM. La hora cerrada usa el programa congelado en el cierre, el mismo del WhatsApp; las seis salidas coincidieron en el cotejo del 04/12 [V04].» |
| 2:45–5:00 | Tablero → **Operación** | B | Tira de 24 horas con sus estados. Tarjeta «Cierre de la hora»: DEM SNI, programa al cierre, desvío y mensajes simulados. Mix y cubrimiento. Lista LDM y **Marcar** la UMD. Panel «Recuperación del AMM» con versiones, huellas y la cola | «Pulso guarda cada versión del programa y del posdespacho; una versión nueva no reescribe lo ya reportado.» |
| 5:00–6:15 | **Airflow** (8080) | B | DAG `pulso_cierre_horario`: runs a las HH:05, las 5 tareas y los reintentos. DAG `pulso_reentrenamiento`, pausado | «Funciona con el navegador cerrado. Si el AMM todavía no publicó la hora, `observar` reintenta cada minuto.» |
| 6:15–8:00 | Tablero → **Asistente** | C | Pregunta: «¿Cuál fue el desvío de la última hora cerrada y qué unidad marcó el operador?». Luego: «¿Cuál es el precio spot?» | En la tarjeta: fuente e intervalo, modelo usado, latencia y costo. Con el spot debe decir **que no tiene fuente**, no inventarlo. |
| 8:00–9:15 | **MLflow** (5000) | A | Experimento de los tres predictores y la línea base del AMM. Registro de modelos con los alias `operativo`, `candidato` y `anterior`. Experimento «Pulso-Asistente», comparando los dos LLM | «Aquí está la evidencia de la elección: calidad, latencia y costo, con las corridas reales conservadas, también las que salieron mal.» |
| 9:15–10:00 | **Swagger** (`/docs`) y cierre | C | 31 rutas y 33 operaciones documentadas, `GET /api/consulta/ahora` en vivo, y de nuevo el QR | «Todo es código abierto, con licencia MIT, y se reproduce con un comando.» |

**Si la demo coincide con un HH:05:** a las HH:05 se pasa a Airflow y se ve el run en curso. Cuando termina, se vuelve a Operación: la hora nueva aparece «reportada» y el mensaje simulado queda en la tarjeta.

## 3. Respaldo si algo falla

| Falla | Qué hacer |
|---|---|
| El AMM o Internet no responden | Operación deja visible la última lectura y su fecha. Para la historia completa, abrir `Demo_Pulso.html`: trae capturas del 29/11 y del 3 y 4/12, y el botón «Demostración». |
| OpenRouter sin saldo, sin clave o caído | El asistente responde en **modo plantilla** con las mismas cifras. Hay que decirlo: es el comportamiento diseñado [V18, V20]. |
| Docker no arranca en el equipo de la demo | Usar el equipo de respaldo con la pila ya levantada, o el tablero sin Docker: `python -m uvicorn service:app --port 8000`. |
| La hora no cierra a tiempo (el AMM publica tarde) | Mostrar el run anterior en Airflow y la evidencia del cierre en vivo [V02]. |

## 4. Defensa: preguntas probables

**Datos y modelos (A)**

- **¿Por qué tres modelos?** Se eligieron con la prueba limpia de noviembre, escenario por escenario y con Diebold-Mariano: Ridge para hoy, LightGBM a la vista en mañana con programa y SARIMAX en mañana preliminar. El ElasticNet llegó después y gana por MAE en los tres escenarios con programa, pero en esa misma prueba, ya usada; por eso se mide en vivo antes de reemplazar nada. Y mañana preliminar, sin programa, sigue necesitando SARIMAX. → [DECISIONES §5.1](DECISIONES_TECNICAS.md)
- **¿Y contra una referencia ingenua?** Está medida: la persistencia amortiguada (programa + una fracción del desvío de la última hora) da 29.25 MW en la siguiente hora, y Ridge 29.19. La mejora frente al AMM viene de tener el dato real a tiempo. Sobre esa referencia aportan LightGBM en mañana y el ElasticNet. → [F2 §6](F2_modelos.md)
- **¿Cómo saben que no hay fuga de información?** El entrenamiento es creciente y las variables usan solo datos hasta el último cierre. La selección se hizo solo con validación. Cuatro auditorías independientes repitieron el cálculo con las horas futuras borradas (NaN) y los números no cambiaron. → [F2 §5](F2_modelos.md)
- **¿Por qué no usar el modelo «mejorado»?** Porque en la prueba no mejoró: elegir la mejor de 6,725 configuraciones infla el resultado de validación. Ridge v2, el único que sí mejoró, corre en sombra.
- **¿Por qué la curva oficial de «mañana con programa» es Ridge si LightGBM es mejor?** Porque los requisitos aprobados fijan Ridge. LightGBM se calcula en cada emisión y cambiar la curva oficial es una decisión del equipo que no necesita reentrenar. → F2 §7.3
- **¿Cada cuánto se reentrena?** Una vez al mes, el día 11, con datos firmes: el posdespacho ya no cambia después de D+10. También se reentrena si el monitor detecta deriva. Una compuerta Diebold-Mariano evalúa las dos semanas anteriores al corte y una persona decide la promoción, que se puede revertir. → [F7d](F7d_reentrenamiento.md)

**Operación y automatización (B)**

- **¿Qué pasa si el AMM publica tarde o cambia el formato?** `observar` reintenta cada minuto y deja una incidencia. La cola persistente busca con espera creciente. Un libro inválido queda marcado y no se usa. Hay evidencia en vivo de cada caso. → [F7](F7_pruebas.md)
- **¿Se duplican mensajes si Airflow reintenta?** No: el cierre y los mensajes se deduplican por hora, y el cierre es inmutable gracias a disparadores de SQLite.
- **¿Por qué SQLite y no PostgreSQL?** Hay un solo escritor y 24 cierres al día. SQLite mantiene el arranque en un solo comando, y el respaldo es copiar un archivo.
- **¿Por qué no DVC?** Git y las huellas SHA-256 cubren la trazabilidad de un histórico de 1.2 MB. DVC sería la mejora para versionar el almacén de libros del AMM, que crece cada día. → DECISIONES §2.2

**Producto e IA generativa (C)**

- **¿Cómo evitan que el LLM invente cifras?** El código calcula todo, por ejemplo `poe_menos_costo_umd`. `verificar()` marca cifras sin respaldo, y dos requisitos los garantiza el código: «última hora cerrada» y «spot no disponible».
- **¿Por qué MCP y no llamar a la API directamente?** MCP da herramientas de solo lectura, descritas y reutilizables: el mismo servidor sirve a LangChain o a cualquier cliente MCP, y el agente no puede escribir nada.
- **¿Qué datos salen a terceros?** A OpenRouter solo viajan la pregunta y datos públicos del AMM. Teléfonos, destinatarios y tokens no salen. Sin clave, no sale nada.
- **¿Cuánto cuesta el asistente?** Cuesta unos 0.0006 US$ por consulta con gpt-4.1-mini y unos 0.007 US$ con Haiku [V15].

**Para todos**

- **¿Cómo se levanta?** `docker compose up -d --build`. Desde un clon limpio, sin `.env`, los 6 servicios quedan sanos a los ≈40 s de terminar la construcción [V19].
- **¿Usaron IA para programar?** Sí, como permite la hackathon. Cada decisión está documentada con su evidencia, y el equipo la defiende con los documentos de cada fase.
