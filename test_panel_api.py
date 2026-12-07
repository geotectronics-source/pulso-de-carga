"""Pruebas sin red de las lecturas de detalle del tablero (F6b): panel_api.py, models/banda_error.json y
las funciones de dist/next.js que las dibujan (banda, umbral de la vista y curvas ocultas).

Servicio: base SQLite temporal (service.DB) con el esquema real; los cierres se escriben a mano, como en
test_deriva. Front: Node ejecuta el next.js real con los cuatro ayudantes de app.js."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from datetime import date, datetime
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

import deriva
import panel_api
import ridge_v2
import service
from engine import ROOT
from horizon import GT

sys.path.insert(0, str(ROOT / "entrenamiento"))
import banda_error  # noqa: E402
import protocolo as P  # noqa: E402

DIST = ROOT / "dist"
NODE = shutil.which("node")
BANDA = json.loads((ROOT / "models" / "banda_error.json").read_text(encoding="utf8"))


def jornada(dia, reales, oficial, curvas, corte=10, corregida=None):
    """Estado mínimo de una jornada en vivo con una emisión en ``corte``: la curva oficial de hoy
    (``forecasts[corte]``) y las de los modelos de ``curvas`` (48 − corte valores cada una)."""
    forecasts = [[] for _ in range(25)]
    forecasts[corte] = oficial
    evento = dict(cut=corte, issued=f"{dia}T{corte:02d}:05:00-06:00", models=curvas)
    if corregida:
        evento["corrected"] = corregida
    return dict(date=dia, source="amm", readings=[dict(actual=v) for v in reales], forecasts=forecasts,
                next_issues=[evento])


class Desempeno(unittest.TestCase):
    def setUp(self):
        reales = [1000.0] * 12                                   # cerradas las horas 0..11
        oficial = [1010.0] * 14                                  # corte 10: horas 10..23, error 10 MW
        mejor = [1004.0] * 14 + [1500.0] * 24                    # error 4 MW en hoy
        peor = [1025.0] * 14 + [1500.0] * 24                     # error 25 MW en hoy
        self.states = {"2026-12-05": jornada("2026-12-05", reales, oficial, {"Mejor": mejor, "Peor": peor})}
        self.filas = panel_api.desempeno(self.states, ["2026-12-05"],
                                         {"Mejor": "comparador a la vista", "Peor": "retador en sombra"}, ("Mejor",))

    def test_mismos_pares_y_diferencia_frente_a_la_oficial(self):
        mejor, peor = self.filas
        self.assertEqual((mejor["nombre"], mejor["papel"]), ("Mejor", "comparador a la vista"))
        # Solo cuentan las horas 10 y 11: cerradas y con las dos curvas.
        self.assertEqual(mejor["acumulado"]["hoy"], dict(n=2, mae_oficial_mw=10.0, mae_modelo_mw=4.0, diferencia_mw=-6.0))
        self.assertEqual(mejor["acumulado"]["siguiente"]["n"], 1)
        self.assertEqual(peor["acumulado"]["hoy"]["diferencia_mw"], 15.0)
        self.assertEqual(mejor["acumulado"]["manana_programa"],
                         dict(n=0, mae_oficial_mw=None, mae_modelo_mw=None, diferencia_mw=None))
        self.assertEqual(list(mejor["por_dia"]), ["2026-12-05"])

    def test_criterio_solo_para_los_candidatos(self):
        mejor, peor = self.filas
        self.assertIsNone(peor["criterio"])
        self.assertEqual(mejor["criterio"]["minimo_jornadas"], ridge_v2.MIN_JORNADAS)
        self.assertEqual(mejor["criterio"]["jornadas_completas"], 0)      # un corte no completa la jornada
        self.assertFalse(mejor["criterio"]["cumple"])

    def test_sin_jornadas_en_vivo_no_falla(self):
        fila, = panel_api.desempeno({}, [], {"Mejor": "comparador a la vista"}, ("Mejor",))
        self.assertEqual(fila["acumulado"]["hoy"]["n"], 0)
        self.assertEqual(fila["por_dia"], {})
        self.assertFalse(fila["criterio"]["cumple"])

    def test_modelo_sin_curva_archivada(self):
        fila, = panel_api.desempeno(self.states, ["2026-12-05"], {"Ausente": "comparador a la vista"})
        self.assertEqual([s["n"] for s in fila["acumulado"].values()], [0, 0, 0])


class MapaDeDesvios(unittest.TestCase):
    HASTA = date(2026, 12, 7)

    def mapa(self, cierres, historico, dias=3):
        return panel_api.mapa_desvios(lambda d: cierres.get(str(d)), lambda d: historico.get(str(d)), self.HASTA, dias)

    def test_el_cierre_manda_sobre_el_historico(self):
        cierres = {"2026-12-07": {"3": dict(real=1050.0, programa=dict(local=1000.0), desvio_pct=5.0, alerta=False),
                                  "4": dict(real=1060.0, programa=dict(local=1000.0), desvio_pct=6.0, alerta=True)}}
        historico = {"2026-12-07": ([900.0] * 24, [1000.0] * 24)}
        hoy = self.mapa(cierres, historico)["dias"][-1]
        self.assertEqual((hoy["dia"], hoy["dia_semana"], hoy["fuente"], hoy["horas"]), ("2026-12-07", "lunes", "mixto", 24))
        self.assertEqual((hoy["real"][3], hoy["desvio_pct"][3], hoy["cerrada"][3], hoy["alerta"][3]), (1050.0, 5.0, True, False))
        self.assertEqual((hoy["desvio_pct"][4], hoy["alerta"][4]), (6.0, True))
        self.assertEqual((hoy["real"][5], hoy["desvio_pct"][5], hoy["cerrada"][5], hoy["alerta"][5]), (900.0, -10.0, False, True))

    def test_alerta_estricta_en_el_historico(self):
        historico = {"2026-12-06": ([1050.0, 1050.01, 949.99] + [1000.0] * 21, [1000.0] * 24)}
        d = self.mapa({}, historico)["dias"][1]
        self.assertEqual(d["fuente"], "histórico")
        self.assertEqual(d["alerta"][:4], [False, True, True, False])     # exactamente 5 % no es alerta

    def test_dias_sin_datos_y_huecos(self):
        historico = {"2026-12-06": ([1000.0, None, float("nan"), 1000.0] + [1000.0] * 20, [1000.0, 1000.0, 1000.0, 0.0] + [1000.0] * 20)}
        m = self.mapa({}, historico)
        self.assertEqual((m["desde"], m["hasta"], m["umbral_oficial_pct"]), ("2026-12-05", "2026-12-07", 5.0))
        self.assertEqual([d["fuente"] for d in m["dias"]], ["sin datos", "histórico", "sin datos"])
        d = m["dias"][1]
        self.assertEqual(d["desvio_pct"][:4], [0.0, None, None, None])     # sin real, real NaN y programa 0
        self.assertEqual(d["horas"], 21)
        self.assertEqual(m["dias"][0]["desvio_pct"], [None] * 24)

    def test_solo_cierres(self):
        cierres = {"2026-12-07": {str(h): dict(real=1010.0, programa=dict(local=1000.0), desvio_pct=None, alerta=False)
                                  for h in range(9)}}
        hoy = self.mapa(cierres, {})["dias"][-1]
        self.assertEqual((hoy["fuente"], hoy["horas"]), ("cierre", 9))
        self.assertEqual(hoy["desvio_pct"][0], 1.0)                        # sin desvío guardado, se calcula


class Rutas(unittest.TestCase):
    HOY = date(2026, 12, 7)

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        for p in (patch.object(service, "DB", Path(tmp.name) / "t.db"),
                  patch.object(deriva, "_ahora", lambda: datetime(2026, 12, 7, 9, 30, tzinfo=GT)),
                  patch.dict(os.environ, {"WA_ENABLED": "false", "AMM_RECUPERACION": "false"})):
            p.start()
            self.addCleanup(p.stop)
        service.setup()
        self.api = TestClient(service.app)

    def test_banda(self):
        r = self.api.get("/api/modelos/banda").json()
        self.assertTrue(r["disponible"])
        self.assertEqual(r["hoy"], BANDA["hoy"])
        with patch.object(panel_api, "BANDA", Path("no-existe.json")):
            self.assertEqual(self.api.get("/api/modelos/banda").json(), {"disponible": False})

    def test_desempeno_sin_jornadas(self):
        r = self.api.get("/api/modelos/desempeno").json()
        self.assertEqual((r["oficial"], r["jornadas_en_vivo"]), ("Ridge", []))
        self.assertEqual(list(r["escenarios"]), ["siguiente", "hoy", "manana_programa"])
        nombres = [m["nombre"] for m in r["modelos"]]
        self.assertIn("SARIMAX", nombres)
        self.assertIn("ElasticNet", nombres)
        self.assertEqual({m["nombre"] for m in r["modelos"] if m["criterio"]}, set(service.EVALUABLES) & set(nombres))

    def test_mapa_con_un_cierre_y_el_historico(self):
        with service.connect() as db:
            db.execute("INSERT INTO cierre VALUES(?,?,?,?,?)",
                       ("2026-12-07", 8, json.dumps(dict(demanda_local_observada=1864.2, demanda_programada=1886.4)),
                        "{}", "2026-12-07T09:07:15-06:00"))
        r = self.api.get("/api/desvios/mapa?dias=7").json()
        self.assertEqual((r["desde"], r["hasta"], len(r["dias"])), ("2026-12-01", "2026-12-07", 7))
        hoy = r["dias"][-1]
        self.assertEqual((hoy["fuente"], hoy["horas"], hoy["cerrada"][8], hoy["real"][8]), ("cierre", 1, True, 1864.2))
        self.assertEqual(hoy["desvio_pct"][8], -1.18)
        primero = r["dias"][0]                                             # 01/12: está en el histórico del repositorio
        self.assertEqual((primero["fuente"], primero["horas"]), ("histórico", 24))

    def test_mapa_rechaza_fechas_futuras_y_rangos(self):
        self.assertEqual(self.api.get("/api/desvios/mapa?hasta=2026-12-08").status_code, 422)
        self.assertEqual(self.api.get("/api/desvios/mapa?dias=0").status_code, 422)
        self.assertEqual(self.api.get(f"/api/desvios/mapa?dias={panel_api.MAX_DIAS_MAPA + 1}").status_code, 422)
        r = self.api.get("/api/desvios/mapa?hasta=0001-01-05&dias=10")    # empezaría antes del primer día del calendario
        self.assertEqual(r.status_code, 422)
        self.assertIn("0001-01-01", r.json()["detail"])
        self.assertEqual(self.api.get("/api/desvios/mapa?hasta=0001-01-10&dias=10").status_code, 200)


class BandaDeError(unittest.TestCase):
    def test_horizontes_y_orden_de_los_percentiles(self):
        self.assertEqual(sorted(map(int, BANDA["hoy"])), list(range(1, 25)))
        self.assertEqual(sorted(map(int, BANDA["manana"])), list(range(2, 49)))
        for escenario in ("hoy", "manana"):
            for lead, q in BANDA[escenario].items():
                self.assertLess(q["p10"], q["p50"], (escenario, lead))
                self.assertLess(q["p50"], q["p90"], (escenario, lead))
                self.assertLess(q["p10"], 0, (escenario, lead))
                self.assertGreater(q["p90"], 0, (escenario, lead))
                self.assertGreaterEqual(q["n"], BANDA["minimo_pares"])

    def test_la_banda_se_abre_con_el_horizonte(self):
        ancho = lambda q: q["p90"] - q["p10"]                              # noqa: E731
        self.assertLess(ancho(BANDA["hoy"]["1"]), ancho(BANDA["hoy"]["6"]))
        self.assertLess(ancho(BANDA["hoy"]["1"]), ancho(BANDA["manana"]["25"]))

    def test_cobertura_de_la_prueba_cerca_del_nivel(self):
        self.assertEqual(BANDA["nivel"], 0.8)
        for clave in ("hoy", "manana", "siguiente_hora"):
            c = BANDA["cobertura_prueba"][clave]
            self.assertEqual(c["cobertura"], round(c["dentro"] / c["n"], 4))
            self.assertTrue(0.70 <= c["cobertura"] <= 0.90, (clave, c))
        # La calibración termina donde empieza la prueba: no se usa noviembre para fijar la banda.
        self.assertEqual(BANDA["calibracion"]["hasta_exclusivo"], BANDA["verificacion"]["desde"])

    def test_el_archivo_es_el_que_da_el_script(self):
        """models/banda_error.json se reproduce con entrenamiento/banda_error.py (Ridge de producción)."""
        self.assertEqual(banda_error.calcular(), BANDA)

    def test_noviembre_no_mueve_los_percentiles(self):
        """Con el real alterado desde el inicio de la prueba, la banda no cambia; la cobertura de la prueba sí.
        Así se comprueba que noviembre no entra en la calibración (los metadatos no bastan)."""
        original, corte = P.cargar, P.index(BANDA["verificacion"]["desde"])

        def alterado(*args, **kw):
            d = original(*args, **kw)
            d.actual[corte:] += 500.0
            return d
        previo = sys.modules.pop("ridge", None)                            # la Ridge vuelve a cargar los datos
        try:
            with patch.object(P, "cargar", alterado), patch.dict(P.REFERENCIAS_MAE, clear=True):
                doc = banda_error.calcular()                               # sin referencias: la prueba ya no da 29.19
        finally:
            sys.modules.pop("ridge", None)
            if previo is not None:
                sys.modules["ridge"] = previo
        for escenario in ("hoy", "manana"):
            self.assertEqual(doc[escenario], BANDA[escenario], escenario)
        for clave in ("hoy", "manana", "siguiente_hora"):                  # la alteración sí llega a la prueba
            self.assertNotEqual(doc["cobertura_prueba"][clave], BANDA["cobertura_prueba"][clave], clave)


FRONT = r"""
const fs=require('fs'),vm=require('vm'),path=require('path');
const dist=process.argv[2];
globalThis.window=globalThis;
vm.runInThisContext(fs.readFileSync(path.join(dist,'app.js'),'utf8').split(/\r?\n/).filter(l=>/^const (hour|signed|pct|exceeded) =/.test(l)).join('\n'));
vm.runInThisContext(fs.readFileSync(path.join(dist,'next.js'),'utf8'));
const out={};
out.sinBanda=bandOf("hoy",1,1900);
out.umbralPorOmision=viewPct();
out.sinOcultos=hiddenModels().size;
const serie=[{values:Array(24).fill(1500),color:"#b95a13",band:null}];
out.graficaSinBanda=nextChart(serie).includes('class="band"');
window.PULSO_BANDA=JSON.parse(fs.readFileSync(0,'utf8'));
out.banda=bandOf("hoy",1,1900);
out.sinHorizonte=bandOf("hoy",49,1900);
out.sinValor=bandOf("hoy",1,null);
serie[0].band=serie[0].values.map((v,h)=>bandOf("manana",25+h,v));
const svg=nextChart(serie);
out.graficaConBanda=(svg.match(/class="band"/g)||[]).length;
out.eje=[...svg.matchAll(/text-anchor="end"[^>]*>(\d+)</g)].map(m=>Number(m[1]));
window.PULSO_UMBRAL=3;
out.umbral=viewPct();
window.PULSO_UMBRAL="x";
out.umbralInvalido=viewPct();
out.sobre=[over(1030,1000,3),over(1030.01,1000,3),over(969.99,1000,3),over(1060,1000,7)];
out.oficial=[exceeded(1050,1000),exceeded(1050.01,1000)];
vm.runInThisContext(fs.readFileSync(path.join(dist,'panel.js'),'utf8').split(/\r?\n/).find(l=>/^\s*const bestOf=/.test(l)));
const marcas=s=>[...s].sort((a,b)=>a-b);
out.mejor={menor:marcas(bestOf([3,-2,NaN,-2,5],v=>v)),cercaDeCero:marcas(bestOf([-0.4,0.1,-0.1,2],Math.abs)),
  unSoloValor:marcas(bestOf([NaN,7],v=>v)),todosIguales:marcas(bestOf([1,1,1],v=>v)),redondeo:marcas(bestOf([1.004,1.001,2],v=>v)),
  ganaUnModelo:marcas(bestOf([0,2.59,-1.34,-4.05],v=>v)),ganaLaOficial:marcas(bestOf([0,2.59,8.07],v=>v)),sinDatos:marcas(bestOf([NaN,NaN],v=>v))};
console.log(JSON.stringify(out));
"""


@unittest.skipUnless(NODE, "node no está instalado")
class Front(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with tempfile.TemporaryDirectory() as tmp:
            js = Path(tmp) / "front.js"
            js.write_text(FRONT, encoding="utf-8")
            r = subprocess.run([NODE, str(js), str(DIST)], input=json.dumps(BANDA), capture_output=True, text=True,
                               encoding="utf-8", timeout=60)
        if r.returncode:
            raise AssertionError(r.stderr)
        cls.out = json.loads(r.stdout)

    def test_sin_panel_el_tablero_queda_como_siempre(self):
        o = self.out
        self.assertIsNone(o["sinBanda"])
        self.assertEqual((o["umbralPorOmision"], o["sinOcultos"], o["graficaSinBanda"]), (5, 0, False))

    def test_banda_real_esperado_entre_p90_y_p10(self):
        q = BANDA["hoy"]["1"]
        bajo, alto = self.out["banda"]
        self.assertAlmostEqual(bajo, 1900 - q["p90"], places=6)
        self.assertAlmostEqual(alto, 1900 - q["p10"], places=6)
        self.assertLess(bajo, 1900)
        self.assertGreater(alto, 1900)
        self.assertIsNone(self.out["sinHorizonte"])
        self.assertIsNone(self.out["sinValor"])

    def test_la_grafica_de_manana_dibuja_la_banda_dentro_del_eje(self):
        self.assertEqual(self.out["graficaConBanda"], 1)
        q = BANDA["manana"]
        alto = max(1500 - q[str(l)]["p10"] for l in range(25, 49))
        bajo = min(1500 - q[str(l)]["p90"] for l in range(25, 49))
        self.assertLessEqual(min(self.out["eje"]), bajo)
        self.assertGreaterEqual(max(self.out["eje"]), alto)

    def test_umbral_de_la_vista_no_toca_el_oficial(self):
        o = self.out
        self.assertEqual((o["umbral"], o["umbralInvalido"]), (3, 5))
        self.assertEqual(o["sobre"], [False, True, True, False])            # estricto, como la alerta oficial
        self.assertEqual(o["oficial"], [False, True])                       # exceeded sigue en 5 %

    def test_el_mejor_valor_depende_de_la_metrica(self):
        m = self.out["mejor"]
        self.assertEqual(m["menor"], [1, 3])                                # menor es mejor; los empates se marcan todos
        self.assertEqual(m["cercaDeCero"], [1, 2])                          # un desvío medio de −0.1 vale lo que uno de +0.1
        self.assertEqual((m["unSoloValor"], m["todosIguales"], m["sinDatos"]), ([], [], []))
        self.assertEqual(m["redondeo"], [0, 1])                             # iguales con los decimales que se muestran
        # Tabla de desempeño: la oficial entra como referencia (0) en la posición 0.
        self.assertEqual(m["ganaUnModelo"], [3])
        self.assertEqual(m["ganaLaOficial"], [0])

    def test_panel_js_no_usa_innerhtml_con_texto_del_servidor(self):
        js = (DIST / "panel.js").read_text(encoding="utf-8")
        for prohibido in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "localStorage"):
            self.assertNotIn(prohibido, js)
        index = (DIST / "index.html").read_text(encoding="utf-8")
        import re
        ids = set(re.findall(r'\bel\("([^"]+)"\)', js))
        self.assertGreater(len(ids), 20)
        self.assertEqual(sorted(i for i in ids if f'id="{i}"' not in index), [])


if __name__ == "__main__":
    unittest.main()
