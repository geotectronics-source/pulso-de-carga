"""Pruebas sin red de la demo guiada del tablero (F6c): dist/guia.js y su enlace en dist/index.html.

Node carga el guia.js real con un documento mínimo y devuelve los pasos. Se comprueba el contenido del
recorrido (cuántos pasos, que cada zona exista en el HTML, que el texto sea breve) y que el script no
escriba HTML ni toque datos. Con un documento falso un poco más completo (ZONAS) se abre la guía de verdad
para ver qué resalta y adónde va el foco. El comportamiento en pantalla se verificó en el navegador (docs/F6b)."""
import json
import re
import shutil
import subprocess
import tempfile
import unittest
from html.parser import HTMLParser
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


# Documento falso con lo justo para abrir la guía: cada zona mide lo que diga ZONAS ([ancho, alto]; null = oculta,
# sin rectángulos; [ancho, 0] = a la vista pero vacía, como un <p> sin texto). Las demás miden 400 × 200.
ABRIR = r"""
const fs=require('fs'),vm=require('vm');
const [,,archivo,caso,zonasJson]=process.argv, ZONAS=JSON.parse(zonasJson||"{}"), creados=[];
class El{constructor(tag){this.tagName=tag.toUpperCase();this.children=[];this.attrs={};this.hidden=false;this.disabled=false;this.className="";this.textContent="";this.tam=[400,200];
    const c=new Set();this.classList={add:x=>c.add(x),remove:x=>c.delete(x),contains:x=>c.has(x)};creados.push(this);}
  setAttribute(k,v){this.attrs[k]=String(v);} getAttribute(k){return k in this.attrs?this.attrs[k]:null;} removeAttribute(k){delete this.attrs[k];}
  append(...n){this.children.push(...n);} replaceChildren(...n){this.children=n;} click(){this.onclick?.();}
  focus(){if(!this.disabled)document.activeElement=this;}
  getBoundingClientRect(){const [w,h]=this.tam||[0,0];return {top:300,left:30,right:30+w,bottom:300+h,width:w,height:h};}
  getClientRects(){return this.tam?[this.getBoundingClientRect()]:[];}
  get offsetWidth(){return 450;} get offsetHeight(){return this.alto||260;}}
const zonas={}, zona=s=>zonas[s]||(zonas[s]=Object.assign(new El("div"),{tam:s in ZONAS?ZONAS[s]:[400,200]}));
const tabs={};for(const id of ["tabForecast","tabOperation","tabAssistant"]){const t=new El("button");t.setAttribute("aria-pressed",String(id==="tabForecast"));
  t.onclick=()=>{for(const k in tabs)tabs[k].setAttribute("aria-pressed",String(k===id));};tabs[id]=t;}
globalThis.window=globalThis;
Object.assign(globalThis,{location:{search:"",hash:""},innerHeight:800,scrollX:0,scrollY:0,scrollTo(){},addEventListener(){},removeEventListener(){},requestAnimationFrame:()=>0});
globalThis.document={body:Object.assign(new El("body"),{alto:3000}),documentElement:{clientWidth:1280},activeElement:null,
  getElementById:id=>tabs[id]||null,querySelector:zona,createElement:t=>new El(t),addEventListener(){},removeEventListener(){}};
document.activeElement=document.body;
vm.runInThisContext(fs.readFileSync(archivo,'utf8'));
const G=window.PULSO_GUIA, de=c=>creados.find(e=>e.className===c), boton=t=>creados.find(e=>e.tagName==="BUTTON"&&e.textContent===t);
const out={};
if(caso==="anterior"){
  G.abrir(1);const prev=boton("← Anterior");prev.focus();prev.click();
  const a=document.activeElement;out.paso=de("tourCount").textContent;out.foco=a.textContent;out.focoDeshabilitado=a.disabled;out.anteriorDeshabilitado=prev.disabled;
}else{
  G.abrir(Number(caso));const spot=de("tourSpot");
  out.zona=spot.hidden?null:spot.attrs.style;out.oscuro=de("tourVeil").classList.contains("dim");out.nota=!de("tourNote").hidden;
}
console.log(JSON.stringify(out));
"""


def abrir(caso, zonas=None):
    """Abre la guía en el documento falso: caso «5» es el paso 6; «anterior» vuelve del paso 2 al 1 con el foco en «Anterior»."""
    with tempfile.TemporaryDirectory() as tmp:
        js = Path(tmp) / "abrir.js"
        js.write_text(ABRIR, encoding="utf-8")
        r = subprocess.run([NODE, str(js), str(DIST / "guia.js"), str(caso), json.dumps(zonas or {})], capture_output=True,
                           text=True, encoding="utf-8", timeout=60)
    if r.returncode:
        raise AssertionError(r.stderr)
    return json.loads(r.stdout)


def luminancia(hexa):
    c = [int(hexa[i:i + 2], 16) / 255 for i in (0, 2, 4)]
    c = [v / 12.92 if v <= 0.03928 else ((v + 0.055) / 1.055) ** 2.4 for v in c]
    return 0.2126 * c[0] + 0.7152 * c[1] + 0.0722 * c[2]


def contraste(a, b):
    x, y = sorted((luminancia(a), luminancia(b)), reverse=True)
    return (x + 0.05) / (y + 0.05)


def cargar(busqueda=""):
    with tempfile.TemporaryDirectory() as tmp:
        js = Path(tmp) / "carga.js"
        js.write_text(CARGA, encoding="utf-8")
        r = subprocess.run([NODE, str(js), str(DIST / "guia.js"), busqueda], capture_output=True, text=True,
                           encoding="utf-8", timeout=60)
    if r.returncode:
        raise AssertionError(r.stderr)
    return json.loads(r.stdout)


VACIOS = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "source", "track", "wbr"}
COMPUESTO = re.compile(r"([a-z][a-z0-9]*)?((?:[#.][\w-]+)*)(:last-child)?")


class Nodo:
    def __init__(self, tag, attrs, padre):
        a = dict(attrs)
        self.tag, self.padre, self.hijos = tag, padre, []
        self.id, self.clases = a.get("id"), set((a.get("class") or "").split())


class Arbol(HTMLParser):
    """El árbol de index.html (solo etiquetas, id y clases), para evaluar los selectores de la guía."""
    def __init__(self, html):
        super().__init__()
        self.pila, self.todos = [Nodo("#documento", [], None)], []
        self.feed(html)

    def handle_starttag(self, tag, attrs):
        n = Nodo(tag, attrs, self.pila[-1])
        self.pila[-1].hijos.append(n)
        self.todos.append(n)
        if tag not in VACIOS:
            self.pila.append(n)

    def handle_endtag(self, tag):
        for i in range(len(self.pila) - 1, 0, -1):
            if self.pila[i].tag == tag:
                del self.pila[i:]
                break


DOM = Arbol(INDEX)


def _coincide(nodo, compuesto):
    m = COMPUESTO.fullmatch(compuesto)
    if not m or not compuesto:
        raise ValueError(f"selector no soportado por la prueba: {compuesto!r}")
    tag, partes, ultimo = m.groups()
    if tag and nodo.tag != tag:
        return False
    for p in re.findall(r"[#.][\w-]+", partes):
        if (p[0] == "#" and nodo.id != p[1:]) or (p[0] == "." and p[1:] not in nodo.clases):
            return False
    return not ultimo or (nodo.padre is not None and nodo.padre.hijos[-1] is nodo)


def coincidencias(selector: str) -> int:
    """Cuántos elementos de index.html cumplen el selector completo, como querySelectorAll: compuestos de
    etiqueta, #id, .clase y :last-child unidos por el combinador de descendiente (espacio)."""
    *antes, ultimo = selector.split()
    total = 0
    for nodo in DOM.todos:
        if not _coincide(nodo, ultimo):
            continue
        pendientes, sube = list(antes), nodo.padre
        while pendientes and sube is not None:
            if sube.tag != "#documento" and _coincide(sube, pendientes[-1]):
                pendientes.pop()
            sube = sube.padre
        total += not pendientes
    return total


def existe(selector: str) -> bool:
    return coincidencias(selector) > 0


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

    def test_el_selector_se_evalua_completo(self):
        # Cada parte existe en la página, pero no en ese anidamiento: la prueba anterior no debe darlas por buenas.
        for selector in ("#operacion .aiIntro", "#asistente .opPlots", "#heatmap .kpis", "#plot section.chart",
                         "#panel .opMerit"):
            self.assertFalse(existe(selector), selector)
        self.assertEqual(coincidencias("#panel .details section:last-child"), 1)
        self.assertEqual(coincidencias("#panel section.chart .sectionHead"), 2)    # hoy y mañana
        self.assertEqual(coincidencias("#operacion .opPlots"), 1)
        with self.assertRaises(ValueError):
            coincidencias("#panel > .intro")                                       # otra sintaxis: que no pase en silencio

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

    def test_los_modelos_que_se_comparan_estan_en_toda_jornada(self):
        # La «Demostración» y las jornadas archivadas no traen ElasticNet; solo la jornada de hoy lo dibuja.
        demo = (DIST / "demo.js").read_text(encoding="utf-8")
        demo = json.loads(demo[demo.index("{"):demo.rindex("}") + 1])
        en_demo = {m for e in demo["next_issues"] for m in e.get("models", {})}
        texto = next(t for p in self.pasos if p["titulo"] == "Cuál se equivoca menos" for t in p["texto"] if "para comparar" in t)
        lista = re.search(r"; ([^;(]+?) se muestran para comparar", texto).group(1)
        self.assertEqual(set(re.split(r", | y ", lista)) - en_demo, set(), texto)
        if "ElasticNet" in texto:
            self.assertIn("en la jornada de hoy, también ElasticNet", texto)

    def test_boton_del_encabezado_cabe_en_un_telefono(self):
        # A 375 px el texto «Demo guiada» desbordaba el encabezado: en pantallas chicas queda solo «▶».
        boton = re.search(r'<button[^>]*id="tourStart"[^>]*>(.*?)</button>', INDEX).group(0)
        self.assertIn('aria-label="Demo guiada"', boton)                   # el nombre no depende del texto visible
        self.assertIn('<span class="tourLabel"> Demo guiada</span>', boton)
        css = (DIST / "guia.css").read_text(encoding="utf-8")
        chico = re.search(r"@media\(max-width:(\d+)px\)\{[^\n]*\.tourLabel\{display:none\}", css)
        self.assertTrue(chico and 414 <= int(chico.group(1)) < 800, "falta ocultar .tourLabel en pantallas chicas")

    def test_puntos_de_paso_con_contraste_3_a_1(self):
        css = (DIST / "guia.css").read_text(encoding="utf-8")
        regla = re.search(r"\n\.tourDots button\{([^}]*)\}", css).group(1)
        fondo = re.search(r"\.tourCard\{[^}]*background:#(\w{3,6})", css).group(1)
        self.assertEqual(fondo.lower(), "fff")
        colores = re.findall(r"(?:border|background)(?:-color)?:[^;]*#([0-9a-fA-F]{6})", regla)
        self.assertGreaterEqual(max(contraste(c, "ffffff") for c in colores), 3, regla)   # WCAG 1.4.11

    def test_solo_lee_la_pagina(self):
        for prohibido in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "localStorage", "fetch("):
            self.assertNotIn(prohibido, JS)



@unittest.skipUnless(NODE, "node no está instalado")
class EnPantalla(unittest.TestCase):
    """La guía abierta en un documento falso: qué zona resalta y adónde va el foco."""

    def test_paso_6_sin_servicio_va_al_centro(self):
        # Sin servicio la tabla de desempeño está oculta y #modelStatus es un <p> vacío: 0 de alto, pero con rectángulo.
        sin = {"#performance .sectionHead": None, "#performance .tableFrame": None, "#modelStatus": [451, 0]}
        self.assertEqual(abrir(5, sin), {"zona": None, "oscuro": True, "nota": True})
        con_texto = abrir(5, dict(sin, **{"#modelStatus": [451, 16]}))          # el respaldo con texto sí se resalta
        self.assertEqual((con_texto["nota"], con_texto["oscuro"]), (True, False))
        self.assertIn("height:32px", con_texto["zona"])
        con_servicio = abrir(5)
        self.assertEqual((con_servicio["nota"], con_servicio["oscuro"]), (False, False))

    def test_volver_al_paso_1_deja_el_foco_en_la_tarjeta(self):
        o = abrir("anterior")
        self.assertTrue(o["paso"].startswith("Paso 1 de "), o)
        self.assertTrue(o["anteriorDeshabilitado"])
        self.assertEqual((o["foco"], o["focoDeshabilitado"]), ("Siguiente →", False))


if __name__ == "__main__":
    unittest.main()
