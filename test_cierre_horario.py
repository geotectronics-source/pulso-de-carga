"""Pruebas sin red del cierre horario (cierre_horario, F4).

La fuente de Operación se sustituye en operacion_api.collect por una gráfica y un programa armados
con datos reales: programa = operacion.parse_plan de los libros WEB28112026V1/WEB29112026V1 de
datos/ejemplos_AMM; DEM SNI = historico.csv de cada hora; tecnologías e interconexión verosímiles
cuya suma reconstruye exactamente el DEM SNI; clima del historico.csv. También se parchean
pronostico_vivo.weather y amm_recuperacion.ciclo. La base SQLite es temporal (service.DB)."""
import csv, hashlib, hmac, io, json, logging, math, os, sqlite3, tempfile, unittest
from copy import deepcopy
from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from urllib import error
from fastapi import HTTPException, Response
import amm_recuperacion as ar
import cierre_horario as ch
import operacion
import operacion_api
import pronostico_vivo as pv
import service
from engine import breach
from horizon import GT

ROOT = Path(__file__).resolve().parent
EJ = ROOT / "datos" / "ejemplos_AMM"
D28, D29 = date(2026, 11, 28), date(2026, 11, 29)
PLANES = {d: operacion.parse_plan((EJ / f).read_bytes(), d, f)
          for d, f in ((D28, "WEB28112026V1.xlsx"), (D29, "WEB29112026V1.xlsx"))}
HIST = {(r["date"], int(r["hour"])): r for r in csv.DictReader(open(ROOT / "historico.csv", encoding="utf-8-sig"))}
CLIMA = {f"{d}T{h:02d}:00": dict(temperature=float(r["temperature"]), cloud=float(r["cloud"]),
                                 radiation=float(r["radiation"]), wind=float(r["wind"]))
         for (d, h), r in HIST.items() if d >= "2026-11-20"}
CUOTAS = dict(vapor=.14, geo=.03, viento=.04, gas=.02, motores=.16)   # hidro y solar completan


def mixto(real, h):
    """Interconexión y siete tecnologías cuya suma + interconexión = DEM SNI (redondeo a 0.1 MW)."""
    inter = round(-60 + 25 * math.cos(2 * math.pi * h / 24), 1)
    nacional = real - inter
    out = {k: round(nacional * c, 1) for k, c in CUOTAS.items()}
    out["solar"] = round(max(0.0, math.sin(math.pi * (h - 6) / 12)) * .12 * nacional, 1) if 6 < h < 18 else 0.0
    out["hidro"] = round(nacional - sum(out.values()), 1)
    return dict(out, inter=inter)


class Fuente:
    """Sustituto de operacion.collect: gráfica del AMM y programa vigente según el reloj simulado."""
    def __init__(self):
        self.ahora, self.ocultas, self.reales = None, set(), {}

    def __call__(self, day):
        when = self.ahora
        scada = []
        for h in range(24):
            r = HIST.get((str(day), h))
            if r is None or (day, h) in self.ocultas or day > when.date() or (day == when.date() and h >= when.hour):
                scada.append({})
                continue
            real = self.reales.get((day, h), float(r["actual"]))
            scada.append(dict(mixto(real, h), real=real))
        plan = deepcopy(PLANES.get(day))
        warnings = [] if plan else ["Programa: El AMM aún no lista un programa diario para esta fecha."]
        return dict(date=str(day), queried=when.isoformat(timespec="seconds"), warnings=warnings, plan=plan, scada=scada)


def t(d, h, m=5):
    return datetime(d.year, d.month, d.day, h, m, tzinfo=GT)


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.fuente = Fuente()
        self.ciclos = []
        for p in (patch.object(service, "DB", Path(tmp.name) / "t.db"),
                  patch.object(operacion_api, "collect", self.fuente),
                  patch.object(pv, "weather", lambda d, n: CLIMA),
                  patch.object(ar, "ciclo", lambda ahora=None, **k: self.ciclos.append(ahora) or
                               dict(inicio=str(ahora), procesados=0, descargados=0, nuevas_versiones=[], errores=[])),
                  patch.dict(os.environ, {"WA_ENABLED": "false", "AMM_RECUPERACION": "false"})):
            p.start()
            self.addCleanup(p.stop)
        for k in ("WA_COORDINADORES", "WA_GERENTES", "WA_RECIPIENTS", "WA_VERIFY_TOKEN", "WA_APP_SECRET"):
            os.environ.pop(k, None)
        service.setup()

    def etapa(self, etapa, hora, ahora):
        self.fuente.ahora = ahora
        return ch.ejecutar(etapa, hora, ahora)

    def cierre(self, hora, ahora, etapas=ch.ETAPAS):
        out = {}
        for e in etapas:
            codigo, cuerpo = self.etapa(e, hora, ahora)
            out[e] = (codigo, cuerpo)
        return out

    def filas(self, sql, args=()):
        with service.connect() as db:
            return [dict(r) for r in db.execute(sql, args)]

    def contar(self, sql, args=()):
        with service.connect() as db:
            return db.execute(sql, args).fetchone()[0]

    def reporte(self, d, h):
        f = self.filas("SELECT * FROM reporte WHERE dia=? AND hora=?", (str(d), h))
        return dict(f[0], valores=json.loads(f[0]["valores"])) if f else None


class Contrato(Base):
    def test_hora_mal_formada_futura_y_etapa_desconocida(self):
        ahora = t(D29, 15)
        self.assertEqual(ch.ejecutar("observar", "2026-11-29 14", ahora)[0], 422)
        self.assertEqual(ch.ejecutar("observar", "2026-11-29T25", ahora)[0], 422)
        self.assertEqual(ch.ejecutar("observar", "2026-11-29T15", ahora)[0], 422)   # 15–16 aún abierto
        self.assertEqual(ch.ejecutar("publicar", "2026-11-29T14", ahora)[0], 404)
        self.assertEqual(ch.clave(ch.ultima_cerrada(t(D29, 8))), "2026-11-29T07")
        self.assertEqual(ch.clave(ch.ultima_cerrada(t(date(2026, 12, 5), 0))), "2026-12-04T23")

    def test_rutas_http(self):
        try:
            from fastapi.testclient import TestClient
        except Exception:  # noqa: BLE001 — httpx no instalado
            self.skipTest("httpx no disponible")
        c = TestClient(service.app)
        self.enterContext(patch.object(ch, "_ahora", lambda a=None: (a or t(D29, 15)).astimezone(GT)))
        self.assertEqual(c.post("/api/cierre/observar", params={"hora": "2999-01-01T00"}).status_code, 422)
        self.assertEqual(c.post("/api/cierre/observar", params={"hora": "ayer"}).status_code, 422)
        r = c.post("/api/cierre/incidencia", params={"hora": "2026-11-29T14", "etapa": "observar", "mensaje": "sin DEM SNI"})
        self.assertEqual(r.status_code, 200)
        estado = c.get("/api/cierre/2026-11-29T14").json()
        self.assertEqual(estado["etapas"]["observar"]["estado"], "incidencia")
        self.assertEqual(estado["etapas"]["reportar"]["estado"], "sin_ejecutar")
        self.assertEqual([m["estado"] for m in estado["mensajes"]], ["simulado"])
        self.assertEqual(estado["mensajes"][0]["destinatario"], "simulado:coordinadores")
        self.assertEqual(c.get("/api/whatsapp/webhook", params={"hub.mode": "subscribe", "hub.verify_token": "x",
                                                                "hub.challenge": "1"}).status_code, 403)
        self.assertEqual(c.post("/api/whatsapp/webhook", content=b"{}").status_code, 403)
        self.assertEqual(c.get("/api/mensajes", params={"dia": "2026-11-29"}).status_code, 200)


class Cierre(Base):
    HORA, AHORA = "2026-11-29T14", t(D29, 15)

    def test_a_cierre_normal_con_navegador_cerrado(self):
        res = self.cierre(self.HORA, self.AHORA)
        self.assertEqual({e: (c, b["estado"]) for e, (c, b) in res.items()},
                         {e: (200, "ok") for e in ch.ETAPAS})
        self.assertEqual(self.ciclos, [self.AHORA])
        # Emisión del corte 15 archivada sin que nadie abriera el tablero.
        self.assertEqual(self.contar("SELECT count(*) FROM live_issue WHERE day=? AND cut=15", (str(D29),)), 1)
        self.assertEqual(res["pronosticar"][1]["detalle"]["objetivos_hoy"], 9)
        rep = self.reporte(D29, 14)
        v = rep["valores"]["campos"]
        # Mismos valores que la API de Operación para esa hora (y que dist/operacion.js render()).
        op = operacion_api.operation(D29, Response(), SimpleNamespace(headers={}))
        sc, pl = op["scada"][14], op["plan"]["hours"][14]
        total = 0
        for k in ("vapor", "geo", "viento", "solar", "hidro", "gas", "motores"):
            total += sc[k]
        self.assertEqual(v["demanda_local_observada"], sc["real"])
        self.assertEqual(v["demanda_local_observada"], float(HIST[("2026-11-29", 14)]["actual"]))
        self.assertEqual(v["demanda_programada"], pl["local"])
        self.assertEqual(v["generacion_nacional"], total)
        self.assertAlmostEqual(total + sc["inter"], sc["real"], delta=0.051)
        self.assertEqual(v["interconexion_observada"], sc["inter"])
        self.assertEqual((v["ser_i_programado"], v["mex_i_programado"]), (pl["ser"], pl["mex"]))
        self.assertEqual((v["poe_programado"], v["poe_central"]), (pl["poe"], pl["poe_plant"]))
        self.assertIsNone(v["ultima_maquina_despachada"])
        cierre = self.filas("SELECT * FROM cierre WHERE dia=? AND hora=14", (str(D29),))[0]
        fuentes = json.loads(cierre["fuentes"])
        self.assertEqual(fuentes["demanda_programada"]["archivo"], "WEB29112026V1.xlsx")
        self.assertEqual(fuentes["demanda_local_observada"]["fuente"], "DEM SNI · AMM")
        self.assertEqual(fuentes["ultima_maquina_despachada"]["estado"], "pendiente de selección")
        texto = rep["texto"]
        for etiqueta in ("Demanda local observada", "Demanda programada", "Generación nacional",
                         "Interconexión observada", "SER-I programado", "MEX-I programado",
                         "Última máquina despachada: pendiente de selección", "POE programado",
                         "Jornada 29/11/2026 · Hora 15 · 14:00–15:00 GT", "MW", "US$/MWh", "DEM SNI · AMM"):
            self.assertIn(etiqueta, texto)
        self.assertIn(f"{sc['real']:,.1f} MW", texto)
        self.assertFalse(rep["tardio"])
        alerta = breach(sc["real"], pl["local"])
        self.assertEqual(bool(rep["valores"]["alerta"]), alerta)
        msgs = self.filas("SELECT tipo,destinatario,grupo,estado FROM mensajes ORDER BY id")
        reportes = [m for m in msgs if m["tipo"] == "reporte"]
        self.assertEqual([(m["destinatario"], m["grupo"], m["estado"]) for m in reportes],
                         [("simulado:coordinadores", "coordinadores", "simulado"), ("simulado:gerentes", "gerentes", "simulado")])
        self.assertEqual(sum(m["tipo"] == "alerta" for m in msgs), 2 * alerta)
        self.assertTrue(all(m["estado"] == "simulado" for m in msgs))
        # La consulta reúne el estado de las cinco etapas y lo archivado.
        estado = ch.consultar_cierre(self.HORA)
        self.assertEqual({e: x["estado"] for e, x in estado["etapas"].items()}, {e: "ok" for e in ch.ETAPAS})
        self.assertEqual(estado["reporte"]["texto"], texto)
        self.assertEqual(len(ch.reportes(D29)), 1)
        self.assertEqual(len(ch.mensajes(D29)), len(msgs))

    def test_b_segundo_intento_no_duplica(self):
        self.cierre(self.HORA, self.AHORA)
        antes = (self.filas("SELECT * FROM reporte"), self.filas("SELECT * FROM mensajes"),
                 self.filas("SELECT day,cut,signature FROM live_issue"))
        again = self.cierre(self.HORA, self.AHORA.replace(minute=10))
        self.assertEqual({e: (c, b["estado"]) for e, (c, b) in again.items()},
                         {e: (200, "ya_hecho") for e in ch.ETAPAS})
        self.assertEqual(again["reportar"][1]["detalle"]["estado_registrado"], "ok")
        # Aunque se perdiera el registro de la etapa, la función no duplica el reporte.
        self.fuente.ahora = self.AHORA
        self.assertTrue(ch.reportar(ch.leer_hora(self.HORA), self.AHORA)[1]["ya_existia"])
        ch.entregar(ch.leer_hora(self.HORA), self.AHORA)
        despues = (self.filas("SELECT * FROM reporte"), self.filas("SELECT * FROM mensajes"),
                   self.filas("SELECT day,cut,signature FROM live_issue"))
        self.assertEqual(antes, despues)
        self.assertEqual(self.contar("SELECT count(*) FROM reporte"), 1)
        self.assertEqual(self.contar("SELECT count(*) FROM live_issue WHERE cut=15"), 1)
        self.assertEqual(self.contar("""SELECT max(n) FROM (SELECT count(*) n FROM mensajes
                                        GROUP BY tipo,dia,hora,destinatario)"""), 1)
        self.assertEqual(self.contar("SELECT intentos FROM cierre_etapa WHERE hora=? AND etapa='reportar'", (self.HORA,)), 1)

    def test_c_dem_sni_ausente_y_luego_llega(self):
        self.fuente.ocultas.add((D29, 14))
        codigo, cuerpo = self.etapa("observar", self.HORA, self.AHORA)
        self.assertEqual((codigo, cuerpo["estado"], cuerpo["faltan"]), (409, "pendiente", ["DEM SNI de la hora"]))
        self.assertEqual(self.etapa("reportar", self.HORA, self.AHORA)[0], 409)
        self.assertEqual(self.contar("SELECT count(*) FROM cierre"), 0)
        self.assertEqual(self.contar("SELECT count(*) FROM reporte"), 0)
        self.assertEqual(self.etapa("entregar", self.HORA, self.AHORA)[0], 409)
        self.assertEqual(self.contar("SELECT count(*) FROM mensajes"), 0)
        self.fuente.ocultas.clear()   # la gráfica publica el dato en el reintento de las 15:10
        codigo, cuerpo = self.etapa("observar", self.HORA, self.AHORA.replace(minute=10))
        self.assertEqual((codigo, cuerpo["estado"]), (200, "ok"))
        self.assertEqual(cuerpo["detalle"]["dem_sni"], float(HIST[("2026-11-29", 14)]["actual"]))
        self.assertEqual(self.contar("SELECT intentos FROM cierre_etapa WHERE hora=? AND etapa='observar'", (self.HORA,)), 2)
        self.assertEqual(self.etapa("reportar", self.HORA, self.AHORA.replace(minute=10))[0], 200)

    def test_d_umbral_exacto_y_superado(self):
        casos = {10: "1.05", 11: "0.95", 12: "1.0501", 13: "0.9499"}
        for h, factor in casos.items():
            prog = PLANES[D29]["hours"][h]["local"]
            self.fuente.reales[(D29, h)] = float(Decimal(str(prog)) * Decimal(factor))
        for h in casos:
            self.assertEqual(self.etapa("reportar", f"2026-11-29T{h:02d}", t(D29, h + 1))[0], 200)
        alertas = self.filas("SELECT hora_objetivo,referencia FROM aviso WHERE tipo='alerta' ORDER BY hora_objetivo")
        self.assertEqual([a["hora_objetivo"] for a in alertas], [12, 13])
        refs = [json.loads(a["referencia"]) for a in alertas]
        self.assertEqual([r["desvio_pct"] for r in refs], [5.01, -5.01])
        self.assertTrue(all(r["archivo"] == "WEB29112026V1.xlsx" for r in refs))
        self.assertIn("dentro del margen", self.reporte(D29, 10)["texto"])
        self.assertIn("+5.00 %", self.reporte(D29, 10)["texto"])
        self.assertIn("-5.00 %", self.reporte(D29, 11)["texto"])
        self.assertIn("ALERTA", self.reporte(D29, 12)["texto"])

    def emitir(self, cut, factores, issued):
        """Emisión archivada del corte con una curva Ridge controlada (factor sobre el programa)."""
        curva = [float(Decimal(str(PLANES[D29]["hours"][h]["local"])) * Decimal(factores.get(h, "1")))
                 for h in range(cut, 24)]
        with service.connect() as db:
            db.execute("INSERT INTO live_issue VALUES(?,?,?,?,?,?)",
                       (str(D29), cut, f"prueba-{cut}", issued, json.dumps(dict(cut=cut, issued=issued, version=None)),
                        json.dumps(curva)))

    def test_e_aviso_anticipado_sin_repetir_horas(self):
        self.emitir(11, {15: "1.06", 16: "0.93"}, "2026-11-29T11:05:00-06:00")
        self.assertEqual(self.cierre("2026-11-29T10", t(D29, 11), ("reportar", "entregar"))["reportar"][0], 200)
        self.emitir(12, {15: "1.06", 16: "0.93", 17: "1.07", 21: "1.05"}, "2026-11-29T12:05:00-06:00")
        self.assertEqual(self.cierre("2026-11-29T11", t(D29, 12), ("reportar", "entregar"))["reportar"][0], 200)
        avisos = self.filas("SELECT hora_cierre,hora_objetivo,referencia FROM aviso WHERE tipo='anticipado' ORDER BY hora_objetivo")
        self.assertEqual([(a["hora_cierre"], a["hora_objetivo"]) for a in avisos],
                         [("2026-11-29T10", 15), ("2026-11-29T10", 16), ("2026-11-29T11", 17)])
        ref = json.loads(avisos[2]["referencia"])
        self.assertEqual((ref["emision"], ref["corte"], ref["modelo"], ref["archivo"]),
                         ("2026-11-29T12:05:00-06:00", 12, "Ridge", "WEB29112026V1.xlsx"))
        self.assertEqual(ref["desvio_pct"], 7.0)
        r11 = self.reporte(D29, 11)["valores"]["anticipado"]
        self.assertEqual(([x["hora"] for x in r11["horas"]], r11["ya_avisadas"]), ([17], [15, 16]))
        msgs = self.filas("SELECT hora,destinatario,texto FROM mensajes WHERE tipo='anticipado' ORDER BY hora,id")
        self.assertEqual([(m["hora"], m["destinatario"]) for m in msgs],
                         [(10, "simulado:coordinadores"), (10, "simulado:gerentes"),
                          (11, "simulado:coordinadores"), (11, "simulado:gerentes")])
        self.assertIn("15:00–16:00", msgs[0]["texto"])
        self.assertIn("16:00–17:00", msgs[0]["texto"])
        self.assertIn("17:00–18:00", msgs[2]["texto"])
        self.assertNotIn("15:00–16:00", msgs[2]["texto"])
        self.assertNotIn("21:00–22:00", msgs[2]["texto"])   # exactamente +5 %: fuera

    def test_f_medianoche(self):
        hora, ahora = "2026-11-28T23", t(D29, 0)
        res = self.cierre(hora, ahora)
        self.assertEqual({e: b["estado"] for e, (c, b) in res.items()}, {e: "ok" for e in ch.ETAPAS})
        rep = self.reporte(D28, 23)
        self.assertIsNotNone(rep)
        self.assertIn("Jornada 28/11/2026 · Hora 24 · 23:00–24:00 GT", rep["texto"])
        self.assertEqual(rep["valores"]["campos"]["demanda_local_observada"], float(HIST[("2026-11-28", 23)]["actual"]))
        self.assertEqual(rep["valores"]["campos"]["demanda_programada"], PLANES[D28]["hours"][23]["local"])
        self.assertFalse(rep["tardio"])
        self.assertIsNone(self.reporte(D29, 23))
        self.assertEqual(res["pronosticar"][1]["detalle"]["dia_corte"], "2026-11-29")
        emision = self.filas("SELECT day,cut,event,forecast FROM live_issue")
        self.assertEqual([(e["day"], e["cut"]) for e in emision], [("2026-11-29", 0)])
        self.assertEqual(len(json.loads(emision[0]["forecast"])), 24)
        self.assertEqual(self.filas("SELECT DISTINCT dia,hora FROM mensajes"), [dict(dia="2026-11-28", hora=23)])

    def test_g_cierre_tardio(self):
        hora, ahora = "2026-11-29T10", t(D29, 15, 20)   # el servicio estuvo caído de 11:00 a 15:00
        res = self.cierre(hora, ahora)
        self.assertEqual(res["observar"][1]["estado"], "ok")
        self.assertEqual(res["pronosticar"][1]["estado"], "omitido")
        self.assertIn("no se fabrica", res["pronosticar"][1]["detalle"]["motivo"])
        self.assertEqual(self.contar("SELECT count(*) FROM live_issue"), 0)
        rep = self.reporte(D29, 10)
        self.assertTrue(rep["tardio"])
        self.assertIn("cierre tardío", rep["texto"])
        self.assertEqual({m["estado"] for m in self.filas("SELECT estado FROM mensajes")}, {"omitido_tardio"})
        # La hora más reciente sí se reporta normalmente.
        res = self.cierre("2026-11-29T14", ahora, ("observar", "reportar", "entregar"))
        self.assertFalse(self.reporte(D29, 14)["tardio"])
        self.assertEqual({m["estado"] for m in self.filas("SELECT estado FROM mensajes WHERE hora=14")}, {"simulado"})

    def test_h_umd_marcada_aparece_con_costo(self):
        self.fuente.ahora = t(D29, 14, 40)
        operacion_api.operation_data(D29)     # el operador tiene abierta la lista vigente
        grupo = next(g for g in PLANES[D29]["groups"] if g["start"] <= 14 <= g["end"])
        pos = next(i for i, u in enumerate(grupo["units"], 1) if u[3] > 0)
        nemo, planta, potencia, costo = grupo["units"][pos - 1]
        operacion_api.mark(D29, 14, operacion_api.Mark(file="WEB29112026V1.xlsx", position=pos, nemo=nemo))
        self.assertEqual(self.etapa("reportar", self.HORA, self.AHORA)[0], 200)
        umd = self.reporte(D29, 14)["valores"]["campos"]["ultima_maquina_despachada"]
        self.assertEqual((umd["nemo"], umd["planta"], umd["costo_usd_mwh"], umd["posicion"]), (nemo, planta, costo, pos))
        texto = self.reporte(D29, 14)["texto"]
        self.assertIn(f"7) Última máquina despachada: {nemo} · {planta}", texto)
        self.assertIn(f"{costo:.2f} US$/MWh", texto)
        self.assertNotIn("pendiente de selección", texto)

    def test_i_conciliacion_posterior_no_altera_lo_congelado(self):
        self.cierre(self.HORA, self.AHORA)
        tablas = ("cierre", "reporte", "mensajes", "aviso", "cierre_etapa")
        antes = {k: self.filas(f"SELECT * FROM {k}") for k in tablas}
        horas = [float(HIST[("2026-11-29", h)]["actual"]) + 3.0 for h in range(24)]
        ar.guardar("posdespacho", D29, dict(nombre="PD20261129.zip", url="https://www.amm.org.gt/PD20261129.zip",
                                            raw=b"PK", sha256="0" * 64, bytes=2, consultado="2026-11-30T13:00:00-06:00",
                                            huella_version="1" * 64, lectura=dict(horas=horas)))
        self.assertEqual(ar.conciliar(D29), 24)
        self.assertEqual(self.contar("SELECT count(*) FROM amm_conciliacion WHERE observado_dem_sni IS NOT NULL"), 15)
        self.assertEqual({k: self.filas(f"SELECT * FROM {k}") for k in tablas}, antes)
        with self.assertRaises(sqlite3.DatabaseError), service.connect() as db:
            db.execute("UPDATE cierre SET valores='{}'")
        with self.assertRaises(sqlite3.DatabaseError), service.connect() as db:
            db.execute("DELETE FROM reporte")


class WhatsApp(Base):
    def mensaje(self, wamid="wamid.ABC", estado="aceptado"):
        with service.connect() as db:
            db.execute("""INSERT INTO mensajes(tipo,dia,hora,destinatario,grupo,texto,estado,wamid,evidencia)
                          VALUES('reporte','2026-11-29',14,'50211111111','coordinadores','x',?,?,'[]')""", (estado, wamid))

    def firmar(self, cuerpo, secreto="secreto"):
        raw = json.dumps(cuerpo).encode()
        return raw, "sha256=" + hmac.new(secreto.encode(), raw, hashlib.sha256).hexdigest()

    @staticmethod
    def estado_meta(wamid, status):
        return {"object": "whatsapp_business_account", "entry": [{"changes": [{"field": "messages", "value": {
            "statuses": [{"id": wamid, "status": status, "timestamp": "1764450000", "recipient_id": "50211111111"}]}}]}]}

    def test_j_webhook(self):
        with self.assertRaises(HTTPException) as e:
            ch.verificar_webhook("subscribe", "tok", "123")
        self.assertEqual(e.exception.status_code, 403)
        with self.assertRaises(HTTPException):
            ch.procesar_webhook(b"{}", None)                         # sin WA_APP_SECRET
        with patch.dict(os.environ, {"WA_VERIFY_TOKEN": "tok", "WA_APP_SECRET": "secreto"}):
            self.assertEqual(ch.verificar_webhook("subscribe", "tok", "123"), "123")
            with self.assertRaises(HTTPException):
                ch.verificar_webhook("subscribe", "otro", "123")
            self.mensaje()
            raw, firma = self.firmar(self.estado_meta("wamid.ABC", "delivered"))
            with self.assertRaises(HTTPException) as e:
                ch.procesar_webhook(raw, "sha256=" + "0" * 64)
            self.assertEqual(e.exception.status_code, 403)
            raw2, firma2 = self.firmar(self.estado_meta("wamid.ABC", "delivered"), "otro-secreto")
            with self.assertRaises(HTTPException):
                ch.procesar_webhook(raw2, firma2)
            self.assertEqual(self.filas("SELECT estado FROM mensajes")[0]["estado"], "aceptado")
            self.assertEqual(ch.procesar_webhook(raw, firma), dict(recibidos=1, aplicados=1, desconocidos=0))
            fila = self.filas("SELECT estado,evidencia FROM mensajes")[0]
            self.assertEqual(fila["estado"], "entregado")
            self.assertEqual(json.loads(fila["evidencia"])[0]["webhook"]["status"], "delivered")
            ch.procesar_webhook(*self.firmar(self.estado_meta("wamid.ABC", "read")))
            ch.procesar_webhook(*self.firmar(self.estado_meta("wamid.ABC", "delivered")))   # llega tarde
            fila = self.filas("SELECT estado,evidencia FROM mensajes")[0]
            self.assertEqual((fila["estado"], len(json.loads(fila["evidencia"]))), ("leido", 3))
            self.assertEqual(ch.procesar_webhook(*self.firmar(self.estado_meta("wamid.OTRO", "read")))["desconocidos"], 1)
            try:
                from fastapi.testclient import TestClient
            except Exception:  # noqa: BLE001
                return
            c = TestClient(service.app)
            r = c.get("/api/whatsapp/webhook", params={"hub.mode": "subscribe", "hub.verify_token": "tok", "hub.challenge": "987"})
            self.assertEqual((r.status_code, r.text), (200, "987"))
            self.assertEqual(c.post("/api/whatsapp/webhook", content=raw, headers={"X-Hub-Signature-256": "sha256=00"}).status_code, 403)
            self.assertEqual(c.post("/api/whatsapp/webhook", content=raw, headers={"X-Hub-Signature-256": firma}).status_code, 200)

    def test_k_envio_habilitado(self):
        env = {"WA_ENABLED": "true", "WA_COORDINADORES": "50211111111", "WA_GERENTES": "50222222222, 50211111111",
               "WA_TOKEN": "x", "WA_TEMPLATE": "x", "WA_VERSION": "v0", "WA_PHONE_ID": "0"}
        enviados = []

        def aceptar(to, text, tipo=None):
            enviados.append((to, text))
            return {"messaging_product": "whatsapp", "messages": [{"id": f"wamid.{len(enviados)}"}]}
        with patch.dict(os.environ, env), patch.object(service, "send_whatsapp", aceptar):
            self.assertEqual(self.cierre("2026-11-29T14", t(D29, 15), ("reportar", "entregar"))["entregar"][0], 200)
        reportes = self.filas("SELECT destinatario,grupo,estado,wamid,intentos FROM mensajes WHERE tipo='reporte' ORDER BY id")
        self.assertEqual([(m["destinatario"], m["grupo"], m["estado"], m["intentos"]) for m in reportes],
                         [("50211111111", "coordinadores", "aceptado", 1), ("50222222222", "gerentes", "aceptado", 1)])
        self.assertTrue(all(m["wamid"].startswith("wamid.") for m in reportes))
        self.assertIn("1) Demanda local observada", enviados[0][1])

        def limitar(to, text, tipo=None):
            raise error.HTTPError("https://graph.facebook.com", 429, "Too Many Requests", {}, io.BytesIO(b'{"error":{}}'))
        with patch.dict(os.environ, env), patch.object(service, "send_whatsapp", limitar):
            self.assertEqual(self.cierre("2026-11-29T13", t(D29, 14), ("reportar", "entregar"))["entregar"][0], 200)
        m13 = self.filas("SELECT id,estado,intentos,due,evidencia FROM mensajes WHERE hora=13 AND tipo='reporte'")
        self.assertEqual({(m["estado"], m["intentos"]) for m in m13}, {("pendiente", 1)})
        self.assertEqual(json.loads(m13[0]["evidencia"])[0]["http"], 429)
        with patch.dict(os.environ, env), patch.object(service, "send_whatsapp", aceptar):
            self.assertFalse(ch.despachar_uno())                       # aún no vence la espera
            while ch.despachar_uno(ahora_ts=max(m["due"] for m in m13) + 1):
                pass
        m13 = self.filas("SELECT estado,intentos,wamid FROM mensajes WHERE hora=13 AND tipo='reporte'")
        self.assertEqual({(m["estado"], m["intentos"]) for m in m13}, {("aceptado", 2)})

        def ambiguo(to, text, tipo=None):
            raise TimeoutError("timed out")
        with patch.dict(os.environ, env), patch.object(service, "send_whatsapp", ambiguo):
            self.assertEqual(self.cierre("2026-11-29T12", t(D29, 13), ("reportar", "entregar"))["entregar"][0], 200)
            n = len(enviados)
            # Lo único pendiente es el aviso de la incidencia de entrega; «revisar» nunca se reenvía solo.
            self.assertEqual(self.filas("SELECT tipo,etapa FROM mensajes WHERE estado='pendiente'"),
                             [dict(tipo="incidencia", etapa="entregar")])
            self.assertTrue(ch.despachar_uno(ahora_ts=1e12))
            self.assertFalse(ch.despachar_uno(ahora_ts=1e12))
        m12 = self.filas("SELECT estado,intentos FROM mensajes WHERE hora=12 AND tipo='reporte'")
        self.assertEqual({(m["estado"], m["intentos"]) for m in m12}, {("revisar", 1)})
        self.assertEqual([i["etapa"] for i in self.filas("SELECT etapa FROM cierre_incidencia WHERE hora='2026-11-29T12'")],
                         ["entregar"])
        self.assertEqual(len(enviados), n)
        # Un «en_proceso» interrumpido por un reinicio queda en revisión.
        with service.connect() as db:
            db.execute("UPDATE mensajes SET estado='en_proceso' WHERE hora=14 AND destinatario='50222222222' AND tipo='reporte'")
        service.setup()
        self.assertEqual(self.filas("SELECT estado FROM mensajes WHERE hora=14 AND destinatario='50222222222' AND tipo='reporte'"),
                         [dict(estado="revisar")])

    def test_parametro_aplanado(self):
        capturado = {}

        class Resp(io.BytesIO):
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        def abrir(req, timeout=8):
            capturado.update(json.loads(req.data))
            return Resp(b'{"messages":[{"id":"wamid.Z"}]}')
        with patch.dict(os.environ, {"WA_TOKEN": "x", "WA_TEMPLATE": "reporte", "WA_VERSION": "v0", "WA_PHONE_ID": "1"}), \
                patch.object(service.request, "urlopen", abrir):
            r = service.send_whatsapp("502", "Línea 1\n  Línea   2\n\nLínea 3")
        self.assertEqual(r["messages"][0]["id"], "wamid.Z")
        self.assertEqual(capturado["template"]["components"][0]["parameters"][0]["text"], "Línea 1 | Línea 2 | Línea 3")


class Planificador(Base):
    def test_reintenta_hasta_hh35_y_registra_incidencia(self):
        reloj = {"t": t(D29, 15)}
        self.fuente.ocultas.add((D29, 14))
        esperas = []

        def esperar(s):
            esperas.append(s)
            reloj["t"] += timedelta(seconds=s)
            return False
        with patch.object(ch.PARADA, "wait", esperar):
            def ahora():
                self.fuente.ahora = reloj["t"]
                return reloj["t"]
            out = ch.ejecutar_cierre("2026-11-29T14", reloj=ahora)
        # observar reintenta cada minuto: 15:05, 15:06 … 15:35 (31 intentos, 30 esperas de 60 s).
        self.assertEqual(esperas, [60] * 30)
        self.assertEqual(reloj["t"], t(D29, 15, 35))
        self.assertEqual(self.contar("SELECT intentos FROM cierre_etapa WHERE hora=? AND etapa='observar'",
                                     ("2026-11-29T14",)), 31)
        self.assertEqual([o["etapa"] for o in out], ["recuperar", "observar"])
        self.assertTrue(out[-1]["incidencia"])
        inc = self.filas("SELECT etapa,mensaje FROM cierre_incidencia")
        self.assertEqual(inc[0]["etapa"], "observar")
        self.assertIn("DEM SNI de la hora", inc[0]["mensaje"])
        self.assertEqual(self.contar("SELECT count(*) FROM reporte"), 0)
        self.assertEqual(self.filas("SELECT tipo,estado FROM mensajes"), [dict(tipo="incidencia", estado="simulado")])

    def test_observar_cada_minuto_y_las_demas_cada_5_min(self):
        """El DEM SNI aparece a las 15:07 y falta el clima del cierre: observar lo toma al minuto
        (15:05, 15:06, 15:07) y el reporte sale a las 15:17, tras los reintentos de 300 s de
        pronosticar (15:07, 15:12, 15:17; su plazo es HH:20). El tablero va antes que el reporte."""
        reloj = {"t": t(D29, 15)}
        self.fuente.ocultas.add((D29, 14))
        esperas = []

        def esperar(s):
            esperas.append(s)
            reloj["t"] += timedelta(seconds=s)
            return False

        def ahora():
            if reloj["t"] >= t(D29, 15, 7):
                self.fuente.ocultas.clear()
            self.fuente.ahora = reloj["t"]
            return reloj["t"]
        with patch.object(ch.PARADA, "wait", esperar), patch.object(pv, "weather", lambda d, n: {}):
            out = ch.ejecutar_cierre("2026-11-29T14", reloj=ahora)
        self.assertEqual(esperas, [60, 60, 300, 300])
        self.assertEqual([(o["etapa"], o["estado"], bool(o.get("incidencia"))) for o in out],
                         [("recuperar", "ok", False), ("observar", "ok", False), ("pronosticar", "pendiente", True),
                          ("reportar", "ok", False), ("entregar", "ok", False)])
        intentos = {r["etapa"]: r["intentos"] for r in self.filas("SELECT etapa,intentos FROM cierre_etapa")}
        self.assertEqual((intentos["observar"], intentos["pronosticar"]), (3, 3))
        self.assertEqual(self.reporte(D29, 14)["creado"], ch._iso(t(D29, 15, 17)))
        self.assertFalse(self.reporte(D29, 14)["tardio"])


class HoraAMM(Base):
    """Rótulo «Hora N · HH:00–HH:00 GT»: número de hora del AMM (fin del intervalo; el periodo
    00:01–01:00 del despacho es la hora 1) junto al intervalo del requisito."""

    def test_rotulos(self):
        self.assertEqual([ch.hora_amm(h) for h in (0, 9, 23)], [1, 10, 24])
        self.assertEqual(ch.etiqueta(9), "Hora 10 · 09:00–10:00 GT")
        self.assertEqual(ch.etiqueta(0), "Hora 1 · 00:00–01:00 GT")
        self.assertEqual(ch.etiqueta(23), "Hora 24 · 23:00–24:00 GT")
        self.assertEqual(ch.etiqueta(23, gt=False), "Hora 24 · 23:00–24:00")
        self.assertEqual((ch.intervalo(9), ch.intervalo(23)), ("09:00–10:00", "23:00–24:00"))   # sin cambio

    def test_alerta_incidencia_y_aviso(self):
        texto = ch._texto_alerta(D29, 9, 1890.4, 1800.3, "WEB29112026V1.xlsx")
        self.assertTrue(texto.startswith("Pulso · ALERTA de desvío · 29/11/2026 · Hora 10 · 09:00–10:00 GT\n"), texto)
        ch.registrar_incidencia("2026-11-29T23", "observar", "sin DEM SNI", t(date(2026, 11, 30), 0, 35))
        inc = self.filas("SELECT dia,hora,texto FROM mensajes WHERE tipo='incidencia'")
        self.assertEqual((inc[0]["dia"], inc[0]["hora"]), ("2026-11-29", 23))
        self.assertEqual(inc[0]["texto"],
                         "Pulso · Incidencia del cierre 29/11/2026 · Hora 24 · 23:00–24:00 GT\nEtapa: observar\nsin DEM SNI")
        p = PLANES[D29]["hours"]
        fila = lambda h, f: dict(hora=h, pronostico=round(p[h]["local"] * f, 1), programa=p[h]["local"],
                                 desvio_pct=ch._pct(round(p[h]["local"] * f, 1), p[h]["local"]))
        det = ch._texto_anticipado(D29, 0, "2026-11-29T00:05:00-06:00", [fila(18, 1.08)])
        self.assertIn("\nHora 19 · 18:00–19:00 GT: Pulso ", det)
        grupo = ch._texto_anticipado(D29, 0, "2026-11-29T00:05:00-06:00", [fila(h, 1.07) for h in range(24)])
        self.assertIn("\nHoras 1–24 · 00:00–24:00 GT (24 h): Pulso vs programa ", grupo)
        alternas = ch._texto_anticipado(D29, 0, "2026-11-29T00:05:00-06:00",
                                        [fila(h, 1.07 if h % 2 else 0.93) for h in range(1, 24)])
        self.assertIn("\nHora 2 · 01:00–02:00 GT (1 h): Pulso vs programa ", alternas)
        for x in (det, grupo, alternas):
            self.assertLessEqual(len(ch.aplanado(x)), ch.MAX_PARAMETRO)

    def test_reporte_y_consulta_del_cierre(self):
        self.cierre("2026-11-29T09", t(D29, 10), ("observar", "reportar"))
        self.assertEqual(self.reporte(D29, 9)["texto"].splitlines()[1], "Jornada 29/11/2026 · Hora 10 · 09:00–10:00 GT")
        c = ch.consultar_cierre("2026-11-29T09")
        self.assertEqual((c["intervalo"], c["hora_amm"], c["etiqueta"]), ("09:00–10:00 GT", 10, "Hora 10 · 09:00–10:00 GT"))
        c = ch.consultar_cierre("2026-11-28T23")
        self.assertEqual((c["dia"], c["intervalo"], c["hora_amm"], c["etiqueta"]),
                         ("2026-11-28", "23:00–24:00 GT", 24, "Hora 24 · 23:00–24:00 GT"))

    def test_reporte_archivado_conserva_su_texto(self):
        """Los reportes anteriores al cambio de rótulo no se reescriben (tabla inmutable)."""
        viejo = "Pulso · Reporte horario del SNI\nJornada 29/11/2026 · intervalo 05:00–06:00 GT"
        with service.connect() as db:
            db.execute("INSERT INTO reporte VALUES(?,?,?,?,?,?)",
                       (str(D29), 5, viejo, json.dumps(dict(campos={}, anticipado={})), "2026-11-29T06:05:00-06:00", 0))
        self.assertEqual(self.etapa("reportar", "2026-11-29T05", t(D29, 6, 10))[1]["detalle"]["ya_existia"], True)
        self.assertEqual(ch.reportes(D29)[0]["texto"], viejo)


class Revision(Base):
    """Correcciones de la revisión de F4: incidencias por etapa, seguridad de los POST, desvío en el
    texto, longitud del parámetro, cierre tardío por run, barrido de huecos, entrega fallida,
    cierre congelado como fuente de Operación y trabajador de WhatsApp."""
    ENV_WA = {"WA_ENABLED": "true", "WA_COORDINADORES": "50211111111", "WA_GERENTES": "50222222222",
              "WA_TOKEN": "x", "WA_TEMPLATE": "x", "WA_VERSION": "v0", "WA_PHONE_ID": "0"}

    def test_incidencias_por_etapa_cada_una_avisa(self):
        for etapa in ("recuperar", "observar", "reportar"):
            ch.registrar_incidencia("2026-11-29T07", etapa, f"falló {etapa}", t(D29, 8, 35))
        ch.registrar_incidencia("2026-11-29T07", "observar", "segundo aviso de la misma etapa", t(D29, 8, 40))
        self.assertEqual(self.contar("SELECT count(*) FROM cierre_incidencia"), 4)
        msgs = self.filas("SELECT etapa,destinatario,texto FROM mensajes WHERE tipo='incidencia' ORDER BY id")
        self.assertEqual([(m["etapa"], m["destinatario"]) for m in msgs],
                         [(e, "simulado:coordinadores") for e in ("recuperar", "observar", "reportar")])
        self.assertIn("Etapa: reportar", msgs[-1]["texto"])

    def test_migracion_de_mensajes_sin_etapa(self):
        with tempfile.TemporaryDirectory() as d, patch.object(service, "DB", Path(d) / "vieja.db"):
            with service.connect() as db:
                db.executescript("""CREATE TABLE mensajes(id INTEGER PRIMARY KEY,
                    tipo TEXT CHECK(tipo IN ('reporte','alerta','anticipado','incidencia')), dia TEXT, hora INTEGER,
                    destinatario TEXT, grupo TEXT CHECK(grupo IN ('coordinadores','gerentes')), texto TEXT, estado TEXT,
                    intentos INTEGER NOT NULL DEFAULT 0, due REAL NOT NULL DEFAULT 0, wamid TEXT, evidencia TEXT,
                    creado TEXT, actualizado TEXT, UNIQUE(tipo,dia,hora,destinatario));
                    INSERT INTO mensajes(tipo,dia,hora,destinatario,grupo,texto,estado,wamid)
                    VALUES('incidencia','2026-11-29',7,'simulado:coordinadores','coordinadores','x','simulado','w1');""")
            service.setup()
            ch.registrar_incidencia("2026-11-29T07", "observar", "otra etapa", t(D29, 8, 35))
            filas = self.filas("SELECT etapa,wamid FROM mensajes ORDER BY id")
        self.assertEqual(filas, [dict(etapa="", wamid="w1"), dict(etapa="observar", wamid=None)])

    def test_post_del_cierre_protegidos(self):
        from fastapi.testclient import TestClient
        c = TestClient(service.app)
        self.enterContext(patch.object(ch, "_ahora", lambda a=None: (a or t(D29, 15)).astimezone(GT)))
        q = {"hora": "2026-11-29T14", "etapa": "observar", "mensaje": "URGENTE: desconecten la planta X"}
        ajeno = {"Origin": "https://sitio-ajeno.example"}
        self.assertEqual(c.post("/api/cierre/incidencia", params=q, headers=ajeno).status_code, 403)
        self.assertEqual(c.post("/api/cierre/observar", params={"hora": "2026-11-29T14"}, headers=ajeno).status_code, 403)
        for hora, etapa in (("2031-01-01T00", "observar"), ("1999-05-05T05", "observar"), ("2026-11-27T13", "observar"),
                            ("2026-11-29T14", "borrar")):
            self.assertEqual(c.post("/api/cierre/incidencia", params=dict(q, hora=hora, etapa=etapa)).status_code, 422, hora)
        self.assertEqual(self.contar("SELECT count(*) FROM mensajes"), 0)
        self.assertEqual(c.post("/api/cierre/incidencia", params=q, headers={"Origin": "http://testserver"}).status_code, 200)
        with patch.dict(os.environ, {"PULSO_CIERRE_TOKEN": "s3creto"}):
            self.assertEqual(c.post("/api/cierre/incidencia", params=q).status_code, 401)
            self.assertEqual(c.post("/api/cierre/observar", params={"hora": "2026-11-29T14"},
                                    headers={"X-Pulso-Token": "otro"}).status_code, 401)
            self.assertEqual(c.post("/api/cierre/incidencia", params=q, headers={"X-Pulso-Token": "s3creto"}).status_code, 200)

    def test_webhook_con_bytes_no_ascii_responde_403(self):
        from fastapi.testclient import TestClient
        c = TestClient(service.app)
        with patch.dict(os.environ, {"WA_VERIFY_TOKEN": "tok", "WA_APP_SECRET": "secreto"}):
            r = c.post("/api/whatsapp/webhook", content=b"{}", headers=[(b"X-Hub-Signature-256", b"sha256=\xe9")])
            self.assertEqual(r.status_code, 403)
            r = c.get("/api/whatsapp/webhook", params={"hub.mode": "subscribe", "hub.verify_token": "tók", "hub.challenge": "1"})
            self.assertEqual(r.status_code, 403)

    def test_desvio_en_el_texto_nunca_dice_5_00_con_alerta(self):
        self.assertEqual(ch._pct_texto(1890.4, 1800.3), "+5.005")          # 5.00472 %: alerta
        self.assertTrue(breach(1890.4, 1800.3))
        self.assertEqual(ch._pct_texto(1890.315, 1800.3), "+5.00")         # exactamente 5 %: sin alerta
        self.assertFalse(breach(1890.315, 1800.3))
        self.assertEqual(ch._pct_texto(1710.2, 1800.3), "-5.005")          # -5.0047 %: alerta
        self.assertEqual(ch._pct_texto(1800.3 * 1.04996, 1800.3), "+5.00")  # 4.996 %: dentro del margen
        prog = PLANES[D29]["hours"][10]["local"]
        self.fuente.reales[(D29, 10)] = float(Decimal(str(prog)) * Decimal("1.05004"))
        self.cierre("2026-11-29T10", t(D29, 11), ("observar", "reportar"))
        rep = self.reporte(D29, 10)
        self.assertTrue(rep["valores"]["alerta"])
        self.assertNotIn("+5.00 % · ALERTA", rep["texto"])
        self.assertIn("+5.004 % · ALERTA", rep["texto"])
        self.assertIn("Desvío +5.004 %", rep["valores"]["alerta"]["texto"])

    def test_parametros_caben_en_la_plantilla(self):
        def hora(h, f):
            p = PLANES[D29]["hours"][h]["local"]
            return dict(hora=h, pronostico=round(p * f, 1), programa=p, desvio_pct=ch._pct(round(p * f, 1), p))
        casos = {"24 h +7 %": [hora(h, 1.07) for h in range(24)],
                 "23 h alternadas": [hora(h, 1.07 if h % 2 else 0.93) for h in range(1, 24)],
                 "3 h": [hora(h, 1.08) for h in (18, 19, 20)]}
        for nombre, horas in casos.items():
            texto = ch._texto_anticipado(D29, 0, "2026-11-29T00:05:00-06:00", horas)
            self.assertLessEqual(len(ch.aplanado(texto)), ch.MAX_PARAMETRO, nombre)
            self.assertIn("Aviso anticipado", texto)
        self.assertIn("18:00–19:00 GT: Pulso", ch._texto_anticipado(D29, 0, "2026-11-29T00:05:00-06:00", casos["3 h"]))
        resumen = ch._texto_anticipado(D29, 0, "2026-11-29T00:05:00-06:00", casos["24 h +7 %"])
        self.assertIn("00:00–24:00 GT (24 h)", resumen)
        self.assertIn("horas más (ver tablero)", ch._texto_anticipado(D29, 0, "2026-11-29T00:05:00-06:00", casos["23 h alternadas"]))
        self.cierre("2026-11-29T14", t(D29, 15), ("observar", "reportar"))
        self.assertLessEqual(len(ch.aplanado(self.reporte(D29, 14)["texto"])), ch.MAX_PARAMETRO)

    def test_tardio_se_decide_por_el_run(self):
        # Reporte de las 07 generado a las 09:00 (observar tardó y pronosticar agotó su plazo): vigente.
        self.cierre("2026-11-29T07", t(D29, 9, 0), ("observar", "reportar", "entregar"))
        self.assertFalse(self.reporte(D29, 7)["tardio"])
        self.assertEqual({m["estado"] for m in self.filas("SELECT estado FROM mensajes WHERE hora=7")}, {"simulado"})
        # Ya empezó el run de la hora siguiente (HH+2:05): tardío.
        self.cierre("2026-11-29T05", t(D29, 7, 5), ("observar", "reportar"))
        self.assertTrue(self.reporte(D29, 5)["tardio"])

    def test_barrido_reprocesa_horas_sin_reporte(self):
        self.cierre("2026-11-29T04", t(D29, 5))                            # Pulso operando
        self.fuente.ocultas.add((D29, 7))                                   # DEM SNI de las 07 tarda
        # 05 no tuvo intento (servicio caído de 06:00 a 07:00) pero es posterior al primer reporte.
        res = self.cierre("2026-11-29T06", t(D29, 7))
        self.assertEqual([(x["hora"], x.get("entregar")) for x in res["recuperar"][1]["detalle"]["huecos"]],
                         [("2026-11-29T05", "ok")])
        self.assertEqual(self.etapa("observar", "2026-11-29T07", t(D29, 8, 35))[0], 409)
        self.fuente.ocultas.clear()                                         # aparece a las 08:40
        res = self.cierre("2026-11-29T08", t(D29, 9))
        self.assertEqual([(x["hora"], x.get("entregar")) for x in res["recuperar"][1]["detalle"]["huecos"]],
                         [("2026-11-29T07", "ok")])
        for h in (5, 7):
            self.assertTrue(self.reporte(D29, h)["tardio"], h)
            self.assertEqual({m["estado"] for m in self.filas("SELECT estado FROM mensajes WHERE hora=? AND tipo!='incidencia'", (h,))},
                             {"omitido_tardio"})
        self.assertFalse(self.reporte(D29, 8)["tardio"])
        self.assertEqual(ch.huecos(ch.leer_hora("2026-11-29T09")), [])
        # Si la fuente sigue sin el dato, la hora sigue pendiente y se vuelve a intentar.
        self.fuente.ocultas.add((D29, 9))
        self.assertEqual(self.etapa("observar", "2026-11-29T09", t(D29, 10, 35))[0], 409)
        res = self.cierre("2026-11-29T10", t(D29, 11), ("recuperar",))
        self.assertEqual(res["recuperar"][1]["detalle"]["huecos"][0]["observar"], "pendiente")
        self.assertEqual(ch.huecos(ch.leer_hora("2026-11-29T11")), ["2026-11-29T10", "2026-11-29T09"])

    def test_entrega_rechazada_registra_incidencia(self):
        def rechazar(to, text, tipo=None):
            raise error.HTTPError("https://graph.facebook.com", 401, "Unauthorized", {}, io.BytesIO(b'{"error":{"code":190}}'))
        with patch.dict(os.environ, self.ENV_WA), patch.object(service, "send_whatsapp", rechazar):
            res = self.cierre("2026-11-29T14", t(D29, 15), ("observar", "reportar", "entregar"))
            codigo, cuerpo = res["entregar"]
            self.assertEqual((codigo, cuerpo["estado"], cuerpo["detalle"]["entrega"]), (200, "ok", "fallida"))
            self.assertEqual(self.etapa("entregar", "2026-11-29T14", t(D29, 15, 10))[1]["estado"], "ya_hecho")
        inc = self.filas("SELECT etapa,mensaje FROM cierre_incidencia")
        self.assertEqual([i["etapa"] for i in inc], ["entregar"])
        self.assertIn("reporte→50211111111: fallido", inc[0]["mensaje"])
        self.assertEqual({m["estado"] for m in self.filas("SELECT estado FROM mensajes WHERE tipo='reporte'")}, {"fallido"})

    def test_cierre_congelado_alimenta_operacion_y_vivo(self):
        self.cierre("2026-11-29T14", t(D29, 15), ("observar", "reportar"))
        congelado = self.reporte(D29, 14)["valores"]["campos"]
        self.fuente.reales[(D29, 14)] = congelado["demanda_local_observada"] + 37   # el AMM revisa la hora
        self.fuente.ahora = t(D29, 15, 20)
        op = operacion_api.operation_data(D29, force=True)
        self.assertEqual(op["scada"][14]["real"], congelado["demanda_local_observada"])
        self.assertEqual(op["scada"][14]["inter"], congelado["interconexion_observada"])
        self.assertIn("14", op["congeladas"])
        self.assertEqual(op["scada"][13]["real"], float(HIST[("2026-11-29", 13)]["actual"]))   # sin congelar: fuente
        with service.connect() as db:   # la caché conserva la lectura cruda de la fuente
            self.assertEqual(operacion_api.cached(db, D29)["scada"][14]["real"], congelado["demanda_local_observada"] + 37)
        with pv.lock:
            vivo = pv.make_live(D29, t(D29, 15, 20))
        self.assertEqual(vivo["readings"][14]["actual"], congelado["demanda_local_observada"])

    def test_trabajador_sobrevive_a_excepciones(self):
        import asyncio
        dormir, llamadas = asyncio.sleep, []

        def despachar():
            llamadas.append(1)
            if len(llamadas) == 1:
                raise sqlite3.OperationalError("database is locked")
            return False

        async def correr():
            tarea = asyncio.create_task(service.worker())
            await dormir(0.3)
            vivo = not tarea.done()
            tarea.cancel()
            return vivo
        with patch.object(service, "dispatch_one", lambda: False), patch.object(ch, "despachar_uno", despachar), \
                patch.object(service.asyncio, "sleep", lambda s: dormir(0)), patch.object(logging.getLogger("pulso.whatsapp"), "disabled", True):
            self.assertTrue(asyncio.run(correr()))
        self.assertGreater(len(llamadas), 1)

    def test_configuracion_whatsapp_por_grupo_y_plantilla_por_tipo(self):
        base = {k: v for k, v in self.ENV_WA.items() if k not in ("WA_COORDINADORES", "WA_GERENTES")}
        with patch.dict(os.environ, dict(base, WA_COORDINADORES="50211111111", WA_GERENTES="", WA_RECIPIENTS="")):
            self.assertEqual(service.whatsapp_incompleto(), ["WA_GERENTES"])
        with patch.dict(os.environ, dict(base, WA_COORDINADORES="50211111111", WA_GERENTES="", WA_RECIPIENTS="50233333333")):
            self.assertEqual(service.whatsapp_incompleto(), [])
        with patch.dict(os.environ, {"WA_TEMPLATE": "pulso_general", "WA_TEMPLATE_REPORTE": "pulso_reporte"}):
            self.assertEqual(service.plantilla_wa("reporte"), "pulso_reporte")
            self.assertEqual(service.plantilla_wa("alerta"), "pulso_general")
            self.assertEqual(service.plantilla_wa(), "pulso_general")


if __name__ == "__main__":
    unittest.main()
