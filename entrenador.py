"""Servicio de reentrenamiento de Pulso (F7d), separado del servicio operativo.

Corre en su propio contenedor (CPU aislada del pronóstico en vivo) y expone, con la biblioteca estándar:

    GET  /salud        -> 200 {"estado": "ok"}
    GET  /estado       -> 200 {"corridas": [últimas 20], "ultimo_dia_datos": "AAAA-MM-DD", "en_curso": bool}
    POST /reentrenar?motivo=mensual|deriva|manual[&corte=AAAA-MM-DD]

Política (aprobada): reentrenar = reajustar la MISMA especificación con todos los datos firmes; el candidato
se compara con el operativo en las 2 semanas más recientes que no vio (reentrenamiento.evaluar) y, si no es
peor, se registra en MLflow con alias «candidato». Nunca pasa a producción solo: lo promueve una persona
con «registro_mlflow.py promover».

POST /reentrenar (síncrono; puede tardar minutos):
- Con PULSO_CIERRE_TOKEN definido exige la cabecera X-Pulso-Token (hmac.compare_digest) -> 401.
- Corte por defecto: mensual = día 1 del mes en curso (hora de Guatemala, UTC-6 fija); deriva = hoy −
  DIAS_FIRMEZA; manual = obligatorio. Motivo o corte inválidos, o corte futuro -> 422.
- 200 {"estado": "ya_hecho", ...} si ya hay una corrida ok/no_apto con el mismo (motivo, corte).
- 409 {"estado": "en_curso"} si ya hay un entrenamiento corriendo (candado de hilo + de archivo).
- 409 {"estado": "pendiente", "faltan": [...]} si faltan datos firmes (posdespacho del AMM hasta D+10).
- 200 {"estado": "ok"|"no_apto", "corrida", "decisiones", "versiones_candidato"} al terminar.
- 500 {"estado": "error", "mensaje"} ante cualquier otro fallo.

Estado en disco (PULSO_ENTRENADOR_DATOS, por defecto /datos):
- ampliado.csv: días posteriores a historico.csv (9 columnas de reentrenamiento.COLUMNAS). Solo se le
  AGREGAN días firmes (D <= hoy − DIAS_FIRMEZA) en orden; un día ya escrito nunca se reescribe.
- corridas.json: lista de corridas {id, motivo, corte, inicio, fin, estado, decisiones, run_id_mlflow,
  versiones_candidato, mensaje}.
- corridas/<id>/informe.json y corridas/<id>/artefactos/ (los artefactos finales del candidato).

Fuentes: posdespacho y programa vigente desde GET {PULSO_URL}/api/amm/archivos/{fecha}; clima de
Open-Meteo con reentrenamiento.clima_open_meteo; operativo = versiones con alias «operativo» en MLflow
(registro_mlflow.materializar) o, sin MLFLOW_TRACKING_URI, los archivos de la imagen.

El núcleo (reentrenamiento.py) se importa de forma perezosa y es inyectable (pruebas)."""
import argparse
import csv
import hmac
import io
import json
import os
import shutil
import sys
import tempfile
import threading
import traceback
from datetime import date, datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit
from urllib.request import Request, urlopen

import registro_mlflow

ROOT = Path(__file__).resolve().parent
GT = timezone(timedelta(hours=-6))
MOTIVOS = ("mensual", "deriva", "manual")
MAX_CORRIDAS_ESTADO = 20
USER_AGENT = "Pulso-Demanda/1.0"
TIMEOUT_HTTP = 60


def _nucleo():
    import reentrenamiento
    return reentrenamiento


def hoy_gt():
    return datetime.now(GT).date()


def _ahora_iso():
    return datetime.now(GT).isoformat(timespec="seconds")


def http_get(url, timeout=TIMEOUT_HTTP):
    """GET con User-Agent propio; devuelve los bytes de la respuesta o lanza."""
    with urlopen(Request(url, headers={"User-Agent": USER_AGENT}), timeout=timeout) as r:
        return r.read()


class FuentesPulso:
    """Insumos de un día D tomados del servicio pulso (lo que ya recuperó del AMM) y de Open-Meteo.

    - posdespacho(D): Demanda SNI horaria (24) del archivo tipo «posdespacho» de mayor id, o None. También
      None mientras la cola de pulso siga vigilando ese posdespacho (estado distinto de «completo»): pulso
      cierra la vigilancia en su consulta de D+11 00:00 y, si el AMM no respondía a esa hora, la versión
      guardada todavía puede no ser la última. Sin entrada de cola (días antiguos) se acepta lo guardado.
    - programa(D): DEM/Local (24) del archivo tipo «programa» marcado vigente (original o mayor V), o None.
    - clima(D): {hora: (temperatura, nubosidad, radiación, viento)} con la agregación de producción."""

    def __init__(self, url, get=http_get, nucleo=None):
        self.url = url.rstrip("/")
        self.get = get
        self.nucleo = nucleo
        self._cache = {}

    def _archivos(self, dia):
        if dia not in self._cache:
            datos = json.loads(self.get(f"{self.url}/api/amm/archivos/{dia.isoformat()}"))
            self._cache[dia] = (datos.get("archivos") or [], datos.get("cola") or [])
        return self._cache[dia][0]

    def _vigilando(self, dia, tipo):
        """True si la cola de pulso tiene (tipo, D) en un estado distinto de «completo»."""
        self._archivos(dia)
        return any(c.get("tipo") == tipo and c.get("estado") != "completo" for c in self._cache[dia][1])

    @staticmethod
    def _horas(valores):
        if not isinstance(valores, list) or len(valores) != 24:
            return None
        if not all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in valores):
            return None
        return [float(v) for v in valores]

    def posdespacho(self, dia):
        pd = [a for a in self._archivos(dia) if a.get("tipo") == "posdespacho"]
        if not pd or self._vigilando(dia, "posdespacho"):
            return None
        ultimo = max(pd, key=lambda a: a["id"])
        return self._horas((ultimo.get("lectura") or {}).get("horas"))

    def programa(self, dia):
        vig = [a for a in self._archivos(dia) if a.get("tipo") == "programa" and a.get("vigente")]
        if not vig:
            return None
        return self._horas((max(vig, key=lambda a: a["id"]).get("lectura") or {}).get("programa"))

    def clima(self, dia):
        nucleo = self.nucleo or _nucleo()
        return dict(enumerate(nucleo.clima_open_meteo(dia, self.get)))


class Rechazo(Exception):
    """Solicitud inválida (422)."""


class Entrenador:
    """Lógica del servicio, independiente de HTTP. Todo lo externo es inyectable:

    nucleo: módulo con el contrato de reentrenamiento.py (§3); fuentes: objeto con posdespacho/programa/
    clima; operativo: f(destino) -> (carpeta con layout de release, descripción); registrar:
    f(carpeta_artefactos, informe) -> {run_id, versiones, decisiones}; hoy: f() -> date (GT)."""

    def __init__(self, datos, *, nucleo=None, fuentes=None, operativo=None, registrar=None, hoy=None,
                 token=None, historico=None, feriados=None):
        self.datos = Path(datos)
        self.datos.mkdir(parents=True, exist_ok=True)
        self._nucleo_inyectado = nucleo
        self.fuentes = fuentes
        self.operativo = operativo or operativo_por_defecto
        self.registrar = registrar or registrar_mlflow
        self.hoy = hoy or hoy_gt
        self.token = (os.environ.get("PULSO_CIERRE_TOKEN", "") if token is None else token).strip()
        self.historico = Path(historico) if historico else ROOT / "historico.csv"
        self.ruta_feriados = Path(feriados) if feriados else ROOT / "models" / "feriados.json"
        self._candado = threading.Lock()
        self._candado_corridas = threading.Lock()

    # ------------------------------------------------------------------ rutas y estado
    @property
    def nucleo(self):
        return self._nucleo_inyectado or _nucleo()

    @property
    def ampliado(self):
        return self.datos / "ampliado.csv"

    @property
    def ruta_corridas(self):
        return self.datos / "corridas.json"

    def corridas(self):
        with self._candado_corridas:
            if not self.ruta_corridas.exists():
                return []
            return json.loads(self.ruta_corridas.read_text(encoding="utf-8"))

    def _guardar_corrida(self, corrida):
        """Agrega o reemplaza (por id) una corrida en corridas.json con escritura atómica."""
        with self._candado_corridas:
            lista = (json.loads(self.ruta_corridas.read_text(encoding="utf-8"))
                     if self.ruta_corridas.exists() else [])
            lista = [c for c in lista if c["id"] != corrida["id"]] + [corrida]
            tmp = self.ruta_corridas.with_suffix(".json.tmp")
            tmp.write_text(json.dumps(lista, ensure_ascii=False, indent=1), encoding="utf-8", newline="\n")
            tmp.replace(self.ruta_corridas)

    @staticmethod
    def _ultima_fecha(ruta):
        """Fecha (str) de la última fila de un CSV cuya primera columna es la fecha, o None."""
        if not ruta.exists():
            return None
        ultima = None
        with open(ruta, encoding="utf-8-sig", newline="") as f:
            for fila in csv.reader(f):
                if fila and fila[0] and fila[0] != "date":
                    ultima = fila[0]
        return ultima

    def ultimo_dia_datos(self):
        return self._ultima_fecha(self.ampliado) or self._ultima_fecha(self.historico)

    def estado(self):
        en_curso = self._candado.locked()
        return dict(corridas=self.corridas_recientes(), ultimo_dia_datos=self.ultimo_dia_datos(),
                    en_curso=en_curso)

    def corridas_recientes(self):
        """Las últimas MAX_CORRIDAS_ESTADO corridas de cualquier estado unidas a las últimas
        MAX_CORRIDAS_ESTADO terminadas (ok/no_apto), en el orden de corridas.json. Sin la unión, una racha
        de intentos pendientes o con error sacaría de la lista la mensual del mes y el DAG volvería a
        pedirla (ya_hecho) en vez de evaluar la deriva."""
        todas = self.corridas()
        terminadas = [c for c in todas if c.get("estado") in ("ok", "no_apto")][-MAX_CORRIDAS_ESTADO:]
        ids = {c["id"] for c in todas[-MAX_CORRIDAS_ESTADO:]} | {c["id"] for c in terminadas}
        return [c for c in todas if c["id"] in ids]

    def autorizado(self, recibido):
        if not self.token:
            return True
        return hmac.compare_digest(str(recibido or "").encode("utf-8", "surrogateescape"),
                                   self.token.encode("utf-8"))

    # ------------------------------------------------------------------ validación
    def corte_de(self, motivo, corte_txt):
        """Corte (date) de la solicitud o Rechazo (422)."""
        if motivo not in MOTIVOS:
            raise Rechazo(f"motivo inválido {motivo!r}; use {', '.join(MOTIVOS)}")
        hoy = self.hoy()
        if corte_txt:
            try:
                corte = date.fromisoformat(corte_txt)
            except ValueError:
                raise Rechazo(f"corte inválido {corte_txt!r}; use AAAA-MM-DD") from None
        elif motivo == "mensual":
            corte = hoy.replace(day=1)
        elif motivo == "deriva":
            corte = hoy - timedelta(days=self.nucleo.DIAS_FIRMEZA)
        else:
            raise Rechazo("el motivo manual requiere corte=AAAA-MM-DD")
        if corte > hoy:
            raise Rechazo(f"el corte {corte} es futuro (hoy {hoy} en Guatemala)")
        return corte

    def ya_hecha(self, motivo, corte):
        for c in reversed(self.corridas()):
            if c["motivo"] == motivo and c["corte"] == corte.isoformat() and c["estado"] in ("ok", "no_apto"):
                return c
        return None

    # ------------------------------------------------------------------ datos
    def filas(self):
        R = self.nucleo
        filas = R.leer_filas(self.historico)
        if self.ampliado.exists():
            filas = R.unir(filas, self._con_feriados_vigentes(R.leer_filas(self.ampliado)))
        return filas

    def _con_feriados_vigentes(self, filas):
        """es_feriado de las filas de ampliado.csv recalculado con el feriados.json vigente.

        ampliado.csv nunca se reescribe y guarda el es_feriado del momento en que se agregó cada día. Si
        después se corrige el calendario (p. ej. el traslado anual del Día del Ejército), la serie y
        feriados.json quedarían en desacuerdo y calendario_horas rechazaría todo reentrenamiento. El
        calendario es un dato de referencia, no una medición: manda el vigente. historico.csv no se toca."""
        dias = self.feriados()
        return [dict(f, es_feriado=int(int(f["hour"]) >= int(dias.get(str(f["date"]), 24)))) for f in filas]

    def feriados(self):
        return json.loads(self.ruta_feriados.read_text(encoding="utf-8"))["dias"]

    def agregar_ampliado(self, nuevas, hoy):
        """Agrega a ampliado.csv las filas de días firmes posteriores al último día guardado, en orden y por
        días completos. Nunca reescribe: el archivo existente se conserva byte a byte y se le añade al
        final. Cualquier fila de un día no firme, repetido o anterior al último -> ValueError sin escribir."""
        R = self.nucleo
        if not nuevas:
            return []
        limite = hoy - timedelta(days=R.DIAS_FIRMEZA)
        ultimo = self.ultimo_dia_datos()
        por_dia = {}
        for f in nuevas:
            por_dia.setdefault(f["date"], []).append(f)
        dias = list(por_dia)
        if dias != sorted(dias) or len(set(dias)) != len(dias):
            raise ValueError("ampliado: los días nuevos no vienen en orden")
        for d in dias:
            if ultimo and d <= ultimo:
                raise ValueError(f"ampliado: el día {d} ya está en los datos (último {ultimo}); no se reescribe")
            if date.fromisoformat(d) > limite:
                raise ValueError(f"ampliado: el día {d} no es firme (límite {limite})")
            horas = [int(f["hour"]) for f in por_dia[d]]
            if horas != list(range(24)):
                raise ValueError(f"ampliado: el día {d} no trae sus 24 horas en orden")
        texto = io.StringIO()
        w = csv.writer(texto, lineterminator="\n")
        if not self.ampliado.exists():
            w.writerow(R.COLUMNAS)
        for fila in nuevas:
            w.writerow([fila[c] for c in R.COLUMNAS])
        with open(self.ampliado, "a", encoding="utf-8", newline="") as f:   # una sola escritura al final
            f.write(texto.getvalue())
            f.flush()
            os.fsync(f.fileno())
        return dias

    # ------------------------------------------------------------------ corrida
    def _nuevo_id(self, motivo):
        base = datetime.now(GT).strftime("%Y%m%dT%H%M%S") + "-" + motivo
        usados = {c["id"] for c in self.corridas()}
        ident, i = base, 1
        while ident in usados or (self.datos / "corridas" / ident).exists():
            i += 1
            ident = f"{base}-{i}"
        return ident

    def reentrenar(self, motivo, corte_txt=None):
        """Atiende POST /reentrenar. Devuelve (código HTTP, cuerpo JSON)."""
        try:
            corte = self.corte_de(motivo, corte_txt)
        except Rechazo as exc:
            return 422, dict(estado="rechazado", mensaje=str(exc))
        previa = self.ya_hecha(motivo, corte)
        if previa:
            return 200, self._ya_hecho(previa)
        if not self._candado.acquire(blocking=False):
            return 409, dict(estado="en_curso")
        try:
            from filelock import FileLock, Timeout
            archivo = FileLock(str(self.datos / ".entrenador.lock"), timeout=0)
            try:
                archivo.acquire()
            except Timeout:
                return 409, dict(estado="en_curso")
            try:
                previa = self.ya_hecha(motivo, corte)
                if previa:
                    return 200, self._ya_hecho(previa)
                return self._correr(motivo, corte)
            finally:
                archivo.release()
        finally:
            self._candado.release()

    @staticmethod
    def _ya_hecho(c):
        return dict(estado="ya_hecho", corrida=c["id"], estado_corrida=c["estado"], motivo=c["motivo"],
                    corte=c["corte"], decisiones=c.get("decisiones"),
                    versiones_candidato=c.get("versiones_candidato") or {})

    def _correr(self, motivo, corte):
        R = self.nucleo
        hoy = self.hoy()
        corrida = dict(id=self._nuevo_id(motivo), motivo=motivo, corte=corte.isoformat(), inicio=_ahora_iso(),
                       fin=None, estado="en_curso", decisiones=None, run_id_mlflow=None,
                       versiones_candidato={}, mensaje=None)
        carpeta = self.datos / "corridas" / corrida["id"]
        try:
            feriados = self.feriados()
            filas = self.filas()
            try:
                fuentes = self.fuentes or FuentesPulso(os.environ.get("PULSO_URL", "http://localhost:8000"),
                                                       nucleo=R)
                nuevas = R.ampliar(filas, corte, hoy, fuentes.posdespacho, fuentes.programa, fuentes.clima,
                                   feriados)
            except R.Pendiente as exc:
                faltan = [str(x) for x in (getattr(exc, "faltan", None) or [str(exc)])]
                corrida.update(estado="pendiente", fin=_ahora_iso(), mensaje="faltan: " + "; ".join(faltan))
                self._guardar_corrida(corrida)
                return 409, dict(estado="pendiente", faltan=faltan, corrida=corrida["id"])
            agregados = self.agregar_ampliado(nuevas, hoy)
            if agregados:
                filas = R.unir(filas, nuevas)
            S = R.serie(R.recortar(filas, corte))
            with tempfile.TemporaryDirectory() as temp:
                carpeta_oper, origen = self.operativo(Path(temp) / "operativo")
                operativo = R.cargar_artefactos(Path(carpeta_oper))
                informe, art = R.reentrenar(S, corte, operativo, feriados)
            informe = dict(informe, motivo=motivo, corrida=corrida["id"], corte=corte.isoformat(),
                           operativo_origen=origen, dias_agregados=agregados)
            carpeta.mkdir(parents=True, exist_ok=True)
            R.escribir_artefactos(art, carpeta / "artefactos")
            (carpeta / "informe.json").write_text(json.dumps(informe, ensure_ascii=False, indent=1,
                                                             default=str), encoding="utf-8", newline="\n")
            informe = json.loads((carpeta / "informe.json").read_text(encoding="utf-8"))
            registro = self.registrar(carpeta / "artefactos", informe)
            decisiones = registro.get("decisiones") or registro_mlflow.decisiones_de(informe)
            versiones = registro.get("versiones") or {}
            corrida.update(estado="ok" if versiones else "no_apto", fin=_ahora_iso(), decisiones=decisiones,
                           run_id_mlflow=registro.get("run_id"), versiones_candidato=versiones)
            self._guardar_corrida(corrida)
            return 200, dict(estado=corrida["estado"], corrida=corrida["id"], corte=corrida["corte"],
                             decisiones=decisiones, versiones_candidato=versiones,
                             run_id_mlflow=corrida["run_id_mlflow"])
        except Exception as exc:  # noqa: BLE001 - se registra la corrida fallida y se responde 500
            traceback.print_exc(file=sys.stderr)
            corrida.update(estado="error", fin=_ahora_iso(), mensaje=f"{type(exc).__name__}: {exc}"[:500])
            self._guardar_corrida(corrida)
            return 500, dict(estado="error", corrida=corrida["id"], mensaje=corrida["mensaje"])


# ---------------------------------------------------------------------- dependencias por defecto
def operativo_por_defecto(destino):
    """Carpeta con los artefactos vigentes y su origen: las versiones «operativo» de MLflow si hay
    MLFLOW_TRACKING_URI; si no, los archivos con que se construyó la imagen (los del repositorio)."""
    destino = Path(destino)
    if os.environ.get("MLFLOW_TRACKING_URI"):
        from mlflow.tracking import MlflowClient
        versiones = registro_mlflow.materializar(MlflowClient(), destino)
        return destino, dict(fuente="mlflow", versiones=versiones)
    (destino / "models").mkdir(parents=True, exist_ok=True)
    for rel in ("weights.json", "next_weights.json", "models/config.json", "models/trees.model"):
        shutil.copyfile(ROOT / rel, destino / rel)
    if (ROOT / "models" / "elasticnet.json").exists():      # comparador ElasticNet (opcional)
        shutil.copyfile(ROOT / "models" / "elasticnet.json", destino / "models" / "elasticnet.json")
    return destino, dict(fuente="archivos de la imagen")


def registrar_mlflow(carpeta, informe):
    from mlflow.tracking import MlflowClient
    return registro_mlflow.registrar_candidato(MlflowClient(), carpeta, informe)


# ---------------------------------------------------------------------- HTTP
def manejador(entrenador):
    class Manejador(BaseHTTPRequestHandler):
        server_version = "PulsoEntrenador/1.0"

        def _responder(self, codigo, cuerpo):
            datos = json.dumps(cuerpo, ensure_ascii=False, default=str).encode("utf-8")
            self.send_response(codigo)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(datos)))
            self.end_headers()
            self.wfile.write(datos)

        def do_GET(self):
            ruta = urlsplit(self.path).path
            if ruta == "/salud":
                self._responder(200, dict(estado="ok"))
            elif ruta == "/estado":
                self._responder(200, entrenador.estado())
            else:
                self._responder(404, dict(estado="no_encontrado"))

        def do_POST(self):
            partes = urlsplit(self.path)
            if partes.path != "/reentrenar":
                self._responder(404, dict(estado="no_encontrado"))
                return
            largo = int(self.headers.get("Content-Length") or 0)
            if largo:
                self.rfile.read(largo)
            if not entrenador.autorizado(self.headers.get("X-Pulso-Token")):
                self._responder(401, dict(estado="no_autorizado", mensaje="Falta o no coincide X-Pulso-Token"))
                return
            q = parse_qs(partes.query)
            motivo = (q.get("motivo") or [""])[0]
            corte = (q.get("corte") or [None])[0]
            self._responder(*entrenador.reentrenar(motivo, corte))

        def log_message(self, formato, *args):
            sys.stderr.write("%s - %s\n" % (self.address_string(), formato % args))

    return Manejador


def servidor(entrenador, host="127.0.0.1", port=8002):
    srv = ThreadingHTTPServer((host, port), manejador(entrenador))
    srv.daemon_threads = True
    return srv


def main(argv=None):
    ap = argparse.ArgumentParser(description="Servicio de reentrenamiento de Pulso")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8002)
    args = ap.parse_args(argv)
    ent = Entrenador(os.environ.get("PULSO_ENTRENADOR_DATOS", "/datos"))
    srv = servidor(ent, args.host, args.port)
    print(f"Entrenador de Pulso en {args.host}:{args.port} (datos en {ent.datos})", flush=True)
    try:
        srv.serve_forever()
    finally:
        srv.server_close()


if __name__ == "__main__":
    main()
