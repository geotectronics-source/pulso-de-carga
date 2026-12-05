"""Prueba de integración de extremo a extremo del cierre horario (F4), sin red.

Simula la JORNADA COMPLETA del 29/11/2026 con el navegador cerrado: 24 ejecuciones del DAG
pulso_cierre_horario a las HH:05 GT (de 01:05 del 29/11 a 00:05 del 30/11). El DAG real
(airflow/dags/pulso_cierre_horario.py, importado con módulos de Airflow falsos como en
test_dag_airflow) y su cliente real (pulso_cliente) hablan HTTP con el servicio a través de
fastapi.testclient: solo se sustituye ``pulso_cliente.urlopen``. Un pequeño planificador emula la
semántica de Airflow que importa aquí: reintentos por tarea (observar cada minuto, las demás cada
5 min), reglas de disparo all_success / all_done, XCom, AirflowFailException sin reintento y
on_failure_callback al agotar reintentos.

Fuente simulada (como test_cierre_horario): gráfica del AMM con DEM SNI de historico.csv y
programa de WEB28112026V1/WEB29112026V1; programas del 30/11 derivados del 29/11. Un programa solo
es visible cuando la etapa «recuperar» (amm_recuperacion.ciclo sustituido) lo «recibe»: así la hora
de recepción es la del ciclo que lo descargó, como en producción.

Escenarios: revisión del DEM SNI de las 09:00 por el AMM después de congelarla (las vistas siguen el
cierre persistido), fuente tardía (DEM SNI de 07:00 publicado a las 08:07: observar lo toma en su
3.er intento, al minuto), clima tardío (Open-Meteo sin
la hora 04:00 hasta 05:40: pronosticar agota su plazo de HH:20 con incidencia y el reporte sale a las 05:20), programa de mañana V0 a media
mañana y revisión V1 a media tarde (otra emisión con su hora de recepción), umbral exacto ±5 % y
superado, recuperar fallido con incidencia (el reporte sale igual), UMD marcada por el operador antes
de un reinicio, reinicio del servicio a mitad de jornada (nueva instancia de TestClient sobre la misma
base; el primer intento de las 13:05 encuentra el servicio caído), segundo intento completo de un
cierre y medianoche. Al final compara el DEM SNI de cada hora entre lo almacenado en cierre/reporte,
el texto de WhatsApp, /api/operacion, live_run, /api/pronostico y el Excel que arma dist/export.js
(ejecutado con Node) y guarda el resumen ("modo": "simulado").

Excel y Node: sin ``node`` en el PATH la comparación del Excel no se hace y queda a la vista como
prueba omitida (test_j2_excel_igual_al_cierre_con_node); el resto de las vistas se compara igual.

Evidencia: por defecto el resumen se escribe en una carpeta temporal
(<temp>/pulso_evidencia/evidencia_cierre_simulado.json) para que correr las pruebas no modifique el
repositorio. Para regenerar la evidencia versionada
entrenamiento/auditoria/evidencia_cierre_simulado.json (exige Node, para que el Excel quede
verificado), desde la raíz del repositorio:

    PULSO_EVIDENCIA=1 python pruebas.py test_e2e_cierre          (Git Bash / Linux / macOS)
    $env:PULSO_EVIDENCIA="1"; python pruebas.py test_e2e_cierre  (PowerShell)

El archivo lleva además "generado" (hora GT), "commit" (git rev-parse --short HEAD), "sin_commit" (archivos
con cambios sin commit al generarlo; [] = el árbol coincide con el commit) y "comando"."""
import importlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from contextlib import ExitStack
from copy import deepcopy
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit

from fastapi.testclient import TestClient
from openpyxl import load_workbook

import amm_recuperacion as ar
import cierre_horario as ch
import operacion_api
import pronostico_vivo as pv
import service
from horizon import GT
from test_cierre_horario import CLIMA, HIST, PLANES, D28, D29, mixto
from test_dag_airflow import FailEx, stubs   # también añade airflow/dags a sys.path
import pulso_cliente as pc

ROOT = Path(__file__).resolve().parent
EVIDENCIA_REPO = ROOT / "entrenamiento" / "auditoria" / "evidencia_cierre_simulado.json"
EVIDENCIA_TEMPORAL = Path(tempfile.gettempdir()) / "pulso_evidencia" / "evidencia_cierre_simulado.json"


def evidencia_versionada():
    """True solo con PULSO_EVIDENCIA=1: entonces se reescribe la evidencia versionada del repositorio."""
    return os.environ.get("PULSO_EVIDENCIA", "").strip() == "1"


def destino_evidencia():
    return EVIDENCIA_REPO if evidencia_versionada() else EVIDENCIA_TEMPORAL


def _commit():
    try:
        r = subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=ROOT, capture_output=True, text=True, timeout=10)
        return r.stdout.strip() or "sin-commit"
    except (OSError, subprocess.SubprocessError):
        return "sin-commit"


def _sin_commit():
    """Archivos con cambios sin commit (entrenamiento/auditoria/metadatos_git.py); None si git no responde."""
    ruta = str(ROOT / "entrenamiento" / "auditoria")
    if ruta not in sys.path:
        sys.path.insert(0, ruta)
    from metadatos_git import sin_commit
    return sin_commit(ROOT)


def _comando():
    """Comando con el que se corrió esta prueba, sin rutas personales (solo nombres de archivo)."""
    prog = sys.argv[0] if sys.argv else ""
    base = "python -m unittest" if "unittest" in prog else f"python {Path(prog).name}".strip()
    args = [Path(a).name if ("/" in a or "\\" in a) else a for a in sys.argv[1:]]
    return " ".join((["PULSO_EVIDENCIA=1"] if evidencia_versionada() else []) + [base] + args)
D30 = date(2026, 11, 30)
REALES = {10: "1.05", 11: "0.95", 12: "1.0501", 13: "0.9499"}   # ±5 % exacto (fuera) y superado
TARDIA = (D29, 7)            # su DEM SNI aparece a las 08:07 (3.er intento de observar, cada minuto)
PUBLICA_TARDIA = datetime(2026, 11, 29, 8, 7, tzinfo=GT)
REVISADA = (D29, 9, 37.0, datetime(2026, 11, 29, 11, 0, tzinfo=GT))   # el AMM sube 37 MW la hora 09 a las 11:00
FALLA_RECUPERAR = "2026-11-29T02"
CLIMA_TARDIO = ("2026-11-29T04:00", datetime(2026, 11, 29, 5, 40, tzinfo=GT))   # Open-Meteo caído hasta 05:40
CAIDA = (datetime(2026, 11, 29, 12, 50, tzinfo=GT), datetime(2026, 11, 29, 13, 10, tzinfo=GT))
UMD_HORA = 12
INCIDENCIAS = [(FALLA_RECUPERAR, "recuperar"), ("2026-11-29T04", "pronosticar")]


def gt(d, h, m=5):
    return datetime(d.year, d.month, d.day, h, m, tzinfo=GT)


def plan_d30(base, archivo, version, factor):
    """Programa del 30/11 derivado del 29/11 (no hay libro de ejemplo): V1 sube 3 % de 17 a 21 h."""
    p = deepcopy(base)
    p["file"] = archivo
    for h, x in enumerate(p["hours"]):
        if 17 <= h <= 21:
            x["local"] = float(Decimal(str(x["local"])) * Decimal(factor))
    return dict(p, version=version, clase="V" if version else "original", sha256=f"{version:064d}")


class FuenteJornada:
    """Sustituto de operacion.collect con reloj simulado y programas recibidos por el ciclo."""
    def __init__(self, reloj):
        self.reloj = reloj
        self.reales = {(D29, h): float(Decimal(str(PLANES[D29]["hours"][h]["local"])) * Decimal(f))
                       for h, f in REALES.items()}
        pre = "2026-11-27T15:05:00-06:00"
        self.publicaciones = [   # (día, plan, publicado en el AMM, recibido por Pulso)
            [D28, dict(PLANES[D28], version=1, clase="V", sha256="28" * 32), pre, pre],
            [D29, dict(PLANES[D29], version=1, clase="V", sha256="29" * 32), pre, pre],
            [D30, plan_d30(PLANES[D29], "WEB30112026.xlsx", 0, "1"), "2026-11-29T10:40:00-06:00", None],
            [D30, plan_d30(PLANES[D29], "WEB30112026V1.xlsx", 1, "1.03"), "2026-11-29T15:12:00-06:00", None]]

    def recibir(self, ahora):
        nuevas = []
        for pub in self.publicaciones:
            if pub[3] is None and datetime.fromisoformat(pub[2]) <= ahora:
                pub[3] = ahora.isoformat(timespec="seconds")
                nuevas.append(dict(tipo="programa", fecha=str(pub[0]), nombre=pub[1]["file"], clase=pub[1]["clase"],
                                   version=pub[1]["version"], sha256=pub[1]["sha256"], primera_recepcion=pub[3]))
        return nuevas

    def plan(self, day):
        vistos = [p for p in self.publicaciones if p[0] == day and p[3] is not None]
        if not vistos:
            return None
        d, plan, _, recibido = max(vistos, key=lambda p: p[1]["version"])
        return dict(deepcopy(plan), primera_recepcion=recibido)

    def __call__(self, day):
        when = self.reloj()
        scada = []
        for h in range(24):
            r = HIST.get((str(day), h))
            oculta = (day, h) == TARDIA and when < PUBLICA_TARDIA
            if r is None or oculta or day > when.date() or (day == when.date() and h >= when.hour):
                scada.append({})
                continue
            real = self.reales.get((day, h), float(r["actual"]))
            if (day, h) == REVISADA[:2] and when >= REVISADA[3]:
                real += REVISADA[2]   # revisión posterior al congelamiento (10:05)
            scada.append(dict(mixto(real, h), real=real))
        plan = self.plan(day)
        warnings = [] if plan else ["Programa: El AMM aún no lista un programa diario para esta fecha."]
        return dict(date=str(day), queried=when.isoformat(timespec="seconds"), warnings=warnings, plan=plan, scada=scada)


class Respuesta:
    def __init__(self, status, cuerpo):
        self.status, self._cuerpo = status, cuerpo

    def read(self):
        return self._cuerpo

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class Jornada(unittest.TestCase):
    """Ejecuta la jornada una vez (setUpClass) y verifica cada aspecto por separado."""

    @classmethod
    def setUpClass(cls):
        cls.pila = ExitStack()
        try:
            cls._preparar()
            cls._correr_jornada()
            cls._recoger()
        except BaseException:
            cls.pila.close()
            raise

    @classmethod
    def tearDownClass(cls):
        cls.pila.close()

    # ------------------------------------------------------------------ preparación
    @classmethod
    def _preparar(cls):
        tmp = cls.pila.enter_context(tempfile.TemporaryDirectory())
        cls.tmp = Path(tmp)
        cls.ahora = gt(D29, 1)
        cls.fuente = FuenteJornada(lambda: cls.ahora)
        cls.ciclos, cls.trafico, cls.caido = [], [], False

        class Reloj(datetime):
            @classmethod
            def now(cls_, tz=None):
                return cls.ahora.astimezone(tz) if tz else cls.ahora.replace(tzinfo=None)

        def ciclo(ahora=None, **k):
            cls.ciclos.append(ahora.isoformat(timespec="minutes"))
            if ch.clave(ch.ultima_cerrada(ahora)) == FALLA_RECUPERAR:
                raise RuntimeError("portal del AMM sin respuesta (simulado)")
            nuevas = cls.fuente.recibir(ahora)
            return dict(inicio=ahora.isoformat(timespec="seconds"), procesados=len(nuevas), descargados=len(nuevas),
                        nuevas_versiones=nuevas, errores=[], pendientes=0, vigilando=0)

        env = {"WA_ENABLED": "false", "AMM_RECUPERACION": "false", "PULSO_CIERRE_INTERNO": "false",
               "PULSO_URL": "http://pulso:8000"}
        for p in (patch.object(service, "DB", cls.tmp / "pulso.db"),
                  patch.object(operacion_api, "collect", cls.fuente),
                  patch.object(pv, "weather", lambda d, n: {k: v for k, v in CLIMA.items()
                                                             if k != CLIMA_TARDIO[0] or n >= CLIMA_TARDIO[1]}),
                  patch.object(pv, "datetime", Reloj),          # /api/pronostico usa el reloj simulado
                  patch.object(operacion_api, "datetime", Reloj),  # caché de 60 s y hora de la marca UMD
                  patch.object(ch.log, "disabled", True),       # los 500 esperados no ensucian la salida
                  patch.object(ch, "_ahora", lambda a=None: (a or cls.ahora).astimezone(GT)),
                  patch.object(ar, "ciclo", ciclo),
                  patch.object(pc, "urlopen", cls._urlopen),
                  patch.dict(os.environ, env)):
            cls.pila.enter_context(p)
        for k in ("WA_COORDINADORES", "WA_GERENTES", "WA_RECIPIENTS", "WA_VERIFY_TOKEN", "WA_APP_SECRET"):
            cls.pila.enter_context(patch.dict(os.environ, {k: ""}))
            os.environ.pop(k, None)
        estado, modulos = stubs()
        with patch.dict(sys.modules, modulos):
            sys.modules.pop("pulso_cierre_horario", None)
            cls.dag_mod = importlib.import_module("pulso_cierre_horario")
        sys.modules.pop("pulso_cierre_horario", None)
        cls.pila.enter_context(patch.object(cls.dag_mod, "reloj", lambda: cls.ahora))   # plazo de pronosticar
        cls.dag, cls.tareas = estado["dag"], estado["tareas"]
        cls.instancias = 0
        cls._arrancar()

    @classmethod
    def _arrancar(cls):
        """Nueva instancia del servicio sobre la misma base (lifespan completo)."""
        cls.servicio = ExitStack()
        cls.pila.callback(cls.servicio.close)
        ch._bloqueos.clear()
        operacion_api.refresh_lock.cache_clear()
        cls.cliente = cls.servicio.enter_context(TestClient(service.app))
        cls.instancias += 1

    @classmethod
    def _detener(cls):
        cls.servicio.close()
        cls.cliente = None

    @classmethod
    def _urlopen(cls, req, timeout=None):
        """El cliente de Airflow sale por aquí: se enruta al TestClient del servicio."""
        u = urlsplit(req.full_url)
        cls.trafico.append((cls.ahora.isoformat(timespec="minutes"), req.get_method(), u.path, u.query))
        if cls.caido or cls.cliente is None:
            raise URLError("[WinError 10061] conexión rechazada (servicio reiniciándose)")
        r = cls.cliente.request(req.get_method(), u.path + ("?" + u.query if u.query else ""))
        if r.status_code >= 400:
            raise HTTPError(req.full_url, r.status_code, r.reason_phrase, {}, io.BytesIO(r.content))
        return Respuesta(r.status_code, r.content)

    # ------------------------------------------------------------------ planificador emulado
    @classmethod
    def _run(cls, programado, inicio=None):
        """Un run del DAG (programado = HH:05 GT; inicio = reloj al empezar, p. ej. un «Clear»
        posterior del mismo run): devuelve estados e intentos por tarea."""
        args = cls.dag["default_args"]
        base = {"data_interval_end": programado.astimezone(timezone.utc)}
        xcom, estados, intentos, cls.ahora = {}, {}, {}, inicio or programado
        for tid, tarea in cls.tareas.items():
            regla = tarea.kwargs.get("trigger_rule", "all_success")
            if regla == "all_success" and any(estados[u] != "success" for u in tarea.upstream):
                estados[tid] = "upstream_failed"
                continue
            reintentos = tarea.kwargs.get("retries", args["retries"])
            intentos[tid] = []
            for n in range(reintentos + 1):
                cls._eventos(cls.ahora)
                ti = SimpleNamespace(task_id=tid, xcom_pull=lambda task_ids: xcom.get(task_ids))
                ctx = dict(base, ti=ti, task_instance=ti)
                try:
                    xcom[tid] = tarea.fn(**ctx)
                    estados[tid] = "success"
                    intentos[tid].append(dict(t=cls.ahora.strftime("%H:%M"), resultado=xcom[tid]["estado"]))
                    break
                except Exception as exc:  # noqa: BLE001
                    intentos[tid].append(dict(t=cls.ahora.strftime("%H:%M"), resultado=type(exc).__name__))
                    if isinstance(exc, FailEx) or n == reintentos:
                        args["on_failure_callback"](dict(ctx, exception=exc))
                        estados[tid] = "failed"
                        break
                    cls.ahora += tarea.kwargs.get("retry_delay", args["retry_delay"])
        return dict(programado=programado.isoformat(timespec="minutes"),
                    hora=pc.hora_de_cierre(programado), estados=estados, intentos=intentos,
                    resultado="success" if all(v == "success" for v in estados.values()) else "failed")

    @classmethod
    def _eventos(cls, t):
        """Acciones fuera del DAG según el reloj: el operador marca la UMD y el servicio se reinicia."""
        if not getattr(cls, "_umd", None) and t >= gt(D29, UMD_HORA, 40):
            grupo = next(g for g in PLANES[D29]["groups"] if g["start"] <= UMD_HORA <= g["end"])
            pos = next(i for i, u in enumerate(grupo["units"], 1) if u[3] > 0)
            cls.ahora = gt(D29, UMD_HORA, 40)
            r = cls.cliente.put(f"/api/operacion/{D29}/umd/{UMD_HORA}",
                                json=dict(file=PLANES[D29]["file"], position=pos, nemo=grupo["units"][pos - 1][0]))
            assert r.status_code == 200, r.text
            cls._umd = dict(r.json(), unidad=grupo["units"][pos - 1])
            cls.ahora = t
        if not getattr(cls, "_reinicio", None) and t >= CAIDA[0]:
            cls._detener()
            cls.caido = True
            cls._reinicio = dict(caida=CAIDA[0].isoformat(timespec="minutes"), regreso=CAIDA[1].isoformat(timespec="minutes"))
        if cls.caido and t >= CAIDA[1]:
            cls.caido = False
            cls._arrancar()

    @classmethod
    def _correr_jornada(cls):
        cls.runs = []
        for i in range(1, 25):
            programado = gt(D29, 0) + timedelta(hours=i)
            cls.runs.append(cls._run(programado))
            if programado == gt(D29, 14):   # «Clear» del run de las 14:05: segundo intento completo
                cls.segundo = dict(cls._run(programado, gt(D29, 14, 20)), ejecutado="14:20")
        cls.segundo_medianoche = dict(cls._run(gt(D30, 0), gt(D30, 0, 40)), ejecutado="00:40")

    # ------------------------------------------------------------------ lectura de lo almacenado
    @classmethod
    def _filas(cls, sql, args=()):
        with service.connect() as db:
            return [dict(r) for r in db.execute(sql, args)]

    @classmethod
    def _recoger(cls):
        c = cls.cliente
        cls.reportes = {r["hora"]: r for r in c.get(f"/api/reportes/{D29}").json()}
        cls.cierres = {h: c.get(f"/api/cierre/2026-11-29T{h:02d}").json() for h in range(24)}
        cls.mensajes = c.get("/api/mensajes", params={"dia": str(D29)}).json()
        cls.operacion = c.get(f"/api/operacion/{D29}").json()          # lectura de la vista Operación
        cls.vivo30 = c.get(f"/api/pronostico/{D30}")                     # tablero abierto a las 00:40
        cls.live = {r["day"]: json.loads(r["payload"]) for r in cls._filas("SELECT day,payload FROM live_run")}
        cls.emisiones = cls._filas("SELECT day,cut,signature,issued,event FROM live_issue ORDER BY day,cut,issued")
        cls.incidencias = cls._filas("SELECT hora,etapa,mensaje FROM cierre_incidencia ORDER BY id")
        cls.avisos = cls._filas("SELECT dia,hora_cierre,hora_objetivo,tipo,referencia FROM aviso ORDER BY tipo,dia,hora_objetivo")
        cls.excel, cls.excel_nota = cls._excel(cls.live[str(D29)])

    @classmethod
    def _excel(cls, day):
        """Arma el libro con la función real exportBook de dist/export.js (Node) y lee la hoja Jornada."""
        node = shutil.which("node")
        if not node:
            return None, "Node no disponible: Excel no verificado"
        dist = ROOT / "dist"
        js = cls.tmp / "excel.js"
        js.write_text("""
const fs=require('fs'),vm=require('vm'),path=require('path');
const [dist,dayFile,cut,out]=process.argv.slice(2);
globalThis.JSZip=require(path.join(dist,'vendor','jszip.min.js'));
const app=fs.readFileSync(path.join(dist,'app.js'),'utf8').split(/\\r?\\n/).filter(l=>/^const (hour|signed|pct|exceeded) =/.test(l)).join('\\n');
vm.runInThisContext(app);
vm.runInThisContext(fs.readFileSync(path.join(dist,'next.js'),'utf8'));
vm.runInThisContext(fs.readFileSync(path.join(dist,'export.js'),'utf8'));
exportBook(JSON.parse(fs.readFileSync(dayFile,'utf8')),Number(cut)).then(b=>fs.writeFileSync(out,Buffer.from(b)));
""", encoding="utf-8")
        dia = cls.tmp / "dia.json"
        dia.write_text(json.dumps(day), encoding="utf-8")
        cut, salida = len(day["forecasts"]) - 1, cls.tmp / "Pulso.xlsx"
        r = subprocess.run([node, str(js), str(dist), str(dia), str(cut), str(salida)], capture_output=True, text=True, timeout=60)
        if r.returncode:
            raise AssertionError(f"exportBook falló: {r.stderr}")
        libro = load_workbook(salida, read_only=True)
        filas = list(libro["Jornada"].values)
        libro.close()
        col_obj, col_real = filas[0].index("Objetivo (GT)"), filas[0].index("Real conocido (MW)")
        reales = {int(f[col_obj][11:13]): f[col_real] for f in filas[1:] if f[col_obj].startswith(str(D29))}
        return dict(corte=cut, reales=reales), f"exportBook de dist/export.js con Node {r.stdout or ''}".strip()

    # ------------------------------------------------------------------ verificaciones
    def test_a_24_runs_y_24_reportes_con_navegador_cerrado(self):
        self.assertEqual([r["hora"] for r in self.runs], [f"2026-11-29T{h:02d}" for h in range(24)])
        self.assertEqual(sorted(self.reportes), list(range(24)))
        self.assertFalse(any(r["tardio"] for r in self.reportes.values()))
        for r in self.runs:
            esperado = "failed" if r["hora"] in (FALLA_RECUPERAR, "2026-11-29T04") else "success"
            self.assertEqual(r["resultado"], esperado, r)
            self.assertEqual(r["estados"]["reportar"], "success", r)
            self.assertEqual(r["estados"]["entregar"], "success", r)
        for h, c in self.cierres.items():
            etapas = {e: x["estado"] for e, x in c["etapas"].items()}
            self.assertEqual(etapas, {e: "incidencia" if (f"2026-11-29T{h:02d}", e) in INCIDENCIAS else "ok"
                                      for e in ch.ETAPAS}, h)
            self.assertIsNotNone(c["cierre"])
            self.assertIn("Última máquina despachada", c["reporte"]["texto"])
        # El cierre de las 23:00 lo procesó la ejecución de las 00:05 del 30/11 y pertenece al 29/11.
        self.assertEqual(self.runs[-1]["programado"], "2026-11-30T00:05-06:00")
        self.assertIn("Jornada 29/11/2026 · Hora 24 · 23:00–24:00 GT", self.reportes[23]["texto"])
        self.assertEqual(self._filas("SELECT count(*) n FROM reporte WHERE dia=?", (str(D30),))[0]["n"], 0)

    def test_b_fuente_tardia_se_toma_al_minuto(self):
        # observar reintenta cada minuto: el DEM SNI publicado a las 08:07 se toma a las 08:07 (antes,
        # con reintentos cada 5 min, hasta las 08:10) y el tablero y el reporte salen enseguida.
        run = next(r for r in self.runs if r["hora"] == "2026-11-29T07")
        self.assertEqual([i["resultado"] for i in run["intentos"]["observar"]], ["Pendiente", "Pendiente", "ok"])
        self.assertEqual([i["t"] for i in run["intentos"]["observar"]], ["08:05", "08:06", "08:07"])
        etapa = self.cierres[7]["etapas"]["observar"]
        self.assertEqual((etapa["estado"], etapa["intentos"]), ("ok", 3))
        self.assertEqual(self.cierres[7]["etapas"]["pronosticar"]["detalle"]["emision"][:16], "2026-11-29T08:07")
        self.assertEqual(self.reportes[7]["creado"][:16], "2026-11-29T08:07")
        self.assertEqual([i["t"] for i in run["intentos"]["reportar"]], ["08:07"])
        self.assertFalse([i for i in self.incidencias if i["hora"] == "2026-11-29T07"])

    def test_b2_clima_tardio_no_impide_el_reporte(self):
        run = next(r for r in self.runs if r["hora"] == "2026-11-29T04")
        self.assertEqual(run["estados"], dict(recuperar="success", observar="success", pronosticar="failed",
                                              reportar="success", entregar="success"))
        # pronosticar deja de reintentar a las 05:20 (plazo del DAG) y el reporte sale enseguida.
        self.assertEqual([i["t"] for i in run["intentos"]["pronosticar"]], ["05:05", "05:10", "05:15", "05:20"])
        self.assertEqual(run["intentos"]["reportar"], [dict(t="05:20", resultado="ok")])
        self.assertEqual(self.reportes[4]["creado"][11:16], "05:20")
        self.assertEqual(self.cierres[4]["etapas"]["observar"]["detalle"]["clima"], None)
        self.assertFalse(self.reportes[4]["tardio"])
        self.assertIn("sin emisión del corte 05:00", self.reportes[4]["valores"]["anticipado"]["motivo"])
        self.assertEqual({m["tipo"] for m in self.mensajes if m["hora"] == 4}, {"reporte", "incidencia"} |
                         ({"alerta"} if self.reportes[4]["valores"]["alerta"] else set()))

    def test_c_cambio_de_programa_de_manana_genera_otra_emision(self):
        d29 = [e for e in self.emisiones if e["day"] == str(D29)]
        version = {e["cut"]: json.loads(e["event"])["version"] for e in d29}
        self.assertEqual({c for c, v in version.items() if v is None}, set(range(1, 11)) - {5})
        self.assertEqual({c for c, v in version.items() if v == "WEB30112026.xlsx"}, set(range(11, 16)))
        self.assertEqual({c for c, v in version.items() if v == "WEB30112026V1.xlsx"}, set(range(16, 24)))
        planes = {p["version"]: p for p in self.live[str(D29)]["next_plans"]}
        # Las dos versiones siguen consultables con la hora en que las recibió el ciclo de recuperar.
        self.assertEqual(planes["WEB30112026.xlsx"]["received_at"], "2026-11-29T11:05:00-06:00")
        self.assertEqual(planes["WEB30112026V1.xlsx"]["received_at"], "2026-11-29T16:05:00-06:00")
        self.assertNotEqual(planes["WEB30112026.xlsx"]["program"], planes["WEB30112026V1.xlsx"]["program"])
        rec = self.cierres[15]["etapas"]["recuperar"]["detalle"]["nuevas_versiones"]
        self.assertEqual([(n["nombre"], n["primera_recepcion"]) for n in rec],
                         [("WEB30112026V1.xlsx", "2026-11-29T16:05:00-06:00")])
        e16 = next(e for e in d29 if e["cut"] == 16)
        self.assertEqual(e16["issued"], "2026-11-29T16:05:00-06:00")   # la misma ejecución reemite
        self.assertEqual(self.live[str(D30)]["today_version"], "WEB30112026V1.xlsx")

    def test_d_umbral_exacto_y_superado(self):
        alertas = {a["hora_objetivo"]: json.loads(a["referencia"]) for a in self.avisos if a["tipo"] == "alerta"}
        esperadas = set()
        for h in range(24):
            real = self.fuente.reales.get((D29, h), float(HIST[("2026-11-29", h)]["actual"]))
            prog = PLANES[D29]["hours"][h]["local"]
            if abs(100 * (Decimal(str(real)) - Decimal(str(prog))) / Decimal(str(prog))) > 5:
                esperadas.add(h)
        self.assertEqual(set(alertas), esperadas)
        self.assertNotIn(10, alertas)
        self.assertNotIn(11, alertas)
        self.assertEqual((alertas[12]["desvio_pct"], alertas[13]["desvio_pct"]), (5.01, -5.01))
        self.assertIn("+5.00 %", self.reportes[10]["texto"])
        self.assertIn("-5.00 %", self.reportes[11]["texto"])
        self.assertIn("dentro del margen", self.reportes[10]["texto"])
        for h, a in alertas.items():
            self.assertEqual((a["archivo"], a["version"]), ("WEB29112026V1.xlsx", 1))
            self.assertEqual(a["real"], self.reportes[h]["valores"]["campos"]["demanda_local_observada"])
            self.assertTrue(self.reportes[h]["valores"]["alerta"])
        msgs = [m for m in self.mensajes if m["tipo"] == "alerta"]
        self.assertEqual(sorted({m["hora"] for m in msgs}), sorted(esperadas))
        self.assertTrue(all(m["destinatario"] in ("simulado:coordinadores", "simulado:gerentes") for m in msgs))

    def test_e_mensajes_unicos_y_simulados(self):
        claves = [(m["tipo"], m["dia"], m["hora"], m["destinatario"]) for m in self.mensajes]
        self.assertEqual(len(claves), len(set(claves)))
        self.assertTrue(all(m["estado"] == "simulado" for m in self.mensajes))
        esperado = set()
        for h, r in self.reportes.items():
            v = r["valores"]
            tipos = ["reporte"] + (["alerta"] if v["alerta"] else []) + (["anticipado"] if v["anticipado"]["texto"] else [])
            esperado |= {(t, str(D29), h, f"simulado:{g}") for t in tipos for g in ch.GRUPOS}
        esperado |= {("incidencia", str(D29), int(k[11:13]), "simulado:coordinadores") for k, _ in INCIDENCIAS}
        self.assertEqual(set(claves), esperado)
        # Aviso anticipado: cada hora objetivo se avisa una sola vez en el día y siempre a futuro.
        anticipados = [a for a in self.avisos if a["tipo"] == "anticipado"]
        self.assertEqual(len({(a["dia"], a["hora_objetivo"]) for a in anticipados}), len(anticipados))
        for a in anticipados:
            ref = json.loads(a["referencia"])
            self.assertGreater(abs(Decimal(str(ref["desvio_pct"]))), 5)
            self.assertEqual(ref["modelo"], "Ridge")
            self.assertGreater((date.fromisoformat(a["dia"]), a["hora_objetivo"]),
                               (D29, int(a["hora_cierre"][11:13])))

    def test_f_emisiones_sin_duplicar(self):
        cortes = [(e["day"], e["cut"]) for e in self.emisiones]
        # El corte 05 no tiene emisión: el clima de las 04:00 llegó después del último reintento.
        self.assertEqual(cortes, [(str(D29), c) for c in range(1, 24) if c != 5] + [(str(D30), 0)])
        # Cada emisión lleva la hora en que la creó la etapa pronosticar (sin navegador).
        for r in self.runs:
            if r["estados"]["pronosticar"] != "success":
                continue
            p = r["intentos"]["pronosticar"][-1]
            dia, cut = ch.corte_de(ch.leer_hora(r["hora"]))
            e = next(x for x in self.emisiones if (x["day"], x["cut"]) == (str(dia), cut))
            self.assertEqual(e["issued"][11:16], p["t"], r["hora"])
        self.assertEqual(self.vivo30.status_code, 200)
        self.assertEqual(len(self.vivo30.json()["forecasts"][0]), 24)

    def test_g_segundo_intento_completo_no_duplica(self):
        for run in (self.segundo, self.segundo_medianoche):
            self.assertEqual(run["resultado"], "success")
            self.assertEqual({e: i[-1]["resultado"] for e, i in run["intentos"].items()},
                             {e: "ya_hecho" for e in ch.ETAPAS})
        self.assertEqual(self.cierres[13]["etapas"]["reportar"]["intentos"], 1)
        self.assertEqual(self.cierres[23]["etapas"]["entregar"]["intentos"], 1)

    def test_h_incidencias_solo_donde_corresponde(self):
        self.assertEqual([(i["hora"], i["etapa"]) for i in self.incidencias], INCIDENCIAS)
        self.assertIn("HTTP 500", self.incidencias[0]["mensaje"])
        self.assertIn("Clima del cierre pendiente", self.incidencias[1]["mensaje"])
        run = next(r for r in self.runs if r["hora"] == FALLA_RECUPERAR)
        self.assertEqual([i["t"] for i in run["intentos"]["recuperar"]], ["03:05", "03:10", "03:15"])
        self.assertEqual(run["estados"]["observar"], "success")       # all_done: el reporte sale igual
        # El reinicio: el primer intento de las 13:05 no encontró servicio y el de las 13:10 sí.
        run13 = next(r for r in self.runs if r["hora"] == "2026-11-29T12")
        self.assertEqual([i["resultado"] for i in run13["intentos"]["recuperar"]], ["Transitorio", "ok"])
        self.assertEqual(self.instancias, 2)

    def test_i_umd_persiste_tras_el_reinicio(self):
        umd = self.reportes[UMD_HORA]["valores"]["campos"]["ultima_maquina_despachada"]
        nemo, planta, potencia, costo = self._umd["unidad"]
        self.assertEqual((umd["nemo"], umd["planta"], umd["costo_usd_mwh"]), (nemo, planta, costo))
        self.assertIn(f"{costo:.2f} US$/MWh", self.reportes[UMD_HORA]["texto"])
        for h in set(range(24)) - {UMD_HORA}:
            self.assertIn("Última máquina despachada: pendiente de selección", self.reportes[h]["texto"])

    def test_j_mismo_dem_sni_en_reporte_api_pronostico_excel_y_whatsapp(self):
        for fila in self._comparacion():
            h = fila["hora"]
            ref = fila["cierre"]
            self.assertIsNotNone(ref)
            self.assertEqual(fila["reporte"], ref, h)
            self.assertEqual(fila["api_operacion"], ref, h)
            self.assertEqual(fila["pronostico_live_run"], ref, h)
            self.assertTrue(fila["whatsapp"], h)
        self.assertEqual(self.vivo30.json()["previous"]["actual"], self.reportes[23]["valores"]["campos"]["demanda_local_observada"])
        # La hora 09 la revisó el AMM después de congelarla: todas las vistas siguen el cierre persistido.
        d, h, delta, _ = REVISADA
        self.assertEqual(self.fuente(d)["scada"][h]["real"], self.cierres[h]["cierre"]["valores"]["demanda_local_observada"] + delta)
        self.assertEqual(self.operacion["scada"][h]["real"], self.cierres[h]["cierre"]["valores"]["demanda_local_observada"])

    def test_j2_excel_igual_al_cierre_con_node(self):
        if self.excel is None:
            self.skipTest(self.excel_nota)
        comparadas = 0
        for fila in self._comparacion():
            if fila["hora"] < 23:      # la hoja Jornada del corte 23 trae el real hasta las 22:00
                self.assertEqual(fila["excel"], fila["cierre"], fila["hora"])
                comparadas += 1
        self.assertEqual(comparadas, 23)

    def _comparacion(self):
        out = []
        vivo29, vivo30 = self.live[str(D29)], self.live[str(D30)]
        for h in range(24):
            cierre = self.cierres[h]["cierre"]["valores"]["demanda_local_observada"]
            rep = self.reportes[h]["valores"]["campos"]["demanda_local_observada"]
            lr = vivo29["readings"][h]["actual"] if h < len(vivo29["readings"]) else vivo30["previous"]["actual"]
            linea = f"1) Demanda local observada: {cierre:,.1f} MW · DEM SNI · AMM"
            wa = [m for m in self.mensajes if m["tipo"] == "reporte" and m["hora"] == h]
            out.append(dict(hora=h, cierre=cierre, reporte=rep, api_operacion=self.operacion["scada"][h]["real"],
                            pronostico_live_run=lr, excel=(self.excel or {}).get("reales", {}).get(h),
                            whatsapp=len(wa) == 2 and all(linea in m["texto"] for m in wa)))
        return out

    def test_z_evidencia(self):
        if evidencia_versionada() and self.excel is None:
            self.fail(f"PULSO_EVIDENCIA=1 exige Node para verificar el Excel ({self.excel_nota}); "
                      "instale Node o corra sin PULSO_EVIDENCIA")
        comparacion = self._comparacion()
        iguales = all(f["reporte"] == f["cierre"] == f["api_operacion"] == f["pronostico_live_run"] and f["whatsapp"]
                      and (not self.excel or f["hora"] == 23 or f["excel"] == f["cierre"]) for f in comparacion)
        self.assertTrue(iguales)
        cuenta = {}
        for m in self.mensajes:
            cuenta.setdefault(m["tipo"], {}).setdefault(m["estado"], 0)
            cuenta[m["tipo"]][m["estado"]] += 1
        resumen = dict(
            modo="simulado",
            generado=datetime.now(GT).isoformat(timespec="seconds"),
            commit=_commit(),
            sin_commit=_sin_commit(),
            comando=_comando(),
            descripcion="Jornada 29/11/2026 con el navegador cerrado: DAG real + cliente real contra el servicio "
                        "(fastapi.testclient, base temporal); fuente del AMM simulada con historico.csv y los libros "
                        "WEB28112026V1/WEB29112026V1; clima de historico.csv; WhatsApp simulado.",
            generado_por="test_e2e_cierre.py",
            ejecuciones=len(self.runs),
            llamadas_http_del_cliente_airflow=len(self.trafico),
            ciclos_de_recuperacion=len(self.ciclos),
            escenarios=dict(
                fuente_tardia=dict(hora="2026-11-29T07", observar=next(r for r in self.runs if r["hora"] == "2026-11-29T07")["intentos"]["observar"]),
                cambio_programa_manana=[dict(cut=e["cut"], issued=e["issued"], version=json.loads(e["event"])["version"])
                                        for e in self.emisiones if e["day"] == str(D29) and e["cut"] in (10, 11, 15, 16)],
                versiones_manana=[{k: p[k] for k in ("version", "received_at")} for p in self.live[str(D29)]["next_plans"]],
                umbral={h: dict(desvio_pct=self.reportes[h]["valores"]["desvio_pct"], alerta=bool(self.reportes[h]["valores"]["alerta"]))
                        for h in REALES},
                recuperar_fallido=dict(hora=FALLA_RECUPERAR, intentos=next(r for r in self.runs if r["hora"] == FALLA_RECUPERAR)["intentos"]),
                reinicio=dict(self._reinicio, instancias_servicio=self.instancias,
                              recuperar_13_05=next(r for r in self.runs if r["hora"] == "2026-11-29T12")["intentos"]["recuperar"]),
                umd_marcada=dict(hora=UMD_HORA, marcada=self._umd["marked"], nemo=self._umd["nemo"],
                                 reporte=self.reportes[UMD_HORA]["valores"]["campos"]["ultima_maquina_despachada"]),
                segundo_intento=dict(hora=self.segundo["hora"], ejecutado=self.segundo["ejecutado"],
                                     etapas={e: i[-1]["resultado"] for e, i in self.segundo["intentos"].items()}),
                clima_tardio=dict(hora="2026-11-29T04", clima_disponible=CLIMA_TARDIO[1].isoformat(timespec="minutes"),
                                  intentos=next(r for r in self.runs if r["hora"] == "2026-11-29T04")["intentos"],
                                  anticipado=self.reportes[4]["valores"]["anticipado"]["motivo"]),
                medianoche=dict(programado=self.runs[-1]["programado"], hora=self.runs[-1]["hora"],
                                texto=self.reportes[23]["texto"].splitlines()[1],
                                segundo_intento={e: i[-1]["resultado"] for e, i in self.segundo_medianoche["intentos"].items()})),
            runs=[dict(programado=r["programado"], hora=r["hora"], resultado=r["resultado"], estados=r["estados"],
                       intentos={e: [f"{i['t']} {i['resultado']}" for i in v] for e, v in r["intentos"].items()})
                  for r in self.runs],
            reportes=len(self.reportes),
            alertas=[dict(hora=a["hora_objetivo"], **{k: json.loads(a["referencia"])[k] for k in ("real", "programa", "desvio_pct", "archivo", "version")})
                     for a in self.avisos if a["tipo"] == "alerta"],
            avisos_anticipados=[dict(hora_cierre=a["hora_cierre"], dia=a["dia"], hora_objetivo=a["hora_objetivo"],
                                     **{k: json.loads(a["referencia"])[k] for k in ("emision", "pronostico", "programa", "desvio_pct", "archivo")})
                                for a in self.avisos if a["tipo"] == "anticipado"],
            emisiones=[dict(dia=e["day"], corte=e["cut"], issued=e["issued"], version_manana=json.loads(e["event"])["version"])
                       for e in self.emisiones],
            incidencias=self.incidencias,
            mensajes=dict(total=len(self.mensajes), por_tipo_y_estado=cuenta,
                          destinatarios=sorted({m["destinatario"] for m in self.mensajes})),
            dem_sni_por_hora=comparacion,
            excel=self.excel_nota,
            reporte_ejemplo=self.reportes[12]["texto"],
            verificaciones=dict(reportes_24=len(self.reportes) == 24,
                                un_mensaje_por_tipo_hora_destinatario=len({(m["tipo"], m["hora"], m["destinatario"]) for m in self.mensajes}) == len(self.mensajes),
                                emisiones_unicas_por_corte=len({(e["day"], e["cut"]) for e in self.emisiones}) == len(self.emisiones) == 23,
                                incidencias=[(i["hora"], i["etapa"]) for i in self.incidencias] == INCIDENCIAS,
                                mismo_dem_sni=iguales))
        destino = destino_evidencia()
        destino.parent.mkdir(parents=True, exist_ok=True)
        destino.write_text(json.dumps(resumen, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")


if __name__ == "__main__":
    unittest.main()
