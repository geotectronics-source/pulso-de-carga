"""Pruebas del servicio de reentrenamiento (entrenador.py) y del registro de candidatos (registro_mlflow.py).

Sin red y sin la pila de Compose: el núcleo (reentrenamiento.py) se sustituye por un núcleo falso con el
mismo contrato (§3), las fuentes del AMM y del clima son falsas y el registro MLflow es local y desechable
(sqlite + artefactos en una carpeta temporal). Los artefactos de los candidatos son los reales del
repositorio (weights.json, next_weights.json, models/config.json, models/trees.model) con una vigencia
distinta, para comprobar que activate() materializa una release que el servicio carga."""
import csv
import json
import shutil
import tempfile
import threading
import unittest
from datetime import date, timedelta
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import elastic_net
import entrenador
import registro_mlflow
from registro_mlflow import FAMILIAS, NAMES, ROOT

COLUMNAS = ("date", "hour", "program", "actual", "temperature", "cloud", "radiation", "wind", "es_feriado")
VIGENCIA_CANDIDATO = 8400   # valid_from_hour del candidato (la de producción es 8040)


# ---------------------------------------------------------------------- núcleo y fuentes falsos
class PendienteFalso(Exception):
    def __init__(self, faltan):
        self.faltan = list(faltan)
        super().__init__("; ".join(self.faltan))


def _informe(decisiones, par=None, mae_cand=40.0, mae_oper=42.0):
    """Informe con la forma de reentrenamiento.evaluar (familias -> escenarios -> métricas)."""
    escenarios = {"Ridge": ("siguiente", "hoy", "manana_programa"),
                  "SARIMAX": ("siguiente", "hoy", "manana_programa", "manana_preliminar"),
                  "LightGBM": ("siguiente", "hoy", "manana_programa", "manana_preliminar")}
    familias = {f: {"escenarios": {s: dict(n=100 + i, mae_candidato=mae_cand + i, mae_operativo=mae_oper + i,
                                           diferencia_mae=mae_cand - mae_oper, dm_p=0.2 + i / 100,
                                           dm_diferencia=-1.0, sesgo_candidato=None)
                                   for i, s in enumerate(esc)},
                    "decision": decisiones.get(f, "no_apto")}
                for f, esc in escenarios.items()}
    if par is None:
        par = "apto" if decisiones.get("SARIMAX") == decisiones.get("LightGBM") == "apto" else "no_apto"
    return {"ventana": {"dias": 14, "inicio_emision": "2026-11-17"}, "n": {"hoy": 100},
            "familias": familias, "decisiones": dict(decisiones), "decision_par": par,
            "avisos": {"operativo_en_muestra": False}}


def copiar_produccion(destino, vigencia=None, ajuste_ridge=0.0):
    """Copia los artefactos de producción del repo con el layout de una release; con ``vigencia`` cambia
    valid_from_hour (simula un candidato) y con ``ajuste_ridge`` mueve un coeficiente de Ridge."""
    destino = Path(destino)
    (destino / "models").mkdir(parents=True, exist_ok=True)
    for rel in ("weights.json", "next_weights.json", "models/config.json", "models/trees.model"):
        shutil.copyfile(ROOT / rel, destino / rel)
    if vigencia is not None:
        cfg = json.loads((destino / "models" / "config.json").read_text())
        cfg["valid_from_hour"] = vigencia
        (destino / "models" / "config.json").write_text(json.dumps(cfg))
        nxt = json.loads((destino / "next_weights.json").read_text())
        nxt["trained_through"] = "2026-11-30"
        (destino / "next_weights.json").write_text(json.dumps(nxt))
    if ajuste_ridge:
        w = json.loads((destino / "weights.json").read_text())
        w[0][0] += ajuste_ridge
        (destino / "weights.json").write_text(json.dumps(w))
    return destino


class NucleoFalso:
    """Mismo contrato que reentrenamiento.py (§3) con datos de juguete."""
    COLUMNAS = COLUMNAS
    DIAS_FIRMEZA = 11
    Pendiente = PendienteFalso

    def __init__(self, decisiones=None, par=None):
        self.decisiones = decisiones or {"Ridge": "apto", "SARIMAX": "apto", "LightGBM": "apto"}
        self.par = par
        self.llamadas = []          # (corte, última fecha de la serie)
        self.entro = threading.Event()
        self.soltar = threading.Event()
        self.soltar.set()
        self.fallo = None
        self.ignorar_firmeza = False   # simula un núcleo defectuoso que entrega días aún no firmes

    @staticmethod
    def leer_filas(ruta):
        with open(ruta, encoding="utf-8-sig", newline="") as f:
            return [{c: r[c] for c in COLUMNAS} for r in csv.DictReader(f)]

    @staticmethod
    def unir(base, extra):
        fechas = {r["date"] for r in base}
        if any(r["date"] in fechas for r in extra):
            raise ValueError("fechas repetidas")
        if base and extra:
            ultimo = date.fromisoformat(base[-1]["date"])
            if date.fromisoformat(extra[0]["date"]) != ultimo + timedelta(days=1):
                raise ValueError("hueco")
        return list(base) + list(extra)

    @staticmethod
    def recortar(filas, hasta):
        return [r for r in filas if date.fromisoformat(r["date"]) < hasta]

    @staticmethod
    def serie(filas):
        return list(filas)

    def ampliar(self, filas_base, corte, hoy, fuente_pd, fuente_programa, fuente_clima, feriados):
        ultimo = max(date.fromisoformat(r["date"]) for r in filas_base)
        limite = date.max if self.ignorar_firmeza else hoy - timedelta(days=self.DIAS_FIRMEZA)
        faltan, nuevas = [], []
        d = ultimo + timedelta(days=1)
        while d < corte:
            if d > limite:
                faltan.append(f"posdespacho firme de {d}")
            else:
                pd, prog, clima = fuente_pd(d), fuente_programa(d), fuente_clima(d)
                if pd is None:
                    faltan.append(f"posdespacho de {d}")
                else:
                    primera = feriados.get(d.isoformat(), 24)
                    for h in range(24):
                        nuevas.append(dict(date=d.isoformat(), hour=h, program=prog[h], actual=pd[h],
                                           temperature=clima[h][0], cloud=clima[h][1], radiation=clima[h][2],
                                           wind=clima[h][3], es_feriado=int(h >= primera)))
            d += timedelta(days=1)
        if faltan:
            raise PendienteFalso(faltan)
        return nuevas

    @staticmethod
    def cargar_artefactos(carpeta):
        return {"config": json.loads((Path(carpeta) / "models" / "config.json").read_text())}

    def reentrenar(self, S, corte, operativo, feriados):
        self.llamadas.append((corte, S[-1]["date"] if S else None, operativo["config"]["valid_from_hour"]))
        self.entro.set()
        self.soltar.wait(30)
        if self.fallo:
            raise self.fallo
        informe = _informe(self.decisiones, self.par)
        informe.update(corte=corte.isoformat(), horas=len(S), sha256_datos="0" * 64,
                       fin_entrenamiento=(corte - timedelta(days=1)).isoformat(), ventana_dias=14)
        return informe, {"corte": corte}

    @staticmethod
    def escribir_artefactos(art, carpeta):
        copiar_produccion(carpeta, vigencia=VIGENCIA_CANDIDATO, ajuste_ridge=0.25)

    @staticmethod
    def clima_open_meteo(dia, get):
        return [(20.0 + h / 10, 50.0, 0.0, 1.0) for h in range(24)]


class FuentesFalsas:
    """Posdespacho/programa/clima por día; ``sin_pd`` = días sin posdespacho recuperado."""

    def __init__(self, sin_pd=()):
        self.sin_pd = set(sin_pd)
        self.pedidos = []

    def posdespacho(self, d):
        self.pedidos.append(d)
        return None if d in self.sin_pd else [1000.0 + d.day + h for h in range(24)]

    def programa(self, d):
        return [1100.0 + h for h in range(24)]

    def clima(self, d):
        return {h: (20.0, 50.0, 0.0, 1.5) for h in range(24)}


def _historico(ruta, desde=date(2026, 11, 25), dias=8):
    with open(ruta, "w", encoding="utf-8", newline="") as f:
        w = csv.writer(f, lineterminator="\n")
        w.writerow(COLUMNAS)
        for k in range(dias):
            d = desde + timedelta(days=k)
            for h in range(24):
                w.writerow([d.isoformat(), h, 1100.0, 1050.0, 20.0, 40.0, 0.0, 1.0, 0])
    return ruta


def _operativo(destino):
    return copiar_produccion(destino), {"fuente": "prueba"}


class Base(unittest.TestCase):
    hoy = date(2026, 12, 11)

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.tmp = Path(self._tmp.name)
        self.addCleanup(self._tmp.cleanup)
        self.nucleo = NucleoFalso()
        self.fuentes = FuentesFalsas()
        self.registros = []
        self.versiones = {"Ridge": "2"}

    def registrar(self, carpeta, informe):
        self.registros.append((Path(carpeta), informe))
        return {"run_id": "r1", "versiones": dict(self.versiones),
                "decisiones": registro_mlflow.decisiones_de(informe)}

    def entrenador(self, token="", **kw):
        return entrenador.Entrenador(self.tmp / "datos", nucleo=self.nucleo, fuentes=self.fuentes,
                                     operativo=_operativo, registrar=kw.pop("registrar", self.registrar),
                                     hoy=kw.pop("hoy", lambda: self.hoy), token=token,
                                     historico=_historico(self.tmp / "historico.csv"), **kw)


class Http(Base):
    """El servicio HTTP real (ThreadingHTTPServer) en un puerto libre de 127.0.0.1."""

    def arrancar(self, ent):
        srv = entrenador.servidor(ent, "127.0.0.1", 0)
        hilo = threading.Thread(target=srv.serve_forever, daemon=True)
        hilo.start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        self.url = f"http://127.0.0.1:{srv.server_address[1]}"
        return ent

    def pedir(self, ruta, metodo="GET", token=None):
        cab = {"X-Pulso-Token": token} if token is not None else {}
        req = Request(self.url + ruta, data=b"" if metodo == "POST" else None, method=metodo, headers=cab)
        try:
            with urlopen(req, timeout=30) as r:
                return r.status, json.loads(r.read())
        except HTTPError as e:
            with e:
                return e.code, json.loads(e.read())

    def test_salud_y_estado(self):
        self.arrancar(self.entrenador())
        self.assertEqual(self.pedir("/salud"), (200, {"estado": "ok"}))
        codigo, est = self.pedir("/estado")
        self.assertEqual(codigo, 200)
        self.assertEqual(est, {"corridas": [], "ultimo_dia_datos": "2026-12-02", "en_curso": False})
        self.assertEqual(self.pedir("/otra")[0], 404)

    def test_token(self):
        self.arrancar(self.entrenador(token="secreto"))
        ruta = "/reentrenar?motivo=manual&corte=2026-11-30"
        self.assertEqual(self.pedir(ruta, "POST")[0], 401)
        self.assertEqual(self.pedir(ruta, "POST", token="otro")[0], 401)
        self.assertEqual(self.pedir(ruta, "POST", token="sécreto")[0], 401)   # no ASCII: 401, no 500
        self.assertEqual(self.nucleo.llamadas, [])
        codigo, cuerpo = self.pedir(ruta, "POST", token="secreto")
        self.assertEqual((codigo, cuerpo["estado"]), (200, "ok"))
        self.assertEqual(len(self.nucleo.llamadas), 1)
        self.assertEqual(self.pedir("/salud"), (200, {"estado": "ok"}))   # los GET no piden token

    def test_422(self):
        self.arrancar(self.entrenador())
        for ruta in ("/reentrenar", "/reentrenar?motivo=semanal", "/reentrenar?motivo=manual",
                     "/reentrenar?motivo=manual&corte=2026-13-01", "/reentrenar?motivo=mensual&corte=ayer",
                     "/reentrenar?motivo=manual&corte=2026-12-12"):   # futuro (hoy 2026-12-11)
            codigo, cuerpo = self.pedir(ruta, "POST")
            self.assertEqual(codigo, 422, ruta)
            self.assertTrue(cuerpo["mensaje"], ruta)
        self.assertEqual(self.nucleo.llamadas, [])
        self.assertEqual(self.pedir("/reentrenar?motivo=manual&corte=2026-12-11", "POST")[0], 409)  # hoy: pendiente

    def test_cortes_por_defecto(self):
        self.arrancar(self.entrenador())
        codigo, cuerpo = self.pedir("/reentrenar?motivo=mensual", "POST")
        self.assertEqual((codigo, cuerpo["corte"]), (200, "2026-12-01"))
        codigo, cuerpo = self.pedir("/reentrenar?motivo=deriva", "POST")
        self.assertEqual((codigo, cuerpo["corte"]), (200, "2026-11-30"))   # hoy − 11
        self.assertEqual([c for c, _, _ in self.nucleo.llamadas], [date(2026, 12, 1), date(2026, 11, 30)])
        # La serie que llega al núcleo termina el día anterior al corte y el operativo es el inyectado.
        self.assertEqual([u for _, u, _ in self.nucleo.llamadas], ["2026-11-30", "2026-11-29"])
        self.assertEqual({v for _, _, v in self.nucleo.llamadas}, {8040})

    def test_pendiente_409(self):
        self.hoy = date(2026, 12, 15)          # firmes hasta el 2026-12-04
        ent = self.arrancar(self.entrenador())
        codigo, cuerpo = self.pedir("/reentrenar?motivo=manual&corte=2026-12-08", "POST")
        self.assertEqual((codigo, cuerpo["estado"]), (409, "pendiente"))
        self.assertEqual(cuerpo["faltan"], [f"posdespacho firme de 2026-12-0{d}" for d in (5, 6, 7)])
        self.assertFalse(ent.ampliado.exists())
        self.assertEqual(self.nucleo.llamadas, [])
        self.assertEqual([c["estado"] for c in self.pedir("/estado")[1]["corridas"]], ["pendiente"])
        # Un día firme sin posdespacho recuperado también es «pendiente».
        self.fuentes.sin_pd = {date(2026, 12, 3)}
        codigo, cuerpo = self.pedir("/reentrenar?motivo=manual&corte=2026-12-05", "POST")
        self.assertEqual((codigo, cuerpo["faltan"]), (409, ["posdespacho de 2026-12-03"]))
        self.assertFalse(ent.ampliado.exists())

    def test_en_curso_concurrente_y_ya_hecho(self):
        ent = self.arrancar(self.entrenador())
        self.nucleo.soltar.clear()
        ruta = "/reentrenar?motivo=mensual"
        primera = {}
        hilo = threading.Thread(target=lambda: primera.update(r=self.pedir(ruta, "POST")))
        hilo.start()
        self.assertTrue(self.nucleo.entro.wait(30))
        # Mientras la primera entrena: la segunda (misma u otra solicitud) recibe 409 en_curso.
        self.assertEqual(self.pedir(ruta, "POST"), (409, {"estado": "en_curso"}))
        self.assertEqual(self.pedir("/reentrenar?motivo=manual&corte=2026-11-20", "POST"),
                         (409, {"estado": "en_curso"}))
        self.assertTrue(self.pedir("/estado")[1]["en_curso"])
        self.nucleo.soltar.set()
        hilo.join(30)
        codigo, cuerpo = primera["r"]
        self.assertEqual((codigo, cuerpo["estado"], cuerpo["versiones_candidato"]), (200, "ok", {"Ridge": "2"}))
        self.assertEqual(cuerpo["decisiones"]["par"], "apto")
        self.assertEqual(len(self.nucleo.llamadas), 1)
        # Idempotente: el mismo (motivo, corte) ya terminado no se vuelve a entrenar.
        codigo, otra = self.pedir(ruta, "POST")
        self.assertEqual((codigo, otra["estado"], otra["corrida"], otra["estado_corrida"]),
                         (200, "ya_hecho", cuerpo["corrida"], "ok"))
        self.assertEqual(otra["versiones_candidato"], {"Ridge": "2"})
        self.assertEqual(len(self.nucleo.llamadas), 1)
        self.assertEqual(len(self.registros), 1)
        est = self.pedir("/estado")[1]
        self.assertFalse(est["en_curso"])
        [corrida] = est["corridas"]
        self.assertEqual((corrida["id"], corrida["estado"], corrida["run_id_mlflow"], corrida["corte"]),
                         (cuerpo["corrida"], "ok", "r1", "2026-12-01"))
        # Informe y artefactos de la corrida en disco; el informe registrado es el mismo.
        carpeta = ent.datos / "corridas" / corrida["id"]
        informe = json.loads((carpeta / "informe.json").read_text(encoding="utf-8"))
        self.assertEqual(informe, self.registros[0][1])
        self.assertEqual((informe["motivo"], informe["corrida"], informe["corte"]),
                         ("mensual", corrida["id"], "2026-12-01"))
        self.assertEqual(self.registros[0][0], carpeta / "artefactos")
        self.assertTrue((carpeta / "artefactos" / "models" / "trees.model").is_file())
        # Otro corte sí entrena.
        self.assertEqual(self.pedir("/reentrenar?motivo=manual&corte=2026-11-20", "POST")[1]["estado"], "ok")
        self.assertEqual(len(self.nucleo.llamadas), 2)

    def test_no_apto_y_error(self):
        self.arrancar(self.entrenador())
        self.nucleo.decisiones = {"Ridge": "no_apto", "SARIMAX": "apto", "LightGBM": "no_apto"}
        self.versiones = {}
        codigo, cuerpo = self.pedir("/reentrenar?motivo=manual&corte=2026-11-25", "POST")
        self.assertEqual((codigo, cuerpo["estado"], cuerpo["versiones_candidato"]), (200, "no_apto", {}))
        self.assertEqual(cuerpo["decisiones"], {"Ridge": "no_apto", "SARIMAX": "apto", "LightGBM": "no_apto",
                                                "ElasticNet": "no_apto", "par": "no_apto"})
        self.assertEqual(self.pedir("/reentrenar?motivo=manual&corte=2026-11-25", "POST")[1]["estado"],
                         "ya_hecho")
        # Un fallo -> 500 y la corrida queda «error»; reintentar el mismo corte vuelve a entrenar.
        self.nucleo.fallo = RuntimeError("sin memoria")
        codigo, cuerpo = self.pedir("/reentrenar?motivo=manual&corte=2026-11-26", "POST")
        self.assertEqual((codigo, cuerpo["estado"]), (500, "error"))
        self.assertIn("sin memoria", cuerpo["mensaje"])
        self.nucleo.fallo = None
        self.versiones = {"Ridge": "3"}
        self.assertEqual(self.pedir("/reentrenar?motivo=manual&corte=2026-11-26", "POST")[1]["estado"], "ok")
        estados = [c["estado"] for c in self.pedir("/estado")[1]["corridas"]]
        self.assertEqual(estados, ["no_apto", "error", "ok"])


class Ampliado(Base):
    """ampliado.csv solo crece con días firmes, en orden, y nunca se reescribe."""

    def test_solo_firmes_y_nunca_reescribe(self):
        self.hoy = date(2026, 12, 20)                       # firmes hasta el 2026-12-09
        ent = self.entrenador()
        codigo, cuerpo = ent.reentrenar("manual", "2026-12-08")
        self.assertEqual(codigo, 200, cuerpo)
        filas = list(csv.DictReader(open(ent.ampliado, encoding="utf-8", newline="")))
        self.assertEqual(len(filas), 5 * 24)
        self.assertEqual(sorted({f["date"] for f in filas}), [f"2026-12-0{d}" for d in range(3, 8)])
        self.assertEqual(filas[0], {"date": "2026-12-03", "hour": "0", "program": "1100.0", "actual": "1003.0",
                                    "temperature": "20.0", "cloud": "50.0", "radiation": "0.0", "wind": "1.5",
                                    "es_feriado": "0"})
        self.assertEqual(ent.ultimo_dia_datos(), "2026-12-07")
        self.assertEqual(self.nucleo.llamadas[-1][:2], (date(2026, 12, 8), "2026-12-07"))
        antes = ent.ampliado.read_bytes()
        # El 10 y el 11 aún no son firmes: 409 y el archivo no cambia (ni siquiera el 8 y el 9, firmes).
        codigo, cuerpo = ent.reentrenar("manual", "2026-12-12")
        self.assertEqual((codigo, cuerpo["faltan"]), (409, ["posdespacho firme de 2026-12-10",
                                                            "posdespacho firme de 2026-12-11"]))
        self.assertEqual(ent.ampliado.read_bytes(), antes)
        # Tres días después ya son firmes: se agregan al final; lo anterior queda byte a byte.
        self.hoy = date(2026, 12, 23)
        self.fuentes.pedidos.clear()
        codigo, cuerpo = ent.reentrenar("manual", "2026-12-12")
        self.assertEqual(codigo, 200, cuerpo)
        despues = ent.ampliado.read_bytes()
        self.assertTrue(despues.startswith(antes))
        self.assertGreater(len(despues), len(antes))
        self.assertEqual(despues.count(b"date,hour"), 1)
        fechas = [f["date"] for f in csv.DictReader(open(ent.ampliado, encoding="utf-8", newline=""))]
        self.assertEqual(fechas, sorted(fechas))
        self.assertEqual(sorted(set(fechas))[-4:], ["2026-12-08", "2026-12-09", "2026-12-10", "2026-12-11"])
        self.assertEqual(len(fechas), 9 * 24)
        # Solo se pidieron los días nuevos (los ya guardados no se vuelven a descargar).
        self.assertEqual(self.fuentes.pedidos, [date(2026, 12, d) for d in (8, 9, 10, 11)])
        # Un corte anterior a lo guardado no agrega ni cambia nada.
        self.assertEqual(ent.reentrenar("manual", "2026-12-05")[0], 200)
        self.assertEqual(ent.ampliado.read_bytes(), despues)

    def test_agregar_rechaza_dias_no_firmes_repetidos_o_incompletos(self):
        ent = self.entrenador()
        hoy = date(2026, 12, 20)

        def dia(d, horas=range(24)):
            return [dict(date=d, hour=h, program=1.0, actual=1.0, temperature=1.0, cloud=1.0, radiation=0.0,
                         wind=1.0, es_feriado=0) for h in horas]
        self.assertEqual(ent.agregar_ampliado(dia("2026-12-03"), hoy), ["2026-12-03"])
        antes = ent.ampliado.read_bytes()
        for filas, texto in ((dia("2026-12-10"), "no es firme"),           # 10 > 20 − 11
                             (dia("2026-12-03"), "no se reescribe"),       # ya está
                             (dia("2026-12-02"), "no se reescribe"),       # en historico.csv
                             (dia("2026-12-04", range(23)), "24 horas"),
                             (dia("2026-12-05") + dia("2026-12-04"), "orden")):
            with self.assertRaisesRegex(ValueError, texto):
                ent.agregar_ampliado(filas, hoy)
            self.assertEqual(ent.ampliado.read_bytes(), antes)
        self.assertEqual(ent.agregar_ampliado(dia("2026-12-04") + dia("2026-12-05"), hoy),
                         ["2026-12-04", "2026-12-05"])
        self.assertTrue(ent.ampliado.read_bytes().startswith(antes))

    def test_ampliado_rechazado_no_entrena(self):
        """Si el núcleo devolviera un día no firme, el servicio no lo guarda ni entrena con él."""
        self.hoy = date(2026, 12, 20)
        ent = self.entrenador()
        self.nucleo.ignorar_firmeza = True               # entregaría el 10 y el 11 (límite 2026-12-09)
        codigo, cuerpo = ent.reentrenar("manual", "2026-12-12")
        self.assertEqual(codigo, 500)
        self.assertIn("no es firme", cuerpo["mensaje"])
        self.assertFalse(ent.ampliado.exists())
        self.assertEqual(self.nucleo.llamadas, [])


class Fuentes(unittest.TestCase):
    """FuentesPulso lee /api/amm/archivos/{fecha} con el formato del servicio pulso."""

    def test_posdespacho_mayor_id_y_programa_vigente(self):
        def archivo(id, tipo, vigente, **lectura):
            return {"id": id, "tipo": tipo, "clase": tipo, "vigente": vigente, "lectura": lectura}
        respuestas = {
            "2026-12-03": {"archivos": [
                archivo(6, "posdespacho", False, horas=[1.0] * 24),
                archivo(9, "posdespacho", True, horas=[float(h) for h in range(24)]),
                archivo(4, "programa", False, programa=[5.0] * 24),
                archivo(5, "programa", True, programa=[7.0 + h for h in range(24)]),
                archivo(8, "programa", False, programa=[9.0] * 24)]},             # un redespacho R
            "2026-12-04": {"archivos": [archivo(1, "programa", True, programa=[1.0] * 23)]},
        }
        pedidos = []

        def get(url):
            pedidos.append(url)
            if "open-meteo" in url:
                return b"{}"
            return json.dumps(respuestas.get(url.rsplit("/", 1)[1], {"archivos": []})).encode()

        class Nucleo:
            @staticmethod
            def clima_open_meteo(dia, g):
                self.assertIs(g, get)
                return [(1.0, 2.0, 3.0, float(h)) for h in range(24)]
        f = entrenador.FuentesPulso("http://pulso:8000/", get=get, nucleo=Nucleo)
        d3, d4, d5 = date(2026, 12, 3), date(2026, 12, 4), date(2026, 12, 5)
        self.assertEqual(f.posdespacho(d3), [float(h) for h in range(24)])
        self.assertEqual(f.programa(d3), [7.0 + h for h in range(24)])
        self.assertIsNone(f.posdespacho(d4))
        self.assertIsNone(f.programa(d4))                # 23 horas: incompleto
        self.assertIsNone(f.posdespacho(d5))
        self.assertIsNone(f.programa(d5))
        self.assertEqual(f.clima(d3)[23], (1.0, 2.0, 3.0, 23.0))
        self.assertEqual(sorted(f.clima(d3)), list(range(24)))
        self.assertEqual(pedidos, [f"http://pulso:8000/api/amm/archivos/{d}" for d in (d3, d4, d5)])

    def test_posdespacho_espera_que_la_cola_lo_cierre(self):
        """Mientras la cola de pulso siga vigilando el posdespacho de D (estado distinto de «completo»), la
        versión guardada puede no ser la última: posdespacho(D) es None. Sin entrada de cola se acepta."""
        horas = [float(h) for h in range(24)]
        programa = [500.0 + h for h in range(24)]

        def dia(cola):
            datos = {"archivos": [
                {"id": 3, "tipo": "posdespacho", "clase": "posdespacho", "vigente": True,
                 "lectura": {"horas": horas}},
                {"id": 4, "tipo": "programa", "clase": "programa", "vigente": True,
                 "lectura": {"programa": programa}}]}
            if cola is not None:
                datos["cola"] = cola
            return datos
        respuestas = {
            "2026-12-01": dia([{"tipo": "posdespacho", "fecha": "2026-12-01", "estado": "pendiente"}]),
            "2026-12-02": dia([{"tipo": "programa", "fecha": "2026-12-02", "estado": "completo"},
                               {"tipo": "posdespacho", "fecha": "2026-12-02", "estado": "fallido"}]),
            "2026-12-03": dia([{"tipo": "posdespacho", "fecha": "2026-12-03", "estado": "completo"}]),
            "2026-12-04": dia([{"tipo": "programa", "fecha": "2026-12-04", "estado": "pendiente"}]),
            "2026-12-05": dia([]),
            "2026-12-06": dia(None),                     # respuesta sin clave «cola» (días antiguos)
        }
        pedidos = []

        def get(url):
            pedidos.append(url)
            return json.dumps(respuestas[url.rsplit("/", 1)[1]]).encode()
        f = entrenador.FuentesPulso("http://pulso:8000", get=get, nucleo=NucleoFalso)
        esperado = {1: None, 2: None, 3: horas, 4: horas, 5: horas, 6: horas}
        for d, pd in esperado.items():
            dia_d = date(2026, 12, d)
            self.assertEqual(f.posdespacho(dia_d), pd, dia_d)
            # La vigilancia del posdespacho no afecta al programa vigente.
            self.assertEqual(f.programa(dia_d), programa, dia_d)
        # Una sola consulta por día (archivos y cola salen de la misma respuesta).
        self.assertEqual(len(pedidos), len(esperado))


class EstadoYFeriados(Base):
    """/estado conserva las corridas terminadas y filas() usa el calendario vigente para ampliado.csv."""

    def escribir_corridas(self, ent, estados):
        corridas = [dict(id=f"c{i:03d}", motivo="mensual", corte="2026-12-01", estado=e)
                    for i, e in enumerate(estados)]
        ent.ruta_corridas.write_text(json.dumps(corridas), encoding="utf-8", newline="\n")
        return [c["id"] for c in corridas]

    def test_estado_conserva_terminadas_tras_racha_de_intentos(self):
        ent = self.entrenador()
        # 30 ok, 1 no_apto y después 25 intentos pendientes/error: las 20 últimas de cualquier estado
        # (c036..c055) unidas a las 20 últimas terminadas (c011..c030), en el orden de corridas.json.
        estados = ["ok"] * 30 + ["no_apto"] + ["pendiente", "error", "en_curso", "pendiente", "error"] * 5
        ids = self.escribir_corridas(ent, estados)
        recientes = [c["id"] for c in ent.estado()["corridas"]]
        self.assertEqual(recientes, ids[11:31] + ids[36:56])
        self.assertEqual(recientes, [c["id"] for c in ent.corridas_recientes()])
        self.assertIn("c030", recientes)                 # la no_apto más reciente sigue visible
        self.assertEqual(ent.estado()["corridas"][19]["estado"], "no_apto")
        # Terminadas entre las últimas 20: sin duplicados y en orden.
        ids = self.escribir_corridas(ent, ["ok", "error", "no_apto", "pendiente", "ok"])
        self.assertEqual([c["id"] for c in ent.estado()["corridas"]], ids)
        # Solo intentos fallidos: las 20 últimas.
        ids = self.escribir_corridas(ent, ["error"] * 25)
        self.assertEqual([c["id"] for c in ent.estado()["corridas"]], ids[5:])
        # Más de 20 terminadas seguidas: solo las 20 últimas.
        ids = self.escribir_corridas(ent, ["ok"] * 23)
        self.assertEqual([c["id"] for c in ent.estado()["corridas"]], ids[3:])

    def test_filas_recalcula_es_feriado_de_ampliado_con_el_calendario_vigente(self):
        ruta_feriados = self.tmp / "feriados.json"

        def calendario(dias):
            ruta_feriados.write_text(json.dumps({"nota": "prueba", "dias": dias}), encoding="utf-8",
                                     newline="\n")
        # 2026-11-26 está en historico.csv (es_feriado 0): el calendario no lo toca.
        calendario({"2026-11-26": 0, "2026-12-04": 12, "2026-12-05": 0})
        ent = self.entrenador(feriados=ruta_feriados)
        with open(ent.ampliado, "w", encoding="utf-8", newline="") as f:
            w = csv.writer(f, lineterminator="\n")
            w.writerow(COLUMNAS)
            for d, feriado in (("2026-12-03", 1), ("2026-12-04", 0), ("2026-12-05", 0)):
                for h in range(24):   # 12-03 guardado como feriado (el calendario de entonces se corrigió)
                    w.writerow([d, h, 1100.0, 1050.0, 20.0, 40.0, 0.0, 1.0, feriado])
        antes = ent.ampliado.read_bytes()

        def por_dia(filas):
            out = {}
            for fila in filas:
                out.setdefault(fila["date"], []).append(fila["es_feriado"])
            return out
        dias = por_dia(ent.filas())
        self.assertEqual(len(dias), 8 + 3)
        self.assertEqual(dias["2026-11-26"], ["0"] * 24)     # historico.csv tal cual (ni siquiera se convierte)
        self.assertEqual(dias["2026-11-25"], ["0"] * 24)
        self.assertEqual(dias["2026-12-03"], [0] * 24)       # ya no es feriado
        self.assertEqual(dias["2026-12-04"], [0] * 12 + [1] * 12)
        self.assertEqual(dias["2026-12-05"], [1] * 24)
        self.assertEqual(ent.ampliado.read_bytes(), antes)   # ampliado.csv no se reescribe
        # Se lee el calendario vigente en cada llamada.
        calendario({"2026-12-03": 18})
        dias = por_dia(ent.filas())
        self.assertEqual(dias["2026-12-03"], [0] * 18 + [1] * 6)
        self.assertEqual(dias["2026-12-04"], [0] * 24)
        self.assertEqual(dias["2026-12-05"], [0] * 24)
        self.assertEqual(ent.ampliado.read_bytes(), antes)


# ---------------------------------------------------------------------- registro MLflow local
class Registro(unittest.TestCase):
    """registrar_candidato / promover / revertir / candidatos contra un MLflow local (sqlite, sin red)."""

    def setUp(self):
        import mlflow  # noqa: F401 - falla pronto si falta
        from mlflow.tracking import MlflowClient
        self._tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self._tmp.cleanup)
        self.base = Path(self._tmp.name)
        self.uri = "sqlite:///" + (self.base / "mlflow.db").as_posix()
        self.releases = self.base / "releases"
        entorno = patch.dict("os.environ", {"MLFLOW_TRACKING_URI": self.uri,
                                            "PULSO_RELEASES_DIR": str(self.releases)})
        entorno.start()
        self.addCleanup(entorno.stop)
        self.client = MlflowClient(tracking_uri=self.uri)
        for nombre, carpeta in ((registro_mlflow.EXPERIMENTO_MODELOS, "modelos"),
                                (registro_mlflow.EXPERIMENTO_REENTRENAMIENTO, "reentrenamiento")):
            self.client.create_experiment(nombre, artifact_location=(self.base / "art" / carpeta).as_uri())
        with patch("sys.stdout"):
            registro_mlflow.publish(self.client, ROOT)
            registro_mlflow.activate(self.client, self.releases)
        from model_release import current_release
        self.primera = current_release()
        self.candidato = copiar_produccion(self.base / "candidato", vigencia=VIGENCIA_CANDIDATO, ajuste_ridge=0.25)

    def alias(self, n):
        return {a: registro_mlflow._version(self.client, n, a) for a in registro_mlflow.ALIASES}

    def informe(self, decisiones, par=None):
        inf = _informe(decisiones, par)
        inf.update(motivo="mensual", corrida="20261211T033000-mensual", corte="2026-12-01", horas=8760,
                   sha256_datos="ab" * 32, fin_entrenamiento="2026-11-30", ventana_dias=14)
        return inf

    def activar(self):
        with patch("sys.stdout"):
            registro_mlflow.activate(self.client, self.releases)
        from model_release import current_release
        return current_release()

    def test_decisiones_conservadoras(self):
        d = registro_mlflow.decisiones_de
        self.assertEqual(d({}), {n: "no_apto" for n in (*FAMILIAS, "par")})
        self.assertEqual(d({"decisiones": {"ElasticNet": "apto"}})["ElasticNet"], "apto")
        self.assertEqual(d({"decisiones": {"Ridge": "apto", "SARIMAX": "apto", "LightGBM": "apto"},
                            "decision_par": "no_apto"})["par"], "no_apto")
        self.assertEqual(d({"decisiones": {"SARIMAX": "apto", "LightGBM": "apto"}})["par"], "apto")
        self.assertEqual(d({"decisiones": {"Ridge": "si", "SARIMAX": "apto"}})["Ridge"], "no_apto")

    def test_solo_familias_aptas_y_par_junto(self):
        inf = self.informe({"Ridge": "apto", "SARIMAX": "apto", "LightGBM": "no_apto"})
        hecho = registro_mlflow.registrar_candidato(self.client, self.candidato, inf)
        self.assertEqual(hecho["versiones"], {"Ridge": "2"})
        self.assertEqual(hecho["decisiones"]["par"], "no_apto")
        self.assertEqual(self.alias("Ridge"), {"operativo": "1", "candidato": "2", "anterior": None})
        for n in ("SARIMAX", "LightGBM"):     # SARIMAX es apto, pero sin LightGBM no se registra
            self.assertEqual(len(self.client.search_model_versions(f"name = 'Pulso-{n}'")), 1)
            self.assertEqual(self.alias(n), {"operativo": "1", "candidato": None, "anterior": None})
        v = self.client.get_model_version("Pulso-Ridge", "2")
        self.assertEqual((v.tags["origen"], v.tags["corte"], v.tags["corrida"]),
                         ("reentrenamiento", "2026-12-01", "20261211T033000-mensual"))
        self.assertEqual(v.run_id, hecho["run_id"])
        # Una corrida por reentrenamiento con params, métricas, decisiones e informe.
        run = self.client.get_run(hecho["run_id"])
        exp = self.client.get_experiment(run.info.experiment_id)
        self.assertEqual(exp.name, "Pulso - Reentrenamiento")
        self.assertEqual(run.info.run_name, "mensual · corte 2026-12-01")
        self.assertEqual(run.info.status, "FINISHED")
        self.assertEqual(run.data.params, {"motivo": "mensual", "corte": "2026-12-01", "ventana": "14",
                                           "horas": "8760", "sha256_datos": "ab" * 32,
                                           "fin_entrenamiento": "2026-11-30"})
        tags = run.data.tags
        self.assertEqual((tags["tipo"], tags["decision.Ridge"], tags["decision.SARIMAX"],
                          tags["decision.LightGBM"], tags["decision.par"]),
                         ("reentrenamiento", "apto", "apto", "no_apto", "no_apto"))
        m = run.data.metrics
        self.assertEqual(m["eval.Ridge.hoy.mae_candidato"], 41.0)
        self.assertEqual(m["eval.Ridge.hoy.mae_operativo"], 43.0)
        self.assertAlmostEqual(m["eval.LightGBM.manana_preliminar.dm_p"], 0.23)
        self.assertEqual(m["eval.SARIMAX.siguiente.n"], 100)
        self.assertNotIn("eval.Ridge.manana_preliminar.mae_candidato", m)
        self.assertFalse(any(k.startswith("vs_oficial.") for k in m))      # este informe no trae la comparación
        import mlflow
        self.assertEqual(mlflow.artifacts.load_dict(run.info.artifact_uri + "/informe.json"), inf)
        # El operativo no cambió: activate da la misma release.
        self.assertEqual(self.activar(), self.primera)

    def test_promover_activa_release_que_carga_y_revertir(self):
        import engine
        import horizon
        import multi_model
        from model_release import model_root
        inf = self.informe({"Ridge": "apto", "SARIMAX": "apto", "LightGBM": "apto"})
        hecho = registro_mlflow.registrar_candidato(self.client, self.candidato, inf)
        self.assertEqual(hecho["versiones"], {n: "2" for n in NAMES})
        self.assertEqual(self.activar(), self.primera)    # registrar no toca producción
        with patch("sys.stdout"):
            registro_mlflow.promover(self.client, "Ridge,SARIMAX,LightGBM", self.releases)
        for n in NAMES:
            self.assertEqual(self.alias(n), {"operativo": "2", "candidato": None, "anterior": "1"})
        from model_release import current_release
        nueva = current_release()
        self.assertEqual(nueva["versions"], {**{n: "2" for n in NAMES}, "ElasticNet": "1"})
        self.assertNotEqual(nueva["id"], self.primera["id"])
        raiz = model_root(nueva)
        spec, arbol = multi_model.bundle(raiz)
        self.assertEqual(spec["valid_from_hour"], VIGENCIA_CANDIDATO)
        self.assertEqual(spec, json.loads((self.candidato / "models" / "config.json").read_text()))
        self.assertEqual(type(arbol).__name__, "Booster")
        self.assertEqual(arbol.num_trees(), multi_model.bundle(model_root(self.primera))[1].num_trees())
        self.assertEqual(engine.load_weights(raiz), json.loads((self.candidato / "weights.json").read_text()))
        self.assertNotEqual(engine.load_weights(raiz), engine.load_weights(ROOT))
        self.assertEqual(horizon.load_next(raiz)["trained_through"], "2026-11-30")
        # «inicializar» al reiniciar la pila no pisa el operativo promovido.
        with patch("sys.stdout"), patch("sys.stderr"):
            registro_mlflow.publish(self.client, ROOT)
        self.assertEqual(self.activar(), nueva)
        # Revertir vuelve a la versión anterior (la misma release) y revertir otra vez la deshace.
        with patch("sys.stdout"):
            registro_mlflow.revertir(self.client, ["Ridge", "SARIMAX", "LightGBM"], self.releases)
        for n in NAMES:
            self.assertEqual(self.alias(n), {"operativo": "1", "candidato": None, "anterior": "2"})
        self.assertEqual(current_release(), self.primera)
        self.assertEqual(multi_model.bundle(model_root(self.primera))[0]["valid_from_hour"], 8040)
        with patch("sys.stdout"):
            registro_mlflow.revertir(self.client, "Ridge,SARIMAX,LightGBM", self.releases)
        self.assertEqual(current_release(), nueva)

    def test_par_se_promueve_junto_y_errores_claros(self):
        inf = self.informe({"Ridge": "apto", "SARIMAX": "apto", "LightGBM": "apto"})
        registro_mlflow.registrar_candidato(self.client, self.candidato, inf)
        antes = {n: self.alias(n) for n in NAMES}
        for modelos in ("SARIMAX", "LightGBM"):     # vigencia 8400 ≠ 8040 del operativo del otro
            with self.assertRaisesRegex(ValueError, "SARIMAX,LightGBM"):
                registro_mlflow.promover(self.client, modelos, self.releases)
        with self.assertRaisesRegex(ValueError, "Modelos inválidos"):
            registro_mlflow.promover(self.client, "Ridge,XGBoost", self.releases)
        with self.assertRaisesRegex(ValueError, "anterior"):
            registro_mlflow.revertir(self.client, "Ridge", self.releases)
        self.assertEqual({n: self.alias(n) for n in NAMES}, antes)
        from model_release import current_release
        self.assertEqual(current_release(), self.primera)
        # Solo Ridge sí se puede promover por separado.
        with patch("sys.stdout"):
            registro_mlflow.promover(self.client, "Ridge", self.releases)
        self.assertEqual(current_release()["versions"], {"Ridge": "2", "SARIMAX": "1", "LightGBM": "1",
                                                         "ElasticNet": "1"})
        with self.assertRaisesRegex(ValueError, "candidato"):
            registro_mlflow.promover(self.client, "Ridge", self.releases)

    def test_elasticnet_se_registra_y_se_promueve_solo_como_comparador(self):
        """El candidato del ElasticNet cambia los pesos del comparador; la curva oficial (Ridge) no se toca."""
        from model_release import current_release, model_root
        self.assertEqual(self.primera["versions"]["ElasticNet"], "1")
        inf = self.informe({"Ridge": "no_apto", "ElasticNet": "apto"})
        inf["elasticnet_vs_oficial"] = {"modelos": "ElasticNet y Ridge de evaluación", "escenarios": {
            "hoy": dict(n=3900, mae_elasticnet=34.55, mae_ridge=38.76, diferencia_mae=-4.21, dm_p=0.067,
                        dm_estadistico=-1.9, sesgo_ridge=None),
            "manana_programa": dict(n=0, mae_elasticnet=None, mae_ridge=None, diferencia_mae=None, dm_p=None)}}
        # «apto» sin pesos en la carpeta del candidato (núcleo anterior a F2c): no hay nada que registrar.
        self.assertEqual(registro_mlflow.registrar_candidato(self.client, self.candidato, inf)["versiones"], {})
        doc = json.loads((ROOT / "models" / "elasticnet.json").read_text(encoding="utf8"))
        doc.update(entrenado_hasta="2026-11-30", origen="reentrenamiento")
        (self.candidato / "models" / "elasticnet.json").write_text(json.dumps(doc), encoding="utf8")
        hecho = registro_mlflow.registrar_candidato(self.client, self.candidato, inf)
        self.assertEqual(hecho["versiones"], {"ElasticNet": "2"})
        self.assertEqual(hecho["decisiones"]["ElasticNet"], "apto")
        self.assertEqual(self.alias("ElasticNet"), {"operativo": "1", "candidato": "2", "anterior": None})
        self.assertEqual(self.alias("Ridge"), {"operativo": "1", "candidato": None, "anterior": None})
        v = self.client.get_model_version("Pulso-ElasticNet", "2")
        self.assertEqual((v.tags["origen"], v.tags["corte"]), ("reentrenamiento", "2026-12-01"))
        self.assertEqual(self.client.get_run(hecho["run_id"]).data.tags["decision.ElasticNet"], "apto")
        # La comparación con la Ridge oficial (mismo corte) queda como métricas de la corrida, sin nulos.
        m = self.client.get_run(hecho["run_id"]).data.metrics
        self.assertEqual({k: v for k, v in m.items() if k.startswith("vs_oficial.")},
                         {"vs_oficial.ElasticNet.hoy.n": 3900.0, "vs_oficial.ElasticNet.hoy.mae_elasticnet": 34.55,
                          "vs_oficial.ElasticNet.hoy.mae_ridge": 38.76, "vs_oficial.ElasticNet.hoy.diferencia_mae": -4.21,
                          "vs_oficial.ElasticNet.hoy.dm_p": 0.067,
                          "vs_oficial.ElasticNet.manana_programa.n": 0.0})   # sin pares: solo el conteo
        self.assertEqual(self.activar(), self.primera)    # registrar no toca la release activa
        filas = {(f["modelo"], f["alias"]): f for f in registro_mlflow.candidatos(self.client)}
        self.assertEqual(filas[("ElasticNet", "candidato")]["version"], "2")
        # El operativo publicado se reajustó hasta el 2/12: su prueba es la del método (entrenado hasta el 31/10).
        oper = filas[("ElasticNet", "operativo")]["metricas"]
        self.assertAlmostEqual(oper["metodo.prueba.mae_mw.hoy"], 37.4173, places=4)
        self.assertNotIn("prueba.mae_mw.hoy", oper)
        with patch("sys.stdout"):
            registro_mlflow.promover(self.client, "ElasticNet", self.releases)
        nueva = current_release()
        self.assertEqual(nueva["versions"], {"Ridge": "1", "SARIMAX": "1", "LightGBM": "1", "ElasticNet": "2"})
        raiz = model_root(nueva)
        self.assertEqual(elastic_net.pesos_de(raiz)["entrenado_hasta"], "2026-11-30")
        self.assertEqual(elastic_net.pesos_de(model_root(self.primera))["entrenado_hasta"], "2026-12-02")
        # El servicio informa los pesos de la release activa aunque un reentrenado no traiga métricas de prueba.
        import service
        solo_pesos = {k: w for k, w in doc.items() if k not in ("metricas_prueba", "diebold_mariano_vs_produccion")}
        with patch.object(service, "DB", self.base / "pulso.db"), \
                patch.object(elastic_net, "pesos_de", lambda root=None: solo_pesos):
            service.setup()
            reporte = service.shadow_report(None, elastic_net.NOMBRE)
        self.assertEqual((reporte["entrenado_hasta"], reporte["metricas_prueba"]), ("2026-11-30", None))
        self.assertEqual(service.versiones()["seleccion"]["versions"]["ElasticNet"], "2")
        for rel in ("weights.json", "next_weights.json", "models/trees.model"):    # lo oficial y los demás, intactos
            self.assertEqual((raiz / rel).read_bytes(), (ROOT / rel).read_bytes())
        with patch("sys.stdout"):
            registro_mlflow.revertir(self.client, "ElasticNet", self.releases)
        self.assertEqual(current_release(), self.primera)
        self.assertEqual(self.alias("ElasticNet"), {"operativo": "1", "candidato": None, "anterior": "2"})

    def test_si_activate_falla_los_alias_vuelven(self):
        inf = self.informe({"Ridge": "apto"})
        registro_mlflow.registrar_candidato(self.client, self.candidato, inf)
        self.client.set_model_version_tag("Pulso-Ridge", "2", "huella", "alterada")
        with self.assertRaisesRegex(ValueError, "Artefactos incompatibles"):
            registro_mlflow.promover(self.client, "Ridge", self.releases)
        self.assertEqual(self.alias("Ridge"), {"operativo": "1", "candidato": "2", "anterior": None})
        from model_release import current_release
        self.assertEqual(current_release(), self.primera)

    def test_elasticnet_danado_no_bloquea_a_las_demas_pero_no_se_promueve(self):
        """El comparador es opcional: una versión suya que no pasa la verificación queda fuera de la release
        sin impedir promover la Ridge, pero promoverla a ella misma sí falla sin mover ningún alias."""
        from model_release import current_release
        doc = json.loads((ROOT / "models" / "elasticnet.json").read_text(encoding="utf8"))
        doc.update(entrenado_hasta="2026-11-30", origen="reentrenamiento")
        (self.candidato / "models" / "elasticnet.json").write_text(json.dumps(doc), encoding="utf8")
        hecho = registro_mlflow.registrar_candidato(self.client, self.candidato,
                                                    self.informe({"Ridge": "apto", "ElasticNet": "apto"}))
        self.assertEqual(hecho["versiones"], {"Ridge": "2", "ElasticNet": "2"})
        self.client.set_model_version_tag("Pulso-ElasticNet", "2", "huella", "alterada")
        with self.assertRaisesRegex(ValueError, "Artefactos incompatibles en Pulso-ElasticNet v2"):
            registro_mlflow.promover(self.client, "ElasticNet", self.releases)
        self.assertEqual(self.alias("ElasticNet"), {"operativo": "1", "candidato": "2", "anterior": None})
        self.assertEqual(current_release(), self.primera)
        # El operativo del comparador se daña: promover la Ridge sigue y la release sale sin él.
        self.client.set_model_version_tag("Pulso-ElasticNet", "1", "huella", "alterada")
        with patch("sys.stdout"), patch("sys.stderr") as err:
            registro_mlflow.promover(self.client, "Ridge", self.releases)
        self.assertIn("Pulso-ElasticNet v1 queda fuera", "".join(str(c.args[0]) for c in err.write.call_args_list))
        self.assertEqual(current_release()["versions"], {"Ridge": "2", "SARIMAX": "1", "LightGBM": "1"})
        self.assertEqual(self.alias("Ridge"), {"operativo": "2", "candidato": None, "anterior": "1"})
        with tempfile.TemporaryDirectory() as d, patch("sys.stderr"):
            self.assertEqual(registro_mlflow.materializar(self.client, Path(d) / "op"),
                             {"Ridge": "2", "SARIMAX": "1", "LightGBM": "1"})

    def test_candidatos_lista_alias_corte_y_metricas(self):
        inf = self.informe({"Ridge": "apto"})
        registro_mlflow.registrar_candidato(self.client, self.candidato, inf)
        filas = {(f["modelo"], f["alias"]): f for f in registro_mlflow.candidatos(self.client)}
        self.assertEqual(set(filas), {("Ridge", "operativo"), ("Ridge", "candidato"),
                                      ("SARIMAX", "operativo"), ("LightGBM", "operativo"),
                                      ("ElasticNet", "operativo")})
        cand = filas[("Ridge", "candidato")]
        self.assertEqual((cand["version"], cand["corte"], cand["origen"]), ("2", "2026-12-01", "reentrenamiento"))
        self.assertEqual(cand["metricas"]["eval.Ridge.siguiente.mae_candidato"], 40.0)
        self.assertFalse(any(k.startswith("eval.SARIMAX") for k in cand["metricas"]))
        oper = filas[("Ridge", "operativo")]
        self.assertEqual((oper["version"], oper["corte"]), ("1", None))
        self.assertAlmostEqual(oper["metricas"]["prueba.mae_mw.siguiente"], 29.185, places=3)

    def test_entrenador_registra_en_mlflow_local(self):
        """De punta a punta con el núcleo falso: POST /reentrenar -> corrida y candidatos en MLflow."""
        nucleo = NucleoFalso({"Ridge": "apto", "SARIMAX": "apto", "LightGBM": "apto"})
        ent = entrenador.Entrenador(
            self.base / "datos", nucleo=nucleo, fuentes=FuentesFalsas(), hoy=lambda: date(2026, 12, 11),
            operativo=lambda destino: (destino, {"versiones": registro_mlflow.materializar(self.client, destino)}),
            registrar=lambda c, i: registro_mlflow.registrar_candidato(self.client, c, i), token="",
            historico=_historico(self.base / "historico.csv"))
        codigo, cuerpo = ent.reentrenar("mensual", None)
        self.assertEqual(codigo, 200, cuerpo)
        self.assertEqual((cuerpo["estado"], cuerpo["versiones_candidato"]), ("ok", {n: "2" for n in NAMES}))
        self.assertEqual(nucleo.llamadas[0][2], 8040)        # operativo materializado desde MLflow
        run = self.client.get_run(cuerpo["run_id_mlflow"])
        self.assertEqual(run.data.tags["corrida"], cuerpo["corrida"])
        self.assertEqual(run.data.params["motivo"], "mensual")
        for n in NAMES:
            self.assertEqual(self.alias(n)["candidato"], "2")
        with patch("sys.stdout"):
            registro_mlflow.promover(self.client, NAMES, self.releases)
        from model_release import current_release, model_root
        import multi_model
        self.assertEqual(multi_model.bundle(model_root(current_release()))[0]["valid_from_hour"],
                         VIGENCIA_CANDIDATO)

    # ------------------------------------------------------------------ _mover (E)
    def todos(self):
        return {n: self.alias(n) for n in NAMES}

    def release_activa(self):
        from model_release import current_release
        return current_release()

    def espiar_alias(self):
        """Lista de las llamadas que mueven alias (set/delete), sin cambiar su efecto."""
        llamadas = []
        for metodo in ("set_registered_model_alias", "delete_registered_model_alias"):
            original = getattr(self.client, metodo)

            def envoltura(*a, _metodo=metodo, _original=original, **k):
                llamadas.append((_metodo,) + a)
                return _original(*a, **k)
            p = patch.object(self.client, metodo, side_effect=envoltura)
            p.start()
            self.addCleanup(p.stop)
        return llamadas

    def otro_candidato_ridge(self, corte="2026-12-02"):
        """Registra (como haría el entrenador en paralelo) un candidato nuevo de Ridge; devuelve su versión."""
        carpeta = copiar_produccion(self.base / f"otro-{corte}", vigencia=VIGENCIA_CANDIDATO, ajuste_ridge=0.5)
        inf = self.informe({"Ridge": "apto"})
        inf.update(corte=corte, corrida=f"otra-{corte}")
        return registro_mlflow.registrar_candidato(self.client, carpeta, inf)["versiones"]["Ridge"]

    def test_mover_destino_invalido_no_mueve_ningun_alias(self):
        registro_mlflow.registrar_candidato(self.client, self.candidato,
                                            self.informe({"Ridge": "apto", "SARIMAX": "apto", "LightGBM": "apto"}))
        antes = self.todos()
        llamadas = self.espiar_alias()
        A, C, P = registro_mlflow.ALIAS, registro_mlflow.CANDIDATO, registro_mlflow.ANTERIOR
        # Par incompatible (SARIMAX v2 con vigencia 8400 junto a LightGBM v1 con 8040), llamando a _mover sin
        # el chequeo previo de promover: la release destino se valida antes de tocar alias.
        with self.assertRaisesRegex(ValueError, "compatibles"):
            registro_mlflow._mover(self.client, {"SARIMAX": {P: "1", A: "2", C: None}}, self.releases)
        self.assertEqual(llamadas, [])
        # Artefacto corrupto en el almacén: trees.model de LightGBM v2 ya no coincide con su ficha.
        from urllib.parse import urlparse
        from urllib.request import url2pathname
        fuente = self.client.get_model_version("Pulso-LightGBM", "2").source
        ruta = Path(url2pathname(urlparse(fuente).path)) / "trees.model"
        self.assertTrue(ruta.is_file(), ruta)
        ruta.write_bytes(ruta.read_bytes() + b"\n#corrupto")
        with self.assertRaisesRegex(ValueError, "Artefactos incompatibles en Pulso-LightGBM v2"):
            registro_mlflow.promover(self.client, NAMES, self.releases)
        self.assertEqual(llamadas, [])
        self.assertEqual(self.todos(), antes)
        self.assertEqual(self.release_activa(), self.primera)

    def test_mover_keyboardinterrupt_a_mitad_deja_los_alias_como_estaban(self):
        registro_mlflow.registrar_candidato(self.client, self.candidato,
                                            self.informe({"Ridge": "apto", "SARIMAX": "apto", "LightGBM": "apto"}))
        antes = self.todos()
        original = self.client.set_registered_model_alias
        llamadas = []

        def segunda_falla(*a, **k):
            llamadas.append(a)
            if len(llamadas) == 2:            # «operativo» de Ridge, tras mover su «anterior»
                raise KeyboardInterrupt
            return original(*a, **k)
        with patch.object(self.client, "set_registered_model_alias", side_effect=segunda_falla), \
                patch("sys.stdout"), self.assertRaises(KeyboardInterrupt):
            registro_mlflow.promover(self.client, NAMES, self.releases)
        self.assertEqual(llamadas[:2], [("Pulso-Ridge", "anterior", "1"), ("Pulso-Ridge", "operativo", "2")])
        self.assertEqual(self.todos(), antes)
        self.assertEqual(self.release_activa(), self.primera)
        # Interrupción al final, dentro de activate (todos los alias ya movidos): también se deshace todo.
        with patch.object(registro_mlflow, "activate", side_effect=KeyboardInterrupt), \
                self.assertRaises(KeyboardInterrupt):
            registro_mlflow.promover(self.client, NAMES, self.releases)
        self.assertEqual(self.todos(), antes)
        self.assertEqual(self.release_activa(), self.primera)
        # Y después la promoción funciona normalmente.
        with patch("sys.stdout"):
            registro_mlflow.promover(self.client, NAMES, self.releases)
        self.assertEqual(self.release_activa()["versions"], {**{n: "2" for n in NAMES}, "ElasticNet": "1"})

    def test_interrupcion_en_la_salida_de_activate_no_deja_la_release_nueva(self):
        """El cambio del puntero es lo último que puede fallar en activate: una salida estándar cerrada
        (BrokenPipe) o un Ctrl+C al imprimir el manifiesto deshace la promoción sin cambiar la release."""
        registro_mlflow.registrar_candidato(self.client, self.candidato,
                                            self.informe({"Ridge": "apto", "SARIMAX": "apto", "LightGBM": "apto"}))
        antes = self.todos()
        for error in (BrokenPipeError, KeyboardInterrupt):
            with patch("builtins.print", side_effect=error), self.assertRaises(error):
                registro_mlflow.promover(self.client, NAMES, self.releases)
            self.assertEqual(self.todos(), antes, error)
            self.assertEqual(self.release_activa(), self.primera, error)

    def test_interrupcion_despues_de_activar_deja_los_alias_como_la_release_activa(self):
        """Si la interrupción llega después de que la release de destino quedó activa, los alias no se
        deshacen: «operativo» sigue coincidiendo con lo que sirve Pulso."""
        registro_mlflow.registrar_candidato(self.client, self.candidato, self.informe({"Ridge": "apto"}))
        original = registro_mlflow.activate

        def y_se_interrumpe(*a, **k):
            original(*a, **k)
            raise KeyboardInterrupt
        with patch.object(registro_mlflow, "activate", side_effect=y_se_interrumpe), patch("sys.stdout"), \
                patch("sys.stderr"), self.assertRaises(KeyboardInterrupt):
            registro_mlflow.promover(self.client, "Ridge", self.releases)
        self.assertEqual(self.release_activa()["versions"], {"Ridge": "2", "SARIMAX": "1", "LightGBM": "1", "ElasticNet": "1"})
        self.assertEqual(self.alias("Ridge"), {"operativo": "2", "candidato": None, "anterior": "1"})

    def test_candidato_registrado_antes_de_mover_se_conserva(self):
        """Un candidato que el entrenador registra entre la lectura de promover y el borrado del alias es
        otra versión: se promueve la leída y el nuevo candidato queda para revisión."""
        registro_mlflow.registrar_candidato(self.client, self.candidato, self.informe({"Ridge": "apto"}))
        original = registro_mlflow._par_compatible
        nuevas = []

        def y_registra(*a, **k):
            nuevas.append(self.otro_candidato_ridge())
            return original(*a, **k)
        with patch.object(registro_mlflow, "_par_compatible", side_effect=y_registra), patch("sys.stdout"):
            hecho = registro_mlflow.promover(self.client, "Ridge", self.releases)
        self.assertEqual(nuevas, ["3"])
        self.assertEqual(self.alias("Ridge"), {"operativo": "2", "candidato": "3", "anterior": "1"})
        self.assertEqual(hecho, {"Ridge": {"operativo": "2", "candidato": "3", "anterior": "1"}})
        self.assertEqual(self.release_activa()["versions"], {"Ridge": "2", "SARIMAX": "1", "LightGBM": "1", "ElasticNet": "1"})

    def test_candidato_registrado_durante_mover_aborta_y_se_conserva(self):
        """Si el candidato cambia después de que _mover leyó los alias (mientras valida la release), el
        borrado no se hace: RuntimeError, se deshace lo movido y el nuevo candidato queda."""
        registro_mlflow.registrar_candidato(self.client, self.candidato, self.informe({"Ridge": "apto"}))
        original = registro_mlflow._armar
        nuevas = []

        def y_registra(*a, **k):
            if not nuevas:                    # la validación previa de _mover (la primera llamada)
                nuevas.append(self.otro_candidato_ridge())
            return original(*a, **k)
        with patch.object(registro_mlflow, "_armar", side_effect=y_registra), patch("sys.stdout"), \
                self.assertRaisesRegex(RuntimeError, "«candidato» de Pulso-Ridge cambió"):
            registro_mlflow.promover(self.client, "Ridge", self.releases)
        self.assertEqual(nuevas, ["3"])
        self.assertEqual(self.alias("Ridge"), {"operativo": "1", "candidato": "3", "anterior": None})
        self.assertEqual(self.release_activa(), self.primera)

    def test_alias_cambiado_por_otro_proceso_runtimeerror_sin_mover_nada_mas(self):
        registro_mlflow.registrar_candidato(self.client, self.candidato,
                                            self.informe({"Ridge": "apto", "SARIMAX": "apto", "LightGBM": "apto"}))
        antes = self.todos()
        llamadas = self.espiar_alias()
        original = registro_mlflow._armar
        externo = []

        def otro_proceso(*a, **k):
            if not externo:   # tras leer los alias: otro proceso pone «operativo» de SARIMAX en la v2
                self.client.set_registered_model_alias("Pulso-SARIMAX", "operativo", "2")
                externo.append(len(llamadas))
            return original(*a, **k)
        with patch.object(registro_mlflow, "_armar", side_effect=otro_proceso), \
                patch.object(registro_mlflow, "activate", wraps=registro_mlflow.activate) as activar, \
                patch("sys.stdout"), self.assertRaisesRegex(RuntimeError, "«operativo» de Pulso-SARIMAX cambió"):
            registro_mlflow.promover(self.client, NAMES, self.releases)
        activar.assert_not_called()
        propias = llamadas[externo[0]:]
        # Se movieron Ridge (3 alias) y el «anterior» de SARIMAX; nada después del cambio detectado, nada de
        # LightGBM, y luego se deshicieron esos 4 en orden inverso.
        self.assertEqual(propias[:4], [("set_registered_model_alias", "Pulso-Ridge", "anterior", "1"),
                                       ("set_registered_model_alias", "Pulso-Ridge", "operativo", "2"),
                                       ("delete_registered_model_alias", "Pulso-Ridge", "candidato"),
                                       ("set_registered_model_alias", "Pulso-SARIMAX", "anterior", "1")])
        self.assertEqual(propias[4:], [("delete_registered_model_alias", "Pulso-SARIMAX", "anterior"),
                                       ("set_registered_model_alias", "Pulso-Ridge", "candidato", "2"),
                                       ("set_registered_model_alias", "Pulso-Ridge", "operativo", "1"),
                                       ("delete_registered_model_alias", "Pulso-Ridge", "anterior")])
        self.assertFalse(any(c[1] == "Pulso-LightGBM" for c in propias))
        esperado = dict(antes, SARIMAX=dict(antes["SARIMAX"], operativo="2"))   # el cambio ajeno se respeta
        self.assertEqual(self.todos(), esperado)
        self.assertEqual(self.release_activa(), self.primera)

    def test_rollback_no_pisa_alias_ajenos_y_si_falla_avisa_y_relanza_el_original(self):
        import io
        registro_mlflow.registrar_candidato(self.client, self.candidato, self.informe({"Ridge": "apto"}))

        def activate_ajeno(*a, **k):
            # Otro proceso cambia «anterior» después de que _mover lo puso en la v1.
            self.client.set_registered_model_alias("Pulso-Ridge", "anterior", "2")
            raise ValueError("activación rota")
        with patch.object(registro_mlflow, "activate", side_effect=activate_ajeno), \
                self.assertRaisesRegex(ValueError, "activación rota"):
            registro_mlflow.promover(self.client, "Ridge", self.releases)
        self.assertEqual(self.alias("Ridge"), {"operativo": "1", "candidato": "2", "anterior": "2"})
        self.assertEqual(self.release_activa(), self.primera)
        # El rollback falla al restaurar un alias: aviso por stderr con lo pendiente y se relanza el original.
        self.client.delete_registered_model_alias("Pulso-Ridge", "anterior")
        original = self.client.delete_registered_model_alias
        fallar = []

        def borrar(*a, **k):
            if fallar:
                raise ConnectionError("sin MLflow")
            return original(*a, **k)

        def activate_falla(*a, **k):
            fallar.append(True)
            raise ValueError("activación rota otra vez")
        err = io.StringIO()
        with patch.object(registro_mlflow, "activate", side_effect=activate_falla), \
                patch.object(self.client, "delete_registered_model_alias", side_effect=borrar), \
                patch("sys.stderr", err), self.assertRaisesRegex(ValueError, "activación rota otra vez"):
            registro_mlflow.promover(self.client, "Ridge", self.releases)
        self.assertIn("corríjalos a mano", err.getvalue())
        self.assertIn("Pulso-Ridge «anterior» -> None", err.getvalue())
        self.assertIn("sin MLflow", err.getvalue())
        # Lo demás sí se restauró; solo «anterior» quedó pendiente (en la v1 puesta por _mover).
        self.assertEqual(self.alias("Ridge"), {"operativo": "1", "candidato": "2", "anterior": "1"})

    # ------------------------------------------------------------------ registrar_candidato (F, G)
    def test_corrida_no_apta_retira_el_candidato_previo(self):
        primera = registro_mlflow.registrar_candidato(
            self.client, self.candidato, self.informe({"Ridge": "apto", "SARIMAX": "apto", "LightGBM": "apto"}))
        self.assertEqual(primera["versiones"], {n: "2" for n in NAMES})
        # Corrida 2: Ridge apto con artefactos nuevos y el par no apto.
        otro = copiar_produccion(self.base / "otro", vigencia=VIGENCIA_CANDIDATO, ajuste_ridge=0.5)
        inf = self.informe({"Ridge": "apto", "SARIMAX": "apto", "LightGBM": "no_apto"})
        inf.update(corte="2026-12-02", corrida="20261212T033000-manual")
        segunda = registro_mlflow.registrar_candidato(self.client, otro, inf)
        self.assertEqual(segunda["versiones"], {"Ridge": "3"})
        self.assertEqual(self.alias("Ridge"), {"operativo": "1", "candidato": "3", "anterior": None})
        for n in ("SARIMAX", "LightGBM"):
            self.assertEqual(self.alias(n), {"operativo": "1", "candidato": None, "anterior": None})
            self.assertEqual(len(self.client.search_model_versions(f"name = 'Pulso-{n}'")), 2)  # no se borra
        with self.assertRaisesRegex(ValueError, "candidato"):
            registro_mlflow.promover(self.client, "SARIMAX,LightGBM", self.releases)
        self.assertEqual(self.client.get_run(segunda["run_id"]).info.status, "FINISHED")
        # Corrida 3: Ridge no apto y el par apto -> Ridge pierde su candidato; el par vuelve (misma huella
        # que en la corrida 1: reutiliza la v2).
        inf = self.informe({"Ridge": "no_apto", "SARIMAX": "apto", "LightGBM": "apto"})
        tercera = registro_mlflow.registrar_candidato(self.client, self.candidato, inf)
        self.assertEqual(tercera["versiones"], {"SARIMAX": "2", "LightGBM": "2"})
        self.assertEqual(self.alias("Ridge"), {"operativo": "1", "candidato": None, "anterior": None})
        for n in ("SARIMAX", "LightGBM"):
            self.assertEqual(self.alias(n)["candidato"], "2")
        # Corrida 4: nada apto -> ningún candidato.
        cuarta = registro_mlflow.registrar_candidato(self.client, self.candidato, self.informe({}))
        self.assertEqual(cuarta["versiones"], {})
        for n in NAMES:
            self.assertEqual(self.alias(n), {"operativo": "1", "candidato": None, "anterior": None})
        self.assertEqual(self.activar(), self.primera)

    def test_reintento_que_solo_cambia_la_corrida_reutiliza_la_version(self):
        import mlflow
        inf1 = self.informe({"Ridge": "apto", "SARIMAX": "apto", "LightGBM": "apto"})
        inf2 = dict(inf1, corrida="20261211T041500-mensual-2")
        h1 = registro_mlflow.registrar_candidato(self.client, self.candidato, inf1)
        h2 = registro_mlflow.registrar_candidato(self.client, self.candidato, inf2)
        self.assertEqual(h1["versiones"], {n: "2" for n in NAMES})
        self.assertEqual(h2["versiones"], h1["versiones"])
        self.assertNotEqual(h1["run_id"], h2["run_id"])          # cada intento tiene su corrida
        self.assertEqual(self.client.get_run(h2["run_id"]).data.tags["corrida"], inf2["corrida"])
        for n in NAMES:
            self.assertEqual(len(self.client.search_model_versions(f"name = 'Pulso-{n}'")), 2)
            self.assertEqual(self.alias(n)["candidato"], "2")
        ficha = mlflow.artifacts.load_dict(
            self.client.get_model_version("Pulso-Ridge", "2").source.rstrip("/") + "/ficha.json")
        self.assertNotIn("corrida", ficha["datos"])
        self.assertEqual(ficha["datos"]["corte"], "2026-12-01")
        # Control: otro corte sí es otra versión.
        h3 = registro_mlflow.registrar_candidato(self.client, self.candidato, dict(inf1, corte="2026-12-02"))
        self.assertEqual(h3["versiones"], {n: "3" for n in NAMES})


if __name__ == "__main__":
    unittest.main()
