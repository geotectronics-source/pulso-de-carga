"""Prueba EN VIVO del cierre horario (F4): fuentes reales (AMM y Open-Meteo), WhatsApp simulado.

No es prueba unitaria: usa la red. Levanta el servicio Pulso con uvicorn en 127.0.0.1 (puerto libre,
lifespan completo, base SQLite nueva en un directorio temporal) y ejecuta las cinco etapas del
cierre de la última hora cerrada de Guatemala con el cliente real de Airflow
(airflow/dags/pulso_cliente.py, HTTP de verdad contra el servicio). Imita las reglas del DAG:
un 409 (insumo pendiente) o un fallo transitorio se reintenta hasta --intentos veces cada --espera s;
al agotarlos se registra la incidencia; recuperar y pronosticar no bloquean el reporte.

Entorno forzado: WA_ENABLED=false (destinatarios «simulado:…», sin salir a Meta),
PULSO_CIERRE_INTERNO=false y AMM_RECUPERACION=false (sin trabajador de fondo: la etapa recuperar
ejecuta el ciclo de recuperación una vez, igual que Airflow a las HH:05). Cuenta cada consulta
externa (amm_fuentes.http_get, operacion.get y pronostico_vivo.get) y corta en --limite.

Uso: .venv/Scripts/python.exe entrenamiento/auditoria/cierre_vivo.py [--hora AAAA-MM-DDTHH]
       [--dir DIRECTORIO_TEMPORAL] [--espera 120] [--intentos 3] [--limite 30] [--db BASE_EXISTENTE]
       [--salida ARCHIVO]
Escribe evidencia_cierre_vivo.json junto a este script, u otro archivo con --salida (con fecha, para
no sobrescribir la evidencia de otra fase) ("modo": "en vivo …"). Con --db (la base de
una corrida anterior) es el SEGUNDO INTENTO del mismo cierre tras reiniciar el servicio (proceso
nuevo): se agrega a la evidencia existente bajo "segundo_intento" con los conteos antes y después.
Sin --db no reemplaza un archivo de evidencia que ya existe (p. ej. el de F4) salvo con --sobrescribir.
La evidencia lleva modo, generado, commit, sin_commit (archivos con cambios sin commit) y comando."""
import argparse
import json
import os
import socket
import sys
import tempfile
import threading
import time
from datetime import datetime
from pathlib import Path
from urllib.parse import urlsplit
from urllib.request import urlopen

from metadatos_git import comando_relativo, commit_corto, sin_commit   # misma carpeta que este script

ROOT = Path(__file__).resolve().parents[2]
SALIDA = Path(__file__).with_name("evidencia_cierre_vivo.json")
MODO = "en vivo (AMM y Open-Meteo reales; WhatsApp simulado)"


def puerto_libre():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--hora", help="AAAA-MM-DDTHH (por defecto, la última hora cerrada en GT)")
    ap.add_argument("--dir", help="directorio para la base temporal (por defecto, uno nuevo del sistema)")
    ap.add_argument("--espera", type=float, default=120, help="s entre reintentos ante 409 (por defecto 120)")
    ap.add_argument("--intentos", type=int, default=3, help="reintentos ante 409 o fallo transitorio")
    ap.add_argument("--limite", type=int, default=30, help="máximo de consultas externas")
    ap.add_argument("--db", help="base de una corrida anterior: segundo intento del mismo cierre")
    ap.add_argument("--salida", help=f"archivo de evidencia (por omisión, {SALIDA.name} junto a este script)")
    ap.add_argument("--sobrescribir", action="store_true",
                    help="sin --db, reemplazar el archivo de evidencia si ya existe (por omisión no se toca)")
    args = ap.parse_args()
    salida = Path(args.salida).resolve() if args.salida else SALIDA
    if not args.db and salida.exists() and not args.sobrescribir:
        raise SystemExit(f"{salida.name} ya existe y puede ser la evidencia de otra fase: use --salida con un archivo "
                         "nuevo (con fecha) o --sobrescribir. No se consultó ninguna fuente.")

    if args.db:
        db = Path(args.db).resolve()
        if not db.exists():
            raise SystemExit("--db debe ser la base de una corrida anterior")
    else:
        carpeta = Path(args.dir or tempfile.mkdtemp(prefix="pulso_cierre_vivo_"))
        carpeta.mkdir(parents=True, exist_ok=True)
        db = (carpeta / f"cierre_vivo_{datetime.now().strftime('%Y%m%d_%H%M%S')}.db").resolve()
    port = puerto_libre()
    os.environ.update(DB_PATH=str(db), WA_ENABLED="false", PULSO_CIERRE_INTERNO="false", AMM_RECUPERACION="false",
                      PULSO_URL=f"http://127.0.0.1:{port}", PULSO_TIMEOUT="300")
    for k in ("WA_COORDINADORES", "WA_GERENTES", "WA_RECIPIENTS"):
        os.environ.pop(k, None)
    sys.path[:0] = [str(ROOT), str(ROOT / "airflow" / "dags")]
    import uvicorn
    import amm_fuentes as af
    import operacion
    import pronostico_vivo as pv
    import service
    import pulso_cliente as pc
    from horizon import GT
    assert service.DB == db and not service.enabled()

    consultas, candado = [], threading.Lock()

    def contar(nombre, real):
        def envoltura(url, *a, **k):
            with candado:
                if len(consultas) >= args.limite:
                    raise OSError(f"límite de {args.limite} consultas externas de la prueba alcanzado")
                consultas.append(dict(momento=datetime.now(GT).isoformat(timespec="seconds"), via=nombre,
                                      host=urlsplit(url).hostname, ruta=urlsplit(url).path))
            return real(url, *a, **k)
        return envoltura
    af.http_get = contar("amm_fuentes.http_get", af.http_get)
    pv.get = contar("pronostico_vivo.get", pv.get)
    operacion.get = contar("operacion.get", operacion.get)

    servidor = uvicorn.Server(uvicorn.Config(service.app, host="127.0.0.1", port=port, log_level="warning", lifespan="on"))
    hilo = threading.Thread(target=servidor.run, name="pulso-uvicorn", daemon=True)
    hilo.start()
    while not servidor.started:
        if not hilo.is_alive():
            raise SystemExit("El servicio no arrancó")
        time.sleep(.1)

    def conteos():
        with service.connect() as cx:
            return {t: cx.execute(f"SELECT count(*) FROM {t}").fetchone()[0]
                    for t in ("cierre", "reporte", "mensajes", "aviso", "live_issue", "cierre_incidencia", "amm_archivo")}
    antes = conteos()
    inicio = datetime.now(GT)
    hora = args.hora or pc.hora_de_cierre(inicio)
    if args.db and salida.exists():
        hora = args.hora or json.loads(salida.read_text(encoding="utf-8"))["hora"]
    print(f"Servicio en 127.0.0.1:{port} · cierre {hora} · ejecución {inicio:%Y-%m-%d %H:%M:%S} GT", flush=True)
    etapas, detenido = {}, None
    for etapa in pc.ETAPAS:
        if detenido:
            etapas[etapa] = dict(estado_tarea="upstream_failed", motivo=detenido)
            continue
        intentos = []
        for n in range(args.intentos + 1):
            t = datetime.now(GT).isoformat(timespec="seconds")
            try:
                r = pc.ejecutar_etapa(etapa, hora)
                intentos.append(dict(momento=t, http=200, estado=r["estado"]))
                etapas[etapa] = dict(estado_tarea="success", intentos=intentos, respuesta=r)
                print(f"  {etapa}: {r['estado']}", flush=True)
                break
            except (pc.Pendiente, pc.Transitorio, pc.Rechazado) as exc:
                intentos.append(dict(momento=t, resultado=type(exc).__name__, mensaje=str(exc)[:400],
                                     faltan=getattr(exc, "faltan", None)))
                print(f"  {etapa}: {type(exc).__name__} · {str(exc)[:160]}", flush=True)
                if isinstance(exc, pc.Rechazado) or n == args.intentos:
                    pc.registrar_incidencia(etapa, hora, str(exc))
                    etapas[etapa] = dict(estado_tarea="failed", intentos=intentos)
                    if etapa not in ("recuperar", "pronosticar"):
                        detenido = f"{etapa} no terminó"
                    break
                time.sleep(args.espera)

    def leer(ruta):
        with urlopen(f"http://127.0.0.1:{port}{ruta}", timeout=300) as r:
            return json.load(r)
    dia = hora[:10]
    estado = leer(f"/api/cierre/{hora}")
    mensajes = [m for m in leer(f"/api/mensajes?dia={dia}") if m["hora"] == int(hora[11:13])]
    operacion_api = leer(f"/api/operacion/{dia}")
    with service.connect() as cx:
        fila = cx.execute("SELECT payload FROM live_run WHERE day=?", (dia,)).fetchone()
        emisiones = [dict(r) for r in cx.execute("SELECT day,cut,issued,json_extract(event,'$.version') AS version_manana "
                                                 "FROM live_issue ORDER BY day,cut,issued")]
    h = int(hora[11:13])
    live = json.loads(fila[0]) if fila else None
    valores = (estado.get("cierre") or {}).get("valores") or {}
    reporte = estado.get("reporte") or {}
    comparacion = dict(
        cierre=valores.get("demanda_local_observada"),
        reporte=((reporte.get("valores") or {}).get("campos") or {}).get("demanda_local_observada"),
        api_operacion=(operacion_api.get("scada") or [{}] * 24)[h].get("real"),
        pronostico_live_run=(live["readings"][h]["actual"] if live and h < len(live["readings"]) else None),
        whatsapp_simulado=all(f"1) Demanda local observada: {valores.get('demanda_local_observada'):,.1f} MW" in m["texto"]
                              for m in mensajes if m["tipo"] == "reporte") if valores else False)
    despues = conteos()
    servidor.should_exit = True
    hilo.join(timeout=30)

    if args.db:
        previa = json.loads(salida.read_text(encoding="utf-8")) if salida.exists() else {}
        if previa.get("hora") != hora:
            raise SystemExit("La evidencia existente es de otro cierre")
        previa["segundo_intento"] = dict(
            descripcion="mismo cierre, misma base, servicio reiniciado (proceso nuevo); cliente real de Airflow",
            ejecucion_inicio=inicio.isoformat(timespec="seconds"),
            etapas={e: [f"{i['momento'][11:19]} {i.get('estado') or i.get('resultado')}" for i in x.get("intentos", [])]
                    for e, x in etapas.items()},
            estado_servicio={e: {k: x.get(k) for k in ("estado", "intentos")} for e, x in estado["etapas"].items()},
            conteos_antes=antes, conteos_despues=despues, sin_duplicados=antes == despues,
            reporte_identico=reporte.get("texto") == previa.get("reporte_texto"),
            dem_sni_misma_hora=comparacion,
            consultas_externas=dict(total=len(consultas), detalle=consultas))
        salida.write_text(json.dumps(previa, ensure_ascii=False, indent=1, default=str) + "\n", encoding="utf-8")
        print(json.dumps(previa["segundo_intento"]["etapas"], ensure_ascii=False), antes == despues, len(consultas))
        return

    evidencia = dict(
        modo=MODO,
        generado=datetime.now(GT).isoformat(timespec="seconds"),
        commit=commit_corto(ROOT), sin_commit=sin_commit(ROOT),
        comando=comando_relativo(ROOT, "entrenamiento/auditoria/cierre_vivo.py"),
        hora=hora, intervalo=estado.get("intervalo"), ejecucion_inicio=inicio.isoformat(timespec="seconds"),
        servicio=dict(transporte="uvicorn en 127.0.0.1 (HTTP real) + cliente pulso_cliente sin parchear",
                      base=f"temporal ({db.name})", WA_ENABLED="false", AMM_RECUPERACION="false",
                      PULSO_CIERRE_INTERNO="false"),
        etapas=etapas,
        estado_servicio={e: {k: x.get(k) for k in ("estado", "intentos", "actualizado")} for e, x in estado["etapas"].items()},
        reporte_texto=reporte.get("texto"),
        reporte_tardio=bool(reporte.get("tardio")) if reporte else None,
        campos=(reporte.get("valores") or {}).get("campos"),
        fuentes=(reporte.get("valores") or {}).get("fuentes"),
        alerta=(reporte.get("valores") or {}).get("alerta"),
        anticipado=(reporte.get("valores") or {}).get("anticipado"),
        avisos=estado.get("avisos"),
        mensajes=[{k: m[k] for k in ("tipo", "destinatario", "grupo", "estado", "texto")} for m in mensajes],
        incidencias=estado.get("incidencias"),
        emisiones=emisiones,
        dem_sni_misma_hora=comparacion,
        consultas_externas=dict(total=len(consultas), limite=args.limite, detalle=consultas),
    )
    salida.parent.mkdir(parents=True, exist_ok=True)
    salida.write_text(json.dumps(evidencia, ensure_ascii=False, indent=1, default=str) + "\n", encoding="utf-8")
    print(json.dumps(dict(hora=hora, etapas={e: x.get("estado_tarea") for e, x in etapas.items()},
                          consultas=len(consultas), dem_sni=comparacion), ensure_ascii=False))
    print(reporte.get("texto") or "(sin reporte)")
    try:
        print(f"Evidencia: {salida.relative_to(ROOT)}")
    except ValueError:
        print(f"Evidencia: {salida}")


if __name__ == "__main__":
    main()
