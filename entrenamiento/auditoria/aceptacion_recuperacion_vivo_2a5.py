"""Aceptación (2)–(5) de la recuperación EN VIVO sobre la pila principal (solo GET; no escribe en el servicio).

Compara el estado del servicio contra una línea base tomada ANTES de que el AMM publique el
posdespacho de --dia (por omisión 2026-12-04, PD20261204.zip): reportes, mensajes y cierres
congelados de ese día. La línea base se incrusta completa en la evidencia (--linea-base la toma de
un archivo; sin él se reutiliza la incrustada en la evidencia anterior), así que la evidencia no
depende de archivos temporales.

Comprobaciones (cada una con «ok» y su detalle):
  posdespacho_publicado     /api/amm/archivos/{dia} ya tiene el posdespacho del día.
  una_fila_por_version      una sola fila amm_archivo por (tipo, clase, versión) y por sha256; los
                            programas de la línea base siguen iguales; sin filas nuevas tras los ciclos.
  conciliacion_24h          /api/amm/conciliacion/{dia}: 24 horas, MAE y máximo |dif| presentes.
  historia_completada       la serie real del posdespacho (lectura.horas, la que usa real_amm como
                            respaldo del histórico) tiene 24 valores y coincide con la conciliación.
  huellas_sin_cambio        sha256 de /api/reportes/{dia}, /api/mensajes?dia={dia} y cada
                            /api/cierre/{dia}THH igual a la línea base (aceptación 3: el posdespacho
                            tardío no duplica ni altera lo enviado; «preserva el reporte enviado»).
  ciclos_posteriores        al menos dos cierres horarios con etapa «recuperar» posterior a la
                            primera recepción del posdespacho (solo con --esperar).
  linea_tiempo_anterior     aceptación (2): el posdespacho de --dia-anterior (PD20261203.zip) dio 404
                            antes y después de la recreación de contenedores (--reinicio, 09:49 GT) y
                            se descargó después; una sola versión y conciliación de 24 h.
  version_anterior_consultable  aceptación (4): /api/pronostico/{dia} conserva en next_plans las
                            versiones V0 y V1 del programa de mañana y en next_issues sus emisiones del
                            corte --corte (20).

Modos:
  --ahora                         una pasada (si el posdespacho aún no está, lo registra como pendiente).
  --esperar --hasta HH:MM [--cada 300]
                                  consulta /api/amm/archivos/{dia} cada --cada s hasta que aparezca
                                  el posdespacho, espera dos ciclos horarios de recuperación más y
                                  comprueba. --hasta es hora de Guatemala de hoy.

Uso:
  .venv/Scripts/python.exe entrenamiento/auditoria/aceptacion_recuperacion_vivo_2a5.py --ahora
      [--base URL] [--dia AAAA-MM-DD] [--linea-base ARCHIVO] [--salida ARCHIVO] [--sin-docker]
  .venv/Scripts/python.exe entrenamiento/auditoria/aceptacion_recuperacion_vivo_2a5.py --esperar --hasta 16:30 --cada 300

Con --sin-docker no consulta «docker inspect» (solo lectura) para la hora de creación de los
contenedores de la pila. Escribe evidencia_recuperacion_vivo_2a5_{AAAAMMDD}.json junto a este
script (o --salida); cada corrida conserva el resumen de las anteriores en «pasadas».
Salida: 0 todo ok, 1 alguna diferencia, 2 posdespacho (o los dos ciclos) aún pendiente al terminar,
3 error de infraestructura (servicio inaccesible o sin línea base).
"""
import argparse
import hashlib
import json
import shlex
import subprocess
import sys
import time
import urllib.error
import urllib.request
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from metadatos_git import sin_commit   # misma carpeta que este script

GT = timezone(timedelta(hours=-6))          # Guatemala, sin horario de verano
AQUI = Path(__file__).resolve().parent
RAIZ = AQUI.parents[1]
MODO = "en vivo (GET sobre la pila principal)"
PROYECTO = "pulso-de-carga"


# --------------------------------------------------------------------------- utilidades
def huella(obj) -> str:
    """Misma forma que la línea base: sha256 de json.dumps(sort_keys=True, ensure_ascii=False)."""
    return hashlib.sha256(json.dumps(obj, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def ahora() -> datetime:
    return datetime.now(GT)


def iso(t: datetime) -> str:
    return t.isoformat(timespec="seconds")


def commit() -> str | None:
    try:
        return subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=RAIZ, capture_output=True,
                              text=True, timeout=15).stdout.strip() or None
    except (OSError, subprocess.SubprocessError):
        return None


def relativa(arg: str) -> str:
    """Rutas absolutas del comando sin datos personales: relativas al repositorio o solo el nombre."""
    p = Path(arg)
    if not p.is_absolute():
        return arg
    try:
        return p.resolve().relative_to(RAIZ).as_posix()
    except ValueError:
        return f"<temporal>/{p.name}"


def comando(argv) -> str:
    return " ".join([".venv/Scripts/python.exe", "entrenamiento/auditoria/" + Path(__file__).name]
                    + [shlex.quote(relativa(a)) for a in argv])


class Cliente:
    """Solo GET. Registra cada consulta (ruta, código, momento)."""

    def __init__(self, base: str, timeout: float):
        self.base, self.timeout, self.consultas = base.rstrip("/"), timeout, []

    def get(self, ruta: str, obligatorio: bool = True):
        req = urllib.request.Request(self.base + ruta, method="GET", headers={"Accept": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as r:
                datos = json.load(r)
            self.consultas.append(dict(ruta=ruta, http=200))
            return datos
        except urllib.error.HTTPError as e:
            self.consultas.append(dict(ruta=ruta, http=e.code))
            if obligatorio:
                raise
            return None


def contenedores() -> dict:
    """docker inspect (solo lectura) de los contenedores de la pila: creación e inicio en GT."""
    try:
        ids = subprocess.run(["docker", "ps", "-aq", "--filter", f"label=com.docker.compose.project={PROYECTO}"],
                             capture_output=True, text=True, timeout=30).stdout.split()
        if not ids:
            return dict(disponible=False, motivo="sin contenedores de la pila")
        fmt = '{{.Name}}|{{.Created}}|{{.State.StartedAt}}'
        salida = subprocess.run(["docker", "inspect", "--format", fmt, *ids], capture_output=True, text=True,
                                timeout=30).stdout.split()
    except (OSError, subprocess.SubprocessError) as e:
        return dict(disponible=False, motivo=str(e)[:200])

    def gt(s):
        try:
            return iso(datetime.fromisoformat(s[:19] + "+00:00").astimezone(GT))
        except ValueError:
            return s
    out = {}
    for linea in salida:
        nombre, creado, iniciado = linea.split("|")
        out[nombre.lstrip("/")] = dict(creado=gt(creado), iniciado=gt(iniciado))
    return dict(disponible=True, contenedores=dict(sorted(out.items())))


# --------------------------------------------------------------------------- comprobaciones
def posdespachos(arch: dict) -> list:
    return [a for a in arch.get("archivos", []) if a["tipo"] == "posdespacho"]


def resumen_archivo(a: dict) -> dict:
    return {k: a.get(k) for k in ("id", "tipo", "nombre", "clase", "version", "sha256", "bytes", "last_modified",
                                  "primera_recepcion", "consultado", "vigente")}


def una_fila_por_version(arch: dict, base_arch: dict, ids_al_detectar) -> dict:
    filas = arch.get("archivos", [])
    claves = [(a["tipo"], a["clase"], a["version"]) for a in filas]
    shas = [(a["tipo"], a["sha256"]) for a in filas]
    dup_v = sorted({str(k) for k in claves if claves.count(k) > 1})
    dup_s = sorted({s for t, s in shas if shas.count((t, s)) > 1})
    previos = {a["id"]: (a["nombre"], a["sha256"], a["version"]) for a in base_arch.get("archivos", [])}
    actuales = {a["id"]: (a["nombre"], a["sha256"], a["version"]) for a in filas}
    cambiados = sorted(i for i, v in previos.items() if actuales.get(i) != v)
    ids = sorted(actuales)
    nuevos_tras_ciclos = sorted(set(ids) - set(ids_al_detectar)) if ids_al_detectar is not None else None
    ok = not dup_v and not dup_s and not cambiados and not nuevos_tras_ciclos
    return dict(ok=ok, filas=[resumen_archivo(a) for a in filas], duplicadas_por_version=dup_v,
                duplicadas_por_sha256=dup_s, filas_linea_base_alteradas=cambiados,
                ids_al_detectar=ids_al_detectar, ids_ahora=ids, filas_nuevas_tras_ciclos=nuevos_tras_ciclos)


def conciliacion_24h(conc: dict) -> dict:
    vers = conc.get("versiones", [])
    detalle = [dict(nombre=v["nombre"], version=v["version"], sha256_posdespacho=v["sha256_posdespacho"],
                    primera_recepcion=v["primera_recepcion"], horas=len(v["horas"]),
                    horas_observadas=v["horas_observadas"], mae_mw=v["mae_mw"], max_abs_mw=v["max_abs_mw"])
               for v in vers]
    ok = bool(vers) and all(d["horas"] == 24 and d["mae_mw"] is not None and d["max_abs_mw"] is not None
                            for d in detalle)
    return dict(ok=ok, definicion=conc.get("definicion"), versiones=detalle,
                horas=[{k: h[k] for k in ("hora", "observado_dem_sni", "posdespacho", "diferencia", "fuente")}
                       for h in (vers[-1]["horas"] if vers else [])])


def historia_completada(arch: dict, conc: dict) -> dict:
    pd = posdespachos(arch)
    if not pd:
        return dict(ok=False, motivo="sin posdespacho")
    serie = (pd[-1].get("lectura") or {}).get("horas") or []
    vers = conc.get("versiones", [])
    conc_serie = [h["posdespacho"] for h in vers[-1]["horas"]] if vers else []
    completa = len(serie) == 24 and all(v is not None for v in serie)
    coincide = bool(conc_serie) and len(conc_serie) == len(serie) and all(
        abs(a - b) < 1e-6 for a, b in zip(serie, conc_serie))
    return dict(ok=completa and coincide, fuente="/api/amm/archivos lectura.horas del posdespacho vigente "
                "(amm_recuperacion.real_amm: respaldo de la serie real cuando history_actual.json no tiene la fecha)",
                horas=len(serie), sin_nulos=completa, coincide_con_conciliacion=coincide,
                columna=(pd[-1].get("lectura") or {}).get("columna_demanda_sni"),
                n_intervalos=(pd[-1].get("lectura") or {}).get("n_intervalos"), serie_mw=serie)


def huellas_sin_cambio(cli: Cliente, dia: str, base: dict) -> dict:
    rep = cli.get(f"/api/reportes/{dia}")
    men = cli.get(f"/api/mensajes?dia={dia}")
    cierres = {int(h): cli.get(f"/api/cierre/{dia}T{int(h):02d}") for h in base["cierres"]}
    actual = dict(reportes=huella(rep), mensajes=huella(men), cierres=huella(cierres))
    por_hora = {}
    for h, previo in base["cierres"].items():
        ahora_h = cierres[int(h)]
        distintas = sorted(k for k in set(previo) | set(ahora_h) if huella(previo.get(k)) != huella(ahora_h.get(k)))
        por_hora[f"{int(h):02d}"] = dict(sha256_antes=huella(previo), sha256_ahora=huella(ahora_h),
                                         igual=not distintas, claves_distintas=distintas)
    iguales = {k: actual[k] == base["huellas"][k] for k in actual}
    return dict(ok=all(iguales.values()) and all(v["igual"] for v in por_hora.values()),
                forma="sha256(json.dumps(respuesta, sort_keys=True, ensure_ascii=False))",
                antes=base["huellas"], ahora=actual, iguales=iguales,
                conteos=dict(reportes=len(rep), mensajes=len(men), cierres=len(cierres),
                             reportes_antes=len(base["reportes"]), mensajes_antes=len(base["mensajes"])),
                mensajes_por_estado=_por_estado(men), cierres_por_hora=por_hora)


def _por_estado(mensajes) -> dict:
    out = {}
    for m in mensajes:
        out[m.get("estado")] = out.get(m.get("estado"), 0) + 1
    return dict(sorted(out.items(), key=lambda kv: str(kv[0])))


def ciclos_posteriores(cli: Cliente, desde: str | None, hasta: datetime) -> dict:
    """Cierres horarios cuya etapa «recuperar» corrió después de la primera recepción del posdespacho."""
    if not desde:
        return dict(ok=False, ciclos=[], motivo="sin posdespacho")
    t0 = datetime.fromisoformat(desde)
    hora = t0.replace(minute=0, second=0, microsecond=0) - timedelta(hours=1)   # el cierre de HH:05 es de HH-1
    ciclos, descarga = [], None
    while hora + timedelta(hours=1) <= hasta:
        clave = hora.strftime("%Y-%m-%dT%H")
        c = cli.get(f"/api/cierre/{clave}", obligatorio=False) or {}
        rec = (c.get("etapas") or {}).get("recuperar") or {}
        act = rec.get("actualizado")
        empezo = (rec.get("detalle") or {}).get("inicio") or act      # el ciclo debe EMPEZAR después
        nuevas = (rec.get("detalle") or {}).get("nuevas_versiones") or []
        if any("PD" in json.dumps(n) for n in nuevas):
            descarga = dict(cierre=clave, nuevas_versiones=nuevas, actualizado=act)
        elif empezo and datetime.fromisoformat(empezo) > t0 and rec.get("estado") == "ok":
            ciclos.append(dict(cierre=clave, recuperar=act, procesados=(rec.get("detalle") or {}).get("procesados"),
                               descargados=(rec.get("detalle") or {}).get("descargados"),
                               nuevas_versiones=nuevas))
        hora += timedelta(hours=1)
    return dict(ok=len(ciclos) >= 2, primera_recepcion=desde, ciclos=ciclos, descarga_en_cierre=descarga)


def linea_tiempo_anterior(cli: Cliente, dia_ant: str, reinicio: str) -> dict:
    arch = cli.get(f"/api/amm/archivos/{dia_ant}")
    conc = cli.get(f"/api/amm/conciliacion/{dia_ant}")
    pd = posdespachos(arch)
    intentos = sorted((i for i in arch.get("intentos", []) if i["tipo"] == "posdespacho"), key=lambda i: i["consultado"])
    t_rei = datetime.fromisoformat(reinicio)
    antes = [i for i in intentos if datetime.fromisoformat(i["consultado"]) < t_rei and i["http_status"] == 404]
    despues = [i for i in intentos if datetime.fromisoformat(i["consultado"]) > t_rei and i["http_status"] == 404]
    ok_tras = [i for i in intentos if i["resultado"] == "ok" and datetime.fromisoformat(i["consultado"]) > t_rei]
    conc_v = [dict(nombre=v["nombre"], version=v["version"], horas=len(v["horas"]),
                   horas_observadas=v["horas_observadas"], mae_mw=v["mae_mw"], max_abs_mw=v["max_abs_mw"])
              for v in conc.get("versiones", [])]
    ok = (bool(antes) and bool(despues) and bool(ok_tras) and len(pd) == 1
          and all(v["horas"] == 24 and v["mae_mw"] is not None for v in conc_v) and bool(conc_v))
    return dict(ok=ok, fecha=dia_ant, reinicio=reinicio,
                intentos_posdespacho=[{k: i[k] for k in ("consultado", "resultado", "http_status", "origen", "mensaje")}
                                      for i in intentos],
                n_404_antes_del_reinicio=len(antes), n_404_despues_del_reinicio=len(despues),
                primer_ok_tras_reinicio=ok_tras[0]["consultado"] if ok_tras else None,
                posdespacho=[resumen_archivo(a) for a in pd], cola=arch.get("cola"), conciliacion=conc_v)


def version_anterior(pron: dict, corte: int) -> dict:
    planes = [dict(version=p.get("version"), recibido=p.get("received_at"), horas=len(p.get("program") or []))
              for p in pron.get("next_plans", [])]
    emis = [dict(corte=e.get("cut"), emitido=e.get("issued"), version=e.get("version"), corregido=e.get("corrected"),
                 objetivos={m: len(v) for m, v in (e.get("models") or {}).items()})
            for e in pron.get("next_issues", [])]
    del_corte = [e for e in emis if e["corte"] == corte]
    versiones_corte = [e["version"] for e in del_corte]
    nombres = [p["version"] for p in planes]
    ok = len(nombres) >= 2 and len(set(versiones_corte) & set(nombres)) >= 2
    return dict(ok=ok, dia_siguiente=pron.get("next_date"), next_plans=planes, corte=corte,
                emisiones_del_corte=del_corte, versiones_con_emision_en_el_corte=versiones_corte,
                emisiones_por_version={n: [e["corte"] for e in emis if e["version"] == n] for n in nombres},
                total_emisiones=len(emis),
                emisiones_corte_9=[dict(corte=e["corte"], emitido=e["emitido"]) for e in emis if e["corte"] == 9])


# --------------------------------------------------------------------------- principal
def cargar_linea_base(args, salida: Path):
    if args.linea_base:
        datos = json.loads(Path(args.linea_base).read_text(encoding="utf-8"))
        return dict(origen="snapshot GET de la fase F7 (antes_pd_20261204.json, archivo temporal; "
                    "copiado aquí completo)", **datos)
    if salida.exists():
        previa = json.loads(salida.read_text(encoding="utf-8"))
        return previa.get("linea_base")
    return None


def validar_linea_base(base: dict) -> list:
    errores = []
    for k in ("reportes", "mensajes"):
        if huella(base[k]) != base["huellas"][k]:
            errores.append(k)
    if huella({int(h): v for h, v in base["cierres"].items()}) != base["huellas"]["cierres"]:
        errores.append("cierres")
    return errores


def pasada(cli: Cliente, args, base: dict, ids_al_detectar, ciclos_hasta) -> dict:
    d = args.dia
    arch = cli.get(f"/api/amm/archivos/{d}")
    conc = cli.get(f"/api/amm/conciliacion/{d}")
    pron = cli.get(f"/api/pronostico/{d}")
    pd = posdespachos(arch)
    comp = dict(
        posdespacho_publicado=dict(ok=bool(pd), posdespacho=[resumen_archivo(a) for a in pd],
                                   cola=arch.get("cola"),
                                   ultimos_intentos=[{k: i[k] for k in ("consultado", "resultado", "http_status", "origen")}
                                                     for i in arch.get("intentos", []) if i["tipo"] == "posdespacho"][:12]),
        una_fila_por_version=una_fila_por_version(arch, base["amm_archivos"], ids_al_detectar),
        conciliacion_24h=conciliacion_24h(conc) if pd else dict(ok=False, motivo="sin posdespacho",
                                                                 respuesta=conc),
        historia_completada=historia_completada(arch, conc),
        huellas_sin_cambio=huellas_sin_cambio(cli, d, base),
        linea_tiempo_anterior=linea_tiempo_anterior(cli, args.dia_anterior, args.reinicio),
        version_anterior_consultable=version_anterior(pron, args.corte),
    )
    if ciclos_hasta is not None:
        comp["ciclos_posteriores"] = ciclos_posteriores(cli, pd[0]["primera_recepcion"] if pd else None, ciclos_hasta)
    return comp


def veredicto(comp: dict, esperar: bool) -> tuple[str, int]:
    pendientes = {"posdespacho_publicado", "conciliacion_24h", "historia_completada"}
    if esperar:
        pendientes.add("ciclos_posteriores")
    fallas = [k for k, v in comp.items() if not v["ok"]]
    duras = [k for k in fallas if k not in pendientes]
    if duras:
        return "diferencias: " + ", ".join(duras), 1
    if not comp["posdespacho_publicado"]["ok"]:
        return "posdespacho pendiente (aún no publicado o no descargado)", 2
    if fallas == ["ciclos_posteriores"]:
        return "posdespacho recibido; faltan ciclos horarios posteriores", 2
    if fallas:
        return "diferencias: " + ", ".join(fallas), 1
    return "ok", 0


def principal(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    modo = ap.add_mutually_exclusive_group(required=True)
    modo.add_argument("--ahora", action="store_true", help="una sola pasada")
    modo.add_argument("--esperar", action="store_true", help="esperar el posdespacho y dos ciclos horarios")
    ap.add_argument("--hasta", help="HH:MM (GT, hoy): límite de --esperar")
    ap.add_argument("--cada", type=int, default=300, help="s entre consultas con --esperar (mínimo 300)")
    ap.add_argument("--base", default="http://127.0.0.1:8000", help="URL del servicio (solo GET)")
    ap.add_argument("--dia", default="2026-12-04", help="día del posdespacho esperado (AAAA-MM-DD)")
    ap.add_argument("--dia-anterior", default=None, help="día de la línea de tiempo de la aceptación 2 (omisión: --dia − 1)")
    ap.add_argument("--reinicio", default=None,
                    help="momento ISO de la recreación de contenedores (omisión: {dia}T09:49:00-06:00)")
    ap.add_argument("--corte", type=int, default=20, help="corte con dos versiones del programa de mañana")
    ap.add_argument("--linea-base", help="JSON de la línea base (omisión: la incrustada en --salida)")
    ap.add_argument("--salida", help="archivo de evidencia (omisión: evidencia_recuperacion_vivo_2a5_{AAAAMMDD}.json)")
    ap.add_argument("--sin-docker", action="store_true", help="no consultar docker inspect")
    ap.add_argument("--timeout", type=float, default=120)
    args = ap.parse_args(argv)
    dia = date.fromisoformat(args.dia)
    args.dia_anterior = args.dia_anterior or str(dia - timedelta(days=1))
    args.reinicio = args.reinicio or f"{dia}T09:49:00-06:00"
    if args.esperar and not args.hasta:
        ap.error("--esperar requiere --hasta HH:MM")
    if args.cada < 300:
        ap.error("--cada debe ser de al menos 300 s (no golpear al servicio)")
    salida = Path(args.salida) if args.salida else AQUI / f"evidencia_recuperacion_vivo_2a5_{dia:%Y%m%d}.json"
    if not salida.is_absolute():
        salida = (Path.cwd() / salida).resolve()
    inicio = ahora()
    limite = None
    if args.hasta:
        hh, mm = (int(x) for x in args.hasta.split(":"))
        limite = inicio.replace(hour=hh, minute=mm, second=0, microsecond=0)

    base = cargar_linea_base(args, salida)
    if not base:
        print("Falta la línea base: --linea-base ARCHIVO (o una evidencia anterior que la incruste).", file=sys.stderr)
        return 3
    if base.get("reportes") and base["reportes"][0].get("dia") != args.dia:
        print(f"La línea base no es del día {args.dia}.", file=sys.stderr)
        return 3
    if (errores := validar_linea_base(base)):
        print(f"La línea base no coincide con sus propias huellas: {errores}", file=sys.stderr)
        return 3
    cli = Cliente(args.base, args.timeout)
    sondeos, ids_al_detectar, detectado = [], None, None
    try:
        if args.esperar:
            while True:
                t = ahora()
                try:
                    arch = cli.get(f"/api/amm/archivos/{args.dia}")
                    pd = posdespachos(arch)
                    sondeos.append(dict(momento=iso(t), posdespacho=bool(pd),
                                        cola=[{k: c.get(k) for k in ("tipo", "estado", "proximo", "ultimo_resultado")}
                                              for c in arch.get("cola", []) if c["tipo"] == "posdespacho"]))
                    print(f"{iso(t)} posdespacho {'presente' if pd else 'pendiente'}", flush=True)
                    if pd:
                        if detectado is None:
                            detectado = iso(t)
                            ids_al_detectar = sorted(a["id"] for a in arch["archivos"])
                        cic = ciclos_posteriores(cli, pd[0]["primera_recepcion"], ahora())
                        print(f"  ciclos posteriores: {len(cic['ciclos'])}", flush=True)
                        if cic["ok"]:
                            break
                except (urllib.error.URLError, OSError, ValueError) as e:
                    # Un tropiezo pasajero del servicio no corta la espera: se registra y se vuelve a consultar.
                    sondeos.append(dict(momento=iso(t), error=str(e)[:200]))
                    print(f"{iso(t)} servicio sin respuesta: {e}", flush=True)
                if t >= limite:
                    break
                time.sleep(min(args.cada, max(1.0, (limite - ahora()).total_seconds())) if limite > ahora()
                           else args.cada)
        comp = pasada(cli, args, base, ids_al_detectar, ahora() if args.esperar else None)
    except (urllib.error.URLError, OSError, ValueError) as e:
        print(f"No responde el servicio en {args.base}: {e}", file=sys.stderr)
        return 3
    estado, codigo = veredicto(comp, args.esperar)
    fin = ahora()
    previa = json.loads(salida.read_text(encoding="utf-8")) if salida.exists() else {}
    pasadas = list(previa.get("pasadas", []))
    if previa.get("generado"):
        pasadas.append({k: previa.get(k) for k in ("generado", "comando", "estado", "codigo_salida")}
                       | dict(resumen={k: v.get("ok") for k, v in (previa.get("comprobaciones") or {}).items()}))
    evidencia = dict(
        modo=MODO, generado=iso(fin), commit=commit(), sin_commit=sin_commit(RAIZ), comando=comando(sys.argv[1:] if argv is None else argv),
        base=args.base, dia=args.dia, inicio=iso(inicio), modo_ejecucion="esperar" if args.esperar else "ahora",
        hasta=iso(limite) if limite else None, cada_s=args.cada if args.esperar else None,
        estado=estado, codigo_salida=codigo,
        resumen={k: v["ok"] for k, v in comp.items()},
        posdespacho_detectado=detectado, sondeos=sondeos,
        contenedores=None if args.sin_docker else contenedores(),
        indicios_reinicio=dict(
            nota="La recreación de 09:49 GT del " + str(dia) + " no queda en la API; indicios: hora de creación de "
                 "airflow/mlflow (docker inspect) y la emisión del corte 9 a las 09:49:53 (emisión de arranque, "
                 "no de HH:10).",
            emisiones_corte_9=comp["version_anterior_consultable"]["emisiones_corte_9"]),
        comprobaciones=comp,
        consultas=len(cli.consultas), consultas_no_200=[c for c in cli.consultas if c["http"] != 200],
        pasadas=pasadas,
        linea_base=base,
    )
    salida.parent.mkdir(parents=True, exist_ok=True)
    with open(salida, "w", encoding="utf-8", newline="\n") as fh:
        json.dump(evidencia, fh, ensure_ascii=False, indent=1)
        fh.write("\n")
    for k, v in comp.items():
        print(f"  {k:<30} {'ok' if v['ok'] else 'NO'}")
    print(f"{estado} · código {codigo} · {len(cli.consultas)} consultas GET · evidencia {relativa(str(salida))}")
    return codigo


if __name__ == "__main__":
    sys.exit(principal())
