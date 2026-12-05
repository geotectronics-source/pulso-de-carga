"""Aceptación (2) y (3) de la recuperación del AMM sobre las tablas del cierre horario (F4).

Modo: simulado (sin red). AMM = PortalFalso de test_amm_recuperacion (libros reales de
datos/ejemplos_AMM); Operación = Fuente de test_cierre_horario (DEM SNI de historico.csv y programa
real WEB29112026V1); WhatsApp simulado (WA_ENABLED=false, destinatarios «simulado:…»); base SQLite
temporal. El reinicio del servicio es en el mismo proceso (service.setup() + amm_recuperacion.arranque()),
como en test_amm_recuperacion.Recuperacion.test_2, con el reloj de la recuperación fijado en el
instante simulado del reinicio para que la cronología del escenario no dependa de la fecha real.

Escenario sobre la jornada D = 29/11/2026, quitada del histórico local (como una jornada en curso):
  1. Se cierran las horas 13, 14 y 15 de D con las cinco etapas reales (recuperar → observar →
     pronosticar → reportar → entregar); la etapa recuperar ejecuta el ciclo real contra el portal
     falso. La hora 13 supera el umbral (+6 % sobre el programa) para que ``aviso`` tenga filas.
  2. D+1 13:00: PD20261129.zip responde 404 → posdespacho «pendiente» (aceptación 2).
  3. Reinicio: la fila de la cola no cambia con service.setup(); arranque() vuelve a consultar, sigue
     «pendiente» con espera creciente y la bitácora conserva cada intento (aceptación 2).
  4. El portal sirve el libro de otra fecha y luego uno sin la hoja esperada: sigue «pendiente» sin
     guardar nada (sin tablas F4, lo mismo cubre test_amm_recuperacion.Recuperacion.test_5).
  5. Aparece el PD válido y el ciclo corre tres veces (la descarga y dos repeticiones con re-descarga):
     una sola fila de amm_archivo por versión, 24 filas de conciliación, cierre/reporte/mensajes/
     aviso/cierre_etapa idénticas fila por fila, a lo sumo un mensaje por (tipo, día, hora,
     destinatario) y la serie real de D (amm_recuperacion.real_horario, respaldo del histórico
     local) igual al posdespacho; la mediana preliminar de service.init_next ya puede usar D."""
import os
import unittest
from datetime import datetime, timedelta
from decimal import Decimal
from unittest.mock import patch
import amm_fuentes as af
import amm_recuperacion as ar
import cierre_horario as ch
import operacion_api
import pronostico_vivo as pv
import service
from horizon import GT
from test_amm_recuperacion import Base, DIA, EJ, LIBRO, REAL, T0, V1, sin_hoja, zip_con
from test_cierre_horario import CLIMA, HIST, PLANES, Fuente, t

PD = "PD20261129.zip"
HORAS = (13, 14, 15)
TABLAS_CIERRE = ("cierre", "reporte", "mensajes", "aviso", "cierre_etapa", "cierre_incidencia")
OTRAS = ("live_issue", "live_run", "operation_day", "days", "operation_umd")


class AceptacionRecuperacion(Base):
    def setUp(self):
        super().setUp()   # base temporal, portal falso del AMM, WA_ENABLED=false
        self.fuente = Fuente()
        for p in (patch.object(operacion_api, "collect", self.fuente), patch.object(pv, "weather", lambda d, n: CLIMA)):
            p.start()
            self.addCleanup(p.stop)
        for k in ("WA_COORDINADORES", "WA_GERENTES", "WA_RECIPIENTS", "WA_VERIFY_TOKEN", "WA_APP_SECRET"):
            os.environ.pop(k, None)   # el patch.dict de Base restaura el entorno al terminar
        self.enterContext(self.sin_historico(DIA))

    def archivado(self):
        with service.connect() as db:
            return {k: [tuple(r) for r in db.execute(f"SELECT * FROM {k} ORDER BY rowid")]
                    for k in TABLAS_CIERRE + OTRAS}

    def preliminar(self):
        """Mediana preliminar de D+7 (7/14/21/28 días: incluye D) con el respaldo de real_amm."""
        with service.connect() as db:
            state = {}
            service.init_next(db, state, DIA + timedelta(days=6))
        return state["preliminary"]

    def siguiente(self):
        """Instante simulado en que vence el próximo intento del posdespacho de D."""
        return datetime.fromtimestamp(self.cola("posdespacho")["proximo"], GT) + timedelta(minutes=1)

    def sigue_pendiente(self, antes, resultado, intentos):
        c = self.cola("posdespacho")
        self.assertEqual((c["estado"], c["ultimo_resultado"], c["intentos"]), ("pendiente", resultado, intentos),
                         c["mensaje"])
        self.assertEqual(self.contar("SELECT count(*) FROM amm_archivo WHERE tipo='posdespacho'"), 0)
        self.assertEqual(self.contar("SELECT count(*) FROM amm_conciliacion"), 0)
        self.assertEqual(ar.conciliacion(DIA)["versiones"], [])
        self.assertEqual(ar.real_horario(DIA), [None] * 24)
        self.assertFalse((self.dir / "amm" / "posdespacho").exists())
        self.assertEqual(self.archivado(), antes)
        return c

    def test_aceptacion_2_y_3_sobre_las_tablas_del_cierre(self):
        prog13 = PLANES[DIA]["hours"][13]["local"]
        self.fuente.reales[(DIA, 13)] = float(Decimal(str(prog13)) * Decimal("1.06"))
        self.amm.programas[DIA] = {"WEB29112026V1.xlsx": V1}

        # 1. Cierres reales de las horas de D (WhatsApp simulado), con el posdespacho aún sin publicar.
        for h in HORAS:
            ahora = t(DIA, h + 1)
            self.fuente.ahora = ahora
            for etapa in ch.ETAPAS:
                codigo, cuerpo = ch.ejecutar(etapa, f"{DIA}T{h:02d}", ahora)
                self.assertEqual((codigo, cuerpo["estado"]), (200, "ok"), (h, etapa, cuerpo))
        reportes = {r["hora"]: r for r in ch.reportes(DIA)}
        self.assertEqual(sorted(reportes), list(HORAS))
        self.assertFalse(any(r["tardio"] for r in reportes.values()))
        msgs = ch.mensajes(DIA)
        self.assertTrue(msgs and all(m["estado"] == "simulado" and m["destinatario"].startswith("simulado:")
                                     for m in msgs))
        self.assertEqual(sorted((m["hora"], m["destinatario"]) for m in msgs if m["tipo"] == "reporte"),
                         [(h, d) for h in HORAS for d in ("simulado:coordinadores", "simulado:gerentes")])
        self.assertEqual([m["hora"] for m in msgs if m["tipo"] == "alerta"], [13, 13])
        self.assertEqual(self.contar("SELECT count(*) FROM aviso WHERE tipo='alerta' AND dia=? AND hora_objetivo=13",
                                     str(DIA)), 1)
        self.assertIsNone(self.cola("posdespacho"))           # el AMM lo publica en D+1: aún no se busca
        self.assertEqual(ar.programa_vigente(DIA)["nombre"], "WEB29112026V1.xlsx")   # recuperar sí corrió
        self.assertEqual(ar.real_horario(DIA), [None] * 24)
        self.assertIsNone(self.preliminar())
        antes = self.archivado()
        self.assertTrue(all(antes[k] for k in ("cierre", "reporte", "mensajes", "aviso", "cierre_etapa",
                                               "live_issue", "operation_day")), antes)
        n_mensajes = len(msgs)

        # 2. D+1 13:00: el posdespacho responde 404 → pendiente (aceptación 2).
        ar.ciclo(T0)
        c1 = self.sigue_pendiente(antes, "sin_publicacion", 1)
        self.assertEqual(c1["url"], af.posdespacho_url(DIA, indice=False))
        self.assertAlmostEqual(c1["proximo"] - T0.timestamp(), ar.BASE_ESPERA, delta=30)
        self.assertEqual(self.amm.veces(PD), 1)

        # 3. Reinicio del servicio: la cola persiste tal cual y el arranque vuelve a buscar.
        service.setup()
        self.assertEqual(self.cola("posdespacho"), c1)
        reinicio = T0 + timedelta(minutes=10)
        with patch.object(ar, "_ahora", lambda ahora=None: (ahora or reinicio).astimezone(GT)):
            self.assertEqual(ar.encolar_faltantes(origen="arranque"), [])   # nada se re-encola desde cero
            ar.arranque()
        c2 = self.sigue_pendiente(antes, "sin_publicacion", 2)
        self.assertEqual((c2["origen"], c2["url"]), (c1["origen"], c1["url"]))
        self.assertAlmostEqual(c2["proximo"] - reinicio.timestamp(), 2 * ar.BASE_ESPERA, delta=30)   # espera creciente
        intentos = [i for i in ar.archivos(DIA)["intentos"] if i["tipo"] == "posdespacho"]
        self.assertEqual([i["resultado"] for i in intentos], ["sin_publicacion"] * 2)
        self.assertTrue(all(i["url"].endswith(PD) for i in intentos))
        self.assertEqual(self.amm.veces(PD), 2)

        # 4. Respuestas inválidas del portal: otra fecha y libro sin la hoja esperada → sigue pendiente.
        self.amm.posdespachos[DIA] = zip_con("29 noviembre 2026.xlsx", (EJ / "28 noviembre 2026.xlsx").read_bytes())
        res = ar.ciclo(self.siguiente())
        self.assertIn(dict(tipo="posdespacho", fecha=str(DIA), resultado="archivo_invalido"),
                      [{k: e[k] for k in ("tipo", "fecha", "resultado")} for e in res["errores"]])
        self.sigue_pendiente(antes, "archivo_invalido", 3)
        self.amm.posdespachos[DIA] = zip_con("29 noviembre 2026.xlsx", sin_hoja())
        ar.ciclo(self.siguiente())
        self.sigue_pendiente(antes, "archivo_invalido", 4)
        self.assertEqual(self.amm.veces(PD), 4)

        # 5. Aparece el posdespacho válido: descarga, conciliación y dos repeticiones (aceptación 3).
        self.amm.posdespachos[DIA] = zip_con("29 noviembre 2026.xlsx", LIBRO)
        llegada = self.siguiente()
        momentos = (llegada, llegada + timedelta(days=1, minutes=1), llegada + timedelta(days=2, minutes=2))
        primera = None
        for k, momento in enumerate(momentos):
            res = ar.ciclo(momento)
            nuevas = [r for r in res["resultados"] if r["tipo"] == "posdespacho" and r["nuevas"]]
            self.assertEqual(len(nuevas), 1 if k == 0 else 0, k)
            self.assertEqual(res["reconciliadas"], 0)
            self.assertEqual(self.amm.veces(PD), 5 + k)          # cada ciclo re-descarga el mismo archivo
            c = self.cola("posdespacho")
            self.assertEqual((c["estado"], c["ultimo_resultado"], c["intentos"]), ("vigilando", "ok", 0))
            info = ar.archivos(DIA)
            pds = [a for a in info["archivos"] if a["tipo"] == "posdespacho"]
            self.assertEqual(len(pds), 1)                          # una sola fila por versión
            self.assertEqual((pds[0]["nombre"], pds[0]["version"]), (PD, 1))
            primera = primera or pds[0]["primera_recepcion"]
            self.assertEqual(pds[0]["primera_recepcion"], primera)
            self.assertEqual(self.contar("""SELECT max(n) FROM (SELECT count(*) n FROM amm_archivo
                                            GROUP BY tipo,fecha,sha256)"""), 1)
            self.assertEqual(self.contar("SELECT count(*) FROM amm_archivo"), 2)   # programa V1 + posdespacho
            self.assertEqual(len(list((self.dir / "amm" / "posdespacho" / str(DIA)).iterdir())), 1)
            self.assertEqual(self.contar("SELECT count(*) FROM amm_conciliacion"), 24)
            # Las tablas del cierre (y lo observado y emitido) quedan idénticas fila por fila.
            self.assertEqual(self.archivado(), antes)
            self.assertEqual(self.contar("SELECT count(*) FROM mensajes"), n_mensajes)
            self.assertEqual(self.contar("""SELECT max(n) FROM (SELECT count(*) n FROM mensajes
                                            GROUP BY tipo,dia,hora,destinatario)"""), 1)
        self.assertEqual(self.amm.veces("/WEB29112026V1.xlsx"), 1)   # el programa guardado no se re-descarga

        # Conciliación: 24 horas; las observadas (0–15, archivadas en operation_day por el último
        # observar) usan el valor congelado en el reporte; el reporte no cambia.
        conc = ar.conciliacion(DIA)["versiones"]
        self.assertEqual(len(conc), 1)
        horas = conc[0]["horas"]
        lectura = ar.real_amm(DIA)
        self.assertEqual([h["hora"] for h in horas], list(range(24)))
        self.assertEqual([h["posdespacho"] for h in horas], lectura)
        self.assertEqual([h["hora"] for h in horas if h["observado_dem_sni"] is not None], list(range(16)))
        self.assertTrue(all(h["fuente"] == "operation_day" for h in horas[:16]))
        self.assertTrue(all(h["diferencia"] is None for h in horas[16:]))
        for h in range(16):
            self.assertAlmostEqual(horas[h]["diferencia"], horas[h]["posdespacho"] - horas[h]["observado_dem_sni"],
                                   delta=1e-3)
        for h in HORAS:
            congelado = reportes[h]["valores"]["campos"]["demanda_local_observada"]
            self.assertEqual(horas[h]["observado_dem_sni"], congelado)
        self.assertEqual(horas[14]["observado_dem_sni"], float(HIST[(str(DIA), 14)]["actual"]))
        self.assertLess(horas[13]["diferencia"], -50)   # la alerta observada queda como diferencia, no se corrige

        # La serie real de D se completa con el posdespacho (respaldo del histórico local).
        self.assertEqual(ar.real_horario(DIA), lectura)
        for a, b in zip(lectura, REAL[str(DIA)], strict=True):
            self.assertAlmostEqual(a, b, delta=0.01)
        prel = self.preliminar()
        self.assertEqual(len(prel), 24)
        self.assertEqual([r["hora"] for r in ch.reportes(DIA)], list(HORAS))


if __name__ == "__main__":
    unittest.main()
