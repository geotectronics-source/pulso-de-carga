# F7d · Política de reentrenamiento de los modelos

Fecha: 05/12/2026, hora de Guatemala (UTC−6). Se pidió antes de F8. Hasta ahora los tres modelos (Ridge, SARIMAX y LightGBM) se entrenaron **una sola vez**, con datos hasta el 31/10/2026, y no había un procedimiento para volver a entrenarlos. Esta fase define cuándo se reentrenan, con qué datos, cómo se decide si el modelo nuevo es mejor y quién lo pone en producción. Deja todo automatizado salvo el último paso, que decide una persona.

## 1. La idea en una frase

Una vez al mes, y también cuando el monitor de deriva detecta un problema sostenido, se reajusta **la misma especificación** con todos los datos firmes. El modelo nuevo («candidato») se compara con el que está en producción («operativo») en las dos semanas más recientes que ninguno de los dos vio. Si no es peor, queda registrado en MLflow con el alias `candidato`, y una persona decide si lo promueve.

## 2. Por qué así

| Decisión | Motivo |
|---|---|
| **Mensual, el día 11** | El AMM republica el posdespacho (PD) de un día D hasta D+10. El día 11 ya son firmes todos los PD del mes anterior: el corte es el día 1 del mes. Con un mes de datos nuevos (~720 h) el cambio de los coeficientes es medible; reentrenar a diario sería ruido. |
| **Más uno por deriva** | La demanda cambia con el clima, los feriados y la economía. El monitor `GET /api/modelos/deriva` mira el error real del pronóstico oficial y, si el sesgo de la semana pasa de ±15 MW o el pronóstico de la hora siguiente es peor que el programa del AMM, pide un reentrenamiento extraordinario (como mucho uno cada 14 días). |
| **Misma especificación, sin búsqueda de hiperparámetros** | En F2 la búsqueda de hiperparámetros sobreajustó el período de validación. Reentrenar es mover los coeficientes con datos nuevos, no rediseñar el modelo. Se conservan las variables, la penalización Ridge (α = 2), la estructura SARIMAX y los parámetros de LightGBM (profundidad 6, 64 hojas, 128 árboles, tasa 0.06, semilla 42). |
| **Solo datos firmes (posdespacho)** | El objetivo de entrenamiento es el real del AMM ya consolidado (posdespacho, «Demanda SNI»). El DEM SNI congelado en vivo es preliminar: se revisa después entre +14 y +24 MW en algunas horas (F7b). Entrenar con él metería ese ruido en los coeficientes. |
| **Promoción manual** | Un modelo de pronóstico de demanda alimenta reportes operativos. El sistema puede recomendar, pero el cambio de modelo en producción lo firma una persona, y se puede revertir con un comando. |

## 3. Datos de cada reentrenamiento

1. **Base:** `historico.csv` (8,808 h, 01/12/2025–02/12/2026), el mismo con que se entrenó producción.
2. **Ampliación:** para cada día firme posterior (D ≤ hoy − 11) el servicio `entrenador` agrega a `ampliado.csv` (volumen `reentrenamiento`):
   - el **posdespacho** de mayor versión que ya recuperó Pulso (`GET /api/amm/archivos/{fecha}`), solo si la cola de recuperación ya cerró la vigilancia de ese día (estado `completo`);
   - el **programa vigente** (original o la V más alta), la misma definición de `historico.csv`;
   - el **clima** de Open-Meteo con la misma agregación de 55 puntos de la inferencia (`models/clima_puntos.json`): el intervalo h toma T(h+1), (N(h)+N(h+1))/2, R(h+1) y (V(h)+V(h+1))/2, consultando D y D+1. Se comprobó que esta agregación reproduce el clima de `historico.csv` con diferencia 0.000;
   - el **feriado**, de `models/feriados.json`.
3. `ampliado.csv` solo crece: un día se agrega una vez, completo (24 h), en orden y nunca se reescribe. Si falta un dato, nada se escribe y el servicio responde `409 pendiente` con la lista de lo que falta. El `es_feriado` de esas filas se recalcula siempre con el `feriados.json` vigente, para que una corrección del calendario se aplique en el siguiente reentrenamiento.
4. Cada corrida guarda la huella SHA-256 de los datos con que entrenó (`sha256_datos`).

## 4. La compuerta: ¿el candidato es mejor?

Con un corte C (primer día **no** usado para entrenar):

- **Candidato de evaluación:** se entrena con objetivos anteriores a C − 14 días.
- **Ventana de evaluación:** emisiones de C − 14 a C − 2 (13 jornadas; se excluye la última para que existan todos los objetivos hasta 48 h, como en F2). Ni el candidato de evaluación ni el operativo vieron esos días.
- Ambos se miden **en los mismos pares** (origen, objetivo) y en los cuatro escenarios de F2: `siguiente` (hora siguiente, con programa), `hoy` (resto del día), `manana_programa` (mañana con programa) y `manana_preliminar` (mañana sin programa).
- **Regla:** una familia es **apta** si en todos sus escenarios principales el MAE del candidato es ≤ el del operativo y en ningún escenario evaluado el candidato es significativamente peor (prueba de Diebold-Mariano sobre la pérdida absoluta agregada por jornada, varianza Newey-West con 2 rezagos, p < 0.05 y diferencia positiva).

| Familia | Escenarios principales | Escenarios evaluados |
|---|---|---|
| Ridge | siguiente, hoy, manana_programa | los mismos 3 |
| SARIMAX | manana_preliminar | los 4 |
| LightGBM | manana_programa | los 4 |
| ElasticNet (desde F2c, 06/12/2026) | siguiente, hoy, manana_programa | los mismos 3 |

- SARIMAX y LightGBM comparten calendario y vigencia (la release lo exige), así que se deciden, registran y promueven **juntos** (el «par»): el par es apto solo si ambos lo son.
- Si es apto, el **candidato definitivo** se entrena con todos los datos anteriores a C y es el que se registra.
- **ElasticNet (comparador, F2c).** Se reajusta con su especificación fija (`reentrenamiento.ELASTICNET`), sin buscar hiperparámetros, y su candidato se compara con el ElasticNet vigente. Se decide y se promueve por separado: `promover --modelos ElasticNet` cambia los pesos del **comparador**, no la curva oficial. Es una familia opcional del registro: una release sin él sigue siendo válida. Si su versión `operativo` no pasa la verificación, la release se arma sin él, con una advertencia; promover o revertir el propio ElasticNet dañado sí falla, sin mover alias.
- **ElasticNet reproducible byte a byte.** Se ajusta con un solo hilo de BLAS (`threadpoolctl.threadpool_limits(1)`), así que el candidato sale idéntico con cualquier límite de CPU y un reintento reutiliza la versión ya registrada por su huella (lo comprueba `test_reentrenamiento`).
- **ElasticNet frente a Ridge con los mismos datos.** El informe trae `elasticnet_vs_oficial`: los dos candidatos de evaluación (objetivos anteriores a C − 14 días) medidos en la misma ventana. No decide nada; es evidencia para una eventual promoción a curva oficial ([F2c](F2c_elasticnet.md) §5).

**¿Por qué 14 días y no 28?** Con reentrenamiento mensual, el operativo se entrenó unos 30 días antes del nuevo corte. Con una ventana de 28 días el candidato de evaluación (entrenado hasta C − 28) sería casi el mismo modelo que el operativo y la comparación no diría nada. Con 14 días el candidato tiene unas dos semanas más de datos recientes y ambos se miden en dos semanas nuevas. La ventana mínima aceptada es de 8 días: con menos jornadas la prueba DM no tiene grados de libertad y daría «significativo» por puro ruido.

## 5. Primer resultado: reentrenamiento mensual simulado con corte 01/12/2026

Evidencia: `entrenamiento/auditoria/evidencia_reentrenamiento_20261201.json`, generada con `python entrenamiento/auditoria/evidencia_reentrenamiento.py --guardar`. Simula el día 11/12/2026 con el operativo igual a los archivos del repositorio y sin registrar nada en MLflow. Tarda 4 s.

Ventana de emisión 17/11–29/11 (objetivos hasta el 30/11); candidato de evaluación entrenado hasta el 16/11.

| Familia | Escenario | n | MAE candidato | MAE operativo | Diferencia | p (DM) |
|---|---|---:|---:|---:|---:|---:|
| Ridge | **siguiente** | 312 | 27.024 | 27.019 | +0.005 | 0.96 |
| Ridge | **hoy** | 3,900 | 38.765 | 39.374 | −0.609 | 0.13 |
| Ridge | **manana_programa** | 7,488 | 39.765 | 40.300 | −0.535 | 0.18 |
| SARIMAX | **manana_preliminar** | 7,488 | 45.721 | 45.885 | −0.164 | 0.53 |
| LightGBM | **manana_programa** | 7,488 | 38.408 | 37.902 | +0.506 | 0.79 |

(En negrita, los escenarios principales; las demás combinaciones están en la evidencia.)

**Decisión:** Ridge **no apto** (empeora 0.005 MW en `siguiente`), SARIMAX apto, LightGBM **no apto** (+0.506 MW en `manana_programa`), par **no apto**. Ningún candidato se registraría: producción sigue con los modelos del 31/10.

Lectura: ninguna diferencia es estadísticamente significativa (todos los p > 0.13). El candidato Ridge mejora 0.5–0.6 MW el resto del día y mañana, pero la regla es estricta en la hora siguiente. Ver §9.

La misma evidencia comprueba que el núcleo **reproduce producción**: con el corte original (01/11/2026) `trees.model` sale idéntico byte a byte y los pesos Ridge y el `config.json` SARIMAX difieren como mucho en 5.5·10⁻¹³ (redondeo de punto flotante). Los feriados de los días entrenados coinciden exactamente; el núcleo agrega además los feriados posteriores al corte (24/12, 25/12, 31/12, 01/01…).

## 6. Arquitectura

```
Airflow · DAG pulso_reentrenamiento (03:30 GT diario, nace pausado)
   evaluar ──► GET pulso /api/modelos/deriva?hasta=hoy−11   (monitor de deriva, días firmes)
           └─► GET entrenador /estado                       (corridas)
              decidir(): mensual (día ≥ 11 y sin corrida mensual terminada del mes)
                         o deriva (alarma y sin corrida en 14 días) o nada (omite)
   reentrenar ──► POST entrenador /reentrenar?motivo=…&corte=…   (X-Pulso-Token)
                     ├─ amplía ampliado.csv con días firmes (GET pulso /api/amm/archivos, Open-Meteo)
                     ├─ materializa el operativo desde MLflow (alias «operativo»)
                     ├─ reentrenamiento.reentrenar(): evaluar + candidato definitivo
                     └─ registro_mlflow.registrar_candidato(): experimento «Pulso - Reentrenamiento»,
                        métricas eval.* y vs_oficial.*, tags decision.*, y versión + alias «candidato» si es apto
Persona ──► docker compose run --rm modelos python registro_mlflow.py candidatos
        ──► docker compose run --rm modelos python registro_mlflow.py promover --modelos Ridge
        ──► docker compose run --rm modelos python registro_mlflow.py revertir --modelos Ridge
```

| Pieza | Archivo | Qué hace |
|---|---|---|
| Núcleo | `reentrenamiento.py` | Datos, ajuste de las tres familias y del ElasticNet (F2c), evaluación, prueba DM, decisión. Sin red. |
| Servicio | `entrenador.py`, `Dockerfile.entrenador` | HTTP en `127.0.0.1:8002`: `GET /salud`, `GET /estado`, `POST /reentrenar`. Un entrenamiento a la vez (candado de hilo + `FileLock`). Idempotente: repetir el mismo motivo y corte responde `ya_hecho`. |
| Registro | `registro_mlflow.py` | `registrar_candidato`, `promover`, `revertir`, `candidatos`. |
| Monitor | `deriva.py` | `GET /api/modelos/deriva?dias=7[&hasta=AAAA-MM-DD]` (solo lectura de la base). |
| Orquestación | `airflow/dags/pulso_reentrenamiento.py`, `airflow/dags/reentrenamiento_cliente.py` | Decide y llama; reintenta 6 veces cada 30 min si faltan datos (409) o el servicio falla (5xx). |
| Inferencia | `multi_model.py` | Une el calendario de feriados del modelo con `models/feriados.json`. |

### 6.1 Alias en MLflow

| Alias | Significado |
|---|---|
| `operativo` | La versión que usa Pulso. Solo la mueven `promover`/`revertir` (o una persona en la interfaz de MLflow + `activar`). |
| `candidato` | La versión que la corrida **más reciente** declaró apta. Si una corrida declara una familia no apta, se le quita el alias aunque viniera de una corrida anterior. |
| `anterior` | La versión operativa previa a la última promoción: `revertir` vuelve a ella (y revertir dos veces deshace la reversión). |

`promover` arma y valida la release de destino **antes** de mover ningún alias (descarga, ficha, huella, compatibilidad SARIMAX+LightGBM). Luego mueve los alias solo si siguen como estaban al leerlos, y llama a `activate()`. Si algo falla (también Ctrl+C), deshace los alias que movió. La release activa solo cambia al final, con un reemplazo atómico del puntero. El servicio `modelos` al arrancar (`inicializar`) nunca pisa una promoción: solo pone el alias `operativo` si no existe. En la familia opcional (ElasticNet) lo pone si el modelo registrado no tiene el tag `alias_puesto` (que se marca al ponerle el alias), es decir, si nunca lo tuvo, también tras un primer arranque cortado; si lo tuvo y alguien se lo quitó para retirarla de la release, avisa «no se repone» y no lo vuelve a poner. Una instalación que ya lo había retirado antes de esta versión debe ponerle a mano el tag `alias_puesto=si` al modelo registrado Pulso-ElasticNet (o arrancar una vez con el alias puesto antes de quitarlo); si no, el siguiente arranque se lo repone. Como en F2, una jornada ya abierta conserva sus versiones; la release nueva se aplica a las jornadas siguientes.

### 6.2 Feriados en la inferencia

`config.json` traía solo los feriados de los datos de entrenamiento (hasta el 01/11/2026). Sin unirlo con el calendario, el 24, 25 y 31 de diciembre y el 1 de enero se habrían tratado como días normales en SARIMAX y LightGBM. Ahora:

- en los días entrenados manda el calendario del modelo (lo que vio el entrenamiento);
- en los días posteriores manda siempre `models/feriados.json`, aunque una release reentrenada traiga una copia, para que una corrección (p. ej. el traslado anual del Día del Ejército) se aplique sin reentrenar;
- si `feriados.json` no se puede leer, se avisa y se usa solo el calendario del modelo: un error de edición no debe impedir la emisión;
- el monitor de deriva avisa 60 días antes de que el calendario se acabe.

Las emisiones ya archivadas no cambian (lo comprueba `test_deriva`, también para el feriado del 01/11/2026).

### 6.3 Monitor de deriva

Para cada día de la ventana compara la curva Ridge oficial de cada corte (última emisión, `live_issue`) con el DEM SNI congelado por el cierre horario:

- `siguiente`: error del pronóstico de la hora siguiente, frente al error del programa en las mismas horas;
- `hoy`: todos los pares (corte, hora del mismo día).

Un día es completo con al menos 18 horas. La alarma exige la ventana entera completa y |sesgo de `hoy`| > 15 MW, o MAE de `siguiente` > MAE del programa.

El DAG pide el monitor de los 7 días **anteriores al corte** del reentrenamiento por deriva (`hasta = hoy − 11`), no de la última semana. Así la alarma se refiere a días que el reentrenamiento sí puede usar. Con la última semana (días aún no firmes) el reentrenamiento no habría visto ningún día de la deriva y además habría gastado el enfriamiento de 14 días.

## 7. Revisión adversarial

Cinco revisores independientes (entrenamiento y fuga de información, estadística de la compuerta, registro y promoción en MLflow, servicio + DAG + despliegue, deriva y feriados), cada uno seguido de un verificador que intentó refutar sus hallazgos ejecutando código, reportaron 16 hallazgos: **12 confirmados** (11 distintos: el de los feriados futuros lo encontraron dos revisores) **y corregidos, 4 refutados**.

Comprobado sin hallazgo:

- no hay fuga de información: alterar los datos posteriores a C − 14 no cambia el candidato de evaluación, y alterar el real o el clima desde una hora no cambia ninguna predicción emitida antes;
- la agregación del clima coincide con la de la inferencia;
- la imagen `Dockerfile.entrenador` tiene todo lo que importa;
- el DAG se cargó en el Airflow vivo pausado y sin errores de importación;
- `inicializar` no pisa promociones.

| # | Hallazgo confirmado | Corrección |
|---|---|---|
| 1 | Un posdespacho todavía vigilado por la cola (p. ej. el AMM no respondía a las 00:00 de D+11) podía quedar fijo en `ampliado.csv` | `FuentesPulso.posdespacho` exige la cola en estado `completo`; si no, `409 pendiente` y el DAG reintenta |
| 2 | Corregir `feriados.json` después de agregar un día bloqueaba todos los reentrenamientos siguientes | `es_feriado` de `ampliado.csv` se recalcula con el calendario vigente |
| 3 | Con una ventana de 2–3 días la prueba DM daba p ≈ 0 por ruido | Ventana mínima de 8 días; DM devuelve «sin evidencia» si hay ≤ 5 jornadas |
| 4 | Un alias `candidato` viejo sobrevivía a una corrida que declaraba la familia no apta | `registrar_candidato` lo quita |
| 5 | La release reentrenada congelaba los feriados futuros y se imponía a las correcciones del calendario | El modelo manda solo en sus días entrenados |
| 6 | Un `feriados.json` mal escrito impedía la emisión oficial | Se avisa y se usa el calendario del modelo |
| 7 | Una promoción interrumpida (Ctrl+C) podía dejar SARIMAX y LightGBM incompatibles y el siguiente `docker compose up` sin arrancar | Se valida el destino antes de mover alias; rollback también ante interrupciones |
| 8 | Carrera entre registrar un candidato y promover: se podía borrar el candidato nuevo | Cada alias se mueve solo si sigue como al leerlo |
| 9 | La huella del candidato incluía el id de la corrida: un reintento duplicaba versiones | La huella depende solo del contenido |
| 10 | El reentrenamiento por deriva no veía los días de la deriva | Alarma evaluada en los 7 días firmes anteriores al corte (§6.3) |
| 11 | `/estado` devolvía solo 20 corridas: una racha de intentos pendientes ocultaba la mensual del mes | `/estado` une las últimas 20 con las últimas 20 terminadas |

Una segunda ronda escribió pruebas para cada corrección y las verificó por mutación: las pruebas de las correcciones 1, 2, 4, 9 y 11 fallan si se restaura el comportamiento anterior. Después, un verificador independiente intentó romper las correcciones. Encontró dos defectos más, también corregidos:

| # | Hallazgo de la segunda ronda | Corrección |
|---|---|---|
| 12 | Si una promoción se interrumpía después de que `activate` cambiara el puntero (limpieza del temporal o `print` del manifiesto con la salida cerrada), los alias volvían atrás pero la release nueva quedaba activa | El cambio del puntero es lo último que puede fallar en `activate`; si la release de destino ya quedó activa, los alias no se deshacen |
| 13 | Con `hasta`, el aviso del calendario de feriados se medía desde `hasta` y no desde hoy (llegaba 11 días tarde) | El aviso se mide siempre desde el día real |

Refutados (comportamiento del contrato, sin defecto):

- la regla estricta «MAE ≤» (ver §9);
- `calendario_horas` rechaza un desacuerdo dentro de `historico.csv`, que es una salvaguarda;
- la ampliación vuelve a pedir el clima en cada reintento, sin problema real con Open-Meteo;
- «un día que nunca llega no se puede pedir»: existe `POST /api/amm/solicitar/{fecha}`.

## 8. Cómo usarlo

```powershell
# Pruebas (sin red)
.venv\Scripts\python.exe -m unittest test_reentrenamiento test_entrenador test_deriva test_dag_reentrenamiento
# Evidencia reproducible del reentrenamiento mensual con corte 01/12
.venv\Scripts\python.exe entrenamiento/auditoria/evidencia_reentrenamiento.py --guardar
# En Compose (tras reconstruir con el servicio entrenador)
docker compose up -d --build
docker compose run --rm modelos python registro_mlflow.py candidatos
docker compose run --rm modelos python registro_mlflow.py promover --modelos Ridge
docker compose run --rm modelos python registro_mlflow.py promover --modelos SARIMAX,LightGBM
docker compose run --rm modelos python registro_mlflow.py revertir --modelos Ridge
```

Un reentrenamiento manual con un corte dado: `POST http://localhost:8002/reentrenar?motivo=manual&corte=AAAA-MM-DD` con la cabecera `X-Pulso-Token` si se definió `PULSO_CIERRE_TOKEN`. En MLflow, el experimento **Pulso - Reentrenamiento** muestra cada corrida con sus métricas `eval.<familia>.<escenario>.mae_candidato|mae_operativo|dm_p|n`, las de `vs_oficial.ElasticNet.<escenario>.*` (ElasticNet frente a Ridge con el mismo corte, [F2c](F2c_elasticnet.md)) y las decisiones en las etiquetas `decision.*`.

## 9. Límites y decisiones abiertas para el equipo

1. **Regla estricta en los escenarios principales.** Con el corte del 01/12, Ridge sale no apto por 0.005 MW en la hora siguiente (p = 0.96), aunque mejora 0.6 MW en el resto del día. Una tolerancia de equivalencia (p. ej. aceptar si el empeoramiento es < 0.5 % del MAE y no significativo) lo habría aceptado. Es una decisión de política: hoy se prefiere no cambiar el modelo sin una mejora en todos los escenarios principales.
2. **Sensibilidad del monitor de deriva.** Con los pesos de producción, en noviembre de 2026 la alarma (|sesgo| > 15 MW) se habría encendido en 19 de 26 ventanas móviles de 7 días: es el sesgo de noviembre ya documentado en F2. En ese régimen la política pide un reentrenamiento por deriva cada 14 días, que es justamente lo que corrige ese sesgo. Cada uno solo registra un candidato, sin tocar producción.
3. **Los últimos días de `historico.csv` no eran firmes.** El archivo se armó el 03/12 y sus días posteriores al 22/11 podían recibir todavía republicaciones del PD. `ampliado.csv` empieza después del 02/12 y no los corrige. El efecto es pequeño (las republicaciones observadas cambian unos MW en pocas horas).
4. **Un error determinista se reintenta.** Por ejemplo, un corte sin historia suficiente responde 500 y el DAG lo reintenta 6 veces ese día y otra vez al día siguiente. Cada intento tarda unos 4 s.

## 10. Estado del despliegue

| Pieza | Estado |
|---|---|
| Código, pruebas y evidencia | Listos (commit local de F7d) |
| DAG `pulso_reentrenamiento` en el Airflow vivo | Cargado, **pausado**, sin errores de importación |
| Servicio `entrenador` | Definido en `compose.yaml`; **no desplegado** (hace falta `docker compose up -d --build`) |
| `GET /api/modelos/deriva` | En el código; el contenedor `pulso` vivo todavía no lo tiene (misma reconstrucción) |
| MLflow vivo | Sin cambios: ningún candidato registrado; `operativo` = v1 de las tres familias |
