"""Chequeos estáticos del tablero (dist/) sin navegador: enlaces de index.html, ids que usa la pestaña
Asistente, el HTML portátil de train.write_portable (escrito en una ruta temporal) y `node --check`."""
import json
import re
import shutil
import subprocess
import tempfile
import unittest
from html.parser import HTMLParser
from pathlib import Path
from unittest.mock import patch

import train

ROOT = Path(__file__).resolve().parent
DIST = ROOT / "dist"
INDEX = (DIST / "index.html").read_text(encoding="utf-8")
NODE = shutil.which("node")


def referencias(html):
    return re.findall(r'<link rel="stylesheet" href="([^"]+)">', html) + re.findall(r'<script src="([^"]+)"></script>', html)


def assets():
    """Hojas de estilo y scripts del tablero: dist/*.css, dist/*.js y dist/vendor/*.js."""
    return sorted(str(p.relative_to(DIST)).replace("\\", "/") for p in
                  [*DIST.glob("*.css"), *DIST.glob("*.js"), *(DIST / "vendor").glob("*.js")])


class IndexHtml(unittest.TestCase):
    def test_enlaza_cada_asset_existente_y_solo_existentes(self):
        refs = referencias(INDEX)
        self.assertEqual(len(refs), len(set(refs)), "asset enlazado dos veces")
        for r in refs:
            self.assertTrue((DIST / r).is_file(), f"index.html enlaza {r}, que no existe")
        self.assertEqual(sorted(refs), assets())

    def test_ids_unicos(self):
        ids = re.findall(r'\sid="([^"]+)"', INDEX)
        dup = sorted({i for i in ids if ids.count(i) > 1})
        self.assertEqual(dup, [])

    def test_tres_pestanas_controlan_paneles_existentes(self):
        nav = re.search(r'<nav class="opTabs"[^>]*>(.*?)</nav>', INDEX, re.S).group(1)
        botones = re.findall(r'<button id="(\w+)" type="button" aria-pressed="(true|false)" aria-controls="(\w+)">([^<]+)</button>', nav)
        self.assertEqual([(b[0], b[3]) for b in botones],
                         [("tabForecast", "Pronóstico"), ("tabOperation", "Operación"), ("tabAssistant", "Asistente")])
        self.assertEqual([b[1] for b in botones], ["true", "false", "false"])
        for _, _, panel, _ in botones:
            self.assertRegex(INDEX, rf'<main id="{panel}"')
        self.assertRegex(INDEX, r'<main id="asistente" hidden')
        self.assertRegex(INDEX, r'<main id="operacion" hidden')

    def test_asistente_accesible(self):
        main = re.search(r'<main id="asistente".*?</main>', INDEX, re.S).group(0)
        self.assertRegex(main, r'<label for="aiQuestion">')
        self.assertRegex(main, r'<textarea id="aiQuestion" maxlength="500"')
        self.assertRegex(main, r'<label for="aiToken">')
        self.assertRegex(main, r'<input id="aiToken" type="password"')
        self.assertRegex(main, r'<div id="aiConversation" aria-live="polite"')
        self.assertRegex(main, r'<details id="aiLog"[^>]*><summary>Consultas de hoy</summary>')
        chips = re.findall(r'<button type="button" class="secondary" data-q="([^"]+)">', main)
        self.assertTrue(4 <= len(chips) <= 5, chips)
        self.assertTrue(all(len(c) <= 500 for c in chips))
        self.assertIn("aiPortable", main)


class Assets(unittest.TestCase):
    def test_sin_caracteres_de_control(self):
        """Un NUL (p. ej. un «\\00FA» de Python escrito sin escapar) se ve como U+FFFD en el navegador y en el portátil."""
        control = re.compile(rb"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
        for name in [a for a in assets() if not a.startswith("vendor/")] + ["index.html"]:
            with self.subTest(name=name):
                datos = (DIST / name).read_bytes()
                self.assertIsNone(control.search(datos), f"{name}: byte de control en {control.search(datos) and control.search(datos).start()}")
                datos.decode("utf-8")

    def test_placeholder_de_la_conversacion(self):
        css = (DIST / "asistente.css").read_text(encoding="utf-8")
        texto = re.search(r'#aiConversation:empty::before\{content:"([^"]*)"', css).group(1)
        texto = re.sub(r"\\([0-9A-Fa-f]{1,6}) ?", lambda m: chr(int(m.group(1), 16)), texto)
        self.assertEqual(texto, "Aún no hay preguntas en esta sesión.")


class AsistenteJs(unittest.TestCase):
    JS = (DIST / "asistente.js").read_text(encoding="utf-8")

    def test_ids_referenciados_existen(self):
        ids = set(re.findall(r'\bel\("([^"]+)"\)', self.JS)) | set(re.findall(r'getElementById\("([^"]+)"\)', self.JS))
        ids |= set(re.findall(r'querySelectorAll?\("#([\w-]+)', self.JS))
        ids |= {i for lista in re.findall(r'for\(const id of \[([^\]]+)\]\)', self.JS) for i in re.findall(r'"([^"]+)"', lista)}
        self.assertGreater(len(ids), 15)
        faltan = sorted(i for i in ids if not re.search(rf'\sid="{re.escape(i)}"', INDEX))
        self.assertEqual(faltan, [])

    def test_texto_del_servidor_sin_innerhtml_y_token_solo_en_sesion(self):
        for prohibido in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "localStorage"):
            self.assertFalse(prohibido in self.JS, f"asistente.js usa {prohibido}")
        self.assertTrue("sessionStorage" in self.JS and '"X-Pulso-Token"' in self.JS)
        self.assertIsNone(re.search(r'[?&]token=', self.JS, re.I), "el token no va en la URL")

    def test_rutas_y_tiempo_de_espera(self):
        self.assertIn('fetch("/api/asistente",{method:"POST"', self.JS)
        self.assertIn('"/api/asistente/estado"', self.JS)
        self.assertIn('"/api/asistente/consultas?dia="', self.JS)
        self.assertIn("TIMEOUT=120000", self.JS)
        for status in ("401", "403", "422", "429", "503"):
            self.assertIn("s===" + status, self.JS)


class Portable(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        repo = ROOT / "Demo_Pulso.html"
        antes = repo.stat().st_mtime_ns if repo.exists() else None
        cls.tmp = tempfile.TemporaryDirectory()
        cls.out = Path(cls.tmp.name) / "Demo_Pulso.html"
        cls.ret = train.write_portable(out=cls.out)
        cls.html = cls.out.read_text(encoding="utf-8")
        cls.repo_intacto = (repo.stat().st_mtime_ns if repo.exists() else None) == antes

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def test_no_toca_el_demo_del_repositorio(self):
        self.assertTrue(self.repo_intacto)
        self.assertEqual(Path(self.ret), self.out)

    def test_incrusta_todos_los_estilos_y_scripts(self):
        self.assertIn('<html data-pulso-portable="true" lang="es-GT">', self.html)
        self.assertEqual(referencias(self.html), [], "quedan <link>/<script src> locales sin incrustar")
        self.assertNotRegex(self.html, r'<script[^>]+src="(?!https?:)[^"]+\.js"')
        self.assertNotRegex(self.html, r'<link[^>]+href="[^"]+\.css"')
        self.assertEqual(self.html.count("<style>"), len([a for a in assets() if a.endswith(".css")]))
        self.assertEqual(self.html.count("<script>"), len([a for a in assets() if a.endswith(".js")]))
        for name in ("asistente.css", "asistente.js", "operacion.css", "operacion.js", "style.css"):
            firma = (DIST / name).read_text(encoding="utf-8").strip().splitlines()[-1].strip()
            self.assertIn(firma, self.html, name)
        self.assertIn('<main id="asistente" hidden', self.html)

    @unittest.skipUnless(NODE, "node no está instalado")
    def test_scripts_incrustados_compilan(self):
        bloques = re.findall(r"<script>(.*?)</script>", self.html, re.S)
        self.assertEqual(len(bloques), len([a for a in assets() if a.endswith(".js")]))
        for i, js in enumerate(bloques):
            f = Path(self.tmp.name) / f"inline_{i}.js"
            f.write_text(js, encoding="utf-8")
            r = subprocess.run([NODE, "--check", str(f)], capture_output=True, text=True, timeout=60)
            self.assertEqual(r.returncode, 0, f"script incrustado {i}: {r.stderr[-800:]}")


class Etiquetas(HTMLParser):
    def __init__(self):
        super().__init__()
        self.inicio = []

    def handle_starttag(self, tag, attrs):
        self.inicio.append(tag)


class PortableTextoHostil(unittest.TestCase):
    """Texto del AMM en un snapshot con «</SCRIPT>», «</ScRiPt» y «<!--<script>»: no cierra el script incrustado
    ni crea elementos HTML, y en JS sigue siendo el mismo texto."""
    HOSTIL = "</SCRIPT><img src=x onerror=alert(document.domain)></ScRiPt ><!--<script>"

    def portable(self):
        """HTML portátil con el snapshot hostil, escrito en una carpeta temporal: (carpeta, html, bloques <script>)."""
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        shutil.copytree(DIST, root / "dist")
        (root / "dist" / "op_snapshot.js").write_text("window.OP_SNAPSHOTS=" + json.dumps({"x": self.HOSTIL}) + ";",
                                                     encoding="utf-8")
        with patch.object(train, "ROOT", root):
            out = train.write_portable(out=root / "Demo.html")
        html = Path(out).read_text(encoding="utf-8")
        return root, html, re.findall(r"<script>(.*?)</script>", html, re.S)

    def test_escapa_cierre_de_script_en_cualquier_mayuscula(self):
        _, html, bloques = self.portable()
        n = len([a for a in assets() if a.endswith(".js")])
        self.assertEqual(len(re.findall(r"(?i)</script", html)), n)
        self.assertEqual(len(bloques), n)
        self.assertFalse(any("<!--" in b for b in bloques))
        p = Etiquetas()
        p.feed(html)
        self.assertNotIn("img", p.inicio)
        self.assertEqual(p.inicio.count("script"), n)

    # Prueba aparte (no un «if NODE:» dentro de la anterior) para que sin Node quede listada como omitida.
    @unittest.skipUnless(NODE, "node no está instalado: texto hostil en JS no verificado")
    def test_texto_hostil_intacto_en_js_con_node(self):
        root, _, bloques = self.portable()
        snap = next(b for b in bloques if b.startswith("window.OP_SNAPSHOTS="))
        f = root / "snap.js"
        f.write_text("const window={};" + snap + "console.log(JSON.stringify(window.OP_SNAPSHOTS.x));", encoding="utf-8")
        r = subprocess.run([NODE, str(f)], capture_output=True, text=True, encoding="utf-8", timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(json.loads(r.stdout), self.HOSTIL)


@unittest.skipUnless(NODE, "node no está instalado")
class NodeCheck(unittest.TestCase):
    def test_cada_script_del_tablero_compila(self):
        for name in assets():
            if not name.endswith(".js"):
                continue
            with self.subTest(name=name):
                r = subprocess.run([NODE, "--check", str(DIST / name)], capture_output=True, text=True, timeout=60)
                self.assertEqual(r.returncode, 0, r.stderr[-800:])


if __name__ == "__main__":
    unittest.main()
