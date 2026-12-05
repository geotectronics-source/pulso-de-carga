# Índice de la evidencia de pruebas (F7)

Generado el 2026-12-05 15:14 GT sobre el commit `e6d2a76`. Las evidencias V04, V06, V07, V08 declaran «commit» a537acb, pero se generaron con cambios de F7 aún sin commit en el árbol de trabajo (los scripts que las generaron no existen en ese commit o difieren); la columna «commit» de cada fila lo dice. V18 también declara a537acb, pero con «sin_commit» de 30 archivos, entre ellos su propio script, que no existe en ese commit. V04, V05 y V08 no se pueden repetir igual: dependen del estado de la pila principal del 04–05/12. V06 depende de que el AMM siga sirviendo WEB04122026.xlsx con el programa de otro día (a las 09:55 del 05/12 aún lo servía, según la cola de V09). V06, V07 (proxy muerto y base temporal, sin la pila principal) y V18 (clave de OpenRouter, ≈US$ 0.016) se podían regenerar sobre 4eada6e, pero no se regeneraron. S01, H01, S04, V09, V10 se generaron después del commit de F7 (4eada6e) con el árbol limpio («sin_commit» []); V09 y V10 construyeron un clon limpio de ese commit. V05 declara el HEAD que había al escribir su pasada final (árbol limpio); su script no cambia desde 4eada6e y la espera empezó a las 09:51 del 05/12. Desde la revisión de F7 cada script de evidencia registra «sin_commit» (archivos con cambios sin commit al generarla; [] = árbol limpio). La versión legible por máquina es [`indice_evidencia.json`](indice_evidencia.json), con los mismos datos. La explicación de la matriz de aceptación está en [`docs/F7_pruebas.md`](../../docs/F7_pruebas.md).

## Cómo leerlo

- **Simulado (sin red):** fuentes del AMM, clima, LLM y WhatsApp falsos. No necesita red ni claves.
- **Datos reales sin red:** el histórico real del AMM (`historico.csv`), sin consultar nada en línea.
- **En vivo:** AMM, Open-Meteo u OpenRouter reales, o la pila Docker en marcha. El campo `modo` de cada archivo dice cuál.
  En las evaluaciones del asistente, `modo: real` significa llamadas reales a OpenRouter.
- **Pendiente:** evidencia que falta generar, con el comando exacto.
- La columna «modo (en el archivo)» copia el campo `modo` del JSON. Si el archivo no lo tiene, se indica «(sin campo)» con la clasificación del índice.
- «fecha · commit»: la fecha y el commit que el archivo declara. Si no los declara, la fecha y el commit que lo versionó, y se dice.
- Todas las rutas son relativas a la raíz del repositorio. Los comandos se corren desde ahí con el entorno virtual del proyecto (`.venv/Scripts/python.exe` en Windows).

Comprobación de que cada archivo existe y su `modo` coincide con este índice:

```bash
python -c "import json;from pathlib import Path as P;i=json.load(open('entrenamiento/auditoria/indice_evidencia.json',encoding='utf-8'));m=[f['id'] for f in i['filas'] if f['tipo']=='evidencia_json' and (not P(f['archivo']).exists() or json.load(open(f['archivo'],encoding='utf-8')).get('modo')!=f['modo_en_archivo'])];print('diferencias:',m or 'ninguna')"
```

Totales: 23 módulos de prueba con 334 pruebas, 22 archivos JSON de evidencia y 1 evidencia pendiente.

## 1. Simulado (sin red)

### 1.1 Pruebas automáticas

Todas se corren con `python pruebas.py` (o un módulo: `python pruebas.py test_medianoche`). Ninguna usa la red ni claves. Cinco módulos ejecutan con Node los archivos reales de `dist/`; sin Node, `python pruebas.py --sin-node` las omite y las lista.

| id | requisitos | módulo | pruebas | qué cubre | fecha · commit | necesita |
|---|---|---|---|---|---|---|
| T01 | A4, A11, M1 | [`test_pulso.py`](../../test_pulso.py) | 3 | Prototipo: reproducción de la jornada histórica, umbral y corte 14 sin fuga | 2026-12-04 · 902aa6d | ninguna |
| T02 | P4, P5 | [`test_registro.py`](../../test_registro.py) | 6 | Registro en MLflow; importación idempotente de las evaluaciones del asistente y de la línea base AMM | 2026-12-05 · 4eada6e | ninguna |
| T03 | M1, M2, O8 | [`test_ridge_v2.py`](../../test_ridge_v2.py) | 6 | Ridge v2 en sombra: reproduce el entrenamiento, huella del histórico, 48 − corte objetivos | 2026-12-04 · 902aa6d | ninguna |
| T04 | R6 | [`test_operacion_plan.py`](../../test_operacion_plan.py) | 10 | Lectura del programa del AMM: fecha errónea y libro sin hoja | 2026-12-04 · f691810 | ninguna |
| T05 | R6, R7 | [`test_amm_fuentes.py`](../../test_amm_fuentes.py) | 18 | Descarga del AMM: 404 sin publicación, 5xx/403/timeout error de acceso, ZIP o libro inválido | 2026-12-04 · f691810 | ninguna |
| T06 | R1, R2, R3, R4, R6, R8, R9, O1 | [`test_amm_recuperacion.py`](../../test_amm_recuperacion.py) | 22 | Recuperación con portal falso; test_3 compara también las tablas de F4 (cierre, reporte, mensajes, aviso) | 2026-12-05 · 4eada6e | ninguna |
| T07 | R2, R3, P7, P10, P11, O1 | [`test_aceptacion_recuperacion.py`](../../test_aceptacion_recuperacion.py) | 1 | Aceptación (2) y (3) sobre las tablas de F4: tres cierres reales, pendiente, reinicio en proceso, libro inválido y tres ciclos | 2026-12-05 · 4eada6e | ninguna |
| T08 | A2, A3, A4, A5, O3, O4, O5, O6, O15, P11 | [`test_cierre_horario.py`](../../test_cierre_horario.py) | 32 | Cierre horario: cinco etapas, ±5 % exacto, aviso anticipado, WhatsApp simulado, tablas congeladas | 2026-12-05 · 7bc4022 | ninguna |
| T09 | A2, A3, O8, O15 | [`test_medianoche.py`](../../test_medianoche.py) | 5 | Medianoche con fuente tardía (DAG real), interconexión ausente queda None, corte 0 con 48 y corte 19 con 29 objetivos | 2026-12-05 · 7bc4022 | ninguna |
| T10 | A2, A8, O6 | [`test_dag_airflow.py`](../../test_dag_airflow.py) | 24 | DAG de Airflow con módulos falsos: 409 reintenta, 422 falla rápido, medianoche pasa al día anterior | 2026-12-05 · 7bc4022 | ninguna |
| T11 | A1, A2, A3, A4, A5, A6, A7, A8, R5, P2, P10 | [`test_e2e_cierre.py`](../../test_e2e_cierre.py) | 13 | Jornada simulada completa con el DAG y el cliente reales; Excel con Node; reinicio a mitad de jornada | 2026-12-05 · 7bc4022 | Node en el PATH (con --sin-node esas pruebas se omiten y se listan) |
| T12 | O9, O15, A4, P12 | [`test_consulta_mcp.py`](../../test_consulta_mcp.py) | 22 | Consultas y herramientas MCP de solo lectura; fuente caída y día sin programa | 2026-12-05 · 7bc4022 | ninguna |
| T13 | A9, O11, O12, P12 | [`test_asistente.py`](../../test_asistente.py) | 62 | Agente: cambio al alterno (429, timeout, 5xx/404, 401/402), plantilla, registro | 2026-12-05 · 7bc4022 | ninguna |
| T14 | A9, O9, O12, P5 | [`test_asistente_integracion.py`](../../test_asistente_integracion.py) | 12 | Asistente con MCP en memoria; simulado y real separados en MLflow | 2026-12-05 · 7bc4022 | ninguna |
| T15 | A9, O12 | [`test_respaldo_llm.py`](../../test_respaldo_llm.py) | 8 | Lógica del script en vivo del respaldo LLM con un OpenRouter falso (sin red, sin clave) | 2026-12-05 · 4eada6e | ninguna |
| T16 | A1, A6 | [`test_tablero_api.py`](../../test_tablero_api.py) | 11 | API del tablero: programa al cierre, guarda de escritura de la UMD | 2026-12-04 · a537acb | ninguna |
| T17 | A11, O14 | [`test_tablero_html.py`](../../test_tablero_html.py) | 19 | Copia portátil y HTML del tablero (Node) | 2026-12-05 · e6d2a76 | Node en el PATH (con --sin-node esas pruebas se omiten y se listan) |
| T18 | A7 | [`test_tablero_front.py`](../../test_tablero_front.py) | 9 | Front del tablero y Excel con los archivos reales de dist/ (Node) | 2026-12-05 · e6d2a76 | Node en el PATH (con --sin-node esas pruebas se omiten y se listan) |
| T19 | R5, A7 | [`test_cotejo_salidas.py`](../../test_cotejo_salidas.py) | 22 | Cotejo de salidas: lectura, cambio de jornada, Excel con Node, guardado con --salida | 2026-12-05 · 7bc4022 | Node en el PATH (con --sin-node esas pruebas se omiten y se listan) |
| T20 | A6, A11, O14 | [`test_operacion_js.py`](../../test_operacion_js.py) | 10 | Operación con Node: marca de UMD, refresco tardío, copia sin servicio | 2026-12-05 · e6d2a76 | Node en el PATH (con --sin-node esas pruebas se omiten y se listan) |
| T21 | P1 | [`test_corredor.py`](../../test_corredor.py) | 2 | Corredor pruebas.py: salida no UTF-8 (tubería, CI, Git Bash) sin romper y cada tearDownClass una sola vez | 2026-12-05 · 4eada6e | ninguna |
| T22 | P13, P14 | [`test_evidencia_scripts.py`](../../test_evidencia_scripts.py) | 8 | Scripts de evidencia: proxy sin credenciales, no reemplazan la evidencia de otra fase sin --sobrescribir, «sin_commit» | 2026-12-05 · 4eada6e | ninguna |
| T23 | R5, O14, O15 | [`test_operacion_amm.py`](../../test_operacion_amm.py) | 9 | Lectura de la gráfica del AMM (F7b): hora en curso parcial aparte, horas sin llenar en 0.0, consolidado del AMM aparte del cierre congelado | 2026-12-05 · 7bc4022 | ninguna |

### 1.2 Evidencia simulada

| id | requisitos | archivo | qué demuestra | modo (en el archivo) | fecha · commit | comando para reproducirlo | conectividad · credenciales |
|---|---|---|---|---|---|---|---|
| S01 | A1, A2, A3, A4, A5, A6, A7, A8, R5, P2, P13 | [`evidencia_cierre_simulado.json`](evidencia_cierre_simulado.json) | Jornada 29/11/2026 simulada con el navegador cerrado: 24 runs del DAG real, reportes, alertas, mensajes simulados, Excel _Nota: Escrito en F4 y regenerado el 05/12 sobre 4eada6e con el árbol limpio («sin\_commit» []): solo se agregaron «generado», «commit», «sin\_commit» y «comando» (4 líneas en git diff); los datos de F4 no cambiaron. Era la fila pendiente X03._ | simulado | 2026-12-05 · 4eada6e (árbol limpio) | `PULSO_EVIDENCIA=1 python pruebas.py test_e2e_cierre -q` | Node en el PATH (obligatorio con PULSO_EVIDENCIA=1) · ninguna |
| S02 | P5, O9, O11, O12 | [`evaluacion_llm_simulada.json`](evaluacion_llm_simulada.json) | Evaluación del asistente con modelos simulados (sin llamadas): preciso 1.0, con errores 0.1 | simulado | 2026-12-04 · 2dcca83 | `python entrenamiento/evaluar_llm.py --modo simulado` | ninguna · ninguna |
| S03 | P5, P13 | MLflow «Pulso-Asistente», corridas con tag modo=simulado | Evaluación simulada importada desde evaluacion_llm_simulada.json (ronda «unica») | tag de MLflow; simulado | 2026-12-04 · 2dcca83 (el de la evidencia) | `docker compose up -d --build   (importa entrenamiento/auditoria/evaluacion_llm_*.json)` | Docker · ninguna |
| S04 | P1 | pruebas.py (corrida completa; la salida de consola no se versiona) | Suite completa sobre 4eada6e con el árbol limpio. python pruebas.py: 303 pruebas en 22 módulos, 303 ok, 0 fallos, 0 errores, 0 omitidas, 99.8 s, código 0; python pruebas.py --sin-node: 303 pruebas, 287 ok, 0 fallos, 0 errores y 16 omitidas por Node, 66.7 s, código 0 _Nota: Era la fila pendiente X04; al quedar hecha pasa a S04 (evidencia simulada) y el id X04 no se reutiliza. La corrida anterior, sobre a537acb + F7 sin commit: 303 ok en 89.1 s y, con --sin-node, 287 ok y 16 omitidas en 66.4 s._ | (salida de consola) simulado | 2026-12-05 · 4eada6e (árbol limpio) | `python pruebas.py   y   python pruebas.py --sin-node` | Node en el PATH (o --sin-node) · ninguna |

## 2. Datos reales sin red (histórico del AMM)

| id | requisitos | archivo | qué demuestra | modo (en el archivo) | fecha · commit | comando para reproducirlo | conectividad · credenciales |
|---|---|---|---|---|---|---|---|
| H01 | P2, P4, P14, M2, M3 | [`evidencia_reproduccion_entrenamiento.json`](evidencia_reproduccion_entrenamiento.json) | Reentrenamiento de Ridge, SARIMAX y LightGBM sin red sobre 4eada6e con el árbol limpio: completo APROBADO en 651.2 s (29 MAE con diferencia 0.0000 frente a lo versionado, 33/33 Diebold-Mariano, trees.model idéntico byte a byte) y rápido APROBADO en 8.8 s _Nota: «comando» del nivel superior es el de la última corrida (la completa); cada corrida guarda el suyo, con su «generado», «commit» y «sin\_commit», en corridas.completo y corridas.rapido. Reemplaza las corridas sobre a537acb + F7 sin commit (607.8 s y 8.5 s, mismas cifras)._ | real (histórico AMM, sin red) | 2026-12-05 · 4eada6e (árbol limpio) | `python entrenamiento/reproducir.py   (≈10 min)  ·  python entrenamiento/reproducir.py --rapido   (≈10 s)` | ninguna (los sockets se bloquean en cada paso) · ninguna |
| H02 | P2, M1, P14 | [`lightgbm_auditoria.json`](lightgbm_auditoria.json) | Auditoría de LightGBM: fugas, prueba, reentrenamiento base byte a byte, validación, inferencia del 15/11 y Diebold-Mariano _Nota: «modo» agregado en F7 (línea F; una línea en 4eada6e); ninguna cifra cambió: son las de 3bba960 (03/12)._ | real (histórico AMM, sin red) | 2026-12-05 · 4eada6e (commit que lo versionó; el archivo no trae «commit») | `python entrenamiento/auditoria/lightgbm_auditoria.py` | ninguna · ninguna |
| H03 | P2, P14 | [`sarimax_auditoria.json`](sarimax_auditoria.json) | Auditoría de SARIMAX: base frente a config.json, candidato, validación e inferencia del 15/11 _Nota: «modo» agregado en F7 (línea F; una línea en 4eada6e); ninguna cifra cambió: son las de 3bba960 (03/12)._ | real (histórico AMM, sin red) | 2026-12-05 · 4eada6e (commit que lo versionó; el archivo no trae «commit») | `python entrenamiento/auditoria/sarimax_auditoria.py` | ninguna · ninguna |
| H04 | P4, P14, M3 | entrenamiento/resultados/*.json | Métricas de F2 que se conservan (comparacion_prueba, diebold_mariano, ridge, sarimax, lightgbm, ridge_v2, ridge_v2_caso, verificacion_datos_amm); H01 las vuelve a obtener sin reescribirlas _Nota: Sin campo «modo» (son resultados de F2, no se reescriben); la clasificación es la del índice._ | (sin campo) real (histórico AMM, sin red) | 2026-12-03 / 2026-12-04 · 3bba960 y 902aa6d (commits que los versionaron; los archivos no traen «commit») | `python entrenamiento/reproducir.py   (compara sin reescribir; los scripts de entrenamiento sí reescriben estos archivos)` | ninguna · ninguna |
| H05 | P4, P14 | MLflow «Pulso - Entrenamiento de modelos» (mlflow.db local, ignorado por git) | Una corrida por familia con MAE de prueba por escenario y Diebold-Mariano; tag evidencia «real (histórico AMM)» _Nota: Solo existe en el mlflow.db local; un clon limpio no lo tiene. Las corridas duplicadas «sin-commit» siguen en ese archivo local (no se toca)._ | tag de MLflow; real (histórico AMM, sin red) | 2026-12-03 / 2026-12-04 · 3bba960 (tag de la corrida) | `python entrenamiento/comparar_y_registrar.py --mlflow sqlite:///mlflow.db` | ninguna · ninguna |
| H06 | P4, M3 | MLflow «Pulso - Demanda SNI» (MLflow de Compose, volumen registro) | Ridge, SARIMAX y LightGBM (tag modo=real) más la línea base «AMM / mediana» como corrida propia; modelos con alias operativo _Nota: Verificado por la línea H en una pila desechable (4 corridas: AMM 48.8936, Ridge 29.1853, SARIMAX 29.3360, LightGBM 37.5568 en «siguiente») y por test\_registro. En el clon limpio de 4eada6e (V09) el registro del servicio modelos dice «AMM / mediana: importada» y «Pulso-Asistente: 12 corridas de evaluación (12 nuevas)»; ese registro no se versiona (V09 guarda solo el conteo de líneas y trazas por servicio). La pila principal lo verá solo tras reconstruir el servicio modelos._ | tag de MLflow; real (histórico AMM, sin red) | 2026-12-05 · 4eada6e (commit que versionó registro_mlflow.py) | `docker compose up -d --build   (servicio modelos: python registro_mlflow.py inicializar)` | Docker · ninguna |

## 3. En vivo

| id | requisitos | archivo | qué demuestra | modo (en el archivo) | fecha · commit | comando para reproducirlo | conectividad · credenciales |
|---|---|---|---|---|---|---|---|
| V01 | R1, P6, R8 | [`evidencia_recuperacion_vivo.json`](evidencia_recuperacion_vivo.json) | Arranque vacío con red real para el 02/12/2026: programa, versiones, posdespacho, huellas y 24 h iguales al histórico | en vivo (red real, no simulado) | 2026-12-04 · f691810 (commit que lo versionó; el archivo no trae «commit») | `python entrenamiento/auditoria/aceptacion_recuperacion_vivo.py 2026-12-02` | red: AMM · ninguna |
| V02 | A5, A8, P10 | [`evidencia_cierre_vivo.json`](evidencia_cierre_vivo.json) | Cierre real de 2026-12-04T08 con AMM y Open-Meteo, cinco etapas ok; proceso reiniciado y segundo intento con cinco «ya_hecho», sin duplicados | en vivo (AMM y Open-Meteo reales; WhatsApp simulado) | 2026-12-04 · f5051b0 (commit que lo versionó; el archivo no trae «commit») | `python entrenamiento/auditoria/cierre_vivo.py [--hora AAAA-MM-DDTHH] [--salida RUTA]` | red: AMM y Open-Meteo · ninguna |
| V03 | R5, A7 | [`evidencia_cotejo_salidas.json`](evidencia_cotejo_salidas.json) | Cotejo del 04/12 a las 21:58 (F6): 14 horas, 0 diferencias _Nota: Archivo de F6 sin «modo» (no se reescribe para conservarlo); lo reemplaza como evidencia V04._ | (sin campo) en vivo (GET sobre la pila principal) | 2026-12-04 · a537acb (commit que lo versionó; el archivo no trae «commit») | `python entrenamiento/auditoria/cotejo_salidas.py --guardar   (reescribe este archivo; use --salida)` | pila principal en 127.0.0.1:8000 (solo GET); Node · ninguna |
| V04 | R5, A7, A2, A3, A4 | [`evidencia_cotejo_salidas_20261204.json`](evidencia_cotejo_salidas_20261204.json) | Cotejo del 04/12 completo: 17 horas, 0 diferencias entre Pronóstico, Operación, Excel, cierre, reporte y asistente; incluye el cambio de jornada y los cierres tardíos de 07 y 23; alertas observadas a las 13 (+5.34 %), 22 (+9.49 %) y 23 (+7.13 %) | en vivo (GET sobre la pila principal) | 2026-12-05 · a537acb + cambios de F7 sin commit — cotejo_salidas.py modificado después de ese commit (--salida y metadatos) | `python entrenamiento/auditoria/cotejo_salidas.py --dia 2026-12-04 --guardar --salida entrenamiento/auditoria/evidencia_cotejo_salidas_20261204.json` | pila principal en 127.0.0.1:8000 (solo GET); Node · ninguna |
| V05 | R2, R3, R4, P7, P9, P11, O1, A1 | [`evidencia_recuperacion_vivo_2a5_20261204.json`](evidencia_recuperacion_vivo_2a5_20261204.json) | Aceptación (2)–(5) sobre la pila principal, pasada final con código 0 y las 8 comprobaciones ok: PD20261204.zip recibido 12:19 GT del 05/12 (una fila por versión), conciliación de 24 h con MAE 6.326 MW (máx. 46.88 MW), historia del 04/12 completada sin nulos, huellas de los 17 reportes, 44 mensajes y 17 cierres del 04/12 sin cambio tras dos cierres posteriores sin nueva descarga; línea de tiempo del PD del 03/12 (404 antes y después del 09:49, ok 12:26, MAE 7.645 MW); corte 20 bajo V0 y V1 del 05/12 _Nota: Cierra la fila pendiente X01 (el id no se reutiliza). La espera arrancó a las 09:51 GT y escribió la pasada final a las 14:06 con 117 consultas GET; conserva las pasadas de 08:24 y 08:31 (código 2, PD aún no publicado). «commit» es el HEAD al escribir el archivo; el script no cambia desde 4eada6e. Durante la espera la pila principal corría la imagen de F7; se reconstruyó con F7b a las 14:11 GT, después de la pasada final._ | en vivo (GET sobre la pila principal) | 2026-12-05 · e6d2a76 (árbol limpio) | `python entrenamiento/auditoria/aceptacion_recuperacion_vivo_2a5.py --esperar --hasta 20:00 --cada 300` | pila principal en 127.0.0.1:8000 (solo GET); docker ps/inspect de solo lectura (opcional) · ninguna |
| V06 | R6, P8, R7 | [`evidencia_libro_invalido_vivo_20261205.json`](evidencia_libro_invalido_vivo_20261205.json) | El AMM sirve WEB04122026.xlsx con contenido del 05/12: queda pendiente/archivo_invalido, sin programa vigente; base temporal _Nota: Reproducible solo mientras el AMM siga sirviendo ese archivo con otra fecha. El tamaño que sirve hoy (7,708,614 bytes) no está en este archivo: es un HEAD de la línea C, confirmado en la revisión; el original (1,712,107 bytes) está en V05._ | en vivo (AMM real, base temporal desechable; sin tocar la pila principal) | 2026-12-05 · a537acb + cambios de F7 sin commit — aceptacion_recuperacion_vivo.py modificado después de ese commit (--salida, --modo, --repeticiones) | `python entrenamiento/auditoria/aceptacion_recuperacion_vivo.py 2026-12-04 --salida entrenamiento/auditoria/evidencia_libro_invalido_vivo_20261205.json --modo 'en vivo (AMM real, base temporal desechable; sin tocar la pila principal)'` | red: AMM · ninguna |
| V07 | P12, R7, R9 | [`evidencia_fuente_inaccesible_20261205.json`](evidencia_fuente_inaccesible_20261205.json) | Red bloqueada con un proxy muerto: error_acceso en ambos tipos, pendiente con intentos 1, 2 y 3 y espera creciente (≈263 s → 581 s → 1182 s) | en vivo (red bloqueada a propósito) | 2026-12-05 · a537acb + cambios de F7 sin commit — aceptacion_recuperacion_vivo.py modificado después de ese commit (--repeticiones no existe en él) | `HTTPS_PROXY=http://127.0.0.1:9 HTTP_PROXY=http://127.0.0.1:9 python entrenamiento/auditoria/aceptacion_recuperacion_vivo.py 2026-12-04 --repeticiones 3 --salida <archivo nuevo> --modo 'en vivo (red bloqueada a propósito)'` | ninguna (la red se bloquea a propósito) · ninguna |
| V08 | A2, A3, O8, O15 | [`evidencia_medianoche_vivo_20261205.json`](evidencia_medianoche_vivo_20261205.json) | Medianoche del 04→05/12: el DEM SNI de 23:00–24:00 llegó tarde, con toda probabilidad en la fuente (faltaba a las 00:05–00:35 y 01:05; a las 02:05 ya estaba consolidado); sin emisión del corte 0; interconexión 0.0 es un valor publicado; corte 19 del 04/12 con 29 objetivos _Nota: Lleva «correccion\_posterior» (revisión de F7): las conclusiones 0 y 2 se reescribieron como hipótesis compatibles con los datos (el 409 rápido no distingue «sin DEM SNI» de un fallo rápido de conexión, y no hubo consultas entre 00:35–01:05 ni 01:05–02:05); los datos crudos no cambiaron._ | en vivo (GET sobre la pila principal) | 2026-12-05 · a537acb + cambios de F7 sin commit — armada por un script de la sesión que no está en el repositorio; los datos son respuestas GET guardadas | `GET de solo lectura sobre la pila principal y la gráfica pública del AMM (ver «comando» y «consultas» en el archivo)` | pila principal (solo GET); red: AMM; docker logs de solo lectura · ninguna |
| V09 | P3, R1, A8, P6 | [`evidencia_compose_limpio_20261205.json`](evidencia_compose_limpio_20261205.json) | Clon limpio de 4eada6e (182 archivos versionados, sin .env, árbol limpio) con un comando: up 23.9 s, todo sano a los 39.7 s; humo de API, tablero, MLflow (tres modelos con alias operativo) y Airflow; cierre de arranque (hora 08) con las cinco etapas ok; desmontaje limpio en 6.1 s; pila principal intacta _Nota: Reemplaza la corrida del mismo día sobre a537acb (159 archivos, sana a los 37.1 s), que llevaba «correccion\_posterior»; esta no la lleva. Era la fila pendiente X06. El registro de servicios de la corrida (no versionado) muestra la importación de MLflow desde el clon: «AMM / mediana: importada» y «Pulso-Asistente: 12 corridas de evaluación (12 nuevas)»._ | en vivo (pila desechable, clon limpio, WhatsApp simulado) | 2026-12-05 · 4eada6e (árbol limpio) | `python entrenamiento/auditoria/pila_desechable.py --carpeta <carpeta temporal nueva> --proyecto pulso-f7 --puertos 200 --esperar-cierre si` | Docker; red: AMM y Open-Meteo · ninguna |
| V10 | R2, A6, P10, O12, O13, A8, A3, A4, R9 | [`evidencia_reinicio_umd_vivo_20261205.json`](evidencia_reinicio_umd_vivo_20261205.json) | Pila desechable del clon limpio de 4eada6e: reinicio real de pulso (sano a los 7.2 s) con el programa del 06/12 pendiente (sigue pendiente, misma cola y origen); UMD marcada en 08 y 09 sobrevive al reinicio y sale en el reporte de 09; asistente sin clave en plantilla mientras el cierre sigue; el cierre de 09 necesitó 2 intentos de observar y alertó con +5.88 % (mensajes simulados) _Nota: La UMD marcada (MAG-B1) es una unidad de prueba elegida por el script, no la UMD real. Reemplaza la corrida del mismo día sobre a537acb (marcas en 07 y 08)._ | en vivo (pila desechable, clon limpio, WhatsApp simulado) | 2026-12-05 · 4eada6e (árbol limpio) | `python entrenamiento/auditoria/pila_desechable.py --carpeta <carpeta temporal nueva> --proyecto pulso-f7 --puertos 200 --esperar-cierre si` | Docker; red: AMM y Open-Meteo · ninguna |
| V11 | O10 | [`openrouter_modelos.json`](openrouter_modelos.json) | Lista pública de OpenRouter: los dos modelos existen, aceptan herramientas y no expiran; precios usados como caché _Nota: «modo» agregado en F7 (línea F; una línea en 4eada6e); ninguna cifra cambió: son las de d8f2093 (04/12). No prueba la disponibilidad en una cuenta concreta._ | en vivo (lista pública de OpenRouter, sin clave) | 2026-12-04 · 4eada6e (commit que lo versionó; el archivo no trae «commit») | `python entrenamiento/auditoria/openrouter_modelos.py` | red: openrouter.ai (lista pública) · ninguna |
| V12 | P5, P14, O10, O11 | [`evaluacion_llm_real_v1_linea_base.json`](evaluacion_llm_real_v1_linea_base.json) | Ronda v1 (línea base, commit d8f2093): gpt-4.1-mini 0.6, claude-haiku-4.5 0.8 _Nota: «modo» «real» = llamadas reales a OpenRouter (no histórico del AMM)._ | real | 2026-12-04 · d8f2093 | `python entrenamiento/evaluar_llm.py --modo real   (en el commit de la ronda; el archivo conserva la ronda)` | red: OpenRouter · OPENROUTER_API_KEY (costo de centavos) |
| V13 | P5, P14, O10, O11 | [`evaluacion_llm_real_v2_intermedia.json`](evaluacion_llm_real_v2_intermedia.json) | Ronda v2 (correcciones sin la garantía del spot): 1.0 / 0.9 _Nota: «modo» «real» = llamadas reales a OpenRouter (no histórico del AMM)._ | real | 2026-12-04 · 5119f87 | `python entrenamiento/evaluar_llm.py --modo real   (en el commit de la ronda)` | red: OpenRouter · OPENROUTER_API_KEY (costo de centavos) |
| V14 | P5, P14, O10, O11 | [`evaluacion_llm_real_control_v2_intermedia.json`](evaluacion_llm_real_control_v2_intermedia.json) | Ronda v2, conjunto de control: 0.9 / 1.0 _Nota: «modo» «real» = llamadas reales a OpenRouter (no histórico del AMM)._ | real | 2026-12-04 · 5119f87 | `python entrenamiento/evaluar_llm.py --modo real --preguntas entrenamiento/preguntas_llm_control.json   (en el commit de la ronda)` | red: OpenRouter · OPENROUTER_API_KEY (costo de centavos) |
| V15 | P5, P14, O10, O11, A9 | [`evaluacion_llm_real.json`](evaluacion_llm_real.json) | Ronda final: 1.0 / 1.0. El cambio al alterno y la caída de ambos se fuerzan localmente, sin llamar al principal _Nota: «modo» «real» = llamadas reales a OpenRouter (no histórico del AMM)._ | real | 2026-12-04 · 5119f87 | `python entrenamiento/evaluar_llm.py --modo real` | red: OpenRouter · OPENROUTER_API_KEY (costo de centavos) |
| V16 | P5, P14, O10, O11 | [`evaluacion_llm_real_control.json`](evaluacion_llm_real_control.json) | Ronda final, conjunto de control: 0.9 / 1.0 _Nota: «modo» «real» = llamadas reales a OpenRouter (no histórico del AMM)._ | real | 2026-12-04 · 5119f87 | `python entrenamiento/evaluar_llm.py --modo real --preguntas entrenamiento/preguntas_llm_control.json` | red: OpenRouter · OPENROUTER_API_KEY (costo de centavos) |
| V17 | P5, P13, P14 | MLflow «Pulso-Asistente», corridas con tag modo=real | 10 corridas reales importadas con tag ronda (v1_linea_base, v2_intermedia, final) y conjunto (principal, control); exactitud final 1.0 / 1.0 | tag de MLflow; real (OpenRouter real) | 2026-12-04 · d8f2093 y 5119f87 (los de cada evidencia) | `docker compose up -d --build   (importa); para volver a medir: python entrenamiento/evaluar_llm.py --modo real` | Docker para ver; red OpenRouter para volver a medir · OPENROUTER_API_KEY solo para volver a medir |
| V18 | A9, O12 | [`evidencia_respaldo_llm_vivo_20261205.json`](evidencia_respaldo_llm_vivo_20261205.json) | Fallo real del principal contra OpenRouter: id inexistente → alterno claude-haiku-4.5 (motivo «error», HTTP 400); espera agotada (0.05 s en el principal) → alterno; ambos ids inválidos → plantilla con las cifras del servicio. 3 de 3 correctos; gastado US$ 0.0158 _Nota: La clave nunca se escribe (enmascarada en registros y evidencia). Base SQLite temporal con el estado fijo simulado del 29/11; sin WhatsApp. Un id inválido llega como HTTP 400 y se clasifica «error», no «indisponible»: el cambio al alterno ocurre igual._ | en vivo (OpenRouter real; base SQLite temporal con el estado fijo simulado del 29/11/2026; sin WhatsApp) | 2026-12-05 · a537acb + 30 archivo(s) sin commit (ver «sin_commit» en el archivo) | `PYTHONIOENCODING=utf-8 .venv/Scripts/python.exe entrenamiento/auditoria/respaldo_llm_vivo.py` | red: OpenRouter · OPENROUTER_API_KEY (≈US$ 0.016; tope previo 0.032 ≤ 0.05) |

## 4. Pendiente

| id | requisitos | qué falta | archivo esperado | comando exacto | conectividad · credenciales |
|---|---|---|---|---|---|
| X05 | A2 | Confirmar en otra medianoche cuándo publica el AMM el DEM SNI de la hora 24 (opcional; una sola medianoche observada) | (sondeo de otra medianoche) | `curl -s -A Pulso-Demanda/1.0 "https://wl12.amm.org.gt/GraficaPW/graficaAreaScada?dt=05/12/2026"   (cada 5 min de 00:00 a 02:30 GT, guardando cada respuesta)` | red: AMM · ninguna |

## 5. Requisitos

| id | requisito |
|---|---|
| A1 | §7 Jornada con cambio de programa |
| A2 | §7 Medianoche |
| A3 | §7 Fuentes tardías |
| A4 | §7 Umbral exacto y superado (±5 % exacto no es alerta) |
| A5 | §7 Segundo intento del mismo cierre |
| A6 | §7 Persistencia de la UMD |
| A7 | §7 Excel |
| A8 | §7 Operación sin pestaña abierta |
| A9 | §7 Fallo del LLM principal |
| A10 | §7 Documentar qué pruebas requieren conectividad o credenciales |
| A11 | §7 Modo histórico explícito sin credenciales |
| R1 | §7 Recuperación (1): arranque vacío, programa y posdespacho publicados, origen, huellas y 24 h |
| R2 | §7 Recuperación (2): archivo aún no publicado, DEM SNI en vivo, reinicio y búsqueda pendiente |
| R3 | §7 Recuperación (3): archivo que aparece, conciliación repetida, una copia por versión y un reporte por destinatario |
| R4 | §7 Recuperación (4): revisión del programa, versión anterior y sus emisiones consultables |
| R5 | §7 Recuperación (5): mismo DEM SNI en ambas pestañas, API, Excel y reporte (cambio de jornada y cierre tardío) |
| R6 | §7 Portal con fecha errónea o sin la hoja esperada conserva el estado pendiente |
| R7 | §2 Distinguir «aún sin publicación», «error de acceso» y «archivo inválido» |
| R8 | §2 Posdespacho republicado es una versión nueva |
| R9 | §2 Cola persistente con reintentos espaciados y crecientes |
| P1 | Paso 6 Pruebas unitarias y de integración |
| P2 | Paso 6 Reproducción de extremo a extremo |
| P3 | Paso 6 / §7 Arranque documentado de Compose desde un clon limpio |
| P4 | Paso 6 Tres predictores evaluados por separado en MLflow |
| P5 | Paso 6 Dos LLM evaluados por separado en MLflow, simulado aparte de real |
| P6 | Paso 6 Descarga real con fecha publicada y almacenamiento vacío |
| P7 | Paso 6 Archivo pendiente que luego aparece |
| P8 | Paso 6 Libro inválido |
| P9 | Paso 6 Revisión |
| P10 | Paso 6 Reinicio |
| P11 | Paso 6 Posdespacho tardío completa el histórico y preserva el reporte enviado |
| P12 | Paso 6 Fuente inaccesible: limitación y reintento pendiente |
| P13 | Paso 6 Pruebas simuladas identificadas aparte de la evidencia en vivo |
| P14 | Paso 6 Conservar las métricas realmente obtenidas |
| M1 | §3 Sin información posterior al corte |
| M2 | §3 Integridad del histórico (8,808 h) |
| M3 | §3 MAE de referencia (Ridge 29.19, SARIMAX 45.90, LightGBM 41.79, AMM 48.89) |
| O1 | §2 La conciliación no dispara otro WhatsApp |
| O3 | §5 Aviso anticipado sin repetir |
| O4 | §5 Reporte también dentro del margen; UMD «pendiente de selección» |
| O5 | §5 WhatsApp: simulación, aceptación del proveedor y entrega confirmada |
| O6 | §5 Reintento por etapa sin duplicar cierres, emisiones ni mensajes |
| O7 | §3 Recalcular al llegar una versión nueva del programa de mañana |
| O8 | §3 A las 00:00 se emiten 48 objetivos; a las 19:00, 29 |
| O9 | §6 Asistente: última hora cerrada, intervalo y fuente, mismas cifras que el tablero |
| O10 | §6 Disponibilidad y soporte de herramientas de los modelos |
| O11 | §6 Registro de modelo efectivo, motivo del cambio, latencia y costo |
| O12 | §6 Ambos LLM caídos: plantilla con los datos del servicio |
| O13 | §6 Tablero, pronóstico y reporte siguen sin el LLM |
| O14 | §4 Captura guardada y datos del servicio rotulados aparte |
| O15 | §2 Un dato ausente queda pendiente |
