"""Pruebas sin red de la consulta de solo lectura (consulta_api, F5) y del servidor MCP (pulso_mcp).

El estado se arma con las piezas de test_cierre_horario: la fuente simulada de Operación (gráfica
del AMM con DEM SNI de historico.csv y programas WEB28112026V1/WEB29112026V1 de datos/ejemplos_AMM),
clima del historico.csv, ciclo de recuperación sustituido y base SQLite temporal (service.DB). El
reloj del servicio es cierre_horario._ahora, parcheado al reloj simulado.

Las herramientas MCP se llaman en memoria (mcp.shared.memory.create_connected_server_and_client_session)
y hablan HTTP con el servicio mediante httpx.ASGITransport: pulso_mcp.cliente() se sustituye por un
cliente con ese transporte (o por uno espía que registra cada método HTTP)."""
import asyncio
import json
import logging
import re
import unittest
from datetime import date
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

import httpx
from fastapi.testclient import TestClient
from mcp.shared.memory import create_connected_server_and_client_session

import cierre_horario as ch
import consulta_api
import pulso_mcp
import service
from horizon import GT
from test_cierre_horario import Base, HIST, PLANES, D29, t

ROOT = Path(__file__).resolve().parent
HERRAMIENTAS = {"fecha_hora_actual", "demanda", "proyeccion", "desvio", "ultima_maquina_despachada",
                "costo_y_poe", "resumen_jornada", "reporte_hora"}
logging.getLogger("mcp").setLevel(logging.WARNING)      # «Processing request of type …»
logging.getLogger("httpx").setLevel(logging.WARNING)
CLIENTE_REAL = pulso_mcp.cliente   # antes de que las pruebas lo sustituyan
TECNOLOGIAS = ("vapor", "geo", "viento", "solar", "hidro", "gas", "motores")


class Espia(httpx.AsyncBaseTransport):
    """Transporte que registra cada solicitud del MCP y la pasa al servicio en memoria."""
    def __init__(self, metodos, base=None):
        self.metodos, self.base = metodos, base or httpx.ASGITransport(app=service.app)

    async def handle_async_request(self, request):
        self.metodos.append((request.method, request.url.path))
        return await self.base.handle_async_request(request)


class Consulta(Base):
    def setUp(self):
        super().setUp()
        self.reloj = t(D29, 15, 20)
        self.enterContext(patch.object(ch, "_ahora", lambda a=None: (a or self.reloj).astimezone(GT)))
        self.api = TestClient(service.app)
        self.metodos = []
        self.enterContext(patch.object(pulso_mcp, "cliente", lambda: httpx.AsyncClient(
            transport=Espia(self.metodos), base_url="http://pulso", timeout=15)))

    def en(self, ahora):
        self.reloj = self.fuente.ahora = ahora

    def hora(self, clave=None):
        r = self.api.get("/api/consulta/hora", params={"hora": clave} if clave else None)
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()

    def herramienta(self, nombre, **args):
        return asyncio.run(self.mcp(lambda s: s.call_tool(nombre, args)))

    async def mcp(self, accion):
        async with create_connected_server_and_client_session(pulso_mcp.mcp) as sesion:
            res = await accion(sesion)
        if hasattr(res, "structuredContent"):
            self.assertFalse(res.isError, res.content)
            return res.structuredContent if res.structuredContent is not None else json.loads(res.content[0].text)
        return res

    def operacion(self, d):
        r = self.api.get(f"/api/operacion/{d}")
        self.assertEqual(r.status_code, 200)
        return r.json()


class A_CongeladaIgualAlReporte(Consulta):
    def test_cifras_identicas_a_reporte_cierre_y_operacion(self):
        self.en(t(D29, 15))
        res = self.cierre("2026-11-29T14", t(D29, 15))
        self.assertEqual({e: b["estado"] for e, (c, b) in res.items()}, {e: "ok" for e in ch.ETAPAS})
        rep = self.reporte(D29, 14)
        campos = rep["valores"]["campos"]
        cierre = self.filas("SELECT * FROM cierre WHERE dia=? AND hora=14", (str(D29),))[0]
        congelado = json.loads(cierre["valores"])
        # El AMM revisa la gráfica después del cierre: todas las vistas siguen el valor congelado.
        self.fuente.reales[(D29, 14)] = float(HIST[("2026-11-29", 14)]["actual"]) + 41.0
        self.en(t(D29, 15, 20))
        x = self.hora("2026-11-29T14")
        c = x["cuadros"]
        self.assertEqual((x["estado"], x["supuesta"], x["intervalo"], x["dia"]),
                         ("congelada", False, "14:00–15:00 GT", "2026-11-29"))
        # El AMM numera la hora por su final: 14:00–15:00 es su hora 15 («intervalo» no cambia).
        self.assertEqual((x["hora_amm"], x["etiqueta"]), (15, "Hora 15 · 14:00–15:00 GT"))
        op = self.operacion(D29)
        sc, pl = op["scada"][14], op["plan"]["hours"][14]
        total = 0
        for k in TECNOLOGIAS:
            total += sc[k]
        pares = [("demanda_local_observada", sc["real"]), ("demanda_programada", pl["local"]),
                 ("generacion_nacional", total), ("interconexion_observada", sc["inter"]),
                 ("ser_i_programado", pl["ser"]), ("mex_i_programado", pl["mex"]), ("poe_programado", pl["poe"])]
        for k, tablero in pares:
            self.assertEqual(c[k]["valor"], campos[k], k)
            self.assertEqual(c[k]["valor"], congelado[k], k)
            self.assertEqual(c[k]["valor"], tablero, k)
        self.assertEqual(c["demanda_local_observada"]["valor"], float(HIST[("2026-11-29", 14)]["actual"]))
        self.assertEqual(c["poe_programado"]["central"], campos["poe_central"])
        self.assertEqual(c["demanda_programada"]["fuente"], "PROGRAMA DEM/Local · WEB29112026V1.xlsx")
        self.assertEqual(c["demanda_local_observada"]["fuente"], "DEM SNI · AMM")
        # Desvío y alerta: los del reporte (mismas funciones), con el texto exacto del reporte.
        d = x["desvio"]
        self.assertEqual(d["pct"], rep["valores"]["desvio_pct"])
        self.assertIn(f"Desvío real vs programa: {d['pct_texto']} %", rep["texto"])
        self.assertEqual(d["alerta"], bool(rep["valores"]["alerta"]))
        self.assertEqual(d["referencia"]["archivo"], "WEB29112026V1.xlsx")
        self.assertEqual(d["umbral_pct"], 5)
        # El «texto» de cada cuadro es el del reporte horario, línea por línea.
        for i, k in enumerate(("demanda_local_observada", "demanda_programada", "generacion_nacional",
                               "interconexion_observada", "ser_i_programado", "mex_i_programado",
                               "ultima_maquina_despachada", "poe_programado"), 1):
            linea = next(x for x in rep["texto"].splitlines() if x.startswith(f"{i}) "))
            self.assertIn(c[k]["texto"], linea, k)
        p = x["procedencia"]
        self.assertEqual((p["congelado"], p["reporte"], p["modo"]), (cierre["congelado"], True, "congelado"))
        self.assertEqual(p["programa"]["archivo"], "WEB29112026V1.xlsx")
        self.assertEqual(p["dem_sni"]["consultado"], rep["valores"]["fuentes"]["demanda_local_observada"]["consultado"])
        # Jornada: la misma cifra y el mismo estado.
        j = self.api.get(f"/api/consulta/jornada/{D29}").json()
        h14 = j["horas"][14]
        self.assertEqual((h14["real"], h14["programa"], h14["desvio_pct"], h14["estado"]),
                         (campos["demanda_local_observada"], campos["demanda_programada"], d["pct"], "congelada"))
        self.assertEqual(len(j["horas"]), 24)
        # Cada fila con su número de hora del AMM y su etiqueta; la jornada completa no lleva etiqueta.
        self.assertEqual([(x["hora"], x["intervalo"], x["hora_amm"], x["etiqueta"]) for x in (j["horas"][0], h14, j["horas"][23])],
                         [(0, "00:00–01:00 GT", 1, "Hora 1 · 00:00–01:00 GT"), (14, "14:00–15:00 GT", 15, "Hora 15 · 14:00–15:00 GT"),
                          (23, "23:00–24:00 GT", 24, "Hora 24 · 23:00–24:00 GT")])
        self.assertEqual((j["intervalo"], "etiqueta" in j, "hora_amm" in j), ("00:00–24:00 GT", False, False))
        mx = j["resumen"]["max_desvio"]
        self.assertEqual((mx["hora_amm"], mx["etiqueta"]), (mx["hora"] + 1, f"Hora {mx['hora'] + 1} · {mx['intervalo']}"))
        self.assertIn(14, j["procedencia"]["congeladas"])
        self.assertEqual(j["procedencia"]["modo"], "mixto")

    def test_rutas_de_solo_lectura(self):
        rutas = [r for r in service.app.routes if getattr(r, "path", "").startswith("/api/consulta")]
        self.assertEqual({r.path for r in rutas}, {"/api/consulta/ahora", "/api/consulta/hora", "/api/consulta/jornada/{dia}"})
        self.assertTrue(all(r.methods == {"GET"} for r in rutas))
        self.assertEqual(self.api.get("/api/consulta/hora", params={"hora": "ayer"}).status_code, 422)
        self.assertEqual(self.api.get("/api/consulta/hora", params={"hora": "2026-11-29T24"}).status_code, 422)
        self.assertEqual(self.api.get("/api/consulta/hora", params={"hora": "2026-02-30T10"}).status_code, 422)
        self.assertEqual(self.api.get("/api/consulta/jornada/29-11-2026").status_code, 422)
        self.assertEqual(self.api.post("/api/consulta/hora").status_code, 405)


class B_UltimaCerrada(Consulta):
    def test_sin_hora_usa_la_ultima_cerrada(self):
        self.en(t(D29, 15, 20))
        a = self.api.get("/api/consulta/ahora").json()
        self.assertEqual((a["dia"], a["ultima_cerrada"], a["hora"], a["intervalo"], a["estado"]),
                         ("2026-11-29", "2026-11-29T14", 14, "14:00–15:00 GT", "pendiente"))
        self.assertEqual((a["hora_amm"], a["etiqueta"]), (15, "Hora 15 · 14:00–15:00 GT"))
        self.assertTrue(a["ahora"].startswith("2026-11-29T15:20:00") and a["ahora"].endswith("-06:00"))
        x = self.hora()
        self.assertEqual((x["hora"], x["supuesta"], x["estado"]), ("2026-11-29T14", True, "observada"))
        self.assertTrue(x["nota"].startswith("Se usó la última hora cerrada: 2026-11-29 Hora 15 · 14:00–15:00 GT."),
                        x["nota"])
        self.assertEqual((x["intervalo"], x["hora_amm"], x["etiqueta"]), ("14:00–15:00 GT", 15, "Hora 15 · 14:00–15:00 GT"))
        self.assertEqual(x["cuadros"]["demanda_local_observada"]["valor"], float(HIST[("2026-11-29", 14)]["actual"]))
        self.assertEqual(x["procedencia"]["modo"], "en vivo")
        self.cierre("2026-11-29T14", t(D29, 15), ("observar", "reportar"))
        self.assertEqual(self.api.get("/api/consulta/ahora").json()["estado"], "reportada")
        self.assertEqual(self.hora()["estado"], "congelada")
        # A las 10:20 la última cerrada es la 09 (09:00–10:00); a las 00:20 la 23 del día anterior.
        self.en(t(D29, 10, 20))
        self.assertEqual(self.hora()["hora"], "2026-11-29T09")
        self.en(t(date(2026, 11, 30), 0, 20))
        a = self.api.get("/api/consulta/ahora").json()
        self.assertEqual((a["dia"], a["ultima_cerrada"], a["dia_cerrada"], a["intervalo"]),
                         ("2026-11-30", "2026-11-29T23", "2026-11-29", "23:00–24:00 GT"))
        # Medianoche: la 23 del día anterior es la hora 24 del AMM de ese mismo día.
        self.assertEqual((a["hora_amm"], a["etiqueta"]), (24, "Hora 24 · 23:00–24:00 GT"))
        self.assertEqual(self.hora()["intervalo"], "23:00–24:00 GT")
        self.assertEqual(self.hora()["etiqueta"], "Hora 24 · 23:00–24:00 GT")


class C_Umd(Consulta):
    def unidad(self, h):
        grupo = next(g for g in PLANES[D29]["groups"] if g["start"] <= h <= g["end"])
        pos = next(i for i, u in enumerate(grupo["units"], 1) if u[3] > 0)
        return pos, grupo["units"][pos - 1]

    def test_pendiente_y_luego_marcada(self):
        self.en(t(D29, 14, 40))
        u = self.hora("2026-11-29T13")["cuadros"]["ultima_maquina_despachada"]
        self.assertEqual((u["estado"], u["nemo"], u["costo"], u["unidad"]), ("pendiente de selección", None, None, "US$/MWh"))
        pos, (nemo, planta, potencia, costo) = self.unidad(13)
        r = self.api.put(f"/api/operacion/{D29}/umd/13", json=dict(file="WEB29112026V1.xlsx", position=pos, nemo=nemo))
        self.assertEqual(r.status_code, 200, r.text)
        u = self.hora("2026-11-29T13")["cuadros"]["ultima_maquina_despachada"]
        self.assertEqual((u["estado"], u["nemo"], u["planta"], u["costo"], u["archivo"], u["marcada"]),
                         ("marcada", nemo, planta, costo, "WEB29112026V1.xlsx", r.json()["marked"]))
        self.assertIn(f"{costo:.2f} US$/MWh", u["texto"])
        # Al congelar la hora, el reporte imprime la UMD con el mismo texto.
        self.en(t(D29, 14, 45))
        self.assertEqual(self.etapa("reportar", "2026-11-29T13", t(D29, 14, 45))[0], 200)
        self.assertIn(f"7) Última máquina despachada: {u['texto']}", self.reporte(D29, 13)["texto"])
        self.assertEqual(self.hora("2026-11-29T13")["cuadros"]["ultima_maquina_despachada"], u)
        # Herramienta MCP: lo mismo, con la regla de que solo el operador marca.
        m = self.herramienta("ultima_maquina_despachada", fecha="2026-11-29", hora=13)
        self.assertEqual(m["ultima_maquina_despachada"], u)
        self.assertIn("operador", m["regla"])

    def test_marcada_despues_del_cierre(self):
        self.en(t(D29, 15))
        self.cierre("2026-11-29T14", t(D29, 15), ("observar", "reportar"))
        self.en(t(D29, 15, 20))
        self.assertEqual(self.hora("2026-11-29T14")["cuadros"]["ultima_maquina_despachada"]["estado"], "pendiente de selección")
        pos, (nemo, _, _, costo) = self.unidad(14)
        self.assertEqual(self.api.put(f"/api/operacion/{D29}/umd/14",
                                      json=dict(file="WEB29112026V1.xlsx", position=pos, nemo=nemo)).status_code, 200)
        x = self.hora("2026-11-29T14")
        u = x["cuadros"]["ultima_maquina_despachada"]
        self.assertEqual((u["estado"], u["nemo"], u["costo"]), ("marcada", nemo, costo))   # igual que el tablero
        self.assertIn("después del cierre", x["nota"])
        self.assertIn("Última máquina despachada: pendiente de selección", self.reporte(D29, 14)["texto"])
        marca = next(m for m in self.operacion(D29)["marks"] if m["hour"] == 14)
        self.assertEqual(marca["nemo"], u["nemo"])


class D_SpotYPoe(Consulta):
    def test_spot_no_disponible_y_poe_programado(self):
        self.en(t(D29, 15, 20))
        for clave in ("2026-11-29T14", "2026-11-29T20", "2026-11-28T10"):
            x = self.hora(clave)
            self.assertEqual(x["spot"], {"estado": "no disponible",
                                         "motivo": "sin fuente observada verificable del precio spot realizado"})
            poe = x["cuadros"]["poe_programado"]
            d = date.fromisoformat(clave[:10])
            ph = PLANES[d]["hours"][int(clave[11:])]
            self.assertEqual((poe["tipo"], poe["valor"], poe["central"], poe["unidad"]),
                             ("programado", ph["poe"], ph["poe_plant"], "US$/MWh"))
        c = self.herramienta("costo_y_poe", fecha="2026-11-29", hora=14)
        self.assertEqual(c["spot"]["estado"], "no disponible")
        self.assertEqual(c["poe_programado"]["tipo"], "programado")
        self.assertEqual(c["costo_merito_umd"]["estado"], "pendiente de selección")
        for palabra in ("Costo de mérito", "POE programado", "spot", "no disponible", "programado"):
            self.assertIn(palabra, c["explicacion"])


class E_Futura(Consulta):
    def test_hora_futura_con_proyeccion_y_sin_real(self):
        self.en(t(D29, 15))
        self.assertEqual(self.cierre("2026-11-29T14", t(D29, 15))["pronosticar"][1]["estado"], "ok")
        emision = self.filas("SELECT issued,forecast,event FROM live_issue WHERE day=? AND cut=15", (str(D29),))[0]
        curva = json.loads(emision["forecast"])
        self.en(t(D29, 15, 20))
        x = self.hora("2026-11-29T20")
        self.assertEqual(x["estado"], "futura")
        self.assertIsNone(x["cuadros"]["demanda_local_observada"]["valor"])
        self.assertEqual(x["cuadros"]["demanda_local_observada"]["estado"], "pendiente")
        self.assertIsNone(x["desvio"])
        prog = PLANES[D29]["hours"][20]["local"]
        self.assertEqual(x["cuadros"]["demanda_programada"]["valor"], prog)
        p = x["proyeccion"]
        self.assertEqual((p["valor"], p["modelo"], p["emision"], p["corte"], p["dia_corte"], p["unidad"]),
                         (curva[20 - 15], "Ridge", emision["issued"], 15, "2026-11-29", "MW"))
        self.assertEqual(p["diferencia_pct"], ch._pct(curva[5], prog))
        self.assertIn("Hora futura", x["nota"])
        # El intervalo en curso (15:00–16:00) también es «futura».
        self.assertEqual(self.hora("2026-11-29T15")["estado"], "futura")
        # Mañana sin programa: la preliminar de la emisión más reciente de hoy (regla de dist/next.js).
        y = self.hora("2026-11-30T10")
        self.assertEqual(y["estado"], "futura")
        self.assertIsNone(y["cuadros"]["demanda_programada"]["valor"])
        ev = json.loads(emision["event"])
        sarimax = (ev.get("models") or {}).get("SARIMAX") or []
        self.assertIsNotNone(sarimax[24 - 15 + 10])
        self.assertEqual((y["proyeccion"]["dia_corte"], y["proyeccion"]["corte"], y["proyeccion"]["modelo"]),
                         ("2026-11-29", 15, "SARIMAX"))
        self.assertEqual(y["proyeccion"]["valor"], sarimax[24 - 15 + 10])
        self.assertIn("preliminar", y["proyeccion"]["tipo"])
        # Herramienta MCP de proyección: la misma emisión frente al programa.
        m = self.herramienta("proyeccion", fecha="2026-11-29", hora=20)
        self.assertEqual(m["proyeccion"], p)
        self.assertEqual(m["demanda_programada"]["valor"], prog)


class F_Pendiente(Consulta):
    def test_dem_sni_pendiente_sin_500(self):
        self.fuente.ocultas.add((D29, 14))
        self.en(t(D29, 15, 10))
        x = self.hora("2026-11-29T14")
        self.assertEqual(x["estado"], "pendiente")
        self.assertEqual(x["cuadros"]["demanda_local_observada"], dict(valor=None, unidad="MW", texto="pendiente",
                                                                       fuente="DEM SNI · AMM", estado="pendiente"))
        self.assertIsNone(x["desvio"])
        self.assertIn("DEM SNI pendiente", x["nota"])
        self.assertEqual(x["cuadros"]["demanda_programada"]["estado"], "ok")
        self.assertIn(14, self.api.get(f"/api/consulta/jornada/{D29}").json()["resumen"]["pendientes"])
        d = self.herramienta("desvio", fecha="2026-11-29", hora=14)
        self.assertIsNone(d["desvio"])
        self.assertIn("Desvío pendiente", d["nota"])

    def test_fuente_caida_y_dia_sin_programa(self):
        self.en(t(D29, 15, 10))
        with patch.object(consulta_api.operacion_api, "operation_data", side_effect=RuntimeError("AMM caído")),                 self.assertLogs("pulso.consulta", "ERROR"):
            x = self.hora("2026-11-29T13")
        self.assertEqual(x["estado"], "pendiente")
        self.assertIn("no disponible", x["nota"])
        self.assertEqual(x["cuadros"]["ultima_maquina_despachada"]["estado"], "pendiente de selección")
        # Jornada sin programa publicado (01/12): todo pendiente, sin 500.
        self.en(t(date(2026, 12, 1), 15, 10))
        j = self.api.get("/api/consulta/jornada/2026-12-01")
        self.assertEqual(j.status_code, 200)
        self.assertEqual(j.json()["resumen"]["max_desvio"], None)


class G_Umbral(Consulta):
    CASOS = {9: ("1.050047", "+5.005", True), 10: ("1.05", "+5.00", False), 11: ("0.95", "-5.00", False),
             12: ("1.0501", "+5.01", True), 13: ("0.9499", "-5.01", True)}

    def setUp(self):
        super().setUp()
        for h, (factor, _, _) in self.CASOS.items():
            prog = PLANES[D29]["hours"][h]["local"]
            self.fuente.reales[(D29, h)] = float(Decimal(str(prog)) * Decimal(factor))

    def test_bordes_en_vivo_y_congelados(self):
        self.en(t(D29, 14, 10))
        vivos = {h: self.hora(f"2026-11-29T{h:02d}")["desvio"] for h in self.CASOS}
        for h, (_, texto, alerta) in self.CASOS.items():
            self.assertEqual((vivos[h]["pct_texto"], vivos[h]["alerta"]), (texto, alerta), h)
            self.assertFalse(vivos[h]["alerta"] and vivos[h]["pct_texto"] in ("+5.00", "-5.00"))
        self.assertEqual([vivos[h]["pct"] for h in (10, 11, 12, 13)], [5.0, -5.0, 5.01, -5.01])
        self.assertIn("ALERTA", vivos[12]["resumen"])
        self.assertIn("dentro del margen", vivos[10]["resumen"])
        for h in self.CASOS:
            self.assertEqual(self.etapa("reportar", f"2026-11-29T{h:02d}", t(D29, h + 1))[0], 200)
        self.en(t(D29, 14, 20))
        for h, (_, texto, alerta) in self.CASOS.items():
            x = self.hora(f"2026-11-29T{h:02d}")
            rep = self.reporte(D29, h)
            self.assertEqual(x["estado"], "congelada")
            self.assertEqual(x["desvio"], dict(vivos[h], referencia=dict(vivos[h]["referencia"],
                                                                         descripcion="programa del AMM vigente al cierre")))
            self.assertIn(f"Desvío real vs programa: {texto} %", rep["texto"])
            self.assertEqual(bool(rep["valores"]["alerta"]), alerta)
        j = self.api.get(f"/api/consulta/jornada/{D29}").json()
        alertas = j["resumen"]["horas_con_alerta"]
        self.assertTrue({9, 12, 13} <= set(alertas) and not {10, 11} & set(alertas), alertas)
        self.assertEqual(alertas, [h for h in range(24) if j["horas"][h]["alerta"]])


class H_Mcp(Consulta):
    def test_herramientas_iguales_a_la_api_y_solo_lectura(self):
        self.en(t(D29, 15))
        self.cierre("2026-11-29T14", t(D29, 15))
        self.en(t(D29, 15, 20))
        herramientas = asyncio.run(self.mcp(lambda s: s.list_tools())).tools
        self.assertEqual({x.name for x in herramientas}, HERRAMIENTAS)
        for x in herramientas:
            self.assertTrue(x.annotations and x.annotations.readOnlyHint, x.name)
            self.assertFalse(x.annotations.destructiveHint, x.name)
        api = self.hora("2026-11-29T14")
        dem = self.herramienta("demanda", fecha="2026-11-29", hora=14)
        for k in ("demanda_local_observada", "demanda_programada", "generacion_nacional", "interconexion_observada"):
            self.assertEqual(dem[k], api["cuadros"][k])
        for k in ("hora", "dia", "intervalo", "hora_amm", "etiqueta", "estado", "procedencia"):
            self.assertEqual(dem[k], api[k])
        self.assertEqual((dem["hora_amm"], dem["etiqueta"]), (15, "Hora 15 · 14:00–15:00 GT"))
        self.assertNotIn("nota", dem)
        des = self.herramienta("desvio", fecha="2026-11-29", hora=14)
        self.assertEqual(des["desvio"], api["desvio"])
        cyp = self.herramienta("costo_y_poe", fecha="2026-11-29", hora=14)
        self.assertEqual((cyp["poe_programado"], cyp["spot"]), (api["cuadros"]["poe_programado"], api["spot"]))
        # Sin fecha ni hora: la última hora cerrada, con supuesta y nota.
        sup = self.herramienta("demanda")
        self.assertEqual((sup["hora"], sup["supuesta"]), ("2026-11-29T14", True))
        self.assertTrue(sup["nota"].startswith("Se usó la última hora cerrada"))
        # Solo hora: la fecha es hoy en Guatemala según el reloj del servicio.
        solo = self.herramienta("demanda", hora=9)
        self.assertEqual((solo["hora"], solo["dia"]), ("2026-11-29T09", "2026-11-29"))
        self.assertIn("se usó hoy", solo["nota"])
        # Solo fecha pasada: el último intervalo de esa jornada.
        ultimo = self.herramienta("demanda", fecha="2026-11-28")
        self.assertEqual((ultimo["intervalo"], ultimo["etiqueta"]), ("23:00–24:00 GT", "Hora 24 · 23:00–24:00 GT"))
        self.assertIn("(Hora 24 · 23:00–24:00 GT)", ultimo["nota"])
        ahora = self.herramienta("fecha_hora_actual")
        self.assertEqual(ahora, self.api.get("/api/consulta/ahora").json())
        jor = self.herramienta("resumen_jornada", fecha="2026-11-29")
        self.assertEqual(jor, self.api.get(f"/api/consulta/jornada/{D29}").json())
        self.assertEqual(self.herramienta("resumen_jornada")["dia"], "2026-11-29")
        rep = self.herramienta("reporte_hora", fecha="2026-11-29", hora=14)
        self.assertEqual(rep["texto"], self.reporte(D29, 14)["texto"])
        self.assertEqual(rep["procedencia"]["programa"]["archivo"], "WEB29112026V1.xlsx")
        self.assertEqual((rep["intervalo"], rep["hora_amm"], rep["etiqueta"]), ("14:00–15:00 GT", 15, "Hora 15 · 14:00–15:00 GT"))
        sin = self.herramienta("reporte_hora")
        self.assertEqual((sin["hora"], sin["etiqueta"]), ("2026-11-29T14", "Hora 15 · 14:00–15:00 GT"))
        self.assertEqual(sin["nota"], "Se usó la última hora cerrada: 2026-11-29 Hora 15 · 14:00–15:00 GT.")
        nada = self.herramienta("reporte_hora", fecha="2026-11-29", hora=3)
        self.assertIsNone(nada["texto"])
        self.assertIn("No hay reporte", nada["nota"])
        self.assertEqual((nada["intervalo"], nada["hora_amm"], nada["etiqueta"]), ("03:00–04:00 GT", 4, "Hora 4 · 03:00–04:00 GT"))
        for r in (dem, des, cyp, sup, solo, ahora, jor, rep, nada):
            self.assertTrue({"intervalo", "dia", "procedencia"} <= set(r), r)
        for r in (dem, des, cyp, sup, solo, ahora, rep, nada):
            self.assertTrue({"hora_amm", "etiqueta"} <= set(r), r)
            self.assertTrue(r["etiqueta"].endswith(" · " + r["intervalo"]), r)


class I_SoloGet(Consulta):
    def test_el_mcp_solo_emite_get(self):
        self.en(t(D29, 15))
        self.cierre("2026-11-29T14", t(D29, 15), ("observar", "reportar"))
        self.en(t(D29, 15, 20))
        llamadas = [("fecha_hora_actual", {}), ("demanda", {}), ("proyeccion", dict(hora=14)),
                    ("desvio", dict(fecha="2026-11-29", hora=14)), ("ultima_maquina_despachada", {}),
                    ("costo_y_poe", {}), ("resumen_jornada", {}), ("reporte_hora", {}),
                    ("demanda", dict(fecha="2026-11-28"))]
        for nombre, args in llamadas:
            self.herramienta(nombre, **args)
        self.assertGreaterEqual(len(self.metodos), len(llamadas))
        self.assertEqual({m for m, _ in self.metodos}, {"GET"})
        self.assertTrue(all(ruta.startswith(("/api/consulta/", "/api/reportes/")) for _, ruta in self.metodos))
        fuente = (ROOT / "pulso_mcp.py").read_text(encoding="utf-8")
        self.assertIsNone(re.search(r"\.(post|put|patch|delete|request|stream)\(|method\s*=", fuente))


class J_Errores(Consulta):
    def test_validacion_y_servicio_caido(self):
        self.en(t(D29, 15, 20))
        for args in (dict(fecha="29/11/2026", hora=14), dict(fecha="2026-02-30", hora=1), dict(fecha="2026-11-29", hora=24),
                     dict(fecha="2026-11-29", hora=-1), dict(fecha="2026-12-25")):
            r = self.herramienta("demanda", **args)
            self.assertEqual(set(r), {"error"}, args)
            self.assertIsInstance(r["error"], str)
        self.assertIn("AAAA-MM-DD", self.herramienta("resumen_jornada", fecha="ayer")["error"])
        self.assertEqual(self.metodos[-1:], [("GET", "/api/consulta/ahora")])   # solo para resolver «hoy»

        def caido(request):
            raise httpx.ConnectError("conexión rechazada", request=request)
        with patch.object(pulso_mcp, "cliente", lambda: httpx.AsyncClient(transport=httpx.MockTransport(caido),
                                                                          base_url="http://pulso")):
            for nombre in sorted(HERRAMIENTAS):
                r = self.herramienta(nombre)
                self.assertEqual(set(r), {"error"}, nombre)
                self.assertIn("Servicio de datos no disponible", r["error"])

        def lento(request):
            raise httpx.ReadTimeout("sin respuesta", request=request)
        with patch.object(pulso_mcp, "cliente", lambda: httpx.AsyncClient(transport=httpx.MockTransport(lento),
                                                                          base_url="http://pulso")):
            self.assertIn("tiempo de espera agotado", self.herramienta("demanda")["error"])
        with patch.object(pulso_mcp, "cliente", lambda: httpx.AsyncClient(
                transport=httpx.MockTransport(lambda req: httpx.Response(500, json={"detail": "fallo interno"})),
                base_url="http://pulso")):
            self.assertEqual(self.herramienta("desvio", fecha="2026-11-29", hora=14),
                             {"error": "El servicio respondió 500: fallo interno"})
        with patch.object(pulso_mcp, "cliente", lambda: httpx.AsyncClient(
                transport=httpx.MockTransport(lambda req: httpx.Response(200, json=[])), base_url="http://pulso")), \
                self.assertLogs("pulso.mcp", "ERROR"):
            r = self.herramienta("costo_y_poe", fecha="2026-11-29", hora=14)
        self.assertIn("Respuesta inesperada", r["error"])

    def test_cliente_por_defecto(self):
        with patch.dict("os.environ", {"PULSO_URL": "http://127.0.0.1:8123/"}):
            c = CLIENTE_REAL()
        self.assertEqual(str(c.base_url), "http://127.0.0.1:8123")
        self.assertEqual(c.timeout.read, 15.0)
        asyncio.run(c.aclose())
        with patch.dict("os.environ", {}, clear=False):
            import os
            os.environ.pop("PULSO_URL", None)
            c = CLIENTE_REAL()
        self.assertEqual(str(c.base_url).rstrip("/"), "http://127.0.0.1:8000")
        asyncio.run(c.aclose())


# --------------------------------------------------------------------------- correcciones de la revisión de F5
class K_Correcciones(Consulta):
    def test_fechas_extremas_422_y_no_500(self):
        self.en(t(D29, 15, 20))
        for ruta in ("/api/consulta/hora?hora=0001-01-01T00", "/api/consulta/hora?hora=9999-12-31T23",
                     "/api/consulta/jornada/0001-01-01", "/api/consulta/jornada/9999-12-31"):
            with self.subTest(ruta=ruta):
                r = self.api.get(ruta)
                self.assertEqual(r.status_code, 422, r.text)
                self.assertIn("fuera del rango", r.json()["detail"])
        for args in (dict(fecha="0001-01-01", hora=0), dict(fecha="9999-12-31", hora=23)):
            self.assertIn("fuera del rango", self.herramienta("demanda", **args)["error"])
        self.assertIn("fuera del rango", self.herramienta("resumen_jornada", fecha="0001-01-01")["error"])

    def test_diferencia_de_la_proyeccion_con_el_texto_del_reporte(self):
        import sqlite3
        from datetime import datetime
        db = sqlite3.connect(":memory:")
        db.row_factory = sqlite3.Row
        db.execute("CREATE TABLE live_issue(day TEXT, cut INTEGER, signature TEXT, issued TEXT, event TEXT, forecast TEXT)")
        db.execute("CREATE TABLE live_run(day TEXT, payload TEXT)")
        db.execute("INSERT INTO live_issue VALUES(?,?,?,?,?,?)",
                   ("2026-12-04", 10, "x", "2026-12-04T10:05:00-06:00", "{}", json.dumps([1050.04] * 14)))
        p = consulta_api._proyeccion(db, date(2026, 12, 4), 15, datetime(2026, 12, 4, 10, 20, tzinfo=GT), 1000.0)
        self.assertEqual((p["diferencia_pct"], p["diferencia_pct_texto"], p["aviso_anticipado"]), (5.0, "+5.004", True))
        # Mañana: se compara con el programa de la versión que usó la emisión (como dist/next.js), no con el vigente.
        ev = dict(version="WEB05122026.xlsx", corrected=[2000.0 + h for h in range(24)], cut=15)
        db.execute("INSERT INTO live_issue VALUES(?,?,?,?,?,?)",
                   ("2026-12-04", 15, "y", "2026-12-04T15:05:00-06:00", json.dumps(ev), "[]"))
        db.execute("INSERT INTO live_run VALUES(?,?)", ("2026-12-04", json.dumps(dict(next_plans=[
            dict(version="WEB05122026.xlsx", program=[2010.0] * 24), dict(version="WEB05122026V1.xlsx", program=[2100.0] * 24)]))))
        ahora = datetime(2026, 12, 4, 15, 30, tzinfo=GT)
        p = consulta_api._proyeccion(db, date(2026, 12, 5), 18, ahora, 2100.0, "WEB05122026V1.xlsx")
        self.assertEqual((p["valor"], p["programa"], p["diferencia_pct_texto"]), (2018.0, 2010.0, ch._pct_texto(2018.0, 2010.0)))
        self.assertEqual(p["programa_referencia"], dict(valor=2010.0, archivo="WEB05122026.xlsx"))
        self.assertIn("Proyección emitida con el programa WEB05122026.xlsx; el programa vigente es WEB05122026V1.xlsx", p["nota"])
        self.assertEqual((p["frente_al_vigente"]["programa"], p["frente_al_vigente"]["diferencia_pct"]),
                         (2100.0, ch._pct(2018.0, 2100.0)))
        # Misma versión vigente: sin nota.
        p = consulta_api._proyeccion(db, date(2026, 12, 5), 18, ahora, 2010.0, "WEB05122026.xlsx")
        self.assertNotIn("nota", p)
        self.assertEqual(p["programa"], 2010.0)

    def test_hora_congelada_con_programa_revisado_despues_del_cierre(self):
        from copy import deepcopy
        self.en(t(D29, 15))
        self.cierre("2026-11-29T14", t(D29, 15))
        antes = self.hora("2026-11-29T14")
        v2 = deepcopy(PLANES[D29])
        v2.update(file="WEB29112026V2.xlsx", version=2)
        for x in v2["hours"]:
            x["local"] = round(x["local"] * 1.04, 2)
        self.en(t(D29, 15, 30))
        with patch.dict(PLANES, {D29: v2}):
            consulta_api.operacion_api.operation_data(D29, force=True)
            x = self.hora("2026-11-29T14")
        self.assertEqual(x["desvio"], antes["desvio"])                       # las cifras del reporte no cambian
        self.assertEqual(x["cuadros"]["demanda_programada"], antes["cuadros"]["demanda_programada"])
        self.assertIn(f"El programa vigente ahora es WEB29112026V2.xlsx ({ch._mw(v2['hours'][14]['local'])} para esta hora)",
                      x["nota"])
        self.assertIn("programa vigente al cierre (WEB29112026V1.xlsx), igual que el reporte horario", x["nota"])
        self.assertNotIn("programa vigente ahora", antes["nota"] or "")

    def test_mcp_en_la_primera_hora_del_dia(self):
        d30 = date(2026, 11, 30)
        self.en(t(D29, 15, 20))
        self.en(t(d30, 0, 20))
        x = self.herramienta("demanda", fecha="2026-11-30")
        self.assertEqual((x["hora"], x["dia"]), ("2026-11-30T00", "2026-11-30"))   # no salta a otra jornada
        self.assertIn("La jornada de hoy (2026-11-30) aún no tiene horas cerradas", x["nota"])
        self.assertIn("se muestra el intervalo en curso Hora 1 · 00:00–01:00 GT", x["nota"])
        self.assertIn("La última hora cerrada es 2026-11-29 Hora 24 · 23:00–24:00 GT", x["nota"])
        y = self.herramienta("demanda", hora=23)
        self.assertEqual(y["hora"], "2026-11-30T23")
        self.assertIn("Ese intervalo de hoy aún no ha cerrado; si se refería a la jornada anterior, indique la fecha 2026-11-29",
                      y["nota"])
        # Una hora de hoy ya cerrada no lleva esa advertencia.
        self.en(t(D29, 15, 20))
        z = self.herramienta("demanda", hora=9)
        self.assertNotIn("aún no ha cerrado", z["nota"])
        self.assertIsNone(self.herramienta("demanda", fecha="2026-11-29").get("error"))


# --------------------------------------------------------------------------- correcciones de la evaluación real del LLM
CUADROS = {"demanda_local_observada", "demanda_programada", "generacion_nacional", "interconexion_observada",
           "ser_i_programado", "mex_i_programado", "ultima_maquina_despachada", "poe_programado"}


class L_DiferenciaPoeCosto(Consulta):
    unidad = C_Umd.unidad

    def test_poe_menos_costo_umd_calculado_por_el_servicio(self):
        self.en(t(D29, 14, 40))
        sin = self.hora("2026-11-29T13")
        self.assertIsNone(sin["poe_menos_costo_umd"])                           # UMD pendiente de selección
        self.assertIsNone(self.herramienta("costo_y_poe", fecha="2026-11-29", hora=13)["poe_menos_costo_umd"])
        pos, (nemo, _, _, costo) = self.unidad(13)
        self.assertEqual(self.api.put(f"/api/operacion/{D29}/umd/13", json=dict(
            file="WEB29112026V1.xlsx", position=pos, nemo=nemo)).status_code, 200)
        x = self.hora("2026-11-29T13")
        poe = x["cuadros"]["poe_programado"]["valor"]
        esperado = float(round(Decimal(str(poe)) - Decimal(str(costo)), 2))
        d = x["poe_menos_costo_umd"]
        self.assertEqual((d["valor"], d["unidad"], d["texto"]), (esperado, "US$/MWh", f"{esperado:+.2f} US$/MWh"))
        self.assertIn("no es precio spot", d["definicion"])
        # Los ocho cuadros (tablero, reporte, Excel) no cambian: la diferencia va fuera de ellos.
        self.assertEqual(set(x["cuadros"]), CUADROS)
        self.assertEqual(x["cuadros"], dict(sin["cuadros"], ultima_maquina_despachada=x["cuadros"]["ultima_maquina_despachada"]))
        # La herramienta la pasa tal cual, sin aritmética propia, y su descripción la nombra.
        cyp = self.herramienta("costo_y_poe", fecha="2026-11-29", hora=13)
        self.assertEqual(cyp["poe_menos_costo_umd"], d)
        self.assertEqual(cyp["costo_merito_umd"]["nemo"], nemo)
        self.assertIn("poe_menos_costo_umd", cyp["explicacion"])
        herramientas = {h.name: h for h in asyncio.run(self.mcp(lambda s: s.list_tools())).tools}
        self.assertIn("poe_menos_costo_umd", herramientas["costo_y_poe"].description)
        for nombre in ("costo_y_poe", "ultima_maquina_despachada"):
            self.assertIn("nemo", herramientas[nombre].description, nombre)
            self.assertIn("planta", herramientas[nombre].description, nombre)
        # Al congelar, el reporte no trae la diferencia (su texto es el de siempre).
        self.en(t(D29, 14, 45))
        self.assertEqual(self.etapa("reportar", "2026-11-29T13", t(D29, 14, 45))[0], 200)
        self.assertNotIn(d["texto"], self.reporte(D29, 13)["texto"])
        self.assertEqual(self.hora("2026-11-29T13")["poe_menos_costo_umd"], d)

    def test_sin_poe_ni_umd_es_nulo(self):
        self.assertIsNone(consulta_api._diferencia_precio(None, dict(estado="marcada", costo=10.0)))
        self.assertIsNone(consulta_api._diferencia_precio(50.0, dict(estado="pendiente de selección", costo=None)))
        self.assertIsNone(consulta_api._diferencia_precio(50.0, None))
        self.assertEqual(consulta_api._diferencia_precio(63.64328988266931, dict(estado="marcada", costo=0.3297178072038947))
                         ["valor"], 63.31)
        neg = consulta_api._diferencia_precio(92.5, dict(estado="marcada", costo=118.4))
        self.assertEqual((neg["valor"], neg["texto"]), (-25.9, "-25.90 US$/MWh"))


class M_UltimaMedicion(Consulta):
    def test_demanda_pendiente_trae_la_ultima_medicion_publicada(self):
        self.fuente.ocultas.add((D29, 14))
        self.en(t(D29, 15, 10))
        x = self.herramienta("demanda", fecha="2026-11-29", hora=14)
        self.assertEqual((x["estado"], x["demanda_local_observada"]["valor"]), ("pendiente", None))
        u = x["ultima_medicion_disponible"]
        self.assertEqual((u["hora"], u["dia"], u["intervalo"]), ("2026-11-29T13", "2026-11-29", "13:00–14:00 GT"))
        self.assertEqual((u["hora_amm"], u["etiqueta"]), (14, "Hora 14 · 13:00–14:00 GT"))
        self.assertEqual(u["demanda_local_observada"]["valor"], float(HIST[("2026-11-29", 13)]["actual"]))
        self.assertEqual(u["demanda_local_observada"], self.hora("2026-11-29T13")["cuadros"]["demanda_local_observada"])
        self.assertIn("pendiente", x["nota"])
        self.assertIn("Medición de Hora 15 · 14:00–15:00 GT pendiente; la última hora con medición publicada es "
                      "Hora 14 · 13:00–14:00 GT de la jornada 2026-11-29", x["nota"])
        # Una hora observada no la trae ni hace llamadas extra.
        self.metodos.clear()
        y = self.herramienta("demanda", fecha="2026-11-29", hora=13)
        self.assertNotIn("ultima_medicion_disponible", y)
        self.assertEqual(self.metodos, [("GET", "/api/consulta/hora")])
        # Hasta 3 horas atrás: si tampoco hay medición, el campo viene nulo (ya se buscó) y la herramienta
        # no falla.
        self.fuente.ocultas.update({(D29, 13), (D29, 12), (D29, 11)})
        self.en(t(D29, 15, 12))
        with service.connect() as db:
            db.execute("DELETE FROM operation_day")           # sin la caché de 60 s de Operación
        self.metodos.clear()
        z = self.herramienta("demanda", fecha="2026-11-29", hora=14)
        self.assertEqual(z["estado"], "pendiente")
        self.assertIsNone(z["ultima_medicion_disponible"])
        self.assertIn("tampoco hay medición publicada en las 3 horas anteriores", z["nota"])
        self.assertEqual(len(self.metodos), 4)

    def test_busqueda_cruza_la_medianoche_y_respeta_limites(self):
        pedidas = []

        def falso(respuestas):
            async def _get(ruta, params=None):
                pedidas.append(params["hora"])
                r = respuestas.get(params["hora"], "pendiente")
                if isinstance(r, Exception):
                    raise r
                valor = None if r == "pendiente" else r
                return dict(hora=params["hora"], dia=params["hora"][:10], intervalo="x", estado="observada",
                            cuadros=dict(demanda_local_observada=dict(valor=valor)), procedencia={})
            return _get

        with patch.object(pulso_mcp, "_get", falso({"2026-11-29T23": 1500.5})):
            u = asyncio.run(pulso_mcp.ultima_medicion("2026-11-30T01"))
        self.assertEqual(pedidas, ["2026-11-30T00", "2026-11-29T23"])
        self.assertEqual((u["hora"], u["demanda_local_observada"]["valor"]), ("2026-11-29T23", 1500.5))
        pedidas.clear()
        with patch.object(pulso_mcp, "_get", falso({})):
            self.assertIsNone(asyncio.run(pulso_mcp.ultima_medicion("2026-11-30T05")))
        self.assertEqual(len(pedidas), 3)
        pedidas.clear()
        with patch.object(pulso_mcp, "_get", falso({"2026-11-30T04": pulso_mcp.ErrorConsulta("caído")})):
            self.assertIsNone(asyncio.run(pulso_mcp.ultima_medicion("2026-11-30T05")))
        self.assertEqual(pedidas, ["2026-11-30T04"])
        pedidas.clear()
        with patch.object(pulso_mcp, "_get", falso({"1999-12-31T23": 1.0})):
            self.assertIsNone(asyncio.run(pulso_mcp.ultima_medicion("2000-01-01T00")))
        self.assertEqual(pedidas, [])
        self.assertIsNone(asyncio.run(pulso_mcp.ultima_medicion(None)))


if __name__ == "__main__":
    unittest.main()
