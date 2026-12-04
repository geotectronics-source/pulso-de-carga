# F3 · Recuperación autónoma del AMM

Fecha: 04/12/2026, hora de Guatemala. Corresponde al paso 3 del prompt maestro (parte de datos) y a la sección «Recuperación automática del AMM» de los requisitos. Objetivo: que Pulso consiga por sí solo el **programa diario** y el **posdespacho** de cada jornada, aunque arranque vacío o después de una interrupción. Cada versión queda guardada con evidencia, y el posdespacho se concilia con lo observado sin tocar lo que ya se emitió.

La orquestación a las HH:05 con Airflow corresponde a F4, que llamará a `amm_recuperacion.ciclo()`.

## 1. Recorrido de descarga verificado en vivo

El requisito pide «documentar y probar el recorrido efectivo». Esto es lo que se comprobó contra el portal el 04/12/2026, con unas 40 consultas en total y el agente `Pulso-Demanda/1.0`:

| Libro | Dónde se descubre | URL del archivo | «Aún no publicado» |
|---|---|---|---|
| Programa diario | `pd.php?fecha=DDMMAAAA&mes=M&anio=AAAA` (mes sin cero) lista todos los libros de la fecha | `…/01_PROGRAMAS_DE_DESPACHO_DIARIO/AAAA/01_PROGRAMAS_DE_DESPACHO_DIARIO/MM_MES/WEBddmmaaaa.xlsx` (original) · `…/02_PROGRAMAS_NUEVAS_VERSIONES/…/WEBddmmaaaaV1.xlsx` (versión) · `…/03_PROGRAMAS_DE_REDESPACHO/…/WEBddmmaaaaR1_0501.xlsx` (redespacho de las 05:01) | `pd.php` responde 200 con el texto «No se encontraron despachos diarios cargados» |
| Posdespacho | El índice `ultpub/ultimas_pub_resul.php` (enlace `descarga.php?tp=<base64 RES_POSDDIARIO>&rl=<base64 de la URL>`) da la carpeta base; la URL por fecha se arma con el patrón | `…/pdfs2/post_despacho/POSDESPACHO_DIARIO/AAAA/MM_MES/PDaaaammdd.zip`, que trae un único libro «dd mes aaaa.xlsx» | 404 |

Hallazgos que cambiaron el diseño:

- **El índice de resultados solo muestra la última publicación modificada**, no la jornada más reciente. El 04/12 mostraba el posdespacho del 28/11. Por eso del índice solo se toma la carpeta base, y si el índice falla se usa la base documentada.
- **El posdespacho se republica.** `PD20261128.zip` se volvió a publicar el 03/12 y su libro ya no es igual al ejemplo del paquete (3,882,075 frente a 3,859,089 bytes). Cada huella distinta se guarda como una versión nueva.
- **La versión se identifica por la huella del libro, no del ZIP.** Si el AMM vuelve a comprimir el mismo libro, la huella del ZIP cambia aunque los datos sean iguales.
- **Calendario de publicación.** El posdespacho de D aparece hacia el mediodía de D+1. El programa de D+1 aparece la tarde de D, y el mismo día pueden llegar versiones V y redespachos R. Las carpetas de mes van de `01_ENERO` a `12_DICIEMBRE`, y septiembre es `09_SEPTIEMBRE`.

## 2. Paso a paso de lo realizado

**Paso 1. Corregir el lector del programa (`operacion.parse_plan`).** Antes rechazaba 204 de los 369 programas históricos, y con ellos la recuperación de fechas pasadas fallaba. Había tres patrones:

| Patrón | Libros | Causa (según el propio libro) | Tratamiento |
|---|---:|---|---|
| Texto «OD» en SER-I o MEX-I | 51 | La leyenda de la hoja PROGRAMA dice «OD = OFERTA DISPONIBLE»: se ofreció el intercambio, pero no se programó | Se toma como 0 MW, con aviso. Se comprobó que Total − SER − MEX = Local cuadra exacto (0.000000 MW) en los 51 libros. **DEM/Local nunca se rellena**: un texto en esa columna rechaza el libro |
| Listas de mérito sin hora en el rótulo (formato anterior a agosto de 2026) | 151 | Los grupos solo dicen «DEMANDA MÍNIMA / MEDIA / MÁXIMA» | Las horas se toman de la columna BANDA de la hoja POE del mismo libro, con aviso. No se suponen |
| Rótulos sueltos de una plantilla defectuosa (23/08–01/09) | 12 | Rótulos viejos sin lista debajo; en un caso, filas de interconexión que se colaban como unidades | Un grupo solo acepta unidades después de su cabecera, y los rótulos vacíos se descartan con aviso |

Resultado: 369 de 369 libros aceptados. Los 165 que ya funcionaban dan una salida **idéntica byte a byte**. En los 369, DEM/Local coincide con el lector validado en F2 dentro de 0.01 MW. Se copiaron a `datos/ejemplos_AMM/` tres libros reales, uno por patrón, y `test_operacion_plan.py` los cubre.

**Paso 2. Módulo de fuentes (`amm_fuentes.py`), sin estado.**
- **Descubre** los libros de una fecha y elige la versión vigente con la regla de archivos depurados: el original o la V mayor. Los R se identifican y se guardan, pero nunca son vigentes.
- **Descarga** los archivos.
- **Clasifica cada fallo en tres estados:**
  - `sin_publicacion`: 404, o la página vacía real de `pd.php`.
  - `error_acceso`: red caída, tiempo agotado, 5xx, 403, 429, o una página HTML donde se esperaba un libro. Por ejemplo, una página de mantenimiento: la fecha sigue pendiente porque eso no prueba que el AMM haya publicado un libro defectuoso.
  - `archivo_invalido`: libro dañado, fecha distinta de la pedida, falta una hoja o columna, horas incompletas o fuera de 200–6000 MW (control de unidades).
- **Lectura del posdespacho.** Porta la lógica validada en F2: hoja «Carga Horaria», columna «Demanda SNI». Las etiquetas marcan el fin de cada intervalo y la demanda se promedia ponderada por duración.

**Paso 3. Cola persistente y almacenamiento (`amm_recuperacion.py`).**

| Tabla | Contenido |
|---|---|
| `amm_archivo` | Una fila por versión, `UNIQUE(tipo, fecha, sha256)`: URL, clase y versión, huella del libro y del archivo descargado, `Last-Modified`/`ETag`, hora de consulta, **primera recepción** (no cambia al volver a descargar) y lectura de 24 h |
| `amm_cola` | Estado por (tipo, fecha): `pendiente` → `vigilando` → `completo`, intentos, próxima consulta, último resultado, URL y origen (`arranque`, `ciclo` o `usuario`) |
| `amm_intento` | Bitácora de solo inserción de cada consulta: URL, código HTTP, resultado y mensaje |
| `amm_conciliacion` | Por versión y hora: DEM SNI observado, posdespacho y diferencia (posdespacho − observado) |
| `amm_nombre` | Nombres que comparten huella, por ejemplo V1 y V1_PUBLICADO idénticos, para no volver a descargarlos |

- **Escritura atómica.** El libro crudo se escribe primero en un temporal del mismo directorio, con `fsync` y `os.replace`. Después se inserta la fila dentro de `BEGIN IMMEDIATE`. Los temporales huérfanos se limpian al arrancar.
- **Política de la cola** (constantes al inicio de `amm_recuperacion.py`):

  | Situación | Comportamiento |
  |---|---|
  | Programa de hoy o de mañana sin publicar | Se consulta cada 5 min |
  | Programa ya recibido | Se vigila cada 5 min, buscando nuevas V o R, hasta el fin de la jornada; luego queda completo |
  | Fecha cerrada | Se cierra con la primera descarga válida |
  | Fecha con una V mayor listada que no se pudo descargar o validar | **No se cierra.** Operación muestra la versión anterior con un aviso |
  | Posdespacho de D | Se busca desde las 10:00 GT de D+1 y se vigila a diario hasta D+10 para captar republicaciones |
  | Fallo | Espera creciente: min(300 s · 2^intentos, tope), con tope de 1 h para lo cercano y 6 h para lo demás |

  Un archivo inválido o de otra fecha **no** marca la fecha como completa.
- **Robustez operativa.**
  - Cada elemento se reclama en la base antes de ir a la red, así que Airflow y el servicio no procesan dos veces lo mismo.
  - El ciclo se interrumpe tras 240 s o tras 3 errores de acceso seguidos (AMM caído).
  - El apagado es cooperativo.
  - La vista Operación no espera a la red: si ya hay una versión guardada, responde con ella.

**Paso 4. Disparadores.** Al arrancar el servicio, si `AMM_RECUPERACION` no vale `false`, un hilo encola los faltantes sin bloquear el inicio:
- el programa de hoy y el de mañana;
- los programas y posdespachos de los últimos 35 días que no estén en el histórico local (los rezagos de 4 semanas de los modelos, más un margen).

Un trabajador ejecuta `ciclo()` cada 300 s. `POST /api/amm/solicitar/{fecha}` permite pedir una fecha histórica. Como la cola vive en SQLite, sobrevive a los reinicios.

**Paso 5. Conciliación.**
- Al guardar una versión de posdespacho, se compara hora por hora con el DEM SNI observado archivado para esa fecha. El observado se busca en la gráfica de Operación, luego en el pronóstico en vivo y luego en las jornadas no simuladas.
- Las horas sin observación quedan en `NULL` y se completan en ciclos posteriores.
- **Solo escribe en `amm_conciliacion`.** No crea avisos de WhatsApp ni modifica emisiones, lecturas o jornadas archivadas. Las pruebas lo verifican tabla por tabla.

**Paso 6. Integración con el resto de Pulso.**
- **Operación** toma el programa de la cola. Como hora de recepción (`plan_at`) usa la **primera descarga de cada versión**, que es el instante real en que se conoció.
- **Pronóstico en vivo** acumula las versiones del programa de mañana y conserva todas las emisiones de cada corte. Así, después de una revisión siguen consultables la versión anterior y sus emisiones (aceptación 4).
- **Días posteriores al 02/12/2026.** Los modelos necesitan rezagos de hasta 4 semanas (SARIMAX, LightGBM, Ridge v2 en sombra y preliminar). Cuando el histórico local no tiene la fecha, se completan con el posdespacho y el programa recuperados. Para fechas del histórico el resultado es idéntico, y lo vigilan `test_pulso` y `test_ridge_v2`.

**Paso 7. API.**

| Ruta | Para qué |
|---|---|
| `GET /api/amm/estado` | Cola y últimos archivos |
| `GET /api/amm/archivos/{fecha}` | Todas las versiones con su evidencia y la bitácora de intentos |
| `GET /api/amm/archivo/{id}` | Libro crudo |
| `GET /api/amm/conciliacion/{fecha}` | Conciliación por versión |
| `POST /api/amm/solicitar/{fecha}` | Pedir una fecha histórica (hasta mañana); repetir la solicitud no consulta el AMM antes de 5 min |

## 3. Cómo se verificó

**Pruebas sin red: 60 de 60 OK**, incluidas las de F1/F2. También pasan con la red externa bloqueada; el único intento bloqueado es la telemetría de mlflow en `test_registro`.

| Archivo | Pruebas | Qué cubre |
|---|---:|---|
| `test_operacion_plan.py` | 10 | Tres patrones corregidos; DEM/Local contra el histórico; fecha errónea, hoja faltante u OD en DEM/Local → rechazo |
| `test_amm_fuentes.py` | 16 | Regla V/R; clasificación de fallos (404, 403, 503, timeout, HTML con 200, página vacía); ZIP en memoria → 24 h iguales al histórico; ZIP de otra fecha o dañado → inválido; índice en base64 → URL por fecha |
| `test_amm_recuperacion.py` | 22 | Pruebas de aceptación de los requisitos con un portal falso hecho de libros reales, más las correcciones de la revisión (ver abajo) |

Detalle de las pruebas de aceptación en `test_amm_recuperacion.py`:
1. **Arranque vacío:** guarda la evidencia.
2. **Archivo no publicado:** sigue pendiente después de un reinicio, con espera creciente.
3. **Archivo que aparece:** se descarga y se concilia. Dos ciclos más dejan una sola copia y una sola conciliación por versión, y no se crea ningún aviso.
4. **Revisión del programa:** original → V1 + R1; las tres versiones son consultables y la vigente es V1.
5. **Fecha errónea o sin la hoja:** sigue pendiente con `archivo_invalido`.
6. **Posdespacho republicado:** se guarda como versión 2 y se re-concilia.
7. **Fechas del histórico:** se siguen leyendo del histórico.

**Prueba de aceptación 1 en vivo** (`entrenamiento/auditoria/aceptacion_recuperacion_vivo.py`; evidencia en `entrenamiento/auditoria/evidencia_recuperacion_vivo.json`):
- Con almacenamiento vacío y la red real, para el 02/12/2026 bajó el programa: original, **V1 vigente** y R1_1201 aparte. También bajó `PD20261202.zip`.
- Ambos coinciden con `historico.csv` en las 24 horas, con diferencia máxima de 4.5 × 10⁻¹³ MW.
- La evidencia guarda URL, huellas, `Last-Modified`, primera recepción y lectura.

**Arranque real del servicio** (04/12/2026, 08:24 GT, base vacía): el servicio arrancó en 0.09 s y en segundo plano:
- descargó el programa del 03/12 (original y V1, completo);
- descargó el de hoy (original más los redespachos R1 y R2, vigilando);
- dejó el programa del 05/12 pendiente (`sin_publicacion`, nueva consulta en 5 min);
- dejó `PD20261203.zip` pendiente (404; nueva búsqueda a las 10:00).

Operación mostró `WEB04122026.xlsx`, con hora de recepción igual a su primera descarga.

**Revisión adversarial.** Tres revisores independientes (cumplimiento de requisitos, corrección y casos límite, robustez operativa) reportaron 25 hallazgos y se verificó cada uno. Se corrigieron 21, cada uno con su prueba; entre ellos, que una fecha cerrada podía quedar completa sin su V mayor, y que la vista podía bloquearse esperando reintentos. Se descartaron 2 por pertenecer a otra fase (tablero F6, emisión sin navegador F4) y quedaron 2 para decisión del equipo (sección 4).

## 4. Decisiones pendientes del equipo

1. **¿Cuándo se da por perdida una fecha?** Hoy una fecha nunca sale de la cola, como dice el requisito: «seguirá en la cola hasta una descarga válida». Se podría añadir un estado terminal o una fecha mínima de solicitud. Mitigación actual: `/api/amm/estado` devuelve como máximo 200 filas, con resumen completo.
2. **GET condicional del posdespacho.** Durante 10 días se descarga completo una vez al día, unos 6 MB diarios. Implementar `If-None-Match` ahorraría tráfico, pero primero hay que confirmar que el AMM respeta esos validadores, porque si no se perdería una republicación.
3. **Ejemplos versionados.** Los tres libros nuevos de `datos/ejemplos_AMM/` pesan unos 4.5 MB. Se dejaron completos para que las pruebas usen archivos reales.

## 5. Reproducir

```powershell
.venv\Scripts\python.exe -m unittest test_operacion_plan test_amm_fuentes test_amm_recuperacion test_pulso test_registro test_ridge_v2
```

```powershell
.venv\Scripts\python.exe entrenamiento\auditoria\auditar_parse_plan.py
```

```powershell
.venv\Scripts\python.exe entrenamiento\auditoria\aceptacion_recuperacion_vivo.py 2026-12-02
```

El segundo requiere la carpeta de libros crudos `../Datos Programados y Datos Reales`. El tercero consulta el AMM en vivo.

## 6. Respuestas para la defensa

- **¿Cómo sabe Pulso qué versión del programa usar?** Aplica la regla de archivos depurados de los requisitos: el original o la V mayor publicada. Los redespachos R se guardan aparte y nunca reemplazan al programa. Si el AMM lista una V que no se pudo validar, la fecha no se cierra y Operación lo avisa.
- **¿Qué pasa si el AMM no ha publicado o está caído?** Son estados distintos: `sin_publicacion` sigue sondeando con la cadencia esperada; `error_acceso` reintenta con espera creciente; `archivo_invalido` no guarda nada. La fecha sigue en la cola persistente, también después de un reinicio. Mientras tanto, el pronóstico y Operación siguen con el DEM SNI en vivo.
- **¿Cómo prueban que no se duplican archivos ni avisos?** Cada versión tiene una clave única por huella del libro, la escritura es atómica e idempotente, y la conciliación solo escribe en su tabla. Hay pruebas que ejecutan el ciclo dos y tres veces y comparan fila por fila los avisos, las emisiones y las jornadas.
- **¿Por qué tocar el lector del programa si ya funcionaba con los libros actuales?** Porque la recuperación de fechas pasadas y los rezagos de 4 semanas de los modelos dependen de libros antiguos. Antes fallaba el 55 % de ellos. La corrección sale de la leyenda y de las bandas del propio libro, no se inventa ningún dato, y no cambia ni un byte de la salida para los libros que ya funcionaban.
