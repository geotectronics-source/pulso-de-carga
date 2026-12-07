"""Pruebas sin red de la demo guiada del tablero (F6c): dist/guia.js y su enlace en dist/index.html.

Node carga el guia.js real con un documento mínimo y devuelve los pasos. Se comprueba el contenido del
recorrido (cuántos pasos, que cada zona exista en el HTML, que el texto sea breve) y que el script no
escriba HTML ni toque datos. El comportamiento en pantalla se verificó en el navegador (docs/F6b)."""
import json
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from engine import ROOT

DIST = ROOT / "dist"
NODE = shutil.which("node")
INDEX = (DIST / "index.html").read_text(encoding="utf-8")
JS = (DIST / "guia.js").read_text(encoding="utf-8")
PESTANAS = {"tabForecast", "tabOperation", "tabAssistant"}

CARGA = r"""
const fs=require('fs'),vm=require('vm');
const boton={};
globalThis.window=globalThis;
globalThis.location={search:process.argv[3]||"",hash:""};
globalThis.document={getElementById:id=>id==="tourStart"?boton:null,querySelector:()=>null,addEventListener(){}};
let programado=0;
globalThis.setTimeout=()=>{programado++;};
vm.runInThisContext(fs.readFileSync(process.argv[2],'utf8'));
console.log(JSON.stringify({pasos:window.PULSO_GUIA.pasos,api:Object.keys(window.PULSO_GUIA).sort(),boton:typeof boton.onclick,programado}));
"""


def cargar(busqueda=""):
    with tempfile.TemporaryDirectory() as tmp:
        js = Path(tmp) / "carga.js"
        js.write_text(CARGA, encoding="utf-8")
        r = subprocess.run([NODE, str(js), str(DIST / "guia.js"), busqueda], capture_output=True, text=True,
                           encoding="utf-8", timeout=60)
    if r.returncode:
        raise AssertionError(r.stderr)
    return json.loads(r.stdout)


def existe(selector: str) -> bool:
    """Cada parte del selector (#id, .clase o etiqueta) aparece en index.html."""
    for parte in re.findall(r"#[\w-]+|\.[\w-]+|\b[a-z]+\b(?![\w-]*\()", selector.replace(":last-child", "")):
        if parte.startswith("#"):
            ok = f'id="{parte[1:]}"' in INDEX
        elif parte.startswith("."):
            ok = re.search(r'class="[^"]*\b' + re.escape(parte[1:]) + r'\b', INDEX) is not None
        else:
            ok = f"<{parte}" in INDEX
        if not ok:
            return False
    return True


@unittest.skipUnless(NODE, "node no está instalado")
class Recorrido(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.guia = cargar()
        cls.pasos = cls.guia["pasos"]

    def test_entre_ocho_y_diez_pasos_completos(self):
        self.assertTrue(8 <= len(self.pasos) <= 10, len(self.pasos))
        for p in self.pasos:
            self.assertEqual(sorted(set(p) - {"respaldo"}), ["objetivos", "pestana", "tema", "texto", "titulo"], p["titulo"])
            self.assertIn(p["pestana"], PESTANAS)
            self.assertTrue(p["tema"] and p["titulo"])
        self.assertEqual(len({p["titulo"] for p in self.pasos}), len(self.pasos))

    def test_recorre_las_tres_pestanas_y_empieza_sin_zona(self):
        self.assertEqual({p["pestana"] for p in self.pasos}, PESTANAS)
        self.assertEqual(self.pasos[0]["objetivos"], [])                    # la bienvenida va al centro
        self.assertTrue(all(p["objetivos"] for p in self.pasos[1:]))

    def test_cada_zona_existe_en_el_html(self):
        for p in self.pasos:
            for selector in p["objetivos"] + p.get("respaldo", []):
                self.assertTrue(existe(selector), (p["titulo"], selector))

    def test_texto_breve_para_quien_no_conoce_el_tema(self):
        for p in self.pasos:
            self.assertTrue(2 <= len(p["texto"]) <= 4, p["titulo"])
            for parrafo in p["texto"]:
                self.assertLessEqual(len(parrafo), 330, (p["titulo"], parrafo[:40]))
                self.assertEqual(parrafo.count("**") % 2, 0, parrafo[:40])  # negritas bien cerradas
            self.assertLessEqual(sum(map(len, p["texto"])), 760, p["titulo"])
        todo = " ".join(t for p in self.pasos for t in p["texto"])
        for termino in ("**MW**", "**AMM**", "**programa**", "**corte**", "**MAE**", "**UMD**"):
            self.assertIn(termino, todo)                                    # los términos del oficio se explican

    def test_boton_del_encabezado_y_arranque_con_demo_en_la_direccion(self):
        self.assertEqual((self.guia["boton"], self.guia["programado"]), ("function", 0))
        self.assertEqual(self.guia["api"], ["abrir", "cerrar", "pasos"])
        self.assertEqual(cargar("?demo")["programado"], 1)
        self.assertEqual(cargar("?dia=2026-12-07&demo")["programado"], 1)
        self.assertEqual(cargar("?demostracion")["programado"], 0)
        encabezado = INDEX[INDEX.index("<header>"):INDEX.index("</header>")]
        self.assertIn('id="tourStart"', encabezado)
        self.assertLess(INDEX.index('src="panel.js"'), INDEX.index('src="guia.js"'))

    def test_solo_lee_la_pagina(self):
        for prohibido in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "localStorage", "fetch("):
            self.assertNotIn(prohibido, JS)


if __name__ == "__main__":
    unittest.main()
