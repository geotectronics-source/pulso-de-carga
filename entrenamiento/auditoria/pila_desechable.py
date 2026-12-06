"""Prueba EN VIVO sobre una pila desechable de Docker Compose levantada desde un clon limpio (F7).

No es prueba unitaria: usa Docker, la red (AMM y Open-Meteo reales) y tarda entre 5 y 45 minutos.
Solo usa la biblioteca estándar. Pasos:

 1. git clone del HEAD del repositorio local en <carpeta>/repo (solo archivos versionados, sin .env).
 2. Override FUERA del clon (<carpeta>/override.yaml): puertos 127.0.0.1:5000+D/8000+D/8001+D/8002+D/8080+D
    (D = --puertos, 200 por defecto), imagen <proyecto>-servicio para pulso y mcp (no pisa la etiqueta
    pulso-de-carga-servicio de la pila principal), --allowed-hosts de MLflow y PULSO_MCP_HOSTS ampliados
    con los puertos nuevos (etiqueta !override de Compose), WA_ENABLED=false y sin OPENROUTER_API_KEY.
 3. docker compose -p <proyecto> ... up -d --build sin .env; espera a que todo esté sano y mide tiempos.
 4. Humo: /docs, /openapi.json, /api/days, /api/consulta/ahora, /api/operacion/<hoy>,
    /api/pronostico/<hoy>, /api/amm/estado (aceptación 1 desde almacenamiento vacío),
    /api/asistente/estado, modelos registrados en MLflow, /salud y /estado del entrenador (F7d) y
    DAG de Airflow (POST /auth/token).
 5. Cierre de arranque: Airflow ejecuta el último intervalo vencido al iniciar; se espera y se archiva.
 6. Marca de la UMD (A6) en la última hora cerrada (y en la hora abierta si se esperará su cierre) con
    Origin/Host del tablero; /api/consulta/hora debe mostrarla.
 7. Aceptación (2) con REINICIO REAL: archivo pendiente de la cola antes y después de
    docker compose restart pulso; la cola persiste, la marca de la UMD persiste y Operación sigue
    mostrando DEM SNI.
 8. LLM apagado (O12/O13): sin clave, POST /api/asistente responde modo=plantilla con cifras mientras
    /api/operacion y el cierre horario siguen funcionando.
 9. Si faltan menos de --ventana minutos para el próximo HH:05 (o con --esperar-cierre si), espera ese
    cierre y verifica que el reporte lleve la UMD marcada.
10. Historial de DAG runs y tareas de Airflow; conteo de Traceback en los registros.
11. down -v --rmi local (salvo --mantener), borra la imagen <proyecto>-servicio y comprueba que no
    queda nada del proyecto y que la pila principal (pulso-de-carga) sigue intacta (solo lectura).

La pila principal nunca se toca: este script solo lee `docker ps`/`docker inspect` de ella y hace
GET a /api/consulta/ahora de 127.0.0.1:8000. Todas las escrituras (PUT de la UMD, POST del asistente,
reinicio) van a la pila desechable.

Uso:
  .venv/Scripts/python.exe entrenamiento/auditoria/pila_desechable.py --carpeta CARPETA_NUEVA
      [--proyecto pulso-f7] [--puertos 200] [--esperar-cierre auto|si|no] [--ventana 25]
      [--mantener] [--sobrescribir]
Escribe en entrenamiento/auditoria/ (con la fecha GT en el nombre):
  evidencia_compose_limpio_AAAAMMDD.json       clon, arranque, humo, cierres, Airflow, desmontaje
  evidencia_reinicio_umd_vivo_AAAAMMDD.json    reinicio real (aceptación 2), UMD (A6), LLM apagado
Los registros completos de Compose quedan en <carpeta> (no se versionan)."""
import argparse
import json
import os
import re
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
AUDITORIA = Path(__file__).resolve().parent
GT = timezone(timedelta(hours=-6), "GT")
MODO = "en vivo (pila desechable, clon limpio, WhatsApp simulado)"
PILA_PRINCIPAL = "pulso-de-carga"
IMAGEN_PRINCIPAL = "pulso-de-carga-servicio"
DAG = "pulso_cierre_horario"
AIRFLOW_USUARIO, AIRFLOW_CLAVE = "admin", "pulso-dev"   # valores de desarrollo documentados (.env.example)
PUERTOS_BASE = {"mlflow": 5000, "pulso": 8000, "mcp": 8001, "entrenador": 8002, "airflow": 8080}
ESPERADO = {"mlflow": "healthy", "modelos": "exited(0)", "pulso": "healthy", "mcp": "healthy",
            "entrenador": "healthy", "airflow": "healthy"}
# Variables del anfitrión que Compose podría interpolar o heredar: no pasan a la pila desechable.
PREFIJOS_FUERA = ("COMPOSE_", "PULSO_", "WA_", "OPENROUTER_", "LLM_", "AIRFLOW_", "MLFLOW_", "DOCKER_DEFAULT_PLATFORM")
TERMINALES = ("success", "failed")
_SIN_PROXY = urllib.request.build_opener(urllib.request.ProxyHandler({}))


# --------------------------------------------------------------------------- utilidades
def ahora():
    return datetime.now(GT)


def iso(dt=None):
    return (dt or ahora()).isoformat(timespec="seconds")


def log(*partes):
    print(f"[{ahora():%H:%M:%S}]", *partes, flush=True)


class Rutas:
    """Reemplaza rutas personales por marcadores antes de guardar texto en la evidencia."""
    def __init__(self, *pares):
        self.pares = []
        for ruta, marca in pares:
            for forma in {str(ruta), str(ruta).replace("\\", "/"), str(ruta).replace("/", "\\")}:
                self.pares.append((forma, marca))
        self.pares.sort(key=lambda p: -len(p[0]))

    def __call__(self, texto):
        texto = str(texto)
        for forma, marca in self.pares:
            texto = texto.replace(forma, marca)
        return texto


def sh(args, cwd=None, env=None, timeout=1800, registro=None):
    """Ejecuta un comando; devuelve (rc, stdout, stderr, segundos). Con registro, agrega la salida."""
    t = time.monotonic()
    try:
        r = subprocess.run(args, cwd=cwd, env=env, capture_output=True, text=True, encoding="utf-8",
                           errors="replace", timeout=timeout)
        rc, out, err = r.returncode, r.stdout, r.stderr
    except subprocess.TimeoutExpired as exc:
        rc, out, err = -1, exc.stdout or "", f"tiempo agotado ({timeout} s)"
    seg = round(time.monotonic() - t, 1)
    if registro:
        with open(registro, "a", encoding="utf-8") as f:
            f.write(f"\n### {iso()} rc={rc} {seg}s :: {' '.join(map(str, args))}\n{out}\n{err}\n")
    return rc, out, err, seg


def http(metodo, url, cuerpo=None, cabeceras=None, timeout=300):
    """Petición HTTP sin proxy. Devuelve dict(status, s, json|texto, cabeceras)."""
    datos = json.dumps(cuerpo).encode() if cuerpo is not None else None
    h = {"Accept": "application/json", **({"Content-Type": "application/json"} if datos else {}), **(cabeceras or {})}
    req = urllib.request.Request(url, data=datos, headers=h, method=metodo)
    t = time.monotonic()
    try:
        with _SIN_PROXY.open(req, timeout=timeout) as r:
            status, cuerpo_r, hdr = r.status, r.read(), dict(r.headers)
    except urllib.error.HTTPError as exc:
        status, cuerpo_r, hdr = exc.code, exc.read(), dict(exc.headers or {})
    except (urllib.error.URLError, OSError) as exc:
        return dict(status=None, s=round(time.monotonic() - t, 2), error=str(exc))
    res = dict(status=status, s=round(time.monotonic() - t, 2), cabeceras=hdr)
    try:
        res["json"] = json.loads(cuerpo_r)
    except ValueError:
        res["texto"] = cuerpo_r.decode("utf-8", "replace")
    return res


def puerto_ocupado(p):
    with socket.socket() as s:
        s.settimeout(1)
        return s.connect_ex(("127.0.0.1", p)) == 0


def _dt(texto):
    if not texto:
        return None
    return datetime.fromisoformat(str(texto).replace("Z", "+00:00"))


def _num(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _hora_clave(dt):
    return f"{dt:%Y-%m-%dT%H}"


# --------------------------------------------------------------------------- pila desechable
class Pila:
    def __init__(self, args):
        self.carpeta = Path(args.carpeta).resolve()
        self.clon = self.carpeta / "repo"
        self.override = self.carpeta / "override.yaml"
        self.registro = self.carpeta / "compose.log"
        self.proyecto = args.proyecto
        self.puertos = {k: v + args.puertos for k, v in PUERTOS_BASE.items()}
        self.base = f"http://127.0.0.1:{self.puertos['pulso']}"
        self.host = f"127.0.0.1:{self.puertos['pulso']}"
        self.tablero = {"Origin": f"http://{self.host}", "Host": self.host}
        self.imagen = f"{self.proyecto}-servicio"
        self.env = {k: v for k, v in os.environ.items() if not k.upper().startswith(PREFIJOS_FUERA)}
        self.limpiar = Rutas((self.clon, "<clon>"), (self.carpeta, "<carpeta>"), (ROOT, "<repo>"),
                             (Path.home(), "<home>"))
        self._token = None

    # -- docker compose
    def compose(self, *args, timeout=1800):
        cmd = ["docker", "compose", "-p", self.proyecto, "-f", str(self.clon / "compose.yaml"),
               "-f", str(self.override), *args]
        return sh(cmd, cwd=self.clon, env=self.env, timeout=timeout, registro=self.registro)

    def ps(self):
        rc, out, err, _ = self.compose("ps", "-a", "--format", "json", timeout=120)
        filas = []
        texto = out.strip()
        if texto.startswith("["):
            filas = json.loads(texto)
        else:
            filas = [json.loads(x) for x in texto.splitlines() if x.strip().startswith("{")]
        return {f.get("Service"): dict(nombre=f.get("Name"), estado=f.get("State"), salud=f.get("Health") or "",
                                       salida=f.get("ExitCode"), status=f.get("Status")) for f in filas}

    @staticmethod
    def resumen_servicio(s):
        if not s:
            return "ausente"
        if s["estado"] == "exited":
            return f"exited({s['salida']})"
        return s["salud"] or s["estado"]

    def esperar_salud(self, t0, servicios=ESPERADO, limite=900):
        """Espera hasta que cada servicio alcance su estado esperado; devuelve tiempos desde t0."""
        hitos, ultimo = {}, {}
        while time.monotonic() - t0 < limite:
            estado = self.ps()
            for nombre, esperado in servicios.items():
                ultimo[nombre] = self.resumen_servicio(estado.get(nombre))
                if nombre not in hitos and ultimo[nombre] == esperado:
                    hitos[nombre] = dict(segundos=round(time.monotonic() - t0, 1), hora=iso())
                    log(f"  {nombre}: {esperado} a los {hitos[nombre]['segundos']} s")
            fallidos = [n for n, e in ultimo.items() if e.startswith("exited(") and e != servicios[n]]
            if len(hitos) == len(servicios) or fallidos:
                break
            time.sleep(2)
        return hitos, ultimo

    def contenedor(self, servicio):
        return (self.ps().get(servicio) or {}).get("nombre")

    # -- HTTP
    def get(self, ruta, **kw):
        return http("GET", self.base + ruta, **kw)

    def airflow(self, ruta, metodo="GET", cuerpo=None):
        url = f"http://127.0.0.1:{self.puertos['airflow']}{ruta}"
        cab = {"Authorization": "Bearer " + self._token} if self._token else {}
        r = http(metodo, url, cuerpo=cuerpo, cabeceras=cab, timeout=60)
        if r.get("status") == 401 and self._token:
            self.token()
            r = http(metodo, url, cuerpo=cuerpo, cabeceras={"Authorization": "Bearer " + self._token}, timeout=60)
        return r

    def token(self):
        r = http("POST", f"http://127.0.0.1:{self.puertos['airflow']}/auth/token",
                 cuerpo={"username": AIRFLOW_USUARIO, "password": AIRFLOW_CLAVE}, timeout=60)
        self._token = (r.get("json") or {}).get("access_token")
        return r.get("status")

    def runs(self, limite=50):
        r = self.airflow(f"/api/v2/dags/{DAG}/dagRuns?order_by=-run_after&limit={limite}")
        return (r.get("json") or {}).get("dag_runs") or []

    def tareas(self, run_id):
        r = self.airflow(f"/api/v2/dags/{DAG}/dagRuns/{urllib.parse.quote(run_id, safe='')}/taskInstances")
        filas = (r.get("json") or {}).get("task_instances") or []
        return [{k: t.get(k) for k in ("task_id", "state", "try_number", "start_date", "end_date", "duration",
                                        "operator")} for t in sorted(filas, key=lambda t: t.get("start_date") or "")]


# --------------------------------------------------------------------------- resúmenes de respuestas
def resumen_operacion(r):
    d = r.get("json") or {}
    scada = d.get("scada") or []
    reales = [i for i, x in enumerate(scada) if isinstance(x, dict) and _num(x.get("real"))]
    plan = d.get("plan") or {}
    return dict(status=r.get("status"), s=r.get("s"), plan_archivo=plan.get("file"),
                grupos_ldm=len(plan.get("groups") or []), horas_con_dem_sni=len(reales),
                ultima_hora_con_dem_sni=reales[-1] if reales else None,
                dem_sni_ultima=scada[reales[-1]]["real"] if reales else None,
                horas_congeladas=sorted(int(h) for h in (d.get("congeladas") or {})),
                marcas=d.get("marks"), avisos=d.get("warnings"))


def resumen_cola(r):
    d = r.get("json") or {}
    cola = [{k: x.get(k) for k in ("tipo", "fecha", "estado", "intentos", "origen", "ultimo_resultado", "mensaje",
                                   "actualizado", "proximo")} for x in d.get("cola") or []]
    archivos = [{k: x.get(k) for k in ("tipo", "fecha", "nombre", "version", "sha256", "primera_recepcion")}
                for x in d.get("ultimos_archivos") or []]
    return dict(status=r.get("status"), activo=d.get("activo"), resumen=d.get("resumen"), cola=cola,
                ultimos_archivos=archivos)


def resumen_asistente(r):
    d = r.get("json") or {}
    campos = ("modo", "modelo_efectivo", "fuente", "costo_usd", "costo_tipo", "cifras_verificadas",
              "cifras_sin_respaldo", "latencia_ms", "intentos", "motivo_cambio", "cambio_alterno", "detail")
    res = dict(status=r.get("status"), s=r.get("s"), **{k: d.get(k) for k in campos if k in d})
    if "respuesta" in d:
        res["respuesta"] = d["respuesta"]
        res["cifras_en_respuesta"] = re.findall(r"\d[\d,]*\.?\d*", d["respuesta"] or "")[:12]
    if "herramientas" in d:
        res["herramientas"] = [h.get("nombre") if isinstance(h, dict) else h for h in d.get("herramientas") or []]
    return res


def resumen_cierre(r):
    d = r.get("json") or {}
    etapas = {k: dict(estado=v.get("estado"), intentos=v.get("intentos"), actualizado=v.get("actualizado"))
              for k, v in (d.get("etapas") or {}).items()}
    valores = (d.get("cierre") or {}).get("valores") or {}
    rep = d.get("reporte") or {}
    return dict(status=r.get("status"), hora=d.get("hora"), etapas=etapas,
                dem_sni=valores.get("demanda_local_observada"), programa=valores.get("demanda_programada"),
                desvio_pct=valores.get("desvio_pct"), umd=valores.get("ultima_maquina_despachada"),
                reporte_creado=rep.get("creado"), tardio=rep.get("tardio"), reporte_texto=rep.get("texto"),
                mensajes=[dict(tipo=m.get("tipo"), destinatario=m.get("destinatario"), estado=m.get("estado"))
                          for m in d.get("mensajes") or []],
                incidencias=len(d.get("incidencias") or []))


def elegir_unidad(plan, hora):
    """Unidad de PRUEBA de la lista de mérito vigente para la hora: la última con potencia > 0. Solo
    ejercita la marca (validación, persistencia y reporte); no pretende ser la UMD real, que la elige
    el operador en el tablero."""
    grupo = next((g for g in plan.get("groups") or [] if g["start"] <= hora <= g["end"]), None)
    if not grupo or not grupo.get("units"):
        return None, None
    units = grupo["units"]
    pos = max((i + 1 for i, u in enumerate(units) if _num(u[2]) and u[2] > 0), default=1)
    return pos, units[pos - 1][0]


def run_resumen(pila, run):
    return dict({k: run.get(k) for k in ("dag_run_id", "run_type", "state", "run_after", "logical_date",
                                         "start_date", "end_date")},
                hora_cerrada=_hora_clave(_dt(run["run_after"]).astimezone(GT) - timedelta(hours=1)),
                tareas=pila.tareas(run["dag_run_id"]))


# --------------------------------------------------------------------------- pila principal (solo lectura)
def estado_principal():
    rc, out, _, _ = sh(["docker", "ps", "-a", "--filter", f"label=com.docker.compose.project={PILA_PRINCIPAL}",
                        "--format", "{{.Names}}"], timeout=60)
    nombres = sorted(x for x in out.split() if x)
    cont = {}
    for n in nombres:
        _, o, _, _ = sh(["docker", "inspect", "-f",
                         "{{.State.Status}}|{{if .State.Health}}{{.State.Health.Status}}{{end}}|"
                         "{{.State.StartedAt}}|{{.RestartCount}}|{{.Image}}|{{.State.ExitCode}}", n], timeout=60)
        st, salud, inicio, reinicios, img, salida = (o.strip().split("|") + [""] * 6)[:6]
        cont[n] = dict(estado=st, salud=salud, iniciado=inicio, reinicios=reinicios, imagen=img[:19],
                       codigo_salida=salida)
    _, img, _, _ = sh(["docker", "image", "inspect", "-f", "{{.Id}}", IMAGEN_PRINCIPAL], timeout=60)
    api = http("GET", "http://127.0.0.1:8000/api/consulta/ahora", timeout=30)
    return dict(contenedores=cont, imagen_servicio=img.strip()[:19] or None,
                get_consulta_ahora=dict(status=api.get("status"),
                                        ultima_cerrada=(api.get("json") or {}).get("ultima_cerrada"),
                                        estado=(api.get("json") or {}).get("estado")))


def restos(proyecto):
    """Lo que quede del proyecto desechable: contenedores, volúmenes, redes e imágenes. Compara con
    «<proyecto>-» y «<proyecto>_» para no confundir otro proyecto con el mismo prefijo (pulso-f7e)."""
    def lista(args):
        return sorted(x for x in sh(args, timeout=60)[1].split() if x.startswith((proyecto + "-", proyecto + "_")))
    return dict(contenedores=lista(["docker", "ps", "-a", "--format", "{{.Names}}"]),
                volumenes=lista(["docker", "volume", "ls", "--format", "{{.Name}}"]),
                redes=lista(["docker", "network", "ls", "--format", "{{.Name}}"]),
                imagenes=lista(["docker", "images", "--format", "{{.Repository}}:{{.Tag}}"]))


# --------------------------------------------------------------------------- pasos
def clonar(pila, ev):
    log("clonando HEAD del repositorio local")
    commit = sh(["git", "-C", str(ROOT), "rev-parse", "--short", "HEAD"])[1].strip()
    sucio = [x for x in sh(["git", "-C", str(ROOT), "status", "--porcelain"])[1].splitlines() if x.strip()]
    pila.carpeta.mkdir(parents=True, exist_ok=True)
    rc, out, err, seg = sh(["git", "clone", "--quiet", str(ROOT), str(pila.clon)], registro=pila.registro)
    if rc != 0:
        raise RuntimeError("git clone falló: " + pila.limpiar(err)[-500:])
    archivos = [x for x in sh(["git", "-C", str(pila.clon), "ls-files"])[1].splitlines() if x]
    ev["clon"] = dict(origen="git clone <repo local> <carpeta>/repo (HEAD, solo archivos versionados)",
                      commit=sh(["git", "-C", str(pila.clon), "rev-parse", "--short", "HEAD"])[1].strip(),
                      rama=sh(["git", "-C", str(ROOT), "rev-parse", "--abbrev-ref", "HEAD"])[1].strip(),
                      segundos=seg, archivos_versionados=len(archivos), env_presente=(pila.clon / ".env").exists(),
                      cambios_sin_commit_en_el_arbol_de_trabajo=len(sucio),
                      nota="el clon usa solo el commit; los cambios sin commit del árbol de trabajo no entran")
    if ev["clon"]["env_presente"]:
        raise RuntimeError("el clon trae .env: no es un clon limpio")
    return commit


def escribir_override(pila, ev):
    """Override fuera del clon. Lee el mando de MLflow y los hosts de MCP del compose.yaml del clon y les
    agrega los puertos nuevos (así sigue valiendo si el compose cambia)."""
    rc, out, err, _ = sh(["docker", "compose", "-p", pila.proyecto, "-f", str(pila.clon / "compose.yaml"),
                          "config", "--format", "json"], cwd=pila.clon, env=pila.env, timeout=120)
    if rc != 0:
        raise RuntimeError("docker compose config falló: " + pila.limpiar(err)[-500:])
    cfg = json.loads(out)["services"]
    p = pila.puertos
    cmd = list(cfg["mlflow"]["command"])
    i = cmd.index("--allowed-hosts") + 1
    cmd[i] = ",".join([cmd[i], f"localhost:{p['mlflow']}", f"127.0.0.1:{p['mlflow']}"])
    hosts_mcp = (cfg["mcp"].get("environment") or {}).get("PULSO_MCP_HOSTS") or "mcp:8001"
    hosts_mcp = ",".join([hosts_mcp, f"localhost:{p['mcp']}", f"127.0.0.1:{p['mcp']}"])
    texto = f"""# Override de la pila desechable «{pila.proyecto}» (generado por entrenamiento/auditoria/pila_desechable.py).
# Solo cambia puertos publicados, la etiqueta de imagen y los hosts admitidos que llevan el puerto publicado;
# WhatsApp queda simulado y el asistente sin clave (modo plantilla).
services:
  mlflow:
    ports: !override
      - "127.0.0.1:{p['mlflow']}:5000"
    command: !override {json.dumps(cmd)}
  pulso:
    image: {pila.imagen}
    ports: !override
      - "127.0.0.1:{p['pulso']}:8000"
    environment:
      WA_ENABLED: "false"
      OPENROUTER_API_KEY: ""
  mcp:
    image: {pila.imagen}
    ports: !override
      - "127.0.0.1:{p['mcp']}:8001"
    environment:
      PULSO_MCP_HOSTS: {json.dumps(hosts_mcp)}
  entrenador:
    ports: !override
      - "127.0.0.1:{p['entrenador']}:8002"
  airflow:
    ports: !override
      - "127.0.0.1:{p['airflow']}:8080"
"""
    pila.override.write_text(texto, encoding="utf-8", newline="\n")
    ev["override"] = dict(ubicacion="<carpeta>/override.yaml (fuera del clon)", contenido=texto)


def levantar(pila, ev, limite):
    log(f"docker compose -p {pila.proyecto} up -d --build")
    t0 = time.monotonic()
    ev["arranque"] = dict(inicio=iso())
    rc, out, err, seg = pila.compose("up", "-d", "--build", timeout=max(3600, limite))
    ev["arranque"].update(up_rc=rc, up_segundos=seg)
    if rc != 0:
        ev["arranque"]["up_error"] = pila.limpiar(err)[-1500:]
        raise RuntimeError("docker compose up falló")
    hitos, ultimo = pila.esperar_salud(t0, limite=limite)
    ev["arranque"].update(sanos=hitos, estado_final=ultimo, todos_sanos=len(hitos) == len(ESPERADO),
                          segundos_hasta_todo_sano=max((h["segundos"] for h in hitos.values()), default=None))
    if not ev["arranque"]["todos_sanos"]:
        raise RuntimeError(f"servicios sin el estado esperado: {ultimo}")


def humo(pila, ev, hoy):
    log("pruebas de humo")
    s = ev["humo"] = {}
    r = pila.get("/docs")
    s["docs"] = dict(status=r.get("status"), s=r.get("s"), swagger="swagger" in (r.get("texto") or "").lower())
    r = pila.get("/openapi.json")
    rutas = (r.get("json") or {}).get("paths") or {}
    s["openapi"] = dict(status=r.get("status"), rutas=len(rutas), operaciones=sum(len(v) for v in rutas.values()))
    r = pila.get("/api/days")
    s["days"] = dict(status=r.get("status"), cuerpo=r.get("json"))
    r = pila.get("/")
    s["tablero"] = dict(status=r.get("status"), pestana_asistente="tabAssistant" in (r.get("texto") or ""),
                        cache_control=(r.get("cabeceras") or {}).get("cache-control")
                        or (r.get("cabeceras") or {}).get("Cache-Control"))
    r = pila.get("/api/consulta/ahora")
    s["consulta_ahora"] = dict(status=r.get("status"), cuerpo=r.get("json"))
    s["operacion_hoy"] = resumen_operacion(pila.get(f"/api/operacion/{hoy}"))
    r = pila.get(f"/api/pronostico/{hoy}")
    d = r.get("json") or {}
    s["pronostico_hoy"] = dict(status=r.get("status"), s=r.get("s"), source=d.get("source"),
                               claves=sorted(d)[:20], avisos=d.get("warnings"))
    s["amm_estado_desde_vacio"] = resumen_cola(pila.get("/api/amm/estado"))
    r = pila.get("/api/asistente/estado")
    s["asistente_estado"] = dict(status=r.get("status"), cuerpo=r.get("json"))
    r = pila.get("/api/modelos")
    s["modelos"] = dict(status=r.get("status"), cuerpo=r.get("json"))
    # MLflow: modelos registrados (Host 127.0.0.1:<puerto nuevo>, admitido por el override)
    r = http("GET", f"http://127.0.0.1:{pila.puertos['mlflow']}/api/2.0/mlflow/registered-models/search?max_results=100",
             timeout=60)
    s["mlflow_modelos_registrados"] = dict(status=r.get("status"), modelos=[
        dict(nombre=m.get("name"), alias=m.get("aliases"),
             versiones=[dict(version=v.get("version"), estado=v.get("status")) for v in m.get("latest_versions") or []])
        for m in (r.get("json") or {}).get("registered_models") or []])
    # Entrenador (F7d): salud y estado (operativo en MLflow, corridas) sin disparar ningún reentrenamiento
    base_ent = f"http://127.0.0.1:{pila.puertos['entrenador']}"
    r = http("GET", f"{base_ent}/salud", timeout=60)
    s["entrenador_salud"] = dict(status=r.get("status"), cuerpo=r.get("json"))
    r = http("GET", f"{base_ent}/estado", timeout=120)
    s["entrenador_estado"] = dict(status=r.get("status"), s=r.get("s"), cuerpo=r.get("json"))
    # Airflow: token, DAG y errores de importación
    st = pila.token()
    mala = http("POST", f"http://127.0.0.1:{pila.puertos['airflow']}/auth/token",
                cuerpo={"username": AIRFLOW_USUARIO, "password": "clave-equivocada"}, timeout=60).get("status")
    dags = (pila.airflow("/api/v2/dags").get("json") or {}).get("dags") or []
    errores = pila.airflow("/api/v2/importErrors").get("json") or {}
    s["airflow"] = dict(token_status=st, token_clave_equivocada_status=mala,
                        dags=[{k: g.get(k) for k in ("dag_id", "is_paused", "timetable_summary", "has_import_errors",
                                                     "next_dagrun_run_after")} for g in dags],
                        errores_importacion=errores.get("total_entries"))


def esperar_runs(pila, limite, condicion, pausa=15):
    t0 = time.monotonic()
    while True:
        runs = pila.runs()
        listo = condicion(runs)
        if listo or time.monotonic() - t0 > limite:
            return runs, listo
        time.sleep(pausa)


def cierre_de_arranque(pila, ev, limite):
    log("esperando el cierre de arranque de Airflow (último intervalo vencido)")
    runs, listo = esperar_runs(pila, limite, lambda rs: bool(rs) and all(r["state"] in TERMINALES for r in rs))
    ev["cierre_de_arranque"] = dict(terminado=bool(listo), runs=[run_resumen(pila, r) for r in runs])
    for r in runs[:1]:
        hora = ev["cierre_de_arranque"]["runs"][0]["hora_cerrada"]
        ev["cierre_de_arranque"]["cierre"] = resumen_cierre(pila.get(f"/api/cierre/{hora}"))
        log(f"  run {r['dag_run_id']}: {r['state']} (hora {hora})")


def marcar_umd(pila, ev, hora_abierta):
    """PUT de la marca como lo hace el tablero (Origin y Host de la pila desechable)."""
    log("marcando la UMD")
    u = ev["umd"] = dict(marcas=[])
    ahora_c = (pila.get("/api/consulta/ahora").get("json") or {})
    objetivos = [(ahora_c.get("dia_cerrada"), ahora_c.get("hora"), "ultima_cerrada")]
    if hora_abierta and _hora_clave(hora_abierta) != ahora_c.get("ultima_cerrada"):
        objetivos.append((str(hora_abierta.date()), hora_abierta.hour, "hora_abierta_del_proximo_cierre"))
    for dia, hora, papel in objetivos:
        op = pila.get(f"/api/operacion/{dia}")       # deja el programa en la caché que valida el PUT
        plan = (op.get("json") or {}).get("plan") or {}
        pos, nemo = elegir_unidad(plan, hora)
        m = dict(papel=papel, dia=dia, hora=hora, archivo=plan.get("file"), posicion=pos, nemo=nemo)
        if nemo:
            r = http("PUT", f"{pila.base}/api/operacion/{dia}/umd/{hora}", cabeceras=pila.tablero,
                     cuerpo=dict(file=plan["file"], position=pos, nemo=nemo), timeout=60)
            m.update(put_status=r.get("status"), put_respuesta=r.get("json") or r.get("texto"))
            log(f"  PUT {dia} hora {hora:02d} {nemo} (pos {pos}) -> {r.get('status')}")
        u["marcas"].append(m)
    m0 = u["marcas"][0]
    if m0.get("nemo"):
        ajeno = {"Origin": f"http://evil.example:{pila.puertos['pulso']}", "Host": f"evil.example:{pila.puertos['pulso']}"}
        r = http("PUT", f"{pila.base}/api/operacion/{m0['dia']}/umd/{m0['hora']}", cabeceras=ajeno,
                 cuerpo=dict(file=m0["archivo"], position=m0["posicion"], nemo=m0["nemo"]), timeout=60)
        u["put_host_ajeno_status"] = r.get("status")
    return u


def vista_umd(pila, marca):
    op = resumen_operacion(pila.get(f"/api/operacion/{marca['dia']}"))
    propias = [x for x in op["marcas"] or [] if x.get("hour") == marca["hora"]]
    c = pila.get(f"/api/consulta/hora?hora={marca['dia']}T{marca['hora']:02d}")
    cu = ((c.get("json") or {}).get("cuadros") or {}).get("ultima_maquina_despachada") or {}
    return dict(marcas_de_la_hora=propias,
                consulta_hora=dict(status=c.get("status"), estado=cu.get("estado"), nemo=cu.get("nemo"),
                                   texto=cu.get("texto"), marcada=cu.get("marcada"),
                                   nota=(c.get("json") or {}).get("nota")))


def reinicio(pila, ev, hoy, limite):
    log("aceptación (2): reinicio real de pulso")
    r2 = ev["reinicio"] = {}
    antes = resumen_cola(pila.get("/api/amm/estado"))
    pend = [x for x in antes["cola"] if x["estado"] == "pendiente"]
    elegido = (next((x for x in pend if x["tipo"] == "programa" and x["fecha"] > str(hoy)), None)
               or next((x for x in pend if x["tipo"] == "posdespacho"), None) or (pend[0] if pend else None))
    r2["archivo_pendiente_elegido"] = elegido
    r2["cola_antes"] = antes
    r2["operacion_antes"] = resumen_operacion(pila.get(f"/api/operacion/{hoy}"))
    marcas = [m for m in (ev.get("umd") or {}).get("marcas", []) if m.get("put_status") == 200]
    r2["umd_antes"] = [vista_umd(pila, m) for m in marcas]
    nombre = pila.contenedor("pulso")
    inicio_antes = sh(["docker", "inspect", "-f", "{{.State.StartedAt}}", nombre])[1].strip()
    t0 = time.monotonic()
    rc, _, err, seg = pila.compose("restart", "pulso", timeout=300)
    hitos, ultimo = pila.esperar_salud(t0, servicios={"pulso": "healthy"}, limite=limite)
    inicio_despues = sh(["docker", "inspect", "-f", "{{.State.StartedAt}}", nombre])[1].strip()
    r2["restart"] = dict(comando=f"docker compose -p {pila.proyecto} -f compose.yaml -f <override> restart pulso",
                         rc=rc, segundos=seg, sano_tras_segundos=(hitos.get("pulso") or {}).get("segundos"),
                         contenedor=nombre, iniciado_antes=inicio_antes, iniciado_despues=inicio_despues,
                         reinicio_real=bool(inicio_antes and inicio_despues and inicio_antes != inicio_despues))
    despues = resumen_cola(pila.get("/api/amm/estado"))
    r2["cola_despues"] = despues
    r2["operacion_despues"] = resumen_operacion(pila.get(f"/api/operacion/{hoy}"))
    r2["umd_despues"] = [vista_umd(pila, m) for m in marcas]
    claves = lambda c: {(x["tipo"], x["fecha"]) for x in c["cola"]}
    tras = next((x for x in despues["cola"] if elegido and (x["tipo"], x["fecha"]) == (elegido["tipo"], elegido["fecha"])), None)
    r2["archivo_pendiente_tras_reinicio"] = tras
    r2["veredicto"] = dict(
        reinicio_real=r2["restart"]["reinicio_real"],
        pendiente_sigue_pendiente=bool(elegido and tras and tras["estado"] == "pendiente"),
        cola_persistio=claves(antes) <= claves(despues),
        origen_conservado=bool(elegido and tras and tras.get("origen") == elegido.get("origen")),
        operacion_muestra_dem_sni=r2["operacion_despues"]["horas_con_dem_sni"] > 0
        and r2["operacion_despues"]["horas_con_dem_sni"] >= r2["operacion_antes"]["horas_con_dem_sni"],
        umd_persistio=bool(marcas) and [u["marcas_de_la_hora"] for u in r2["umd_antes"]]
        == [u["marcas_de_la_hora"] for u in r2["umd_despues"]],
        consulta_muestra_umd=bool(marcas) and all(u["consulta_hora"]["estado"] == "marcada"
                                                  and u["consulta_hora"]["nemo"] == m["nemo"]
                                                  for u, m in zip(r2["umd_despues"], marcas)))
    log("  veredicto:", r2["veredicto"])


def asistente_apagado(pila, ev, hoy):
    log("O12/O13: asistente sin clave (modo plantilla)")
    a = ev["llm_apagado"] = {}
    a["asistente_estado"] = (pila.get("/api/asistente/estado").get("json") or {})
    preguntas = ["¿Cuál fue la demanda de la última hora cerrada y su desvío contra el programa?",
                 "¿Cuál es la última máquina despachada de la última hora cerrada?"]
    a["respuestas"] = []
    for p in preguntas:
        r = http("POST", f"{pila.base}/api/asistente", cuerpo={"pregunta": p}, cabeceras=pila.tablero, timeout=180)
        a["respuestas"].append(dict(pregunta=p, **resumen_asistente(r)))
        log(f"  {r.get('status')} modo={(r.get('json') or {}).get('modo')}")
    ajeno = {"Origin": f"http://evil.example:{pila.puertos['pulso']}", "Host": f"evil.example:{pila.puertos['pulso']}"}
    a["host_ajeno_status"] = http("POST", f"{pila.base}/api/asistente", cuerpo={"pregunta": preguntas[0]},
                                  cabeceras=ajeno, timeout=60).get("status")
    op = resumen_operacion(pila.get(f"/api/operacion/{hoy}"))
    a["operacion_con_llm_apagado"] = op
    a["veredicto"] = dict(
        sin_clave=a["asistente_estado"].get("clave") is False,
        plantilla_con_cifras=all(x.get("status") == 200 and x.get("modo") == "plantilla" and x.get("cifras_en_respuesta")
                                 for x in a["respuestas"]),
        costo_nulo=all(x.get("costo_usd") in (None, 0) for x in a["respuestas"]),
        operacion_funciona=op["status"] == 200 and op["horas_con_dem_sni"] > 0)


def cierre_siguiente(pila, ev, objetivo, limite):
    """Espera el run de Airflow del HH:05 `objetivo` (GT) y archiva el cierre de la hora anterior."""
    hora = objetivo - timedelta(hours=1)
    c = ev["cierre_siguiente"] = dict(hh05=iso(objetivo), hora=_hora_clave(hora))
    log(f"esperando el cierre de las {objetivo:%H:%M} GT (hora {hora:%H})")
    while ahora() < objetivo:
        time.sleep(min(30, max(1, (objetivo - ahora()).total_seconds())))

    def hecho(rs):
        r = next((x for x in rs if _dt(x["run_after"]) == objetivo.astimezone(timezone.utc)), None)
        return r if r and r["state"] in TERMINALES else None
    runs, run = esperar_runs(pila, limite, hecho, pausa=30)
    run = run or next((x for x in runs if _dt(x["run_after"]) == objetivo.astimezone(timezone.utc)), None)
    c["run"] = run_resumen(pila, run) if run else None
    c["cierre"] = resumen_cierre(pila.get(f"/api/cierre/{c['hora']}"))
    c["operacion_tras_cierre"] = resumen_operacion(pila.get(f"/api/operacion/{hora.date()}"))
    marca = next((m for m in (ev.get("umd") or {}).get("marcas", [])
                  if m.get("put_status") == 200 and f"{m['dia']}T{m['hora']:02d}" == c["hora"]), None)
    if marca:
        umd = c["cierre"].get("umd") or {}
        c["umd_en_reporte"] = dict(marcada=marca["nemo"], congelada=umd.get("nemo") if isinstance(umd, dict) else umd,
                                   en_texto=marca["nemo"] in (c["cierre"].get("reporte_texto") or ""))
    log(f"  run: {(run or {}).get('state')}; etapas: {c['cierre'].get('etapas')}")


def historial_airflow(pila, ev):
    runs = pila.runs(100)
    ev["airflow_historial"] = dict(exportado=iso(), dag=DAG, runs=[run_resumen(pila, r) for r in runs])


def registros(pila, ev):
    rc, out, err, _ = pila.compose("logs", "--no-color", "--timestamps", timeout=300)
    (pila.carpeta / "logs_servicios.txt").write_text(out + err, encoding="utf-8")
    por_servicio = {}
    for linea in out.splitlines():
        serv = linea.split("|", 1)[0].strip().rsplit("-", 1)[0] if "|" in linea else "?"
        d = por_servicio.setdefault(serv, dict(lineas=0, traceback=0))
        d["lineas"] += 1
        d["traceback"] += "Traceback" in linea
    ev["registros"] = dict(archivo="<carpeta>/logs_servicios.txt (no versionado)", por_servicio=por_servicio)


def desmontar(pila, ev):
    log("desmontando la pila desechable")
    d = ev["desmontaje"] = {}
    rc, out, err, seg = pila.compose("down", "-v", "--rmi", "local", "--remove-orphans", timeout=600)
    d.update(comando=f"docker compose -p {pila.proyecto} -f compose.yaml -f <override> down -v --rmi local --remove-orphans",
             rc=rc, segundos=seg)
    # --rmi local no borra imágenes con «image:» propio: la etiqueta del proyecto se borra por nombre.
    existe = sh(["docker", "image", "inspect", pila.imagen], timeout=60)[0] == 0
    if existe:
        d["rmi_imagen_servicio_rc"] = sh(["docker", "image", "rm", pila.imagen], timeout=120)[0]
    d["restos"] = restos(pila.proyecto)
    d["limpio"] = not any(d["restos"].values())


# --------------------------------------------------------------------------- principal
def guardar(ruta, datos):
    ruta.write_text(json.dumps(datos, ensure_ascii=False, indent=1, default=str) + "\n", encoding="utf-8")
    log("evidencia:", ruta.relative_to(ROOT).as_posix())


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--carpeta", required=True, help="carpeta de trabajo NUEVA fuera del repo (clon, override, registros)")
    ap.add_argument("--proyecto", default="pulso-f7", help="nombre del proyecto de Compose desechable")
    ap.add_argument("--puertos", type=int, default=200,
                    help="desplazamiento sobre 5000/8000/8001/8002/8080 (200 → 5200/8200/8201/8202/8280)")
    ap.add_argument("--esperar-cierre", choices=("auto", "si", "no"), default="auto",
                    help="esperar el próximo HH:05 (auto: solo si faltan menos de --ventana minutos)")
    ap.add_argument("--ventana", type=float, default=25, help="minutos máximos hasta el HH:05 en modo auto")
    ap.add_argument("--espera-salud", type=int, default=900, help="segundos máximos para que la pila esté sana")
    ap.add_argument("--espera-cierre-max", type=int, default=2400,
                    help="segundos máximos tras el HH:05 (el DAG reintenta observar hasta ~HH:35)")
    ap.add_argument("--mantener", action="store_true", help="no desmontar la pila al terminar")
    ap.add_argument("--sobrescribir", action="store_true", help="reemplazar la evidencia del mismo día si existe")
    args = ap.parse_args(argv)

    carpeta = Path(args.carpeta).resolve()
    if args.proyecto == PILA_PRINCIPAL or args.puertos == 0:
        ap.error("el proyecto y los puertos deben ser distintos de los de la pila principal")
    if carpeta.exists() and any(carpeta.iterdir()):
        ap.error("--carpeta debe ser nueva o estar vacía")
    if ROOT in carpeta.parents or carpeta == ROOT:
        ap.error("--carpeta debe quedar fuera del repositorio")
    pila = Pila(args)
    ocupados = [p for p in pila.puertos.values() if puerto_ocupado(p)]
    if ocupados:
        ap.error(f"puertos ocupados: {ocupados}")
    if restos(args.proyecto)["contenedores"]:
        ap.error(f"ya hay contenedores del proyecto {args.proyecto}")

    inicio = ahora()
    hoy, sello = inicio.date(), f"{inicio:%Y%m%d}"
    salida_c = AUDITORIA / f"evidencia_compose_limpio_{sello}.json"
    salida_r = AUDITORIA / f"evidencia_reinicio_umd_vivo_{sello}.json"
    for s in (salida_c, salida_r):
        if s.exists() and not args.sobrescribir:
            ap.error(f"{s.name} ya existe (use --sobrescribir para reemplazar la de este día)")
    comando = " ".join(["python entrenamiento/auditoria/pila_desechable.py", "--carpeta <carpeta temporal nueva>",
                        f"--proyecto {args.proyecto}", f"--puertos {args.puertos}",
                        f"--esperar-cierre {args.esperar_cierre}"] + (["--mantener"] if args.mantener else []))
    commit = sh(["git", "-C", str(ROOT), "rev-parse", "--short", "HEAD"])[1].strip()
    from metadatos_git import sin_commit   # misma carpeta que este script
    # «commit» es el del clon (lo que se construye); «sin_commit», los cambios del árbol de trabajo donde corre
    # este script (el script mismo puede no estar en ese commit).
    cabecera = dict(modo=MODO, generado=iso(inicio), commit=commit, sin_commit=sin_commit(ROOT), comando=comando)
    ev_c = dict(prueba="Pila desechable desde un clon limpio: arranque, humo, cierres y desmontaje (F7, P3)",
                **cabecera, proyecto=args.proyecto, puertos=pila.puertos, imagen_servicio=pila.imagen,
                entorno=dict(env_file="ausente en el clon (required: false)",
                             docker_compose=sh(["docker", "compose", "version", "--short"])[1].strip()),
                pila_principal_antes=estado_principal())
    ev_r = dict(prueba="Reinicio real (aceptación 2), persistencia de la UMD (A6) y LLM apagado (O12/O13) "
                       "sobre la pila desechable (F7)", **cabecera, proyecto=args.proyecto, puertos=pila.puertos)
    errores = []
    try:
        clonar(pila, ev_c)
        escribir_override(pila, ev_c)
        levantar(pila, ev_c, args.espera_salud)
        humo(pila, ev_c, hoy)
        cierre_de_arranque(pila, ev_c, 900)
        prox = (ahora() + timedelta(hours=1)).replace(minute=5, second=0, microsecond=0)
        if ahora() < ahora().replace(minute=5, second=0, microsecond=0):
            prox = ahora().replace(minute=5, second=0, microsecond=0)
        faltan = (prox - ahora()).total_seconds() / 60
        esperar = args.esperar_cierre == "si" or (args.esperar_cierre == "auto" and faltan <= args.ventana)
        ev_r["plan_de_cierre"] = dict(proximo_hh05=iso(prox), minutos_faltantes=round(faltan, 1), esperar=esperar)
        marcar_umd(pila, ev_r, prox - timedelta(hours=1) if esperar else None)
        reinicio(pila, ev_r, hoy, 300)
        asistente_apagado(pila, ev_r, hoy)
        if esperar:
            cierre_siguiente(pila, ev_r, prox, args.espera_cierre_max)
        else:
            ev_r["cierre_siguiente"] = dict(omitido=f"faltaban {faltan:.1f} min para el HH:05 (> {args.ventana}); "
                                                    "vale el cierre de arranque de evidencia_compose_limpio")
        historial_airflow(pila, ev_c)
        registros(pila, ev_c)
    except Exception as exc:          # se registra y se desmonta igual
        errores.append(pila.limpiar(f"{type(exc).__name__}: {exc}"))
        log("ERROR:", errores[-1])
        try:
            registros(pila, ev_c)
        except Exception:
            pass
    finally:
        if args.mantener:
            ev_c["desmontaje"] = dict(omitido="--mantener")
        else:
            desmontar(pila, ev_c)
        ev_c["pila_principal_despues"] = estado_principal()
        antes, despues = ev_c["pila_principal_antes"], ev_c["pila_principal_despues"]
        ev_c["pila_principal_intacta"] = dict(
            mismos_contenedores_y_arranques={n: (c["iniciado"], c["reinicios"]) for n, c in antes["contenedores"].items()}
            == {n: (c["iniciado"], c["reinicios"]) for n, c in despues["contenedores"].items()},
            misma_imagen_servicio=antes["imagen_servicio"] == despues["imagen_servicio"] and bool(antes["imagen_servicio"]),
            # en ejecución y sanos; el servicio de una sola vez (modelos) cuenta si terminó con 0
            todos_sanos=all((c["estado"] == "running" and c["salud"] in ("healthy", ""))
                            or (c["estado"] == "exited" and c.get("codigo_salida") == "0")
                            for c in despues["contenedores"].values()))
        fin = iso()
        for ev in (ev_c, ev_r):
            ev.update(terminado=fin, completo=not errores, errores=errores)
        ev_r["evidencia_relacionada"] = salida_c.relative_to(ROOT).as_posix()
        guardar(salida_c, ev_c)
        guardar(salida_r, ev_r)
    return 1 if errores else 0


if __name__ == "__main__":
    sys.exit(main())
