"""Pruebas sin red de la hora en curso y del consolidado del AMM en Operación (F7b).

Decisiones del equipo (05/12/2026):
- Hora en curso: la gráfica del AMM dibuja la hora que transcurre con generación parcial (su «hora N»
  es (N-1):01–N:00). /api/operacion/{día} la entrega aparte en ``en_curso`` solo para hoy y para la
  hora actual de Guatemala, marcada ``parcial``; nunca entra en ``scada``, cierres, reportes, desvíos,
  alertas, Excel ni asistente.
- Consolidado: las horas cerradas se quedan con el valor congelado en su cierre; lo que el AMM publica
  después para esas horas va aparte en ``consolidado`` con su diferencia (``dif_real``).
Reutiliza por importación la fuente simulada y la base temporal de test_cierre_horario."""
import json
import unittest
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from fastapi import Response

import amm_recuperacion as ar
import cierre_horario as ch
import operacion
import operacion_api
import service
from horizon import GT
from test_cierre_horario import D28, D29, HIST, PLANES, Base, Fuente, mixto, t

ROOT = Path(__file__).resolve().parent
ROTULOS = dict(vapor="TURBINA DE VAPOR", gas="TURBINA DE GAS", motores="MOTOR RECIPROCANTE",
               hidro="HIDROELÉCTRICA", geo="GEOTÉRMICA", solar="FOTOVOLTAICA", viento="EÓLICO",
               inter="INTERCONEXIÓN", real="DEM SNI", programada="DEMANDA LOCAL PROG")
TECH = ("vapor", "geo", "viento", "solar", "hidro", "gas", "motores")


def grafica(horas):
    """JSON de graficaAreaScada: {hora AMM (1..24): {clave: potencia}}."""
    return json.dumps([dict(hora=str(n), potencia=v, tipo=ROTULOS[k])
                       for n, valores in horas.items() for k, v in valores.items()]).encode()


def completa(real, h):
    return dict(mixto(real, h), real=real, programada=real + 10)


def parcial(h):
    """Generación parcial de la hora en curso (el AMM aún no publica DEM SNI)."""
    return dict(vapor=210.5 + h, geo=31.0, viento=12.25, solar=0.0, hidro=640.75, gas=0.0, motores=95.5,
                inter=-41.3, programada=1500.0 + h)


class HoraEnCurso(unittest.TestCase):
    def test_a_hora_en_curso_parcial_y_horas_siguientes_ignoradas(self):
        ahora = t(D29, 10, 35)
        raw = grafica({10: completa(1700.0, 9),
                       11: dict(parcial(10), real=850.0),            # DEM SNI parcial: se ignora
                       12: dict(vapor=999.0, programada=1600.0)})    # hora siguiente: se ignora
        ec = operacion.parse_en_curso(raw, D29, ahora)
        self.assertEqual({k: ec[k] for k in ("hora", "hora_amm", "etiqueta", "consultado", "parcial")},
                         dict(hora=10, hora_amm=11, etiqueta="Hora 11 · 10:00–11:00 GT",
                              consultado="2026-11-29T10:35:00-06:00", parcial=True))
        self.assertEqual({k: ec[k] for k in parcial(10)}, parcial(10))
        self.assertNotIn("real", ec)
        # parse_scada no cambia: la hora en curso y las siguientes quedan vacías; la cerrada conserva su DEM SNI.
        scada = operacion.parse_scada(raw, D29, ahora)
        self.assertEqual((scada[9]["real"], scada[10], scada[11]), (1700.0, {}, {}))
        # Otro día (pasado o futuro): no hay hora en curso.
        self.assertIsNone(operacion.parse_en_curso(raw, D28, ahora))
        self.assertIsNone(operacion.parse_en_curso(raw, D29, t(D28, 10, 35)))
        # Solo programa (sin ninguna tecnología): None.
        self.assertIsNone(operacion.parse_en_curso(grafica({11: dict(programada=1500.0, inter=-3.0)}), D29, ahora))
        # Tecnologías ausentes quedan en None.
        ec = operacion.parse_en_curso(grafica({11: dict(hidro=600.0)}), D29, ahora)
        self.assertEqual((ec["hidro"], ec["vapor"], ec["inter"], ec["programada"]), (600.0, None, None, None))

    def test_a2_horas_sin_llenar_vienen_en_cero(self):
        """Codificación real del AMM (05/12/2026 11:26 GT): las horas que aún no llena no traen null sino
        0.0 en todas las tecnologías y en la interconexión, DEM SNI null y la demanda programada del día."""
        vacia = lambda h: dict(dict.fromkeys((*TECH, "inter"), 0.0), real=None, programada=1726.302 + h)
        horas = {n: vacia(n) for n in range(11, 25)}
        horas[10] = completa(1766.71, 9)
        raw = grafica(horas)
        for minuto in (0, 2, 9):
            with self.subTest(minuto=minuto):
                self.assertIsNone(operacion.parse_en_curso(raw, D29, t(D29, 10, minuto)))
        # Una hora llenada conserva sus ceros verdaderos (turbinas de gas, solar de noche).
        horas[11] = dict(vacia(11), vapor=795.07, hidro=285.7, gas=0.0, solar=0.0)
        ec = operacion.parse_en_curso(grafica(horas), D29, t(D29, 10, 26))
        self.assertEqual((ec["hora"], ec["vapor"], ec["hidro"], ec["gas"], ec["solar"]), (10, 795.07, 285.7, 0.0, 0.0))
        # Solo valores negativos o nulos (sin generación positiva): tampoco ha empezado.
        horas[11] = dict(vacia(11), inter=-40.0)
        self.assertIsNone(operacion.parse_en_curso(grafica(horas), D29, t(D29, 10, 26)))

    def test_b_bordes_de_la_jornada(self):
        ec = operacion.parse_en_curso(grafica({24: parcial(23)}), D29, t(D29, 23, 40))
        self.assertEqual((ec["hora"], ec["hora_amm"], ec["etiqueta"]), (23, 24, "Hora 24 · 23:00–24:00 GT"))
        ec = operacion.parse_en_curso(grafica({1: parcial(0), 24: parcial(23)}), D29, t(D29, 0, 7))
        self.assertEqual((ec["hora"], ec["hora_amm"], ec["etiqueta"], ec["vapor"]),
                         (0, 1, "Hora 1 · 00:00–01:00 GT", parcial(0)["vapor"]))

    def test_c_collect_una_descarga_scada_igual_y_en_curso(self):
        ahora = t(D29, 10, 35)
        raw = grafica({**{n: completa(1600.0 + n, n - 1) for n in range(1, 11)}, 11: parcial(10)})
        urls = []

        class Reloj(datetime):
            @classmethod
            def now(cls, tz=None):
                return ahora

        def get(url):
            urls.append(url)
            return raw
        with patch.object(operacion, "datetime", Reloj), patch.object(operacion, "get", get), \
                patch.object(ar, "plan_operacion", lambda day, now: dict(PLANES[D29])):
            out = operacion.collect(D29)
        self.assertEqual(urls, [operacion.SCADA + "29/11/2026"])
        self.assertEqual(out["scada"], operacion.parse_scada(raw, D29, ahora))
        self.assertEqual(out["en_curso"], operacion.parse_en_curso(raw, D29, ahora))
        self.assertEqual(out["en_curso"]["hora"], 10)
        self.assertEqual(out["warnings"], [])
        # Si la gráfica falla, scada y en_curso quedan en None con el aviso de siempre.
        with patch.object(operacion, "datetime", Reloj), \
                patch.object(operacion, "get", lambda url: (_ for _ in ()).throw(TimeoutError("timed out"))), \
                patch.object(ar, "plan_operacion", lambda day, now: dict(PLANES[D29])):
            out = operacion.collect(D29)
        self.assertEqual((out["scada"], out["en_curso"]), (None, None))
        self.assertEqual(out["warnings"], ["Generación real: el AMM no respondió a tiempo (se reintenta en la próxima consulta)."])


EN_CURSO_10 = dict(hora=10, hora_amm=11, etiqueta="Hora 11 · 10:00–11:00 GT", consultado="2026-11-29T10:35:00-06:00",
                   parcial=True, **parcial(10))


class Api(Base):
    def setUp(self):
        super().setUp()
        try:
            from fastapi.testclient import TestClient
        except Exception:  # noqa: BLE001 — httpx no instalado
            self.skipTest("httpx no disponible")
        operacion_api.refresh_lock.cache_clear()
        self.api = TestClient(service.app)
        self.reloj = t(D29, 10, 35)
        self.en_curso = dict(EN_CURSO_10)
        self.scada_cae = False

        def collect(day):
            out = self.fuente(day)
            if self.scada_cae:
                return dict(out, scada=None, warnings=["Generación real: sin conexión con el AMM."])
            return dict(out, en_curso=self.en_curso)     # la fuente la devuelve para cualquier día
        self.enterContext(patch.object(operacion_api, "collect", collect))
        self.enterContext(patch.object(operacion_api, "_ahora", lambda: self.reloj))

    def get(self, day=D29):
        r = self.api.get(f"/api/operacion/{day}")
        self.assertEqual(r.status_code, 200)
        return r.json()

    def test_a_en_curso_solo_hoy_y_en_la_hora_actual(self):
        self.fuente.ahora = self.reloj
        op = self.get()
        self.assertEqual(op["en_curso"], EN_CURSO_10)
        self.assertEqual((op["scada"][10], op["scada"][11]), ({}, {}))   # scada no cambia
        self.assertEqual(op["scada"][9]["real"], float(HIST[("2026-11-29", 9)]["actual"]))
        self.assertEqual(op["consolidado"], {})
        # El reloj pasa a las 11:00 y la fuente (o el caché de 60 s) aún trae la de las 10: no se muestra.
        self.reloj = t(D29, 11, 0)
        self.assertIsNone(self.get()["en_curso"])
        # Otro día: nunca.
        self.reloj = t(D29, 10, 40)
        self.assertIsNone(self.get(D28)["en_curso"])
        self.assertEqual(self.get()["en_curso"]["hora"], 10)

    def test_b_no_se_arrastra_si_falla_la_grafica(self):
        self.fuente.ahora = self.reloj
        self.assertIsNotNone(self.get()["en_curso"])
        self.scada_cae = True
        op = self.get()
        self.assertIsNone(op["en_curso"])
        self.assertEqual(op["scada"][9]["real"], float(HIST[("2026-11-29", 9)]["actual"]))   # scada sí se conserva
        self.assertIn("Generación real: sin conexión con el AMM.", op["warnings"])

    def test_c_en_curso_no_entra_en_el_cierre(self):
        # A las 15:05 se cierra 14:00–15:00 con la gráfica trayendo la hora 15 en curso con valores absurdos.
        self.reloj = t(D29, 15, 5)
        self.en_curso = dict(EN_CURSO_10, hora=15, hora_amm=16, etiqueta="Hora 16 · 15:00–16:00 GT",
                             vapor=87654.3, programada=87654.3)
        res = self.cierre("2026-11-29T14", t(D29, 15))
        self.assertEqual({e: c for e, (c, _) in res.items()}, {e: 200 for e in ch.ETAPAS})
        for tabla in ("cierre", "reporte"):
            filas = self.filas(f"SELECT * FROM {tabla} WHERE dia=?", (str(D29),))
            self.assertEqual([f["hora"] for f in filas], [14])
            self.assertNotIn("87654", json.dumps(filas))
        self.assertNotIn("87654", json.dumps(self.filas("SELECT * FROM mensajes")))
        op = self.get()
        self.assertEqual(op["en_curso"]["vapor"], 87654.3)
        self.assertEqual(op["scada"][15], {})
        self.assertNotIn("15", op["cierres"])
        self.assertEqual(operacion_api.operation_data(D29)["scada"][15], {})


class Consolidado(Base):
    HORA = "2026-11-29T14"

    def operacion(self):
        return operacion_api.operation(D29, Response(), SimpleNamespace(headers={}))

    def test_d_consolidado_aparte_y_cierre_congelado(self):
        self.cierre(self.HORA, t(D29, 15))
        fijo = float(HIST[("2026-11-29", 14)]["actual"])
        op = self.operacion()
        self.assertEqual(set(op["consolidado"]), {"14"})
        self.assertEqual(op["consolidado"]["14"]["dif_real"], 0.0)
        antes = {x: self.filas(f"SELECT * FROM {x}") for x in ("cierre", "reporte", "mensajes", "aviso")}
        texto = self.reporte(D29, 14)["texto"]
        # El AMM consolida la hora 15 (índice 14) con +37 MW después del cierre.
        self.fuente.reales[(D29, 14)] = fijo + 37
        op = self.operacion()
        c = op["consolidado"]["14"]
        self.assertEqual(c["dif_real"], 37.0)
        self.assertEqual(c["real"], fijo + 37)
        nuevo = mixto(fijo + 37, 14)
        self.assertEqual({k: c[k] for k in (*TECH, "inter")}, {k: nuevo[k] for k in (*TECH, "inter")})
        total = 0
        for k in TECH:
            total += nuevo[k]
        self.assertEqual(c["generacion"], total)
        self.assertEqual(c["consultado"], op["scada_at"])
        # Horas abiertas (13 sin cierre, 15 en adelante) no llevan consolidado.
        self.assertEqual(set(op["consolidado"]), {"14"})
        # Cierre, scada superpuesto, cierres, reporte y mensajes siguen congelados.
        self.assertEqual(op["scada"][14]["real"], fijo)
        self.assertEqual({k: op["scada"][14][k] for k in TECH}, {k: mixto(fijo, 14)[k] for k in TECH})
        self.assertEqual(op["cierres"]["14"]["real"], fijo)
        self.assertEqual(operacion_api.operation_data(D29, force=True)["scada"][14]["real"], fijo)
        self.assertEqual({x: self.filas(f"SELECT * FROM {x}") for x in antes}, antes)
        self.assertEqual(ch.consultar_cierre(self.HORA)["reporte"]["texto"], texto)
        # El redondeo del AMM (5 → 2 decimales) da diferencias de milésimas; el umbral de 0.05 MW es del tablero.
        self.fuente.reales[(D29, 14)] = fijo + 0.004
        self.assertEqual(self.operacion()["consolidado"]["14"]["dif_real"], 0.0)
        # Sin DEM SNI en la lectura actual del AMM: sin entrada de consolidado, el congelado se mantiene.
        self.fuente.ocultas.add((D29, 14))
        op = self.operacion()
        self.assertEqual((op["consolidado"], op["scada"][14]["real"]), ({}, fijo))


class Compatibilidad(Base):
    def test_e_cargas_sin_los_campos_nuevos(self):
        # Las instantáneas del tablero (dist/op_snapshot.js) y las lecturas guardadas antes del cambio
        # no traen en_curso ni consolidado: el tablero debe tratarlos como ausentes.
        txt = (ROOT / "dist" / "op_snapshot.js").read_text(encoding="utf-8").strip()
        snaps = json.loads(txt[txt.index("=") + 1:].rstrip(";"))
        self.assertTrue(snaps)
        for payload in snaps.values():
            self.assertNotIn("en_curso", payload)
            self.assertNotIn("consolidado", payload)
            self.assertEqual(operacion_api.programa_al_cierre(payload)["plan"], payload["plan"])
        # Lectura vigente en caché con el formato anterior: la API responde con en_curso null y consolidado {}.
        fuente = Fuente()
        fuente.ahora = t(D29, 10, 35)
        viejo = dict(fuente(D29), queried=datetime.now(GT).isoformat(timespec="seconds"))
        viejo["scada_at"] = viejo["plan_at"] = viejo["queried"]
        with service.connect() as db:
            db.execute("INSERT OR REPLACE INTO operation_day VALUES(?,?)", (str(D29), json.dumps(viejo)))
        with patch.object(operacion_api, "collect", side_effect=AssertionError("no debe consultar")), \
                patch.object(operacion_api, "_ahora", lambda: t(D29, 10, 35)):
            op = operacion_api.operation(D29, Response(), SimpleNamespace(headers={}))
        self.assertIsNone(op["en_curso"])
        self.assertEqual(op["consolidado"], {})
        self.assertEqual(op["scada"], viejo["scada"])


if __name__ == "__main__":
    unittest.main()
