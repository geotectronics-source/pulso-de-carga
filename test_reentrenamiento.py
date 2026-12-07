"""Pruebas del núcleo de reentrenamiento (reentrenamiento.py).

1. Reproducción de producción con corte 2026-11-01 sobre historico.csv (pesos Ridge, SARIMAX,
   LightGBM byte a byte salvo el fin de línea que depende del sistema, y calendario de feriados).
2. Evaluación de los artefactos de producción en el bloque de prueba de F2: MAE publicados.
3. evaluar()/reentrenar() con corte 2026-12-01 y la regla de decisión con errores sintéticos.
4. Ampliación de datos con fuentes falsas y agregación del clima de Open-Meteo.
5. ElasticNet de F2c: reproducción de sus pesos con el corte de producción y cuarta familia del
   reentrenamiento.
"""
import csv
import hashlib
import json
import tempfile
import unittest
from datetime import date, timedelta
from functools import lru_cache
from pathlib import Path
from unittest import mock
from urllib.parse import parse_qs, urlsplit

import numpy as np

import reentrenamiento as R

ROOT = Path(__file__).resolve().parent
CORTE_PRODUCCION = date(2026, 11, 1)
FIN_F2 = date(2026, 12, 3)


def bytes_modelo(ruta):
    """Bytes de un trees.model con los fines de línea normalizados a \\n.

    El núcleo de LightGBM escribe los árboles y los parámetros igual en cualquier sistema, pero la API
    de Python agrega al final la línea «pandas_categorical» en modo texto: en Windows termina en \\r\\n
    y en Linux (Docker, GitHub Actions) en \\n. models/trees.model se generó en Windows, así que el
    resto del archivo se compara byte a byte sin ese detalle de plataforma."""
    return Path(ruta).read_bytes().replace(b"\r\n", b"\n")


@lru_cache(maxsize=None)
def filas_historico():
    return tuple(R.leer_filas(ROOT / "historico.csv"))


@lru_cache(maxsize=None)
def serie_historico():
    return R.serie(filas_historico())


@lru_cache(maxsize=None)
def pares_y_matriz():
    S = serie_historico()
    pr = R.pares(S.n)
    x, y = R.matriz_arboles(S, pr)
    return pr, x, y


ELASTICNET_AUDITADO = "entrenamiento/candidatos/elasticnet/elasticnet_prueba.json"


@lru_cache(maxsize=None)
def operativo_repo():
    """Artefactos del repositorio. Las tres familias de producción terminan el 31/10; para que el
    ElasticNet sea comparable se usa el auditado en la prueba de F2c (también hasta el 31/10) y no
    models/elasticnet.json, que se reajustó con todo el histórico."""
    return dict(R.cargar_artefactos(ROOT), ElasticNet=leer_json(ELASTICNET_AUDITADO))


@lru_cache(maxsize=None)
def datos_en():
    return R.datos_elasticnet(serie_historico(), pares_y_matriz()[0])


def feriados_repo():
    return json.loads((ROOT / "models" / "feriados.json").read_text(encoding="utf8"))


def leer_json(ruta):
    return json.loads((ROOT / ruta).read_text(encoding="utf8"))


# ----------------------------------------------------------------------------- 1. reproducción
class ReproduccionProduccion(unittest.TestCase):
    """Con corte 2026-11-01 el núcleo da los artefactos que están en el repositorio."""

    @classmethod
    def setUpClass(cls):
        cls.S = serie_historico()
        cls.c = R.indice(CORTE_PRODUCCION)

    def test_serie_acepta_historico(self):
        self.assertEqual(self.S.n, 8808)
        self.assertEqual(self.c, 8040)
        self.assertEqual(self.S.fechas[0], "2025-12-01")
        self.assertEqual(self.S.fechas[-1], "2026-12-02")
        self.assertEqual(self.S.climate.shape, (4, 8808))
        self.assertTrue(np.isnan(self.S.week[:672]).all())
        self.assertTrue(np.isfinite(self.S.week[672:]).all())
        i = 5000
        self.assertEqual(self.S.week[i], np.median([self.S.actual[i - l] for l in (168, 336, 504, 672)]))
        self.assertEqual(len(self.S.sha256), 64)

    def test_ridge_hoy_igual_a_weights_json(self):
        w = np.array(R.entrenar_ridge_hoy(self.S, self.c))
        prod = np.array(leer_json("weights.json"))
        self.assertEqual(w.shape, prod.shape)
        self.assertLessEqual(np.max(np.abs(w - prod)), 1e-12)

    def test_ridge_hoy_detecta_otro_corte(self):
        # Prueba de control: un corte un día antes ya no reproduce los pesos.
        w = np.array(R.entrenar_ridge_hoy(self.S, self.c - 24))
        self.assertGreater(np.max(np.abs(w - np.array(leer_json("weights.json")))), 1e-6)

    def test_ridge_manana_igual_a_next_weights_json(self):
        nw = R.entrenar_ridge_manana(self.S, self.c)
        prod = leer_json("next_weights.json")
        self.assertEqual(nw["group"], prod["group"])
        self.assertEqual(nw["trained_through"], prod["trained_through"])
        self.assertEqual(list(nw["weights"]), list(prod["weights"]))
        dif = max(np.max(np.abs(np.array(nw["weights"][k]) - np.array(v))) for k, v in prod["weights"].items())
        self.assertLessEqual(dif, 1e-12)

    def test_sarimax_igual_a_config(self):
        sx = R.entrenar_sarimax(self.S, self.c)
        prod = leer_json("models/config.json")["seasonal"]
        self.assertEqual(set(sx), {"program", "median"})
        for modo in ("program", "median"):
            self.assertEqual(len(sx[modo]["beta"]), len(prod[modo]["beta"]))
            self.assertLessEqual(np.max(np.abs(np.array(sx[modo]["beta"]) - prod[modo]["beta"])), 1e-9)
            self.assertLessEqual(abs(sx[modo]["u"] - prod[modo]["u"]), 1e-9)
            self.assertLessEqual(abs(sx[modo]["v"] - prod[modo]["v"]), 1e-9)

    def test_lightgbm_byte_a_byte(self):
        booster = R.entrenar_lightgbm(self.S, self.c)
        with tempfile.TemporaryDirectory() as d:
            ruta = Path(d) / "trees.model"
            booster.save_model(str(ruta))
            self.assertEqual(bytes_modelo(ruta), bytes_modelo(ROOT / "models" / "trees.model"))

    def test_lightgbm_independiente_de_las_horas_posteriores(self):
        # Con la serie recortada al corte (pares de otro tamaño) el modelo es el mismo.
        pr, x, y = pares_y_matriz()
        b1 = R.entrenar_lightgbm(self.S, self.c, pr, x, y)
        b2 = R.entrenar_lightgbm(R.cortar(self.S, self.c), self.c)
        self.assertEqual(b1.model_to_string(), b2.model_to_string())

    def comparar_elasticnet(self, doc, ref):
        """Mismos modelos salvo el redondeo del álgebra (hilos de BLAS): 1e-8 en cada coeficiente."""
        self.assertEqual(doc["configuracion"], ref["configuracion"])
        self.assertEqual((doc["variables"], doc["entrenado_hasta"]), (ref["variables"], ref["entrenado_hasta"]))
        for k in ("hoy", "manana"):
            self.assertEqual(list(doc[k]), list(ref[k]))
            for lead, m in doc[k].items():
                r = ref[k][lead]
                np.testing.assert_allclose(m["media"], r["media"], rtol=0, atol=1e-9)
                np.testing.assert_allclose(m["escala"], r["escala"], rtol=0, atol=1e-9)
                self.assertAlmostEqual(m["intercepto"], r["intercepto"], delta=1e-12)
                a = {(t[0], t[1]): t[4] for t in m["terminos"]}
                b = {(t[0], t[1]): t[4] for t in r["terminos"]}
                self.assertLessEqual(max(abs(a.get(c, 0.0) - b.get(c, 0.0)) for c in set(a) | set(b)), 1e-8)

    def test_elasticnet_igual_al_auditado_y_al_del_servicio(self):
        pr, de = pares_y_matriz()[0], datos_en()
        # Corte 2026-11-01: el modelo evaluado en la prueba de F2c. Todo el histórico: el del servicio.
        self.comparar_elasticnet(R.entrenar_elasticnet(self.S, self.c, pr, de), leer_json(ELASTICNET_AUDITADO))
        self.comparar_elasticnet(R.entrenar_elasticnet(self.S, self.S.n, pr, de), leer_json("models/elasticnet.json"))
        self.assertEqual(leer_json("entrenamiento/resultados/elasticnet.json")["elegido"], R.ELASTICNET)

    def test_elasticnet_independiente_de_las_horas_posteriores(self):
        completo = R.entrenar_elasticnet(self.S, self.c, pares_y_matriz()[0], datos_en())
        recortado = R.entrenar_elasticnet(R.cortar(self.S, self.c), self.c)
        self.assertEqual(completo, recortado)

    def test_elasticnet_byte_a_byte_con_cualquier_numero_de_hilos(self):
        # La huella del candidato incluye el sha256 de sus bytes: un reintento en un contenedor con otro
        # límite de CPU debe dar el mismo archivo (con varios hilos de BLAS cambiaba en el decimal 15).
        from threadpoolctl import threadpool_limits
        pr, de = pares_y_matriz()[0], datos_en()
        huellas = set()
        for hilos in (None, 1, 3):
            with threadpool_limits(hilos):
                doc = R.entrenar_elasticnet(self.S, self.c, pr, de)
            huellas.add(hashlib.sha256(json.dumps(doc, ensure_ascii=False, separators=(",", ":")).encode()).hexdigest())
        self.assertEqual(len(huellas), 1)

    def test_elasticnet_escribir_y_cargar(self):
        import elastic_net
        art = dict(R.cargar_artefactos(ROOT), ElasticNet=leer_json(ELASTICNET_AUDITADO))
        with tempfile.TemporaryDirectory() as d:
            R.escribir_artefactos(art, Path(d) / "con")
            self.assertEqual(R.cargar_artefactos(Path(d) / "con")["ElasticNet"], art["ElasticNet"])
            self.assertEqual(elastic_net.pesos_de(Path(d) / "con"), art["ElasticNet"])    # lo lee el servicio
            R.escribir_artefactos(dict(art, ElasticNet=None), Path(d) / "sin")            # release anterior a F2c
            self.assertFalse((Path(d) / "sin" / "models" / "elasticnet.json").exists())
            self.assertIsNone(R.cargar_artefactos(Path(d) / "sin")["ElasticNet"])

    def test_calendario_horas(self):
        fer = feriados_repo()
        cal = R.calendario_horas(R.cortar(self.S, self.c), fer)
        prod = leer_json("models/config.json")["holiday_hours"]
        ultimo = (CORTE_PRODUCCION - R.EPOCH).days
        self.assertEqual({k: v for k, v in cal.items() if int(k) <= ultimo}, prod)
        futuros = {str((date.fromisoformat(d) - R.EPOCH).days): h for d, h in fer["dias"].items()
                   if (date.fromisoformat(d) - R.EPOCH).days > ultimo}
        self.assertEqual({k: v for k, v in cal.items() if int(k) > ultimo}, futuros)
        self.assertEqual(cal["388"], 12)   # 2026-12-24 desde las 12 h
        self.assertEqual(cal["396"], 0)    # 2027-01-01
        self.assertEqual(list(cal), sorted(cal, key=int))

    def test_calendario_con_feriado_incoherente(self):
        fer = {"dias": {"2025-12-24": 0}}   # el histórico lo marca desde las 12 h
        with self.assertRaises(ValueError):
            R.calendario_horas(self.S, fer)
        with self.assertRaises(ValueError):   # feriado que el histórico no marca
            R.calendario_horas(self.S, {"dias": {"2026-03-02": 0}})

    def test_escribir_y_cargar_artefactos(self):
        import engine
        import horizon
        import multi_model
        pr, x, y = pares_y_matriz()
        art = R.artefactos(self.S, self.c, feriados_repo(), pr, x, y)
        self.assertEqual(art["config"]["valid_from_hour"], 8040)
        self.assertEqual(art["config"]["winner"], "LightGBM")
        self.addCleanup(multi_model.bundle.cache_clear)
        with tempfile.TemporaryDirectory() as d:
            carpeta = Path(d)
            R.escribir_artefactos(art, carpeta)
            self.assertEqual(bytes_modelo(carpeta / "models" / "trees.model"),
                             bytes_modelo(ROOT / "models" / "trees.model"))
            self.assertNotIn(b"\n ", (carpeta / "models" / "config.json").read_bytes())
            self.assertEqual(engine.load_weights(carpeta), art["Ridge"]["weights.json"])
            self.assertEqual(horizon.load_next(carpeta), art["Ridge"]["next_weights.json"])
            spec, modelo = multi_model.bundle(carpeta)
            self.assertEqual(spec["holiday_hours"], art["config"]["holiday_hours"])
            vuelta = R.cargar_artefactos(carpeta)
            self.assertEqual(vuelta["config"], json.loads(json.dumps(art["config"])))
            self.assertEqual(vuelta["LightGBM"]["booster"].model_to_string(),
                             art["LightGBM"]["booster"].model_to_string())


# ----------------------------------------------------------------------------- 2. MAE publicados
class EvaluacionBloquePruebaF2(unittest.TestCase):
    """Los artefactos del repo evaluados con el núcleo reproducen los MAE de F2 (benchmark_mlflow.json)."""

    @classmethod
    def setUpClass(cls):
        cls.S = serie_historico()
        cls.pr, cls.x, _ = pares_y_matriz()
        cls.masks = cls.pr.scope_masks()
        B, E = R.indice(CORTE_PRODUCCION), R.indice(FIN_F2)
        cls.assert_be = (B, E)
        cls.sel = (cls.pr.origin >= B) & (cls.pr.origin < E - 24)
        cls.err = R.errores(operativo_repo(), cls.S, cls.pr, cls.sel, cls.x)
        cls.ref = leer_json("models/benchmark_mlflow.json")["modelos"]

    def comprobar(self, familia, escenarios):
        m = R.metricas(self.err[familia], self.masks, self.sel)
        for s in escenarios:
            with self.subTest(familia=familia, escenario=s):
                ref = self.ref[familia]["metricas"][f"prueba.mae_mw.{s}"]
                self.assertEqual(m[s]["n"], self.ref[familia]["metricas"][f"prueba.n.{s}"])
                self.assertAlmostEqual(m[s]["mae"], ref, delta=0.01)

    def test_indices(self):
        self.assertEqual(self.assert_be, (8040, 8808))

    def test_ridge(self):
        self.comprobar("Ridge", ("siguiente", "hoy", "manana_programa"))
        self.assertTrue(np.isnan(self.err["Ridge"][self.masks["manana_preliminar"]]).all())

    def test_sarimax(self):
        self.comprobar("SARIMAX", R.ESCENARIOS)

    def test_lightgbm(self):
        self.comprobar("LightGBM", R.ESCENARIOS)

    def test_elasticnet(self):
        # Los MAE de F2c (entrenamiento/resultados/elasticnet.json) con el modelo auditado en la prueba.
        ref = leer_json("entrenamiento/resultados/elasticnet.json")["metricas"]["prueba"]
        m = R.metricas(self.err["ElasticNet"], self.masks, self.sel)
        for s in R.ELASTICNET_ESCENARIOS:
            self.assertEqual(m[s]["n"], ref[s]["n"])
            self.assertAlmostEqual(m[s]["mae"], ref[s]["mae"], places=4)
        self.assertTrue(np.isnan(self.err["ElasticNet"][self.masks["manana_preliminar"]]).all())
        sin = R.errores(dict(operativo_repo(), ElasticNet=None), self.S, self.pr, self.sel, self.x)
        self.assertTrue(np.isnan(sin["ElasticNet"]).all())      # release sin ElasticNet: nada que comparar

    def test_elasticnet_igual_a_la_inferencia_del_servicio(self):
        import elastic_net
        S, pr = self.S, self.pr
        doc = operativo_repo()["ElasticNet"]
        filas = filas_historico()
        o = R.indice(date(2026, 11, 20)) + 9
        estado = dict(date="2026-11-20", previous=filas[o - 10], readings=[filas[i] for i in range(o - 9, o)],
                      program=[filas[i]["program"] for i in range(o - 9, o + 15)])
        plan = dict(version="V1", program=[filas[i]["program"] for i in range(o + 15, o + 39)])
        curva = elastic_net.curva(estado, 9, plan, lambda i: (filas[i]["actual"], filas[i]["program"]), doc,
                                  elastic_net.feriados())
        pred = R.predecir_elasticnet(doc, S, pr, pr.origin == o)
        mismos = (pr.origin == o) & pr.plan
        orden = np.argsort(pr.target[mismos])
        self.assertEqual(len(curva), 39)
        self.assertEqual(list(pred[mismos][orden]), curva)
        self.assertTrue(np.isnan(pred[~mismos]).all())

    def test_resultados_entrenamiento(self):
        # Los mismos MAE que entrenamiento/resultados (4 decimales redondeados).
        sar = json.loads((ROOT / "entrenamiento/resultados/sarimax.json").read_text(encoding="utf8"))
        m = R.metricas(self.err["SARIMAX"], self.masks, self.sel)
        for s, v in sar["reproduccion"]["mae_prueba_vs_referencia"].items():
            self.assertAlmostEqual(m[s]["mae"], v["reproducido"], delta=0.01)

    def test_fuera_de_sel_es_nan(self):
        for f in R.FAMILIAS:
            self.assertTrue(np.isnan(self.err[f][~self.sel]).all())

    def test_ridge_igual_a_engine_predict(self):
        # Una emisión concreta comparada con engine.predict / horizon.issue_next.
        import engine
        import horizon
        S, pr = self.S, self.pr
        op = operativo_repo()["Ridge"]
        o = R.indice(date(2026, 11, 20)) + 9
        filas = filas_historico()
        hoy = [filas[i] for i in range(o - 9, o + 15)]
        curva = engine.predict(op["weights.json"], filas[o - 1], [r["program"] for r in hoy], 9)
        pred = R.predecir_ridge(op, S, pr, pr.origin == o)
        mismos = (pr.origin == o) & pr.plan & (pr.target // 24 == o // 24)
        orden = np.argsort(pr.target[mismos])
        self.assertEqual(list(pred[mismos][orden]), curva)
        estado = dict(date="2026-11-20", readings=[filas[i] for i in range(o - 9, o)], previous=filas[o - 10],
                      next_issues=[])
        plan = dict(version="V1", program=[filas[i]["program"] for i in range(o + 15, o + 39)])
        horizon.issue_next(estado, 9, op["next_weights.json"], plan, "x")
        man = (pr.origin == o) & pr.plan & (pr.target // 24 == o // 24 + 1)
        orden = np.argsort(pr.target[man])
        self.assertEqual(list(pred[man][orden]), estado["next_issues"][0]["corrected"])


# ----------------------------------------------------------------------------- 3. evaluar / reentrenar
class EvaluarYReentrenar(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls.S = serie_historico()
        cls.informe, cls.art = R.reentrenar(cls.S, date(2026, 12, 1), operativo_repo(), feriados_repo())

    def test_informe_json(self):
        texto = json.dumps(self.informe, allow_nan=False, ensure_ascii=False)
        inf = json.loads(texto)
        self.assertEqual(inf["ventana"]["B"], R.indice(date(2026, 11, 17)))
        self.assertEqual(inf["ventana"]["E"], R.indice(date(2026, 12, 1)))
        self.assertEqual(inf["n"], {"siguiente": 13 * 24, "hoy": 13 * 300, "manana_programa": 13 * 576,
                                    "manana_preliminar": 13 * 576})
        self.assertEqual(inf["corte"], "2026-12-01")
        self.assertEqual(inf["fin_entrenamiento"], "2026-11-30")
        self.assertEqual(inf["horas"], R.indice(date(2026, 12, 1)))
        self.assertEqual(inf["sha256_datos"], R.cortar(self.S, inf["horas"]).sha256)
        self.assertNotEqual(inf["sha256_datos"], self.S.sha256)
        self.assertFalse(inf["avisos"]["operativo_en_muestra"])   # el operativo termina el 31/10
        self.assertEqual(set(inf["decisiones"]), set(R.FAMILIAS))
        for f in R.FAMILIAS:
            self.assertEqual(list(inf["familias"][f]["escenarios"]), list(R.EVALUADOS[f]))

    def test_decisiones_siguen_la_regla(self):
        for f in R.FAMILIAS:
            esc = self.informe["familias"][f]["escenarios"]
            esperado = all(esc[s]["mae_candidato"] <= esc[s]["mae_operativo"] for s in R.PRINCIPALES[f]) and \
                not any(esc[s]["dm_p"] < R.ALFA_DM and esc[s]["dm_diferencia"] > 0 for s in R.EVALUADOS[f])
            self.assertEqual(self.informe["decisiones"][f], "apto" if esperado else "no_apto")
            self.assertEqual(self.informe["familias"][f]["decision"], self.informe["decisiones"][f])
        par = self.informe["decisiones"]["SARIMAX"] == self.informe["decisiones"]["LightGBM"] == "apto"
        self.assertEqual(self.informe["decision_par"], "apto" if par else "no_apto")

    def test_metricas_del_operativo_coinciden_con_evaluacion_directa(self):
        S = R.cortar(self.S, R.indice(date(2026, 12, 1)))
        pr = R.pares(S.n)
        sel = (pr.origin >= self.informe["ventana"]["B"]) & (pr.origin < S.n - 24)
        err = R.errores(operativo_repo(), S, pr, sel)
        m = R.metricas(err["LightGBM"], pr.scope_masks(), sel)
        esc = self.informe["familias"]["LightGBM"]["escenarios"]
        for s in R.ESCENARIOS:
            self.assertAlmostEqual(esc[s]["mae_operativo"], m[s]["mae"], places=9)

    def test_artefacto_final_usa_todos_los_datos(self):
        E = R.indice(date(2026, 12, 1))
        self.assertEqual(self.art["config"]["valid_from_hour"], E)
        self.assertEqual(self.art["Ridge"]["next_weights.json"]["trained_through"], "2026-11-30")
        self.assertEqual(self.art["Ridge"]["weights.json"], R.entrenar_ridge_hoy(self.S, E))
        self.assertEqual(self.art["config"]["holiday_hours"]["388"], 12)
        self.assertNotEqual(self.art["Ridge"]["weights.json"], operativo_repo()["Ridge"]["weights.json"])
        en = self.art["ElasticNet"]
        self.assertEqual((en["entrenado_hasta"], en["origen"], en["rol"]), ("2026-11-30", "reentrenamiento", "comparador"))
        self.assertEqual(en["datos_sha256"], self.informe["sha256_datos"])
        self.assertEqual({k: (v["l1_ratio"], v["alpha"]) for k, v in en["configuracion"].items()},
                         {k: (v["l1_ratio"], v["alpha"]) for k, v in R.ELASTICNET.items()})
        self.assertEqual((list(en["hoy"]), list(en["manana"])),
                         ([str(l) for l in range(1, 25)], [str(l) for l in range(2, 49)]))

    def test_elasticnet_vs_oficial_con_los_mismos_datos(self):
        """El informe compara el ElasticNet y la Ridge de evaluación (los dos con objetivos < B) en la ventana."""
        S = R.cortar(self.S, R.indice(date(2026, 12, 1)))
        pr = R.pares(S.n)
        B = self.informe["ventana"]["B"]
        sel = (pr.origin >= B) & (pr.origin < S.n - 24)
        masks = pr.scope_masks()
        real = S.actual[pr.target]
        ridge = R.predecir_ridge({"weights.json": R.entrenar_ridge_hoy(S, B),
                                  "next_weights.json": R.entrenar_ridge_manana(S, B)}, S, pr, sel) - real
        elastic = R.predecir_elasticnet(R.entrenar_elasticnet(S, B), S, pr, sel) - real
        bloque = self.informe["elasticnet_vs_oficial"]["escenarios"]
        self.assertEqual(list(bloque), list(R.ELASTICNET_ESCENARIOS))
        for s in R.ELASTICNET_ESCENARIOS:
            m = masks[s] & sel
            self.assertEqual(bloque[s]["n"], int(m.sum()))
            self.assertAlmostEqual(bloque[s]["mae_ridge"], np.abs(ridge[m]).mean(), places=9)
            self.assertAlmostEqual(bloque[s]["mae_elasticnet"], np.abs(elastic[m]).mean(), delta=0.01)
            self.assertEqual(bloque[s]["mae_ridge"], self.informe["familias"]["Ridge"]["escenarios"][s]["mae_candidato"])
            self.assertEqual(bloque[s]["mae_elasticnet"],
                             self.informe["familias"]["ElasticNet"]["escenarios"][s]["mae_candidato"])
            self.assertTrue(0 <= bloque[s]["dm_p"] <= 1)

    def test_operativo_igual_al_candidato_es_apto(self):
        # Si el operativo es el mismo modelo que el candidato de evaluación: diferencias nulas, p = 1, apto.
        corte = date(2026, 12, 1)
        B = R.indice(corte - timedelta(days=R.VENTANA_EVALUACION))
        mismo = R.artefactos(self.S, B, feriados_repo())
        inf = R.evaluar(self.S, corte, mismo, feriados=feriados_repo())
        self.assertEqual(inf["decisiones"], {f: "apto" for f in R.FAMILIAS})
        self.assertEqual(inf["decision_par"], "apto")
        for f in R.FAMILIAS:
            for s, v in inf["familias"][f]["escenarios"].items():
                self.assertEqual(v["diferencia_mae"], 0.0)
                self.assertEqual(v["dm_p"], 1.0)
        self.assertFalse(inf["avisos"]["operativo_en_muestra"])

    def test_operativo_en_muestra(self):
        en_muestra = R.artefactos(self.S, R.indice(date(2026, 11, 24)), feriados_repo())
        inf = R.evaluar(self.S, date(2026, 12, 1), en_muestra, feriados=feriados_repo())
        self.assertTrue(inf["avisos"]["operativo_en_muestra"])
        self.assertEqual(inf["avisos"]["operativo_en_muestra_por_familia"],
                         {"Ridge": True, "SARIMAX": True, "LightGBM": True, "ElasticNet": True})
        # models/elasticnet.json se reajustó con todo el histórico: como operativo también queda en muestra.
        del_servicio = dict(operativo_repo(), ElasticNet=leer_json("models/elasticnet.json"))
        inf = R.evaluar(self.S, date(2026, 12, 1), del_servicio, feriados=feriados_repo())
        self.assertEqual(inf["avisos"]["operativo_en_muestra_por_familia"],
                         {"Ridge": False, "SARIMAX": False, "LightGBM": False, "ElasticNet": True})

    def test_faltan_datos(self):
        with self.assertRaises(ValueError):
            R.evaluar(self.S, date(2026, 12, 5), operativo_repo())


class ReglaDeDecision(unittest.TestCase):
    """La regla §3.4 con errores sintéticos (14 jornadas de emisión, 4 escenarios)."""

    @classmethod
    def setUpClass(cls):
        rng = np.random.default_rng(7)
        dias, por_dia = 14, 40
        cls.origin = np.repeat(np.arange(dias) * 24 + 10, por_dia)
        n = len(cls.origin)
        escenario = np.tile(np.arange(4), n // 4)
        cls.masks = {s: escenario == k for k, s in enumerate(R.ESCENARIOS)}
        cls.sel = np.ones(n, dtype=bool)
        cls.base = rng.normal(0, 40, n)

    def comparar(self, cand, oper=None):
        oper = oper or {}
        err_o = {f: oper.get(f, self.base) for f in R.FAMILIAS}
        err_c = {f: cand.get(f, err_o[f]) for f in R.FAMILIAS}
        comp = R.comparar_errores(err_c, err_o, self.origin, self.masks, self.sel)
        return comp, R.decidir(comp)

    def peor_en(self, escenario, mw):
        """|e| crece en promedio mw en ese escenario (entre 0.5·mw y 1.5·mw por par)."""
        e = self.base.copy()
        m = self.masks[escenario]
        e[m] = e[m] + np.sign(e[m]) * mw * np.random.default_rng(11).uniform(.5, 1.5, m.sum())
        return e

    def test_mejor_es_apto(self):
        comp, dec = self.comparar({f: self.base * 0.9 for f in R.FAMILIAS})
        self.assertEqual(dec["decisiones"], {f: "apto" for f in R.FAMILIAS})
        self.assertEqual(dec["decision_par"], "apto")
        self.assertLess(comp["Ridge"]["hoy"]["dm_diferencia"], 0)
        self.assertLess(comp["Ridge"]["hoy"]["dm_p"], R.ALFA_DM)   # mejor y significativo: sigue apto

    def test_peor_en_principal_es_no_apto(self):
        _, dec = self.comparar({"Ridge": self.peor_en("hoy", 0.01)})
        self.assertEqual(dec["decisiones"]["Ridge"], "no_apto")
        self.assertEqual(dec["decisiones"]["SARIMAX"], "apto")

    def test_ridge_ignora_preliminar(self):
        _, dec = self.comparar({"Ridge": self.peor_en("manana_preliminar", 30)})
        self.assertEqual(dec["decisiones"]["Ridge"], "apto")

    def test_significativamente_peor_en_no_principal(self):
        # SARIMAX mejora su principal (preliminar) pero empeora mucho «siguiente»: no apto.
        e = self.peor_en("siguiente", 8)
        m = self.masks["manana_preliminar"]
        e[m] = self.base[m] * 0.9
        comp, dec = self.comparar({"SARIMAX": e})
        self.assertLess(comp["SARIMAX"]["siguiente"]["dm_p"], R.ALFA_DM)
        self.assertGreater(comp["SARIMAX"]["siguiente"]["dm_diferencia"], 0)
        self.assertLess(comp["SARIMAX"]["manana_preliminar"]["diferencia_mae"], 0)
        self.assertEqual(dec["decisiones"]["SARIMAX"], "no_apto")
        self.assertEqual(dec["decision_par"], "no_apto")

    def test_peor_no_significativo_en_no_principal(self):
        rng = np.random.default_rng(3)
        e = self.base.copy()
        m = self.masks["hoy"]
        e[m] = e[m] * (1 + rng.uniform(-.2, .2, m.sum()))   # |e| sube o baja sin dirección
        m2 = self.masks["manana_programa"]
        e[m2] = self.base[m2] * 0.95
        comp, dec = self.comparar({"LightGBM": e})
        self.assertGreater(comp["LightGBM"]["hoy"]["dm_p"], R.ALFA_DM)
        self.assertEqual(dec["decisiones"]["LightGBM"], "apto")

    def test_par_requiere_ambos(self):
        _, dec = self.comparar({"SARIMAX": self.base * 0.9, "LightGBM": self.peor_en("manana_programa", 1)})
        self.assertEqual(dec["decisiones"]["SARIMAX"], "apto")
        self.assertEqual(dec["decisiones"]["LightGBM"], "no_apto")
        self.assertEqual(dec["decision_par"], "no_apto")

    def test_diebold_mariano_signo_y_nulo(self):
        d, est, p = R.diebold_mariano(self.base * 0.5, self.base, self.origin)
        self.assertLess(d, 0)
        self.assertLess(est, 0)
        self.assertLess(p, 0.05)
        self.assertEqual(R.diebold_mariano(self.base, self.base, self.origin), (0.0, 0.0, 1.0))
        # Peor por una constante en todas las jornadas (varianza nula): significativo, no p = 1.
        d, est, p = R.diebold_mariano(np.abs(self.base) + 5, self.base, self.origin)
        self.assertAlmostEqual(d, 5.0, places=9)
        self.assertEqual(p, 0.0)


class VentanaMinimaYPocasJornadas(unittest.TestCase):
    """evaluar exige ventana >= VENTANA_MINIMA y la DM sin jornadas suficientes no da evidencia."""

    def test_constantes_coherentes(self):
        # ventana − 1 jornadas de emisión (se excluye la última) deben superar 2·lags + 1 = 5.
        self.assertEqual(R.VENTANA_MINIMA, 8)
        self.assertGreater(R.VENTANA_MINIMA - 1, 2 * 2 + 1)
        self.assertGreaterEqual(R.VENTANA_EVALUACION, R.VENTANA_MINIMA)

    def test_ventana_menor_a_la_minima_se_rechaza(self):
        S = serie_historico()
        for ventana in (R.VENTANA_MINIMA - 1, 2, 1, 0, -3):
            with self.subTest(ventana=ventana), self.assertRaises(ValueError) as ctx:
                R.evaluar(S, date(2026, 12, 1), operativo_repo(), ventana=ventana)
            self.assertIn(str(R.VENTANA_MINIMA), str(ctx.exception))

    def test_ventana_corta_se_rechaza_antes_que_faltan_datos(self):
        with self.assertRaises(ValueError) as ctx:
            R.evaluar(serie_historico(), date(2030, 1, 1), operativo_repo(), ventana=R.VENTANA_MINIMA - 1)
        self.assertIn("ventana", str(ctx.exception))
        self.assertNotIn("Faltan datos", str(ctx.exception))

    def test_ventana_minima_pasa_la_guarda(self):
        class Centinela(Exception):
            pass
        with mock.patch.object(R, "cortar", side_effect=Centinela):
            with self.assertRaises(Centinela):
                R.evaluar(serie_historico(), date(2026, 12, 1), operativo_repo(), ventana=R.VENTANA_MINIMA)

    @staticmethod
    def jornadas(T, por_dia=12, semilla=5):
        rng = np.random.default_rng(semilla)
        origin = np.repeat(np.arange(T) * 24 + 7, por_dia)
        return origin, rng.normal(0, 30, len(origin))

    def test_dm_sin_jornadas_suficientes_es_nan(self):
        for lags, T in ((2, 1), (2, 2), (2, 5), (1, 3), (0, 1)):
            with self.subTest(lags=lags, T=T):
                origin, e = self.jornadas(T)
                peor = np.abs(e) + np.linspace(1, 9, len(e))
                d, est, p = R.diebold_mariano(peor, e, origin, lags=lags)
                self.assertAlmostEqual(d, float((np.abs(peor) - np.abs(e)).mean()), places=9)
                self.assertTrue(np.isnan(est))
                self.assertTrue(np.isnan(p))

    def test_dm_constante_con_pocas_jornadas_no_es_evidencia_total(self):
        # Con 5 jornadas una diferencia constante daría p = 0 por varianza nula: ahora es NaN.
        origin, e = self.jornadas(5)
        d, est, p = R.diebold_mariano(np.abs(e) + 5, e, origin)
        self.assertAlmostEqual(d, 5.0, places=9)
        self.assertTrue(np.isnan(est) and np.isnan(p))
        # Con 6 jornadas (T > 2·2 + 1) vuelve la evidencia total (varianza nula o de redondeo).
        origin, e = self.jornadas(6)
        _, est, p = R.diebold_mariano(np.abs(e) + 5, e, origin)
        self.assertGreater(est, 1e6)
        self.assertEqual(p, 0.0)

    def test_dm_con_jornadas_justas_es_finito(self):
        for lags, T in ((2, 6), (1, 4), (0, 2)):
            with self.subTest(lags=lags, T=T):
                origin, e = self.jornadas(T)
                rng = np.random.default_rng(T)
                d, est, p = R.diebold_mariano(e * rng.uniform(.5, 1.5, len(e)), e, origin, lags=lags)
                self.assertTrue(np.isfinite(est))
                self.assertTrue(0.0 <= p <= 1.0)

    def comparar(self, T, cand):
        origin = np.repeat(np.arange(T) * 24 + 10, 40)
        n = len(origin)
        escenario = np.tile(np.arange(4), n // 4)
        masks = {s: escenario == k for k, s in enumerate(R.ESCENARIOS)}
        base = np.random.default_rng(7).normal(0, 40, n)
        err_o = {f: base for f in R.FAMILIAS}
        err_c = {f: cand(base, masks) if f == "SARIMAX" else base for f in R.FAMILIAS}
        comp = R.comparar_errores(err_c, err_o, origin, masks, np.ones(n, dtype=bool))
        return comp, R.decidir(comp)

    def test_pocas_jornadas_peor_en_no_principal_no_bloquea(self):
        # SARIMAX peor por 5 MW constantes en «siguiente» (no principal) y mejor en su principal.
        def cand(base, masks):
            e = base.copy()
            m = masks["siguiente"]
            e[m] = np.sign(e[m]) * (np.abs(e[m]) + 5)
            e[masks["manana_preliminar"]] *= 0.9
            return e
        comp, dec = self.comparar(5, cand)
        json.dumps(comp, allow_nan=False)                       # NaN -> None
        esc = comp["SARIMAX"]["siguiente"]
        self.assertAlmostEqual(esc["dm_diferencia"], 5.0, places=9)
        self.assertIsNone(esc["dm_estadistico"])
        self.assertIsNone(esc["dm_p"])
        self.assertEqual(dec["decisiones"]["SARIMAX"], "apto")   # sin evidencia: no cuenta como peor
        # Con 14 jornadas la misma diferencia constante sí es significativamente peor.
        comp, dec = self.comparar(14, cand)
        self.assertEqual(comp["SARIMAX"]["siguiente"]["dm_p"], 0.0)
        self.assertEqual(dec["decisiones"]["SARIMAX"], "no_apto")

    def test_pocas_jornadas_peor_en_principal_sigue_no_apto(self):
        # La regla del MAE en los escenarios principales no depende de la DM.
        def cand(base, masks):
            e = base.copy()
            m = masks["manana_preliminar"]
            e[m] = np.sign(e[m]) * (np.abs(e[m]) + 0.01)
            return e
        comp, dec = self.comparar(3, cand)
        self.assertIsNone(comp["SARIMAX"]["manana_preliminar"]["dm_p"])
        self.assertEqual(dec["decisiones"]["SARIMAX"], "no_apto")
        self.assertEqual(dec["decision_par"], "no_apto")


# ----------------------------------------------------------------------------- 4. ampliación
def filas_dia(d, base=1500.0):
    return [{"date": d.isoformat(), "hour": h, "program": base + h, "actual": base + h - 5,
             "temperature": 20.0, "cloud": 50.0, "radiation": 0.0, "wind": 2.0, "es_feriado": 0}
            for h in range(24)]


class Ampliar(unittest.TestCase):

    def fuentes(self, pd=None, programa=None, clima=None):
        self.llamadas = []

        def fuente_pd(d):
            self.llamadas.append(("pd", d))
            return pd(d) if pd else [1000.0 + d.day + h / 10 for h in range(24)]

        def fuente_programa(d):
            self.llamadas.append(("programa", d))
            return programa(d) if programa else [1100.0 + h for h in range(24)]

        def fuente_clima(d):
            self.llamadas.append(("clima", d))
            return clima(d) if clima else [(20.0 + h, 40.0, 10.0 * h, 3.0) for h in range(24)]
        return fuente_pd, fuente_programa, fuente_clima

    def test_dias_a_ampliar(self):
        self.assertEqual(R.dias_a_ampliar(date(2026, 12, 2), date(2026, 12, 5)),
                         [date(2026, 12, 3), date(2026, 12, 4)])
        self.assertEqual(R.dias_a_ampliar(date(2026, 12, 2), date(2026, 12, 3)), [])

    def test_columnas_valores_y_feriado(self):
        base = filas_dia(date(2026, 12, 2))
        nuevas = R.ampliar(base, date(2026, 12, 5), date(2026, 12, 15), *self.fuentes(),
                           {"dias": {"2026-12-04": 12}})
        self.assertEqual(len(nuevas), 48)
        for r in nuevas:
            self.assertEqual(tuple(r), R.COLUMNAS)
        self.assertEqual([r["date"] for r in nuevas[::24]], ["2026-12-03", "2026-12-04"])
        self.assertEqual([r["hour"] for r in nuevas[:24]], list(range(24)))
        self.assertEqual(nuevas[5]["actual"], 1003.5)
        self.assertEqual(nuevas[5]["program"], 1105.0)
        self.assertEqual((nuevas[5]["temperature"], nuevas[5]["radiation"]), (25.0, 50.0))
        self.assertEqual([r["es_feriado"] for r in nuevas[:24]], [0] * 24)
        self.assertEqual([r["es_feriado"] for r in nuevas[24:]], [0] * 12 + [1] * 12)
        # Acepta también el dict de feriados sin envoltorio y clima por hora como dict.
        dic = R.ampliar(base, date(2026, 12, 4), date(2026, 12, 15),
                        *self.fuentes(clima=lambda d: {h: dict(zip(R.WEATHER, (1, 2, 3, 4)))
                                                       for h in range(24)}), {"2026-12-03": 0})
        self.assertEqual([r["es_feriado"] for r in dic], [1] * 24)
        self.assertEqual((dic[0]["temperature"], dic[0]["wind"]), (1.0, 4.0))

    def test_dia_no_firme_es_pendiente(self):
        base = filas_dia(date(2026, 12, 2))
        with self.assertRaises(R.Pendiente) as ctx:
            R.ampliar(base, date(2026, 12, 6), date(2026, 12, 15), *self.fuentes(), {})
        self.assertEqual(ctx.exception.faltan, ["posdespacho firme de 2026-12-05"])
        self.assertNotIn(("pd", date(2026, 12, 5)), self.llamadas)   # no se consulta lo que no es firme
        # El límite: 2026-12-04 es firme el 2026-12-15 (D <= hoy − 11).
        self.assertEqual(len(R.ampliar(base, date(2026, 12, 5), date(2026, 12, 15), *self.fuentes(), {})), 48)

    def test_pd_none_es_pendiente(self):
        base = filas_dia(date(2026, 12, 2))
        pd = lambda d: None if d == date(2026, 12, 4) else [1000.0] * 24  # noqa: E731
        with self.assertRaises(R.Pendiente) as ctx:
            R.ampliar(base, date(2026, 12, 5), date(2026, 12, 20), *self.fuentes(pd=pd), {})
        self.assertEqual(ctx.exception.faltan, ["posdespacho de 2026-12-04"])
        incompleto = lambda d: [1000.0] * 23 + [None]  # noqa: E731
        with self.assertRaises(R.Pendiente) as ctx:
            R.ampliar(base, date(2026, 12, 4), date(2026, 12, 20), *self.fuentes(pd=incompleto,
                                                                                 clima=lambda d: None), {})
        self.assertEqual(ctx.exception.faltan, ["posdespacho de 2026-12-03", "clima de 2026-12-03"])

    def test_programa_invalido(self):
        base = filas_dia(date(2026, 12, 2))
        with self.assertRaises(ValueError):
            R.ampliar(base, date(2026, 12, 4), date(2026, 12, 20),
                      *self.fuentes(programa=lambda d: [0.0] * 24), {})

    def test_unir_y_serie_con_historico(self):
        filas = list(filas_historico())
        nuevas = R.ampliar(filas, date(2026, 12, 5), date(2026, 12, 16), *self.fuentes(), feriados_repo())
        S = R.serie(R.unir(filas, nuevas))
        self.assertEqual(S.n, 8808 + 48)
        self.assertEqual(S.fechas[-1], "2026-12-04")
        self.assertEqual(S.week[-1], np.median([S.actual[S.n - 1 - l] for l in (168, 336, 504, 672)]))
        with self.assertRaises(ValueError):          # fecha repetida
            R.unir(filas, filas_dia(date(2026, 12, 2)))
        with self.assertRaises(ValueError):          # hueco
            R.unir(filas, filas_dia(date(2026, 12, 4)))
        self.assertEqual(R.recortar(filas, date(2025, 12, 3)), filas[:48])

    def test_serie_rechaza_datos_invalidos(self):
        filas = [dict(r) for r in filas_historico()[:48 * 15]]
        R.serie(filas)
        malas = [dict(r) for r in filas]
        malas[30]["program"] = 0.0
        with self.assertRaises(ValueError):
            R.serie(malas)
        with self.assertRaises(ValueError):
            R.serie(filas[:-1])                 # día incompleto
        with self.assertRaises(ValueError):
            R.serie(filas[24:])                 # no empieza en EPOCH
        malas = [dict(r) for r in filas]
        malas[40]["actual"] = float("nan")
        with self.assertRaises(ValueError):
            R.serie(malas)

    def test_huella_canonica(self):
        filas = list(filas_historico()[:24 * 40])
        S = R.serie(filas)
        self.assertEqual(S.sha256, hashlib.sha256(R.texto_csv(filas).encode()).hexdigest())
        self.assertEqual(R.cortar(serie_historico(), 24 * 40).sha256, S.sha256)
        self.assertEqual([R._fila(r) for r in filas[:3]],
                         [R._fila(r) for r in csv.DictReader(R.texto_csv(filas[:3]).splitlines())])


# ----------------------------------------------------------------------------- clima Open-Meteo
PUNTOS = json.loads((ROOT / "models" / "clima_puntos.json").read_text(encoding="utf8"))


def grillas(dia, horas=48, nulo=None, cuantas=None):
    """55 grillas sintéticas con valores distintos por punto, variable y hora."""
    t0 = date.fromisoformat(str(dia))
    tiempos = [f"{t0 + timedelta(days=k // 24)}T{k % 24:02d}:00" for k in range(horas)]
    out = []
    for i in range(cuantas or len(PUNTOS)):
        hourly = {"time": tiempos}
        for j, var in enumerate(R.VARIABLES_OPEN_METEO):
            hourly[var] = [10 * j + i * 0.37 + k * 1.13 + (k * i % 7) for k in range(horas)]
        if nulo and i == nulo[0]:
            hourly[nulo[1]][nulo[2]] = None
        out.append({"location_id": i, "utc_offset_seconds": -21600, "hourly": hourly})
    return out


class ClimaOpenMeteo(unittest.TestCase):
    D = date(2026, 12, 3)

    def get_falso(self, respuestas):
        self.urls = []

        def get(url):
            self.urls.append(url)
            r = respuestas[len(self.urls) - 1]
            if isinstance(r, Exception):
                raise r
            return json.dumps(r).encode()
        return get

    def esperado(self, gr):
        def total(var, k):
            s = 0.0
            for p, g in zip(PUNTOS, gr):
                s += p[2] * g["hourly"][var][k]
            return s
        T, N, Rd, V = R.VARIABLES_OPEN_METEO
        return [(total(T, h + 1), (total(N, h) + total(N, h + 1)) / 2, total(Rd, h + 1),
                 (total(V, h) + total(V, h + 1)) / 2) for h in range(24)]

    def test_agregacion_y_consulta(self):
        gr = grillas(self.D)
        valores = R.clima_open_meteo(self.D, self.get_falso([gr]))
        self.assertEqual(len(valores), 24)
        for h, (v, e) in enumerate(zip(valores, self.esperado(gr))):
            for a, b in zip(v, e):
                self.assertAlmostEqual(a, b, delta=0.0005, msg=f"hora {h}")
        # T y R al final del intervalo, N y V promedio: la hora 23 usa el 00:00 del día siguiente.
        self.assertNotAlmostEqual(valores[23][0], self.esperado(gr)[22][0], delta=0.5)
        self.assertEqual(len(self.urls), 1)
        partes = urlsplit(self.urls[0])
        self.assertEqual(f"{partes.scheme}://{partes.netloc}{partes.path}", R.URL_HISTORICO_PRONOSTICO)
        q = {k: v[0] for k, v in parse_qs(partes.query).items()}
        self.assertEqual(q["start_date"], "2026-12-03")
        self.assertEqual(q["end_date"], "2026-12-04")
        self.assertEqual(q["timezone"], "America/Guatemala")
        self.assertEqual(q["wind_speed_unit"], "ms")
        self.assertEqual(q["hourly"], "temperature_2m,cloud_cover,shortwave_radiation,wind_speed_10m")
        self.assertEqual(len(q["latitude"].split(",")), 55)

    def test_respaldo_archivo(self):
        gr = grillas(self.D)
        valores = R.clima_open_meteo(self.D, self.get_falso([OSError("caída"), gr]))
        self.assertEqual(len(self.urls), 2)
        self.assertTrue(self.urls[1].startswith(R.URL_ARCHIVO + "?"))
        self.assertEqual(valores, [tuple(round(x, 3) for x in e) for e in self.esperado(gr)])

    def test_incompleto_es_pendiente(self):
        casos = {
            "valor None": grillas(self.D, nulo=(3, "cloud_cover", 24)),
            "sin la hora 24": grillas(self.D, horas=24),
            "54 grillas": grillas(self.D, cuantas=54),
        }
        for nombre, gr in casos.items():
            with self.subTest(nombre), self.assertRaises(R.Pendiente) as ctx:
                R.clima_open_meteo(self.D, self.get_falso([gr, gr]))
            self.assertIn("clima de 2026-12-03", ctx.exception.faltan[0])
        with self.assertRaises(R.Pendiente):
            R.clima_open_meteo(self.D, self.get_falso([OSError("x"), OSError("y")]))

    def test_none_fuera_del_dia_no_importa(self):
        # Un None en la hora 30 (fuera de D 00:00 .. D+1 00:00) no afecta.
        gr = grillas(self.D, nulo=(0, "temperature_2m", 30))
        self.assertEqual(len(R.clima_open_meteo(self.D, self.get_falso([gr]))), 24)


if __name__ == "__main__":
    unittest.main()
