"""Pruebas sin red de la recuperación automática del AMM (amm_recuperacion).

La red se sustituye en amm_fuentes.http_get por un portal falso construido con los libros reales de
datos/ejemplos_AMM; la base SQLite es temporal (service.DB parcheado)."""
import asyncio, hashlib, io, json, os, sqlite3, tempfile, threading, time, unittest, zipfile
from contextlib import contextmanager
from datetime import date, datetime, timedelta
from pathlib import Path
from unittest.mock import patch
from fastapi import BackgroundTasks, HTTPException
from openpyxl import Workbook
import amm_fuentes as af
import amm_recuperacion as ar
import operacion
import service
from horizon import GT

ROOT = Path(__file__).resolve().parent
EJ = ROOT / "datos" / "ejemplos_AMM"
DIA = date(2026, 11, 29)
T0 = datetime(2026, 11, 30, 13, 0, tzinfo=GT)   # posdespacho del 29 ya publicable; jornada cerrada
T1 = datetime(2026, 11, 29, 8, 0, tzinfo=GT)    # jornada del 29 en curso: se vigilan revisiones
P = "https://www.amm.org.gt/pdfs2/programas_despacho/01_PROGRAMAS_DE_DESPACHO_DIARIO/2026/"
CARPETA = {"original": "01_PROGRAMAS_DE_DESPACHO_DIARIO", "V": "02_PROGRAMAS_NUEVAS_VERSIONES",
           "R": "03_PROGRAMAS_DE_REDESPACHO"}
V1 = (EJ / "WEB29112026V1.xlsx").read_bytes()
LIBRO = (EJ / "29 noviembre 2026.xlsx").read_bytes()
REAL, PROG = service.archive(), service.program_archive()
# Página real de pd.php para una fecha sin programa (consultada el 04/12/2026).
PD_VACIO = (b"<html><head><title>AMM - Despachos Diarios</title></head><body><span class=\"titulo\">"
            b"Despacho Diario<br></span> No se encontraron despachos diarios cargados</body></html>")


def zip_con(nombre, raw):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr(nombre, raw)
    return buf.getvalue()


def reempacar(raw, metodo=zipfile.ZIP_STORED, nivel=None):
    """Mismo contenido, otros bytes (otra huella): simula una republicación o una revisión."""
    src, buf = zipfile.ZipFile(io.BytesIO(raw)), io.BytesIO()
    with zipfile.ZipFile(buf, "w", metodo, compresslevel=nivel) as z:
        for info in src.infolist():
            z.writestr(info.filename, src.read(info.filename))
    return buf.getvalue()


def sin_hoja():
    wb, buf = Workbook(), io.BytesIO()
    wb.active.title = "OTRA"
    wb.active["A1"] = "sin la hoja esperada"
    wb.save(buf)
    return buf.getvalue()


def respuesta(status, body, tipo="text/html; charset=UTF-8", **extra):
    return dict(status=status, body=body, headers={"content-type": tipo, **extra}, url_final="https://www.amm.org.gt/")


class PortalFalso:
    """Responde como www.amm.org.gt: pd.php por fecha, libros de programa y ZIP del posdespacho."""
    def __init__(self):
        self.programas, self.posdespachos, self.llamadas, self.fallar = {}, {}, [], {}

    @staticmethod
    def url_programa(nombre):
        return P + CARPETA[af._info_nombre_programa(nombre)["clase"]] + "/11_NOVIEMBRE/" + nombre

    def __call__(self, url, timeout=30):
        self.llamadas.append(url)
        for fragmento, error in self.fallar.items():   # fallos inyectados por fragmento de URL
            if fragmento in url:
                if isinstance(error, int):
                    return respuesta(error, b"<html><body>Service Unavailable</body></html>")
                raise error
        for day, libros in self.programas.items():
            if url == af.url_pd(day):
                enlaces = "".join(f'<a href="{self.url_programa(n)}">{n}</a>' for n in libros)
                return respuesta(200, f"<html><body>{enlaces}</body></html>".encode())
            for n, raw in libros.items():
                if url == self.url_programa(n):
                    return respuesta(200, raw, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                                     **{"last-modified": "Sat, 28 Nov 2026 21:00:00 GMT"})
        for day, raw in self.posdespachos.items():
            if url == af.posdespacho_url(day, indice=False):
                return respuesta(200, raw, "application/zip", **{"last-modified": "Mon, 30 Nov 2026 18:00:03 GMT"})
        if "pd.php" in url:
            return respuesta(200, PD_VACIO)
        return respuesta(404, b"<html><body>404 Not Found</body></html>")

    def veces(self, fragmento):
        return sum(fragmento in u for u in self.llamadas)


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.amm = PortalFalso()
        for p in (patch.object(service, "DB", self.dir / "t.db"), patch.object(af, "http_get", self.amm),
                  patch.object(af, "ESPERAS", ()),
                  patch.dict(os.environ, {"WA_ENABLED": "false", "AMM_RECUPERACION": "false"})):
            p.start()
            self.addCleanup(p.stop)
        af._cache_indice.clear()
        service.setup()

    @contextmanager
    def sin_historico(self, *dias):
        """Almacenamiento local sin esas fechas (como un arranque sin archivos)."""
        quitar = {str(d) for d in dias}
        with patch.object(service, "archive", lambda: {k: v for k, v in REAL.items() if k not in quitar}), \
                patch.object(service, "program_archive", lambda: {k: v for k, v in PROG.items() if k not in quitar}):
            yield

    def cola(self, tipo, fecha=DIA):
        with service.connect() as db:
            r = db.execute("SELECT * FROM amm_cola WHERE tipo=? AND fecha=?", (tipo, str(fecha))).fetchone()
            return dict(r) if r else None

    def contar(self, sql, *args):
        with service.connect() as db:
            return db.execute(sql, args).fetchone()[0]


class Recuperacion(Base):
    def test_1_arranque_vacio_descarga_y_guarda_evidencia(self):
        self.amm.programas[DIA] = {"WEB29112026V1.xlsx": V1}
        self.amm.posdespachos[DIA] = zip_con("29 noviembre 2026.xlsx", LIBRO)
        with self.sin_historico(DIA):
            encolados = ar.encolar_faltantes(T0.date(), origen="arranque")
            self.assertIn(dict(tipo="programa", fecha=str(DIA)), encolados)
            self.assertIn(dict(tipo="posdespacho", fecha=str(DIA)), encolados)
            res = ar.ciclo(T0)
            self.assertEqual(res["descargados"], 2)
            info = ar.archivos(DIA)
            self.assertEqual(sorted(a["tipo"] for a in info["archivos"]), ["posdespacho", "programa"])
            for a in info["archivos"]:
                self.assertTrue(a["url"].startswith("https://www.amm.org.gt/"))
                self.assertEqual(len(a["sha256"]), 64)
                self.assertTrue(a["primera_recepcion"].endswith("-06:00"))
                crudo = (self.dir / a["ruta"]).read_bytes()          # archivo conservado tal como llegó
                self.assertEqual(hashlib.sha256(crudo).hexdigest(), a["sha256_archivo"])
                self.assertTrue(a["vigente"])
            prog = next(a for a in info["archivos"] if a["tipo"] == "programa")
            pd = next(a for a in info["archivos"] if a["tipo"] == "posdespacho")
            self.assertEqual((prog["nombre"], prog["clase"], prog["version"]), ("WEB29112026V1.xlsx", "V", 1))
            self.assertEqual(pd["nombre"], "PD20261129.zip")
            self.assertEqual(pd["sha256"], hashlib.sha256(LIBRO).hexdigest())   # versión = huella del libro
            for a, b in zip(prog["lectura"]["programa"], PROG[str(DIA)], strict=True):
                self.assertAlmostEqual(a, b, delta=0.01)
            for a, b in zip(pd["lectura"]["horas"], REAL[str(DIA)], strict=True):
                self.assertAlmostEqual(a, b, delta=0.01)
            # Sin histórico local, las lecturas para el resto del sistema salen de lo recuperado.
            self.assertEqual(ar.real_horario(DIA), pd["lectura"]["horas"])
            self.assertEqual(ar.programa_horario(DIA), prog["lectura"]["programa"])
            self.assertEqual(ar.programa_vigente(DIA)["file"], "WEB29112026V1.xlsx")
        self.assertEqual(self.cola("programa")["estado"], "completo")      # jornada cerrada
        self.assertEqual(self.cola("posdespacho")["estado"], "vigilando")  # republicaciones hasta D+10
        self.assertEqual(self.cola("programa", T0.date())["ultimo_resultado"], "sin_publicacion")
        self.assertEqual(self.cola("posdespacho")["origen"], "arranque")

    def test_2_sin_publicacion_sigue_pendiente_tras_reinicio(self):
        with self.sin_historico(DIA):
            ar.ciclo(T0)
            c1 = self.cola("posdespacho")
            self.assertEqual((c1["estado"], c1["ultimo_resultado"], c1["intentos"]), ("pendiente", "sin_publicacion", 1))
            self.assertAlmostEqual(c1["proximo"] - T0.timestamp(), ar.BASE_ESPERA, delta=1)
            self.assertEqual(c1["url"], af.posdespacho_url(DIA, indice=False))      # evidencia del intento
            # Reinicio del servicio: setup y encolado de arranque no reinician la espera ni el estado.
            service.setup()
            self.assertEqual(ar.encolar_faltantes(T0.date(), origen="arranque"), [])
            res = ar.ciclo(T0 + timedelta(seconds=10))
            self.assertNotIn(("posdespacho", str(DIA)), [(r["tipo"], r["fecha"]) for r in res["resultados"]])
            c2 = self.cola("posdespacho")
            self.assertEqual(c2, c1)
            self.assertGreater(c2["proximo"], (T0 + timedelta(seconds=10)).timestamp())
            t2 = T0 + timedelta(seconds=ar.BASE_ESPERA + 1)
            ar.ciclo(t2)
            c3 = self.cola("posdespacho")
            self.assertEqual((c3["estado"], c3["intentos"]), ("pendiente", 2))
            self.assertAlmostEqual(c3["proximo"] - t2.timestamp(), 2 * ar.BASE_ESPERA, delta=1)   # espera creciente
            # Arranque real del servicio (hilo de arranque: arranque()) con el reloj del sistema: la
            # fecha sigue pendiente, sin archivos inventados, y la bitácora conserva cada intento.
            ar.arranque()
            c4 = self.cola("posdespacho")
            self.assertEqual((c4["estado"], c4["ultimo_resultado"]), ("pendiente", "sin_publicacion"))
            self.assertGreaterEqual(c4["intentos"], 2)
            intentos = [i for i in ar.archivos(DIA)["intentos"] if i["tipo"] == "posdespacho"]
            self.assertGreaterEqual(len(intentos), 3)
            self.assertTrue(all(i["url"].endswith("PD20261129.zip") and i["resultado"] == "sin_publicacion"
                                for i in intentos))
            # Operación sigue mostrando el DEM SNI en vivo con el programa pendiente.
            from operacion_api import operation_data
            scada = json.dumps([{"tipo": "DEM SNI", "hora": h + 1, "potencia": 1500.0 + h} for h in range(24)]).encode()
            with patch.object(operacion, "get", return_value=scada):
                data = operation_data(DIA)
            self.assertIsNone(data["plan"])
            self.assertEqual(data["scada"][5]["real"], 1505.0)
            self.assertIn("Programa: El AMM aún no lista un programa diario para esta fecha.", data["warnings"])
        self.assertEqual(ar.espera("posdespacho", DIA - timedelta(days=5), 30, T0.date()), ar.TOPE_LEJANO)
        self.assertEqual(ar.espera("posdespacho", DIA, 30, T0.date()), ar.TOPE_CERCANO)
        self.assertEqual(ar.espera("programa", T0.date(), 30, T0.date()), ar.TOPE_CERCANO)
        self.assertEqual(ar.espera("programa", T0.date(), 30, T0.date(), "sin_publicacion"), ar.SONDEO_CERCANO)

    def test_3_al_aparecer_descarga_concilia_y_es_idempotente(self):
        observado = [{"real": REAL[str(DIA)][h] + 10} if h < 20 else {} for h in range(24)]
        payload = json.dumps(dict(date=str(DIA), queried="2026-11-29T23:59:00-06:00", scada=observado, plan=None))
        lecturas = [dict(hour=h, actual=REAL[str(DIA)][h] + 10, program=PROG[str(DIA)][h]) for h in range(20)]
        with service.connect() as db:
            db.execute("INSERT INTO operation_day VALUES(?,?)", (str(DIA), payload))
            db.execute("INSERT INTO days VALUES(?,?,?)", (str(DIA), json.dumps(dict(readings=lecturas)), "{}"))
            for h in (18, 19):
                for dest in ("+50200000001", "+50200000002"):
                    db.execute("INSERT INTO notices(day,hour,recipient,message,status) VALUES(?,?,?,?,?)",
                               (str(DIA), h, dest, f"Reporte {h}:00", "aceptado por Meta"))
            db.execute("INSERT INTO live_issue VALUES(?,?,?,?,?,?)",
                       (str(DIA), 19, "firma", "2026-11-29T19:16:00-06:00", '{"cut": 19}', "[1500.0]"))
            # Tablas del cierre horario (F4) de las mismas horas: cierre congelado, reporte, alerta,
            # etapas y mensajes simulados (el camino real completo está en test_aceptacion_recuperacion).
            for h in (18, 19):
                k, creado = f"{DIA}T{h:02d}", f"2026-11-29T{h + 1:02d}:05:30-06:00"
                campos = json.dumps(dict(campos=dict(demanda_local_observada=REAL[str(DIA)][h] + 10)))
                db.execute("INSERT INTO cierre VALUES(?,?,?,?,?)", (str(DIA), h, campos, '{"fuente": "DEM SNI · AMM"}', creado))
                db.execute("INSERT INTO reporte VALUES(?,?,?,?,?,?)", (str(DIA), h, f"Reporte {h}:00", campos, creado, 0))
                for etapa in ("recuperar", "observar", "pronosticar", "reportar", "entregar"):
                    db.execute("INSERT INTO cierre_etapa VALUES(?,?,?,?,?,?)", (k, etapa, "ok", 1, "{}", creado))
                for tipo in ("reporte", "alerta") if h == 19 else ("reporte",):
                    for grupo in ("coordinadores", "gerentes"):
                        db.execute("""INSERT INTO mensajes(tipo,dia,hora,destinatario,grupo,texto,estado,creado)
                                      VALUES(?,?,?,?,?,?,?,?)""", (tipo, str(DIA), h, f"simulado:{grupo}", grupo,
                                                                   f"{tipo} {h}:00", "simulado", creado))
            db.execute("INSERT INTO aviso VALUES(?,?,?,?,?,?)",
                       (str(DIA), f"{DIA}T19", 19, "alerta", '{"desvio_pct": 6.0}', "2026-11-29T20:05:30-06:00"))
        def archivado():
            with service.connect() as db:
                return {t: [tuple(r) for r in db.execute(f"SELECT * FROM {t} ORDER BY rowid")]
                        for t in ("days", "notices", "live_issue", "operation_day",
                                  "cierre", "reporte", "mensajes", "aviso", "cierre_etapa", "cierre_incidencia")}
        antes = archivado()
        self.assertEqual({t: len(v) for t, v in antes.items() if t not in ("days", "operation_day", "live_issue")},
                         dict(notices=4, cierre=2, reporte=2, mensajes=6, aviso=1, cierre_etapa=10, cierre_incidencia=0))
        with self.sin_historico(DIA):
            ar.ciclo(T0)
            self.assertEqual(self.cola("posdespacho")["estado"], "pendiente")
            self.amm.posdespachos[DIA] = zip_con("29 noviembre 2026.xlsx", LIBRO)
            t = T0 + timedelta(hours=2)
            res = ar.ciclo(t)
            self.assertEqual(self.cola("posdespacho")["estado"], "vigilando")
            self.assertIn("posdespacho", [n["tipo"] for n in res["resultados"] if n["nuevas"]])
            conc = ar.conciliacion(DIA)["versiones"]
            self.assertEqual(len(conc), 1)
            horas = conc[0]["horas"]
            self.assertEqual(len(horas), 24)
            for h in horas[:20]:
                self.assertAlmostEqual(h["diferencia"], -10, delta=0.02)   # posdespacho − observado
                self.assertEqual(h["fuente"], "operation_day")
            self.assertTrue(all(h["observado_dem_sni"] is None and h["diferencia"] is None for h in horas[20:]))
            descargas = self.amm.veces("PD20261129.zip")
            for k in (1, 2):   # dos ciclos más con re-descarga del mismo archivo
                ar.ciclo(t + timedelta(days=k, minutes=k))
            self.assertEqual(self.amm.veces("PD20261129.zip"), descargas + 2)
            # Llega después la observación de las 20-23 h (p. ej. el pronóstico en vivo archivó la
            # jornada): el siguiente ciclo completa esas horas sin re-descargar ni tocar lo archivado.
            vivo = json.dumps(dict(readings=[dict(hour=h, actual=REAL[str(DIA)][h] - 5) for h in range(24)]))
            with service.connect() as db:
                db.execute("INSERT INTO live_run VALUES(?,?,?)", (str(DIA), "{}", vivo))
            res = ar.ciclo(t + timedelta(days=2, minutes=5))
            self.assertEqual(res["reconciliadas"], 4)
            horas = ar.conciliacion(DIA)["versiones"][0]["horas"]
            self.assertTrue(all(abs(h["diferencia"] - 5) < 0.02 and h["fuente"] == "live_run" for h in horas[20:]))
            self.assertTrue(all(h["fuente"] == "operation_day" for h in horas[:20]))
            self.assertEqual(ar.ciclo(t + timedelta(days=2, minutes=6))["reconciliadas"], 0)
        self.assertEqual(self.contar("SELECT count(*) FROM amm_archivo WHERE tipo='posdespacho'"), 1)
        self.assertEqual(self.contar("SELECT count(*) FROM amm_conciliacion"), 24)
        self.assertEqual(len(list((self.dir / "amm" / "posdespacho" / str(DIA)).iterdir())), 1)
        # Sin WhatsApp nuevo (un solo reporte por hora y destinatario) y con jornada, emisiones y
        # observación archivadas idénticas a las del cierre.
        self.assertEqual(archivado(), antes)
        self.assertEqual(self.contar("SELECT count(*) FROM notices"), 4)
        self.assertEqual(self.contar("SELECT count(*) FROM mensajes"), 6)
        self.assertEqual(self.contar("""SELECT max(n) FROM (SELECT count(*) n FROM mensajes
                                        GROUP BY tipo,dia,hora,destinatario)"""), 1)

    def test_4_revision_del_programa_conserva_la_anterior(self):
        original = reempacar(V1)
        self.amm.programas[DIA] = {"WEB29112026.xlsx": original}
        ar.ciclo(T1)
        self.assertEqual(ar.programa_vigente(DIA)["nombre"], "WEB29112026.xlsx")
        self.assertEqual(self.cola("programa")["estado"], "vigilando")
        recibido_original = ar.programa_vigente(DIA)["primera_recepcion"]
        self.amm.programas[DIA].update({"WEB29112026V1.xlsx": V1,
                                        "WEB29112026R1_0501.xlsx": reempacar(V1, zipfile.ZIP_DEFLATED, 1)})
        t = T1 + timedelta(seconds=ar.VIGILAR_PROGRAMA + 60)
        res = ar.ciclo(t)
        self.assertEqual(sorted(n["nombre"] for n in res["nuevas_versiones"]),
                         ["WEB29112026R1_0501.xlsx", "WEB29112026V1.xlsx"])
        self.assertEqual(self.amm.veces("/WEB29112026.xlsx"), 1)        # la versión guardada no se re-descarga
        info = ar.archivos(DIA)
        por_nombre = {a["nombre"]: a for a in info["archivos"]}
        self.assertEqual(set(por_nombre), {"WEB29112026.xlsx", "WEB29112026V1.xlsx", "WEB29112026R1_0501.xlsx"})
        self.assertEqual(info["programa_vigente"], "WEB29112026V1.xlsx")
        self.assertTrue(por_nombre["WEB29112026V1.xlsx"]["vigente"])
        self.assertFalse(por_nombre["WEB29112026.xlsx"]["vigente"])      # sigue consultable
        self.assertFalse(por_nombre["WEB29112026R1_0501.xlsx"]["vigente"])
        self.assertEqual(por_nombre["WEB29112026R1_0501.xlsx"]["clase"], "R")
        self.assertEqual(por_nombre["WEB29112026.xlsx"]["primera_recepcion"], recibido_original)
        self.assertEqual(str(ar.archivo(por_nombre["WEB29112026.xlsx"]["id"]).path),
                         str(self.dir / por_nombre["WEB29112026.xlsx"]["ruta"]))
        vigente = ar.programa_vigente(DIA)
        self.assertEqual((vigente["clase"], vigente["version"]), ("V", 1))
        self.assertTrue(vigente["groups"])
        self.assertEqual(len(vigente["hours"]), 24)
        # Operación toma el plan de la recuperación y usa la primera recepción como plan_at.
        from operacion_api import operation_data
        with patch.object(operacion, "get", side_effect=OSError("sin red")):
            data = operation_data(DIA)
        self.assertEqual(data["plan"]["file"], "WEB29112026V1.xlsx")
        self.assertEqual(data["plan"]["url"], PortalFalso.url_programa("WEB29112026V1.xlsx"))
        self.assertEqual(data["plan_at"], vigente["primera_recepcion"])
        self.assertEqual(self.cola("programa")["estado"], "completo")   # consultada tras el fin de la jornada

    def test_5_fecha_erronea_o_sin_hoja_sigue_pendiente(self):
        self.amm.programas[DIA] = {"WEB29112026V1.xlsx": (EJ / "WEB28112026V1.xlsx").read_bytes()}
        self.amm.posdespachos[DIA] = zip_con("29 noviembre 2026.xlsx", (EJ / "28 noviembre 2026.xlsx").read_bytes())
        with self.sin_historico(DIA):
            res = ar.ciclo(T0)
            for tipo in ("programa", "posdespacho"):
                c = self.cola(tipo)
                self.assertEqual((c["estado"], c["ultimo_resultado"]), ("pendiente", "archivo_invalido"), c["mensaje"])
            self.assertEqual({(e["tipo"], e["resultado"]) for e in res["errores"]},
                             {("programa", "archivo_invalido"), ("posdespacho", "archivo_invalido")})
            self.amm.programas[DIA] = {"WEB29112026V1.xlsx": sin_hoja()}
            self.amm.posdespachos[DIA] = zip_con("29 noviembre 2026.xlsx", sin_hoja())
            ar.ciclo(T0 + timedelta(hours=7))
            for tipo in ("programa", "posdespacho"):
                c = self.cola(tipo)
                self.assertEqual((c["estado"], c["ultimo_resultado"], c["intentos"]), ("pendiente", "archivo_invalido", 2))
            self.assertIn("PROGRAMA", self.cola("programa")["mensaje"])
            self.assertIsNone(ar.programa_vigente(DIA))
            self.assertEqual(ar.real_horario(DIA), [None] * 24)
        self.assertEqual(self.contar("SELECT count(*) FROM amm_archivo"), 0)
        self.assertFalse((self.dir / "amm").exists())

    def test_6_posdespacho_republicado_es_otra_version(self):
        self.amm.posdespachos[DIA] = zip_con("29 noviembre 2026.xlsx", LIBRO)
        with self.sin_historico(DIA):
            ar.ciclo(T0)
            libro2 = reempacar(LIBRO)
            self.amm.posdespachos[DIA] = zip_con("29 noviembre 2026.xlsx", libro2)
            t = T0 + timedelta(days=1, minutes=1)
            res = ar.ciclo(t)
            self.assertEqual([(n["tipo"], n["version"]) for n in res["nuevas_versiones"]], [("posdespacho", 2)])
            # Recomprimir el ZIP con el mismo libro no es una versión nueva.
            self.amm.posdespachos[DIA] = reempacar(self.amm.posdespachos[DIA])
            ar.ciclo(t + timedelta(days=1, minutes=1))
            info = ar.archivos(DIA)
            pds = [a for a in info["archivos"] if a["tipo"] == "posdespacho"]
            self.assertEqual([a["version"] for a in pds], [1, 2])
            self.assertEqual([a["vigente"] for a in pds], [False, True])
            self.assertEqual(info["posdespacho_vigente"], hashlib.sha256(libro2).hexdigest())
            conc = ar.conciliacion(DIA)["versiones"]
            self.assertEqual([c["sha256_posdespacho"] for c in conc], [a["sha256"] for a in pds])
            self.assertTrue(all(len(c["horas"]) == 24 for c in conc))
            self.assertTrue(all(h["observado_dem_sni"] is None for c in conc for h in c["horas"]))
            self.assertEqual(ar.real_horario(DIA), pds[1]["lectura"]["horas"])
        self.assertEqual(self.contar("SELECT count(*) FROM amm_conciliacion"), 48)

    def test_7_fechas_del_historico_siguen_saliendo_del_historico(self):
        self.amm.posdespachos[DIA] = zip_con("29 noviembre 2026.xlsx", LIBRO)
        self.amm.programas[DIA] = {"WEB29112026V1.xlsx": V1}
        for tipo in ("programa", "posdespacho"):
            ar.procesar(tipo, DIA, T0, solo_vencido=False)
        self.assertIsNotNone(ar.real_amm(DIA))
        self.assertIsNotNone(ar.programa_amm(DIA))
        self.assertEqual(ar.real_horario(DIA), REAL[str(DIA)])
        self.assertEqual(ar.programa_horario(DIA), PROG[str(DIA)])
        self.assertEqual(ar.real_horario(date(2027, 3, 1)), [None] * 24)
        self.assertIsNone(ar.programa_horario(date(2027, 3, 1)))

    def test_api_solicitar_y_estado(self):
        with self.assertRaises(HTTPException) as ctx:
            ar.solicitar_fecha(date.today() + timedelta(days=5), BackgroundTasks())
        self.assertEqual(ctx.exception.status_code, 422)
        res = ar.solicitar_fecha(DIA, BackgroundTasks())                  # ya está en el histórico local
        self.assertEqual({i["fuente"] for i in res["insumos"]}, {"histórico"})
        with self.sin_historico(DIA):
            res = ar.solicitar(DIA, ahora=T0)
        self.assertEqual({i["tipo"]: i["estado"] for i in res["insumos"]},
                         {"programa": "pendiente", "posdespacho": "pendiente"})
        self.assertEqual(self.cola("posdespacho")["origen"], "usuario")
        estado = ar.estado()
        self.assertEqual(estado["resumen"], {"pendiente": 2})
        self.assertFalse(estado["activo"])
        rutas = service.app.openapi()["paths"]
        for ruta in ("/api/amm/estado", "/api/amm/archivos/{fecha}", "/api/amm/conciliacion/{fecha}",
                     "/api/amm/solicitar/{fecha}"):
            self.assertIn(ruta, rutas)
        self.assertEqual(self.amm.llamadas, [])                            # solicitar no toca la red

    def test_archivo_con_id_fuera_de_rango_es_422(self):
        """Un id que no cabe en un INTEGER de SQLite respondía 500 (encontrado con Schemathesis)."""
        from fastapi.testclient import TestClient
        cliente = TestClient(service.app)
        self.assertEqual(cliente.get("/api/amm/archivo/9223372036854775808").status_code, 422)
        self.assertEqual(cliente.get("/api/amm/archivo/0").status_code, 422)
        self.assertEqual(cliente.get("/api/amm/archivo/9223372036854775807").status_code, 404)

    def test_api_solicitar_ejecuta_la_busqueda_en_segundo_plano(self):
        def post(fecha):
            bg = BackgroundTasks()
            res = ar.solicitar_fecha(fecha, bg)
            for tarea in bg.tasks:            # lo que FastAPI ejecuta tras responder
                tarea.func(*tarea.args, **tarea.kwargs)
            return res
        self.amm.programas[DIA] = {"WEB29112026V1.xlsx": V1}
        self.amm.posdespachos[DIA] = zip_con("29 noviembre 2026.xlsx", LIBRO)
        hoy, otro = datetime.now(GT).date(), DIA - timedelta(days=1)
        with patch.dict(os.environ, {"AMM_RECUPERACION": "true"}), self.sin_historico(DIA, otro):
            res = post(DIA)
            self.assertEqual([(i["tipo"], i["buscar"]) for i in res["insumos"]], [("programa", True), ("posdespacho", True)])
            info = ar.archivos(DIA)
            self.assertEqual(sorted(a["nombre"] for a in info["archivos"]), ["PD20261129.zip", "WEB29112026V1.xlsx"])
            self.assertEqual({i["tipo"]: i["estado"] for i in post(DIA)["insumos"]},
                             {"programa": "disponible", "posdespacho": "disponible"})
            antes = len(self.amm.llamadas)
            post(otro)                                                    # aún no publicado
            primera = len(self.amm.llamadas) - antes
            self.assertGreaterEqual(primera, 2)
            for _ in range(5):                                            # repetir no vuelve a consultar
                res = post(otro)
            self.assertEqual(len(self.amm.llamadas) - antes, primera)
            self.assertEqual({i["ultimo_resultado"] for i in res["insumos"]}, {"sin_publicacion"})
            res = post(hoy)                                               # hoy: solo el programa
            self.assertEqual([i["tipo"] for i in res["insumos"]], ["programa"])
        self.assertIsNone(self.cola("posdespacho", hoy))
        self.assertFalse(any(f"PD{hoy:%Y%m%d}" in u for u in self.amm.llamadas))

class Correcciones(Base):
    """Casos de la revisión de F3: versión vigente, esperas, ruta interactiva, ciclo y apagado."""
    T2 = datetime(2026, 12, 2, 10, 0, tzinfo=GT)   # jornada del 29/11 cerrada hace más de un día

    def test_v_mayor_fallida_en_fecha_cerrada_no_cierra_y_avisa(self):
        from operacion_api import operation_data
        self.amm.programas[DIA] = {"WEB29112026.xlsx": reempacar(V1), "WEB29112026V1.xlsx": V1}
        self.amm.fallar["WEB29112026V1.xlsx"] = 503
        with self.sin_historico(DIA):
            r = ar.procesar("programa", DIA, self.T2)
            self.assertEqual((r["estado"], r["resultado"]), ("vigilando", "error_acceso"))
            self.assertIn("WEB29112026V1.xlsx", r["falta"])
            plan = ar.programa_vigente(DIA)
            self.assertEqual(plan["nombre"], "WEB29112026.xlsx")
            self.assertIn("WEB29112026V1.xlsx", plan["aviso_recuperacion"])
            with patch.object(operacion, "get", side_effect=OSError("sin red")):
                data = operation_data(DIA)
            self.assertEqual(data["plan"]["file"], "WEB29112026.xlsx")
            self.assertTrue(any(w.startswith("Programa: el AMM lista WEB29112026V1.xlsx") for w in data["warnings"]))
            prog = ar.solicitar(DIA, ahora=self.T2 + timedelta(hours=1))["insumos"][0]
            self.assertEqual((prog["fuente"], prog["buscar"]), ("archivo AMM", True))   # el usuario puede forzarla
            # Una V1 con el libro de otra fecha tampoco cierra la jornada.
            self.amm.fallar.clear()
            self.amm.programas[DIA]["WEB29112026V1.xlsx"] = (EJ / "WEB28112026V1.xlsx").read_bytes()
            r = ar.procesar("programa", DIA, self.T2 + timedelta(days=1), solo_vencido=False)
            self.assertEqual((r["estado"], r["resultado"]), ("vigilando", "archivo_invalido"))
            # Cuando el AMM sirve bien la V1, el ciclo la recupera y recién entonces cierra.
            self.amm.programas[DIA]["WEB29112026V1.xlsx"] = V1
            ar.ciclo(self.T2 + timedelta(days=2))
        c = self.cola("programa")
        self.assertEqual((c["estado"], c["ultimo_resultado"], c["falta"]), ("completo", "ok", None))
        vigente = ar.programa_vigente(DIA)
        self.assertEqual(vigente["nombre"], "WEB29112026V1.xlsx")
        self.assertNotIn("aviso_recuperacion", vigente)

    def test_redespacho_fallido_no_impide_cerrar_tras_varios_intentos(self):
        self.amm.programas[DIA] = {"WEB29112026V1.xlsx": V1, "WEB29112026R1_0501.xlsx": sin_hoja()}
        estados = [ar.procesar("programa", DIA, self.T2 + timedelta(hours=i), solo_vencido=False)
                   for i in range(ar.INTENTOS_R)]
        self.assertEqual([(r["estado"], r["resultado"]) for r in estados],
                         [("vigilando", "archivo_invalido")] * (ar.INTENTOS_R - 1) + [("completo", "archivo_invalido")])
        self.assertEqual(ar.programa_vigente(DIA)["nombre"], "WEB29112026V1.xlsx")

    def test_misma_huella_con_otro_nombre_no_se_redescarga(self):
        self.amm.programas[DIA] = {"WEB29112026V1.xlsx": V1, "WEB29112026V1_PUBLICADO.xlsx": V1}
        for i in range(4):
            r = ar.procesar("programa", DIA, T1 + timedelta(seconds=i * (ar.VIGILAR_PROGRAMA + 1)))
            self.assertEqual(r["resultado"], "ok")
        self.assertEqual((self.amm.veces("/WEB29112026V1.xlsx"), self.amm.veces("/WEB29112026V1_PUBLICADO.xlsx")), (1, 1))
        self.assertEqual(self.contar("SELECT count(*) FROM amm_archivo"), 1)        # una sola copia por versión
        self.assertEqual(self.contar("SELECT count(*) FROM amm_nombre"), 2)
        self.assertIsNone(self.cola("programa")["falta"])

    def test_posdespacho_reciente_espera_la_hora_de_publicacion(self):
        t = datetime(2026, 11, 30, 0, 5, tzinfo=GT)
        ar.procesar("posdespacho", DIA, t)
        c = self.cola("posdespacho")
        publica = datetime(2026, 11, 30, ar.HORA_POSDESPACHO, tzinfo=GT)
        self.assertEqual((c["estado"], c["ultimo_resultado"], c["intentos"]), ("pendiente", "sin_publicacion", 0))
        self.assertEqual(c["proximo"], publica.timestamp())
        self.assertIsNone(ar.procesar("posdespacho", DIA, t + timedelta(hours=3)))   # madrugada: no consulta
        m, recibido = publica, None
        while m < datetime(2026, 11, 30, 18, tzinfo=GT):    # el AMM publica a las 12:00
            if m.hour >= 12:
                self.amm.posdespachos[DIA] = zip_con("29 noviembre 2026.xlsx", LIBRO)
            r = ar.procesar("posdespacho", DIA, m)
            if r and r["resultado"] == "ok":
                recibido = m
                break
            m += timedelta(minutes=5)
        self.assertIsNotNone(recibido)
        self.assertLessEqual(recibido, datetime(2026, 11, 30, 13, tzinfo=GT))        # antes con tope de 6 h: 16:40
        self.assertLessEqual(self.amm.veces("PD20261129.zip"), 8)

    def test_plan_operacion_no_espera_a_la_red(self):
        self.amm.programas[DIA] = {"WEB29112026V1.xlsx": V1}
        ar.procesar("programa", DIA, T1)
        n = len(self.amm.llamadas)
        with patch.dict(os.environ, {"AMM_RECUPERACION": "true"}):           # el ciclo vigila las revisiones
            plan = ar.plan_operacion(DIA, T1 + timedelta(hours=1))
        self.assertEqual((plan["nombre"], len(self.amm.llamadas)), ("WEB29112026V1.xlsx", n))
        manana = DIA + timedelta(days=1)
        self.amm.fallar["pd.php"] = af.ErrorAcceso("timeout")
        with patch.object(af, "ESPERAS", (3, 9)), patch.object(af.PARADA, "wait") as dormir, \
                patch.object(af, "http_get", wraps=self.amm) as get:
            with self.assertRaises(ValueError) as ctx:
                ar.plan_operacion(manana, T1)
        self.assertEqual((get.call_count, dormir.call_count), (1, 0))          # un intento, sin esperas
        self.assertEqual(get.call_args.kwargs["timeout"], af.TIMEOUT_INTERACTIVO)
        self.assertIn("error_acceso", str(ctx.exception))
        self.amm.fallar.clear()
        n = len(self.amm.llamadas)
        with ar._bloqueo(("programa", str(manana))):                         # otro hilo consulta la fecha
            t0 = time.monotonic()
            with self.assertRaises(ValueError):
                ar.plan_operacion(manana, T1 + timedelta(hours=2))
            self.assertLess(time.monotonic() - t0, 1)
        self.assertEqual(len(self.amm.llamadas), n)

    def test_pd_en_mantenimiento_es_error_de_acceso(self):
        with patch.object(af, "http_get", return_value=respuesta(200, b"<html><body><h1>Mantenimiento</h1></body></html>")):
            r = ar.procesar("programa", DIA, T0)
        self.assertEqual((r["estado"], r["resultado"]), ("pendiente", "error_acceso"))

    def test_ciclo_usa_su_reloj_por_elemento_y_tiene_presupuesto(self):
        reloj = iter(range(0, 10 ** 6, 100))
        falso = type("Reloj", (), {"monotonic": staticmethod(lambda: next(reloj)), "time": staticmethod(time.time)})
        with self.sin_historico(DIA), patch.object(ar, "time", falso):
            res = ar.ciclo(T0)
        self.assertEqual((res["procesados"], res["interrumpido"]), (1, "presupuesto de tiempo agotado"))
        procesado = res["resultados"][0]
        c = self.cola(procesado["tipo"], procesado["fecha"])
        self.assertEqual(c["actualizado"], (T0 + timedelta(seconds=200)).isoformat())   # instante real del intento

    def test_ciclo_se_corta_con_el_amm_caido(self):
        self.amm.fallar["www.amm.org.gt"] = af.ErrorAcceso("sin respuesta")
        with self.sin_historico(DIA):
            res = ar.ciclo(T0)
        self.assertEqual(res["procesados"], ar.CORTE_ERRORES)
        self.assertIn("errores de acceso seguidos", res["interrumpido"])
        self.assertGreater(self.contar("SELECT count(*) FROM amm_cola WHERE proximo<=?", T0.timestamp()), 0)

    def test_elemento_se_reclama_en_la_base_antes_de_consultar(self):
        visto = {}
        def espia(d, plazo=None):
            visto["proximo"] = self.cola("programa")["proximo"]
            raise af.SinPublicacion("nada")
        with patch.object(ar, "_procesar_programa", espia):
            ar.procesar("programa", DIA, T0)
        self.assertEqual(visto["proximo"], T0.timestamp() + ar.RECLAMO)
        with service.connect() as db:   # reclamado por otro proceso: no se vuelve a consultar
            db.execute("UPDATE amm_cola SET proximo=? WHERE tipo='programa'", (T0.timestamp() + 60,))
        self.assertIsNone(ar.procesar("programa", DIA, T0 + timedelta(seconds=1)))

    def test_apagado_no_espera_al_hilo_del_ciclo(self):
        self.addCleanup(ar.iniciar)
        liberar = threading.Event()
        self.addCleanup(liberar.set)

        async def principal():
            tarea = asyncio.create_task(ar.trabajador(periodo=0))
            await asyncio.sleep(0.2)
            ar.detener()
            tarea.cancel()
            try:
                await tarea
            except asyncio.CancelledError:
                pass
        with patch.object(ar, "ciclo", lambda *a, **k: liberar.wait(20)):
            t0 = time.monotonic()
            asyncio.run(principal())
            self.assertLess(time.monotonic() - t0, 3)
        self.assertEqual(ar.ciclo(T0)["interrumpido"], "servicio detenido")   # con PARADA no empieza nada
        ar.iniciar()

    def test_temporales_huerfanos_y_fallo_interno(self):
        carpeta = self.dir / "amm" / "posdespacho" / str(DIA)
        carpeta.mkdir(parents=True)
        viejo, nuevo = carpeta / ".tmp_a.part", carpeta / ".tmp_b.part"
        viejo.write_bytes(b"x"), nuevo.write_bytes(b"y")
        os.utime(viejo, (time.time() - 7200, time.time() - 7200))
        self.assertEqual(ar.limpiar_temporales(), 1)
        self.assertEqual((viejo.exists(), nuevo.exists()), (False, True))
        self.amm.programas[DIA] = {"WEB29112026V1.xlsx": V1}
        with patch.object(ar, "guardar", side_effect=sqlite3.OperationalError("database is locked")),                 self.assertLogs("pulso.amm", "ERROR"):
            r = ar.procesar("programa", DIA, T0)
        self.assertEqual((r["estado"], r["resultado"]), ("pendiente", "error_interno"))

    def test_preliminar_de_manana_usa_el_posdespacho_recuperado(self):
        d3 = date(2026, 12, 3)
        self.assertNotIn(str(d3), REAL)
        ar.guardar("posdespacho", d3, dict(nombre="PD20261203.zip", url=af.posdespacho_url(d3, indice=False),
                                           raw=b"PK", sha256="0" * 64, bytes=2, consultado=T0.isoformat(),
                                           huella_version="1" * 64, lectura=dict(horas=[1500.0] * 24)))
        with service.connect() as db:
            state = {}
            service.init_next(db, state, date(2026, 12, 9))     # mediana de 7/14/21/28 días: incluye el 03/12
        self.assertIsNotNone(state["preliminary"])
        self.assertEqual(len(state["preliminary"]), 24)

    def test_revision_del_programa_de_manana_conserva_sus_emisiones(self):
        import pronostico_vivo as pv
        from multi_model import WEATHER
        hoy, ahora = date(2026, 12, 4), datetime(2026, 12, 4, 15, 10, tzinfo=GT)
        clima = {f"{d}T{h:02d}:00": dict(zip(WEATHER, [25.0, 40.0, 300.0, 3.0]))
                 for d in ("2026-12-03", "2026-12-04") for h in range(24)}
        prog = [1500.0 + 10 * h for h in range(24)]

        def op(day, archivo, factor=1.0, recibido="2026-12-04T13:00:00-06:00"):
            return dict(date=str(day), queried=ahora.isoformat(), warnings=[], scada_at=ahora.isoformat(),
                        scada=[dict(real=1600.0) if (day < hoy or h < ahora.hour) else {} for h in range(24)],
                        plan=dict(file=archivo, groups=[], hours=[dict(local=v * factor, ser=0, mex=0) for v in prog]),
                        plan_at=recibido)
        versiones = [("WEB05122026.xlsx", 1.0, "2026-12-04T13:00:00-06:00"),
                     ("WEB05122026V1.xlsx", 1.05, "2026-12-04T15:05:00-06:00"),
                     ("WEB05122026V1.xlsx", 1.05, "2026-12-04T15:05:00-06:00")]   # repetir no duplica
        for archivo, factor, recibido in versiones:
            datos = {hoy: op(hoy, "WEB04122026.xlsx"), hoy - timedelta(days=1): op(hoy - timedelta(days=1), "WEB03122026.xlsx"),
                     hoy + timedelta(days=1): op(hoy + timedelta(days=1), archivo, factor, recibido)}
            with patch.object(pv, "operation_data", lambda d: datos[d]), patch.object(pv, "weather", lambda d, n: clima):
                estado = pv.make_live(hoy, ahora)
        self.assertEqual([(p["version"], p["received_at"]) for p in estado["next_plans"]],
                         [(v, r) for v, _, r in versiones[:2]])
        self.assertEqual([(e["cut"], e["version"]) for e in estado["next_issues"]],
                         [(15, "WEB05122026.xlsx"), (15, "WEB05122026V1.xlsx")])
        self.assertEqual(self.contar("SELECT count(*) FROM live_issue"), 2)


if __name__ == "__main__":
    unittest.main()
