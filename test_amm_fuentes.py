"""Pruebas sin red de amm_fuentes: se sustituye amm_fuentes.http_get (o urlopen) con unittest.mock."""
import base64
import csv
import io
import socket
import unittest
import zipfile
from datetime import date
from pathlib import Path
from unittest.mock import patch

import amm_fuentes as af

ROOT = Path(__file__).resolve().parent
EJEMPLOS = ROOT / "datos" / "ejemplos_AMM"
DIA = date(2026, 11, 29)
P = "https://www.amm.org.gt/pdfs2/programas_despacho/01_PROGRAMAS_DE_DESPACHO_DIARIO/2026/"


def respuesta(status=200, body=b"", tipo="text/html; charset=UTF-8", **extra):
    return dict(status=status, body=body, headers={"Content-Type": tipo, **extra}, url_final="https://www.amm.org.gt/")


def zip_con(nombre, raw):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr(nombre, raw)
    return buf.getvalue()


def historico(columna, day):
    with open(ROOT / "historico.csv", encoding="utf-8-sig", newline="") as f:
        filas = [r for r in csv.DictReader(f) if r["date"] == day.isoformat()]
    return [float(r[columna]) for r in sorted(filas, key=lambda r: int(r["hour"]))]


PD_HTML = f"""<html><body><a href="{P}01_PROGRAMAS_DE_DESPACHO_DIARIO/12_DICIEMBRE/WEB03122026.xlsx">Original</a>
<a href="{P}02_PROGRAMAS_NUEVAS_VERSIONES/12_DICIEMBRE/WEB03122026V1.xlsx">V1</a>
<a href="{P}03_PROGRAMAS_DE_REDESPACHO/12_DICIEMBRE/WEB03122026R1_0501.xlsx">R1</a>
<a href="{P}01_PROGRAMAS_DE_DESPACHO_DIARIO/12_DICIEMBRE/WEB02122026.xlsx">otra fecha</a>
<a href="https://otro.example.com/WEB03122026V9.xlsx">ajeno</a></body></html>""".encode()
# Página real de pd.php para una fecha sin programa (05-06/12/2026 consultadas el 04/12/2026, 516 bytes).
PD_VACIO = b"""<html><head><style type="text/css">.titulo {color: #68a9d2;}</style>
<title>AMM - Despachos Diarios</title></head><body><span class="titulo">Despacho Diario<br></span>
No se encontraron despachos diarios cargados</body></html>"""


class Programa(unittest.TestCase):
    def test_original_v1_r1_vigente_v1_y_redespacho_aparte(self):
        with patch.object(af, "http_get", return_value=respuesta(body=PD_HTML)) as get:
            lista = af.programas_publicados(date(2026, 12, 3))
        self.assertEqual(get.call_args[0][0], "https://www.amm.org.gt/pd.php?fecha=03122026&mes=12&anio=2026")
        self.assertEqual([(x["clase"], x["version"]) for x in lista], [("original", 0), ("V", 1), ("R", 1)])
        self.assertEqual(af.vigente(lista)["nombre"], "WEB03122026V1.xlsx")
        r = next(x for x in lista if x["clase"] == "R")
        self.assertEqual((r["nombre"], r["hora"]), ("WEB03122026R1_0501.xlsx", "0501"))
        self.assertIsNone(af.vigente([r]))

    def test_vigente_prefiere_mayor_version_y_publicado(self):
        lista = [dict(clase="original", version=0, publicado=False, nombre="a"),
                 dict(clase="V", version=2, publicado=False, nombre="b"),
                 dict(clase="V", version=2, publicado=True, nombre="c"),
                 dict(clase="R", version=5, publicado=False, nombre="d")]
        self.assertEqual(af.vigente(lista)["nombre"], "c")

    def test_pd_sin_enlaces_es_sin_publicacion(self):
        with patch.object(af, "http_get", return_value=respuesta(body=PD_VACIO)):
            with self.assertRaises(af.SinPublicacion) as ctx:
                af.programas_publicados(date(2026, 12, 5))
        self.assertEqual(ctx.exception.estado, "sin_publicacion")

    def test_pd_con_pagina_inesperada_es_error_de_acceso(self):
        # Mantenimiento, error PHP o bloqueo servidos con 200: no es «aún sin publicación».
        for html in (b"<html><body><h1>Sitio en mantenimiento</h1></body></html>", b"", b"<html><body></body></html>"):
            with patch.object(af, "http_get", return_value=respuesta(body=html)):
                with self.assertRaises(af.ErrorAcceso, msg=html):
                    af.programas_publicados(date(2026, 12, 5))

    def test_programa_de_ejemplo_coincide_con_historico(self):
        raw = (EJEMPLOS / "WEB29112026V1.xlsx").read_bytes()
        lectura = af.leer_programa(raw, DIA, "WEB29112026V1.xlsx")
        for a, b in zip(lectura["programa"], historico("program", DIA)):
            self.assertAlmostEqual(a, b, delta=0.01)
        self.assertEqual(len(lectura["programa"]), 24)
        self.assertEqual(lectura["fecha_libro"], "2026-11-29")

    def test_programa_otra_fecha_o_no_xlsx_es_invalido(self):
        raw = (EJEMPLOS / "WEB29112026V1.xlsx").read_bytes()
        with self.assertRaises(af.ArchivoInvalido):
            af.leer_programa(raw, date(2026, 11, 28), "WEB28112026V1.xlsx")
        with self.assertRaises(af.ArchivoInvalido):
            af.leer_programa(b"<html>error</html>", DIA, "WEB29112026V1.xlsx")

    def test_descargar_programa_registra_huella_y_cabeceras(self):
        raw = (EJEMPLOS / "WEB29112026V1.xlsx").read_bytes()
        item = dict(nombre="WEB29112026V1.xlsx", url=P + "02_PROGRAMAS_NUEVAS_VERSIONES/11_NOVIEMBRE/WEB29112026V1.xlsx",
                    clase="V", version=1, hora=None, publicado=False)
        r = respuesta(body=raw, tipo="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                      **{"Last-Modified": "Sat, 28 Nov 2026 20:00:00 GMT", "ETag": '"abc"'})
        with patch.object(af, "http_get", return_value=r):
            d = af.descargar_programa(item, DIA)
        self.assertEqual((d["clase"], d["version"], d["bytes"], d["etag"]), ("V", 1, len(raw), '"abc"'))
        self.assertEqual(len(d["sha256"]), 64)
        self.assertTrue(d["consultado"].endswith("-06:00"))
        self.assertEqual(len(d["lectura"]["programa"]), 24)


class Posdespacho(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.libro = (EJEMPLOS / "29 noviembre 2026.xlsx").read_bytes()
        cls.zip = zip_con("29 noviembre 2026.xlsx", cls.libro)

    def setUp(self):
        af._cache_indice.clear()

    def test_zip_en_memoria_coincide_con_historico(self):
        lec = af.leer_posdespacho(self.zip, DIA)
        self.assertEqual((lec["miembro"], lec["fecha_libro"]), ("29 noviembre 2026.xlsx", "2026-11-29"))
        self.assertEqual(len(lec["horas"]), 24)
        for a, b in zip(lec["horas"], historico("actual", DIA)):
            self.assertAlmostEqual(a, b, delta=0.01)
        self.assertEqual(lec, af.leer_posdespacho(self.libro, DIA) | {"miembro": "29 noviembre 2026.xlsx"})

    def test_mismo_zip_para_otra_fecha_es_invalido(self):
        with self.assertRaises(af.ArchivoInvalido):
            af.leer_posdespacho(self.zip, date(2026, 11, 30))
        # Aunque el miembro tuviera el nombre de la fecha pedida, manda la fecha escrita en el libro.
        with self.assertRaises(af.ArchivoInvalido) as ctx:
            af.leer_posdespacho(zip_con("30 noviembre 2026.xlsx", self.libro), date(2026, 11, 30))
        self.assertEqual(ctx.exception.estado, "archivo_invalido")

    def test_zip_corrupto_o_sin_libro_es_invalido(self):
        for raw in (self.zip[: len(self.zip) // 2], b"PK\x03\x04basura", zip_con("leeme.txt", b"x"),
                    zip_con("a.xlsx", b"PK") + b""):
            with self.assertRaises(af.ArchivoInvalido):
                af.leer_posdespacho(raw, DIA)

    def test_404_es_sin_publicacion(self):
        with patch.object(af, "http_get", return_value=respuesta(404, b"<html>404 Not Found</html>")):
            with self.assertRaises(af.SinPublicacion) as ctx:
                af.descargar_posdespacho(date(2026, 12, 3), indice=False)
        self.assertEqual(ctx.exception.status, 404)

    def test_timeout_es_error_de_acceso_con_reintentos(self):
        with patch.object(af, "urlopen", side_effect=socket.timeout("timed out")):
            with self.assertRaises(af.ErrorAcceso) as ctx:
                af.http_get("https://www.amm.org.gt/x.zip")
        self.assertEqual(ctx.exception.estado, "error_acceso")
        with patch.object(af, "ESPERAS", (3, 9)), patch.object(af.PARADA, "wait", return_value=False) as dormir, \
                patch.object(af, "http_get", side_effect=af.ErrorAcceso("timeout")) as get:
            with self.assertRaises(af.ErrorAcceso):
                af.descargar_posdespacho(DIA, indice=False)
        self.assertEqual(get.call_count, 3)
        self.assertEqual([c.args[0] for c in dormir.call_args_list], [3, 9])          # espera creciente
        self.assertEqual({c.kwargs["timeout"] for c in get.call_args_list}, {af.TIMEOUT})
        # Ruta interactiva (vista Operación): un solo intento, timeout corto y sin esperas.
        with patch.object(af, "ESPERAS", (3, 9)), patch.object(af.PARADA, "wait") as dormir, \
                patch.object(af, "http_get", side_effect=af.ErrorAcceso("timeout")) as get, af.modo_interactivo():
            with self.assertRaises(af.ErrorAcceso):
                af.descargar_posdespacho(DIA, indice=False)
        self.assertEqual((get.call_count, dormir.call_count), (1, 0))
        self.assertEqual(get.call_args.kwargs["timeout"], af.TIMEOUT_INTERACTIVO)

    def test_parada_corta_reintentos_y_descargas_lentas(self):
        with patch.object(af, "ESPERAS", (3, 9)), patch.object(af.PARADA, "wait", return_value=True), \
                patch.object(af, "http_get", side_effect=af.ErrorAcceso("timeout")) as get:
            with self.assertRaises(af.ErrorAcceso):
                af.descargar_posdespacho(DIA, indice=False)
        self.assertEqual(get.call_count, 1)

        class Lento:   # entrega bloques sin fin: el plazo total corta la descarga
            status, headers = 200, {}
            def __enter__(self): return self
            def __exit__(self, *a): return False
            def read(self, n): return b"x" * 10
            def geturl(self): return "https://www.amm.org.gt/x.zip"
        reloj = iter(range(0, 10 ** 6, 50))
        with patch.object(af, "urlopen", return_value=Lento()), patch.object(af.time, "monotonic", lambda: next(reloj)):
            with self.assertRaises(af.ErrorAcceso) as ctx:
                af.http_get("https://www.amm.org.gt/x.zip")
        self.assertIn("plazo total", str(ctx.exception))

    def test_5xx_y_403_son_error_de_acceso(self):
        with patch.object(af, "ESPERAS", ()):
            for st in (503, 403):
                with patch.object(af, "http_get", return_value=respuesta(st, b"<html></html>")):
                    with self.assertRaises(af.ErrorAcceso):
                        af.descargar_posdespacho(DIA, indice=False)

    def test_html_con_200_es_error_de_acceso(self):
        # Una página HTML con 200 donde se esperaba el ZIP no es el archivo: no hay evidencia de que
        # el AMM publicara un libro defectuoso (sería una página intermedia o de mantenimiento), así
        # que se clasifica como error de acceso y la fecha sigue pendiente para reintentar.
        mant = b"<!DOCTYPE html><html><body>Sitio en mantenimiento</body></html>"
        with patch.object(af, "http_get", return_value=respuesta(200, mant)):
            with self.assertRaises(af.ErrorAcceso):
                af.descargar_posdespacho(DIA, indice=False)
        no_existe = b"<html><body>El archivo solicitado no existe</body></html>"
        with patch.object(af, "http_get", return_value=respuesta(200, no_existe)):
            with self.assertRaises(af.SinPublicacion):
                af.descargar_posdespacho(DIA, indice=False)

    def test_indice_base64_resuelve_url_por_fecha(self):
        b = lambda s: base64.b64encode(s.encode()).decode()
        real = "https://www.amm.org.gt/pdfs2/post_despacho/POSDESPACHO_DIARIO/2026/11_NOVIEMBRE/PD20261128.zip\n"
        reg = "https://www.amm.org.gt/pdfs2/post_despacho/POSDESPACHO_DIARIO_REGIONAL/2026/11_NOVIEMBRE/PDR20261129.zip\n"
        html = (f'<a href="descarga.php?tp={b("RES_POSDDIARIO_REG")}&amp;rl={b(reg)}">Regional</a>'
                f'<a href="descarga.php?tp={b("RES_POSDDIARIO")}&amp;rl={b(real)}">Posdespacho</a>').encode()
        with patch.object(af, "http_get", return_value=respuesta(body=html)) as get:
            url = af.posdespacho_url(date(2026, 9, 15))
            self.assertEqual(af.posdespacho_url(date(2026, 12, 2)),
                             "https://www.amm.org.gt/pdfs2/post_despacho/POSDESPACHO_DIARIO/2026/12_DICIEMBRE/PD20261202.zip")
            self.assertEqual(af.ultimo_posdespacho(), real.strip())
        self.assertEqual(url, "https://www.amm.org.gt/pdfs2/post_despacho/POSDESPACHO_DIARIO/2026/09_SEPTIEMBRE/PD20260915.zip")
        self.assertEqual(get.call_count, 1)  # caché en memoria

    def test_indice_caido_usa_patron_documentado(self):
        with patch.object(af, "ESPERAS", ()), patch.object(af, "http_get", side_effect=af.ErrorAcceso("red")):
            url = af.posdespacho_url(date(2026, 1, 15))
        self.assertEqual(url, af.PD_BASE + "2026/01_ENERO/PD20260115.zip")

    def test_descargar_posdespacho_completo(self):
        z = respuesta(body=self.zip, tipo="application/zip", **{"Last-Modified": "Mon, 30 Nov 2026 18:00:03 GMT"})
        with patch.object(af, "http_get", return_value=z):
            d = af.descargar_posdespacho(DIA, indice=False)
        self.assertEqual(d["nombre"], "PD20261129.zip")
        self.assertEqual(d["sha256"], af._sha(self.zip))
        self.assertEqual(d["huella_version"], af._sha(self.libro))
        self.assertEqual(d["last_modified"], "Mon, 30 Nov 2026 18:00:03 GMT")
        self.assertEqual(len(d["lectura"]["horas"]), 24)


if __name__ == "__main__":
    unittest.main()
