"""Pruebas sin red del tablero en el navegador (F6): ejecutan con Node los archivos reales de dist/
(next.js, export.js y app.js con un DOM mínimo) sobre el payload de /api/pronostico del escenario de
test_tablero_api. Las horas 09–13 se cierran con V0, el corte 14 emite con V0 a las 14:10 y vuelve a
emitir con la revisión V1 a las 14:20. Decisión del equipo: una hora cerrada usa el programa y el
desvío congelados en su cierre (los del reporte); las demás, el programa vigente."""
import json
import re
import shutil
import subprocess
import tempfile
import unittest
from datetime import timedelta
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

from openpyxl import load_workbook

import cierre_horario as ch
import test_tablero_api as T
from horizon import GT
from test_cierre_horario import D29, t

ROOT = Path(__file__).resolve().parent
DIST = ROOT / "dist"
NODE = shutil.which("node")

# Mismo arranque que test_e2e_cierre: jszip, los helpers de app.js, next.js y export.js reales.
CARGA = r"""
const fs=require('fs'),vm=require('vm'),path=require('path');
const dist=process.argv[2];
globalThis.JSZip=require(path.join(dist,'vendor','jszip.min.js'));
vm.runInThisContext(fs.readFileSync(path.join(dist,'app.js'),'utf8').split(/\r?\n/).filter(l=>/^const (hour|signed|pct|exceeded) =/.test(l)).join('\n'));
vm.runInThisContext(fs.readFileSync(path.join(dist,'next.js'),'utf8'));
vm.runInThisContext(fs.readFileSync(path.join(dist,'export.js'),'utf8'));
"""
EXCEL = CARGA + r"""
const [,,,dayFile,cut,out,mode]=process.argv;
const day=JSON.parse(fs.readFileSync(dayFile,'utf8'));
if(mode==='pendiente'){const c=day.readings.length;day.forecasts[c]=[];day.next_issues=day.next_issues.filter(e=>e.cut!==c);}
exportBook(day,Number(cut),mode==='primera'?availableIssues(day,Number(cut))[0]:undefined).then(b=>fs.writeFileSync(out,Buffer.from(b)));
"""
TEXTO = CARGA + r"""
console.log(JSON.stringify(JSON.parse(fs.readFileSync(0,'utf8')).map(([a,b])=>pctText(a,b))));
"""
# DOM mínimo: lo justo para que app.js pinte el Pronóstico; devuelve los textos visibles en JSON. Opcionales:
# el umbral de la vista (window.PULSO_UMBRAL, como lo fija panel.js) y unos pasos de JS que se corren al final
# en el contexto de la página; lo que dejen en PULSO_EXTRA sale en «extra».
DOM = r"""
const fs=require('fs'),vm=require('vm'),path=require('path');
const [,,dist,dayFile,cutArg,arch,umbral,pasos]=process.argv;
class El{constructor(t){this.tag=t;this.children=[];this._t="";this.innerHTML="";this.className="";this.hidden=false;this.disabled=false;this.value="";this.title="";this.attrs={};}
  get textContent(){return this._t||this.children.map(c=>typeof c==="string"?c:c.textContent).join("");}
  set textContent(v){this._t=String(v);this.children=[];}
  append(...n){this.children.push(...n);} prepend(...n){this.children.unshift(...n);} replaceChildren(...n){this.children=n;this._t="";this.innerHTML="";}
  after(n){els[n.id]=n;} closest(){return table;} querySelector(){return new El("p");}
  setAttribute(k,v){this.attrs[k]=v;} focus(){ctx.document.activeElement=this;}}
const els={},get=id=>els[id]||(els[id]=new El("x")),table=new El("table");table.tHead={rows:[new El("tr")]};
const today=new Intl.DateTimeFormat("sv-SE",{timeZone:"America/Guatemala"}).format(new Date());
const ok=v=>({ok:true,status:200,headers:{get:()=>"application/json"},json:async()=>v});
const ctx={console,setTimeout,clearTimeout,setInterval:()=>0,clearInterval:()=>0,AbortSignal,CustomEvent,Intl,Date,Math,JSON,Number,String,Array,Object,Promise,Error,
  location:{protocol:"http:"},sessionStorage:{getItem:()=>null,setItem(){},removeItem(){}},
  Option:function(t,v){const e=new El("option");e.textContent=t;e.value=v;return e;},
  document:{getElementById:get,createElement:t=>new El(t),querySelector:()=>get("nav"),addEventListener(){},dispatchEvent(){},hidden:false},
  fetch:async url=>{
    if(url.includes("/api/pronostico/"+today))return ok(Object.assign(JSON.parse(fs.readFileSync(dayFile,"utf8")),{date:today}));
    if(url.includes("/api/days")||url.includes("/api/pronostico/dias"))return ok([]);
    throw new TypeError("Failed to fetch");
  }};
ctx.window=ctx;ctx.globalThis=ctx;if(umbral)ctx.PULSO_UMBRAL=Number(umbral);vm.createContext(ctx);
for(const s of ["vendor/jszip.min.js","demo.js","export.js","next.js","app.js"])vm.runInContext(fs.readFileSync(path.join(dist,s),"utf8"),ctx,{filename:s});
setTimeout(()=>{
  // Jornada archivada: lo mismo que refreshArchive (app.js), con el selector en «archivo:<día>».
  // «demo»: la fuente Demostración del selector (window.DEMO), como byId("source").onchange.
  if(arch==="demo")vm.runInContext('activeSource="demo";data=window.DEMO;cut=0;render();',ctx);
  else if(arch)vm.runInContext('activeSource="archivo:'+arch+'";data=Object.assign('+fs.readFileSync(dayFile,"utf8")+',{connection:"archived"});cut=dayEnd();render();',ctx);
  if(cutArg!=="")ctx.selectCut(Number(cutArg));
  if(pasos)vm.runInContext(pasos,ctx);
  const txt=id=>get(id).textContent, html=id=>get(id).innerHTML.replace(/<[^>]+>/g,"");
  console.log(JSON.stringify({mode:txt("mode"),planLabel:txt("planLabel"),plan:html("plan"),planSub:txt("planSub"),dev:txt("dev"),devClass:get("dev").className,
    devSub:txt("devSub"),actualSub:txt("actualSub"),weatherSub:txt("weatherSub"),time:txt("time"),slider:get("slider").attrs["aria-valuetext"],
    sliderMax:String(get("slider").max),cutOptions:get("cut").innerHTML.replace(/<[^>]+>/g,"\n").split("\n").filter(Boolean),forecastKey:txt("forecastKey"),
    plot:get("plot").innerHTML,nextPlot:get("nextPlot").innerHTML,modelPlot:get("modelPlot").innerHTML,pred:html("pred"),predSub:txt("predSub"),cutDisabled:get("cut").disabled,cut:String(get("cut").value),excel:get("exportXlsx").title,
    alerts:get("alerts").children.map(n=>({cls:n.className,text:n.textContent})),
    rows:get("rows").children.map(tr=>tr.children.map(td=>[td.textContent,td.className])),extra:ctx.PULSO_EXTRA}));
},300);
"""


def pintar(tmp, dia, cut="", archivo="", umbral="", pasos=""):
    """Corre app.js con el DOM mínimo y devuelve los textos y las gráficas («demo» elige la fuente Demostración)."""
    js = Path(tmp) / "dom.js"
    js.write_text(DOM, encoding="utf-8")
    r = subprocess.run([NODE, str(js), str(DIST), str(dia), str(cut), archivo, str(umbral), pasos], capture_output=True,
                       text=True, encoding="utf-8", timeout=60)
    if r.returncode:
        raise AssertionError(r.stderr)
    return json.loads(r.stdout)


# «Demanda de hoy» (app.js): viewBox 1060 × 280, área de 64 a 1028 px; el eje es la hora de reloj 0..24.
IZQ, DER = 64, 1028
X = lambda t: IZQ + (DER - IZQ) * t / 24          # noqa: E731
PUNTO = re.compile(r'<circle cx="([\d.]+)" cy="[\d.]+" r="3" fill="[^"]+"><title>([^<]+?) · Hora (\d+) · (\d\d):00–(\d\d):00 GT · '
                   r'([\d,.]+) MW</title></circle>')
# La Hora 24 del día anterior termina a las 00:00 de hoy: se dibuja en x(0) con su propio rótulo.
PREVIO = re.compile(r'<circle cx="([\d.]+)" cy="[\d.]+" r="3" fill="[^"]+"><title>([^<]+?) · Hora 24 · 23:00–24:00 GT del día anterior · '
                    r'([\d,.]+) MW</title></circle>')


def mw(v):
    """El texto de fmt (app.js, es-GT): miles con coma y hasta un decimal."""
    t = f"{v:,.1f}"
    return t[:-2] if t.endswith(".0") else t


def grafica(svg):
    """Marcas del eje {rótulo: x}, x de la línea de corte (o None) y puntos {serie: {hora AMM: (x, «MW»)}}."""
    marcas = {k: float(x) for x, k in re.findall(r'<text (?:class="tick" )?x="([\d.]+)" y="265"[^>]*>(\d\d:00)</text>', svg)}
    corte = re.search(r'<path (?:class="cutLine" )?d="M ([\d.]+) [\d.]+ V [\d.]+" stroke="#b79869"', svg)
    puntos = {}
    for cx, serie, n, ini, fin, mw in PUNTO.findall(svg):
        n, ini, fin = int(n), int(ini), int(fin)
        assert ini == n - 1 and fin == n, (serie, n, ini, fin)        # el rótulo es «Hora N · (N−1):00–N:00»
        puntos.setdefault(serie, {})[n] = (float(cx), mw)
    return marcas, float(corte.group(1)) if corte else None, puntos


def previo(svg):
    """Puntos de la Hora 24 del día anterior: {serie: (x, «MW»)}."""
    return {serie: (float(cx), v) for cx, serie, v in PREVIO.findall(svg)}


def _texto_reporte(rep):
    return re.search(r"Desvío real vs programa: (\S+) %", rep["texto"]).group(1)


class TextoDelDesvio(unittest.TestCase):
    @unittest.skipUnless(NODE, "Node no disponible")
    def test_a_pct_text_igual_a_pct_texto_del_reporte(self):
        """Umbral exacto: ±5 % no es alerta («+5.00»); 5.0047 % sí y se lee «+5.005», como el reporte."""
        pares = [(1050.047, 1000), (1050, 1000), (949.953, 1000), (950, 1000), (1000.0, 1000), (999.99, 1000),
                 (1050.0001, 1000), (2323.33627, 2260.09), (1633.8926045009998, 1555.9400099999998)]
        for i in range(400):   # alrededor de ±5 % y de los empates de redondeo
            p = 900 + i * 4.25
            pares += [(float(Decimal(str(p)) * Decimal(f)), p) for f in ("1.05", "0.95", "1.050047", "0.949953", "1.0500004")]
        with tempfile.TemporaryDirectory() as tmp:
            js = Path(tmp) / "texto.js"
            js.write_text(TEXTO, encoding="utf-8")
            r = subprocess.run([NODE, str(js), str(DIST)], input=json.dumps(pares), capture_output=True, text=True,
                               encoding="utf-8", timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(json.loads(r.stdout), [ch._pct_texto(a, b) for a, b in pares])
        self.assertEqual(json.loads(r.stdout)[:4], ["+5.005", "+5.00", "-5.005", "-5.00"])


@unittest.skipUnless(NODE, "Node no disponible")
class TableroNavegador(T.Escenario):
    def escenario(self):
        """Emisión del corte 13 (13:20, V0), cierres 09–13 con V0, corte 14 con V0 (14:10) y con V1 (14:20)."""
        self.reloj = self.fuente.ahora = t(D29, 13, 20)
        self.assertEqual(self.api.get(f"/api/pronostico/{D29}").status_code, 200)
        for h, f in ((T.ALERTA, "1.0501"), (T.EXACTA, "1.05")):
            self.fuente.reales[(D29, h)] = float(Decimal(str(T.V0["hours"][h]["local"])) * Decimal(f))
        for h in T.CERRADAS:
            self.cierre(f"2026-11-29T{h:02d}", t(D29, h + 1), ("reportar", "entregar"))
        self.reloj = self.fuente.ahora = t(D29, 14, 10)
        self.assertEqual(self.api.get(f"/api/pronostico/{D29}").status_code, 200)
        self.fuente.plan = T.V1
        self.reloj = self.fuente.ahora = t(D29, 14, 20)
        r = self.api.get(f"/api/pronostico/{D29}")
        self.assertEqual(r.status_code, 200, r.text)
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        dia = self.tmp / "dia.json"
        dia.write_text(json.dumps(r.json()), encoding="utf-8")
        return r.json(), dia, {h: self.reporte(D29, h) for h in T.CERRADAS}

    def excel(self, dia, cut, modo=""):
        js, out = self.tmp / "excel.js", self.tmp / f"Pulso_{cut}_{modo}.xlsx"
        js.write_text(EXCEL, encoding="utf-8")
        r = subprocess.run([NODE, str(js), str(DIST), str(dia), str(cut), str(out), modo], capture_output=True, text=True,
                           encoding="utf-8", timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)
        libro = load_workbook(out, read_only=True)
        hojas = {n: [list(f) for f in libro[n].values] for n in libro.sheetnames}
        libro.close()
        return {n: [dict(zip(f[0], x)) for x in f[1:]] for n, f in hojas.items()}

    def formatos(self, dia, cut):
        """Formato de número de «Hora AMM» y «Programa (MW)» en la primera fila de la hoja Jornada."""
        self.excel(dia, cut)
        libro = load_workbook(self.tmp / f"Pulso_{cut}_.xlsx")
        hoja = libro["Jornada"]
        cab = {c.column: c.value for c in hoja[1]}
        out = {cab[c.column]: c.number_format for c in hoja[2] if cab[c.column] in ("Hora AMM", "Programa (MW)")}
        libro.close()
        return out

    def tablero(self, dia, cut="", archivo=""):
        return pintar(self.tmp, dia, cut, archivo)

    def test_b_excel_programa_al_cierre_y_ultima_emision_del_corte(self):
        s, dia, reportes = self.escenario()
        emisiones = [e["issued"] for e in s["next_issues"] if e["cut"] == 14]
        self.assertEqual([e[11:16] for e in emisiones], ["14:10", "14:20"])
        libro = self.excel(dia, 14)
        jornada = {int(f["Objetivo (GT)"][11:13]): f for f in libro["Jornada"]}
        for h in T.CERRADAS:
            f, campos = jornada[h], reportes[h]["valores"]["campos"]
            self.assertEqual((f["Referencia del programa"], f["Archivo del programa"]), ("Programa al cierre", T.V0["file"]), h)
            self.assertEqual(f["Programa (MW)"], campos["demanda_programada"], h)
            self.assertEqual(f["Real conocido (MW)"], campos["demanda_local_observada"], h)
            self.assertEqual(f["Desvío (%)"], _texto_reporte(reportes[h]), h)
            self.assertEqual(f["Alerta >5 % (cierre)"], "Alerta observada" if h == T.ALERTA else "Sin alerta", h)
            self.assertIn("WhatsApp simulado", f["Reporte y mensajes"])
            self.assertEqual(f["Fin objetivo (GT)"], f"{D29} {h + 1:02d}:00")
            self.assertEqual(f["Hora AMM"], h + 1, h)                                 # número del AMM, entero
        self.assertEqual(jornada[T.EXACTA]["Desvío (%)"], "+5.00")
        self.assertEqual((jornada[8]["Referencia del programa"], jornada[8]["Archivo del programa"]), ("Programa vigente", T.V1["file"]))
        self.assertEqual(jornada[8]["Programa (MW)"], T.V1["hours"][8]["local"])
        self.assertIn(jornada[8]["Alerta >5 % (cierre)"], ("Sin cierre", "Supera 5 % · sin cierre"))
        self.assertIsNone(jornada[8]["Reporte y mensajes"])
        self.assertEqual(jornada[13]["Emisión a 1 h (GT)"], f"{D29} 13:20:00")
        self.assertEqual(jornada[14]["Emisión a 1 h (GT)"], f"{D29} 14:20:00")          # la última del corte
        self.assertEqual(jornada[14]["Pronóstico a 1 h (MW)"], s["forecasts"][14][0])
        hoy = [f for f in libro["Proyección"] if f["Período"] == "Hoy"]
        self.assertEqual({f["Emisión (GT)"] for f in hoy}, {f"{D29} 14:20:00"})
        self.assertEqual([f["Ridge (MW)"] for f in hoy], s["forecasts"][14])
        self.assertEqual({f["Estado de la proyección"] for f in hoy}, {"Emisión del corte 14:00"})
        # «Hora AMM» junto al intervalo en las dos hojas: entero 1..24 (la 23:00–24:00 es la 24), con formato 0.
        manana = [f for f in libro["Proyección"] if f["Período"] == "Mañana"]
        for f in [*hoy, *manana, *libro["Jornada"]]:
            inicio = f.get("Inicio objetivo (GT)") or f["Objetivo (GT)"]
            self.assertEqual(f["Hora AMM"], int(inicio[11:13]) + 1, f)
            self.assertIs(type(f["Hora AMM"]), int, f)
        self.assertEqual([f["Hora AMM"] for f in manana], list(range(1, 25)))
        for nombre in ("Proyección", "Jornada"):
            cab = list(libro[nombre][0])
            self.assertEqual(cab[cab.index("Fin objetivo (GT)") + 1], "Hora AMM", nombre)
        self.assertEqual(self.formatos(dia, 14), {"Hora AMM": "0", "Programa (MW)": "#,##0.00"})
        self.assertEqual(hoy[0]["Programa (MW)"], T.V1["hours"][14]["local"])
        # «Emisión del corte» en la primera (14:10): hoy sigue en la última del corte y lo dice; mañana, la elegida.
        primera = self.excel(dia, 14, "primera")["Proyección"]
        hoy1, manana1 = [f for f in primera if f["Período"] == "Hoy"], [f for f in primera if f["Período"] == "Mañana"]
        self.assertEqual({f["Emisión (GT)"] for f in hoy1}, {f"{D29} 14:20:00"})
        self.assertEqual({f["Estado de la proyección"] for f in hoy1}, {"Emisión del corte 14:00 · hoy: última emisión del corte "
                         f"({D29} 14:20:00); mañana: emisión elegida ({D29} 14:10:00)"})
        self.assertEqual({f["Emisión (GT)"] for f in manana1}, {f"{D29} 14:10:00"})
        self.assertEqual({f["Estado de la proyección"] for f in manana1}, {"Emisión del corte 14:00"})
        # Proyección pendiente en el corte 14: la última emisión válida (corte 13) con su fecha y hora.
        pend = [f for f in self.excel(dia, 14, "pendiente")["Proyección"] if f["Período"] == "Hoy"]
        self.assertEqual({f["Emisión (GT)"] for f in pend}, {f"{D29} 13:20:00"})
        self.assertEqual([f["Ridge (MW)"] for f in pend], s["forecasts"][13][1:])
        self.assertEqual({f["Estado de la proyección"] for f in pend},
                         {"Proyección pendiente en el corte 14:00 · última emisión válida (corte 13:00)"})

    def test_c_pronostico_programa_al_cierre_y_alertas_observadas(self):
        s, dia, reportes = self.escenario()
        v = self.tablero(dia)
        self.assertEqual((v["mode"], v["planLabel"], v["cut"], v["cutDisabled"]), ("Hoy · AMM", "Programa al cierre", "14", False))
        self.assertIn(T.V0["file"], v["planSub"])
        self.assertIn("vigente ahora", v["planSub"])                                     # V1 revisó la hora 13
        self.assertEqual(v["dev"], _texto_reporte(reportes[13]) + " %")
        self.assertIn("emisión 14:20:00", v["predSub"])
        alertas = [a for a in v["alerts"] if a["cls"] == "notice"]                         # solo horas con cierre
        self.assertEqual(len(alertas), 1)
        self.assertTrue(alertas[0]["text"].startswith(f"Hora 13 · 12:00–13:00 · {_texto_reporte(reportes[T.ALERTA])} % · alerta observada"),
                        alertas[0]["text"])
        self.assertIn("WhatsApp simulado", alertas[0]["text"])
        # Rótulo «Hora N · HH:00–HH:00»: N es la hora del AMM (fin del intervalo), la del índice + 1.
        abiertas = [re.match(r"Hora (\d+) · (\d\d):00–", a["text"]).groups() for a in v["alerts"] if a["cls"] == "notice open"]
        self.assertTrue(abiertas and all(int(n) == int(h) + 1 for n, h in abiertas), abiertas)
        self.assertFalse({int(h) for _, h in abiertas} & set(T.CERRADAS))
        self.assertTrue(v["predSub"].startswith("Para la Hora 15 · 14:00–15:00 GT"), v["predSub"])
        self.assertTrue(v["planSub"].startswith("Hora 14 · 13:00–14:00 GT"), v["planSub"])
        filas = v["rows"]
        self.assertRegex(filas[0][0][0], r"^\d{4}-\d\d-\d\d · Hora 1 · 00:00–01:00$")                # registro: «día · Hora N · intervalo»
        self.assertRegex(filas[23][0][0], r"^\d{4}-\d\d-\d\d · Hora 24 · 23:00–24:00$")
        self.assertEqual(filas[T.ALERTA][6], [_texto_reporte(reportes[T.ALERTA]) + " %", "warn"])
        self.assertEqual(filas[T.EXACTA][6], ["+5.00 %", ""])
        self.assertTrue(filas[T.EXACTA][2][0].startswith("Al cierre · " + T.V0["file"]))
        self.assertEqual(filas[15][2][0], "Vigente")
        # Corte anterior de hoy: su emisión (13:20) sigue consultable en vivo.
        v13 = self.tablero(dia, 13)
        self.assertEqual(v13["cut"], "13")
        self.assertIn("emisión 13:20:00", v13["predSub"])
        self.assertTrue(v13["predSub"].startswith("Para la Hora 14 · 13:00–14:00 GT"), v13["predSub"])

    def test_d_jornada_archivada_incluye_horas_congeladas_tras_el_ultimo_guardado(self):
        """La hora 23 cierra a las 00:05 del día siguiente, después del último live_run del día. En la jornada
        archivada, el Excel (export.js) y la pestaña (app.js) muestran su real, desvío y alerta del reporte."""
        D30 = D29 + timedelta(days=1)
        self.enterContext(patch.object(ch, "_ahora", lambda a=None: (a or self.reloj).astimezone(GT)))
        for h, f in ((22, "1.0"), (23, "1.0601")):
            self.fuente.reales[(D29, h)] = float(Decimal(str(T.V0["hours"][h]["local"])) * Decimal(f))
        self.assertEqual(self.cierre("2026-11-29T22", t(D29, 23), ("reportar", "entregar"))["reportar"][0], 200)
        self.reloj = self.fuente.ahora = t(D29, 23, 20)
        self.assertEqual(self.api.get(f"/api/pronostico/{D29}").status_code, 200)        # último guardado: 23 lecturas
        self.assertEqual(self.cierre("2026-11-29T23", t(D30, 0, 5), ("reportar", "entregar"))["reportar"][0], 200)
        self.fuente.plan = T.V1
        self.reloj = self.fuente.ahora = t(D30, 0, 7)
        r = self.api.get(f"/api/pronostico/{D29}")
        self.assertEqual(r.status_code, 200, r.text)
        s, rep = r.json(), self.reporte(D29, 23)
        self.assertTrue(s["archived"])
        self.assertEqual(len(s["readings"]), 23)
        self.assertIn(23, s["frozen_hours"])
        self.assertTrue(rep["valores"]["alerta"])
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        dia = self.tmp / "dia.json"
        dia.write_text(json.dumps(s), encoding="utf-8")
        campos = rep["valores"]["campos"]
        f = {int(x["Objetivo (GT)"][11:13]): x for x in self.excel(dia, len(s["readings"]))["Jornada"]}[23]
        self.assertEqual((f["Referencia del programa"], f["Archivo del programa"]), ("Programa al cierre", T.V0["file"]))
        self.assertEqual(f["Programa (MW)"], campos["demanda_programada"])
        self.assertEqual(f["Real conocido (MW)"], campos["demanda_local_observada"])
        self.assertEqual(f["Desvío (%)"], _texto_reporte(rep))
        self.assertEqual(f["Alerta >5 % (cierre)"], "Alerta observada")
        self.assertIn("WhatsApp simulado", f["Reporte y mensajes"])
        v = self.tablero(dia, "", str(D29))
        fila = v["rows"][23]
        self.assertEqual(fila[6], [_texto_reporte(rep) + " %", "warn"])
        self.assertTrue(fila[2][0].startswith("Al cierre · " + T.V0["file"]))
        # La jornada archivada abre en «24:00 · cierre»: la Hora 24 (congelada a las 00:05) ya está cerrada, sin línea
        # de corte ni «siguiente hora»; cae en el borde derecho, 24:00, y ningún real queda en la zona de proyección.
        self.assertEqual((v["cut"], v["sliderMax"], v["cutOptions"][-1]), ("24", "24", "24:00 · cierre"))
        marcas, corte, puntos = grafica(v["plot"])
        self.assertEqual((marcas["24:00"], corte), (DER, None))
        self.assertAlmostEqual(puntos["Real"][24][0], DER)
        self.assertEqual(puntos["Real"][24][1], mw(campos['demanda_local_observada']))
        self.assertEqual(v["time"], "24:00 · hasta la Hora 24 · 23:00–24:00")
        self.assertEqual(v["slider"], "Corte 24:00 · hasta la Hora 24 · 23:00–24:00")
        self.assertEqual(v["predSub"], "Jornada cerrada")
        for k in ("actualSub", "planSub", "devSub", "weatherSub"):
            self.assertIn("Hora 24 · 23:00–24:00 GT", v[k], k)
        self.assertFalse([a for a in v["alerts"] if a["cls"] == "notice ahead"], v["alerts"])
        self.assertTrue(any(a["text"].startswith("Hora 24 · 23:00–24:00 · " + _texto_reporte(rep) + " % · alerta observada")
                            for a in v["alerts"]), v["alerts"])
        # El corte 23:00 sigue consultable: la Hora 24 vuelve a ser la siguiente (su pronóstico), no una hora medida.
        v23 = self.tablero(dia, 23, str(D29))
        marcas, corte, puntos = grafica(v23["plot"])
        self.assertAlmostEqual(corte, X(23))
        self.assertEqual(max(puntos["Real"]), 23)
        self.assertAlmostEqual(puntos["Real"][23][0], corte)                  # última cerrada sobre la línea
        self.assertTrue(all(x <= corte + 1e-9 for x, _ in puntos["Real"].values()))
        self.assertEqual(sorted(puntos["Pronóstico"]), [24])
        self.assertEqual(v23["time"], "23:00 · hasta la Hora 23 · 22:00–23:00")
        self.assertTrue(v23["predSub"].startswith("Para la Hora 24 · 23:00–24:00 GT"), v23["predSub"])
        self.assertTrue(v23["actualSub"].startswith("Hora 23 · 22:00–23:00 GT"), v23["actualSub"])
        self.assertFalse(any(a["text"].startswith("Hora 24") and "alerta observada" in a["text"] for a in v23["alerts"]))
        self.assertEqual(v23["rows"][23][4][0], "—")

    def test_e_grafica_de_hoy_al_final_de_cada_hora_como_el_amm(self):
        """Opción A: «Demanda de hoy» dibuja cada valor al final de su hora (la Hora N del AMM en N:00), como el
        cubrimiento de Operación y la gráfica del AMM. El corte sigue en su hora de reloj: la última hora cerrada
        cae sobre la línea y el primer objetivo, una hora después. Con la convención anterior (inicio del
        intervalo, eje 00:00..23:00) la Hora 1 caía en x = 64 y no había marca «01:00» ni «24:00»."""
        s, dia, _ = self.escenario()
        v = self.tablero(dia)
        marcas, corte, puntos = grafica(v["plot"])
        self.assertEqual(list(marcas), ["01:00", "03:00", "06:00", "09:00", "12:00", "15:00", "18:00", "21:00", "24:00"])
        for k, x in marcas.items():
            self.assertAlmostEqual(x, X(int(k[:2])), msg=k)
        self.assertAlmostEqual(corte, X(14))                                   # «Emisión 14:00» en las 14:00
        real, prono = puntos["Real"], puntos["Pronóstico"]
        programa = {**puntos.get("Programa al cierre", {}), **puntos.get("Programa vigente", {})}
        self.assertEqual(sorted(real), list(range(1, 15)))                     # Horas 1..14 = índices 0..13
        self.assertEqual(sorted(programa), list(range(1, 25)))
        self.assertEqual(sorted(prono), list(range(15, 25)))
        for serie in (real, programa, prono):
            for n, (x, _) in serie.items():
                self.assertAlmostEqual(x, X(n), msg=n)                        # la Hora N en N:00
        self.assertAlmostEqual(real[1][0], marcas["01:00"])                    # 00:00–01:00 en «01:00»
        self.assertAlmostEqual(programa[1][0], marcas["01:00"])
        self.assertAlmostEqual(real[14][0], corte)                             # última cerrada sobre el corte
        self.assertAlmostEqual(prono[15][0], X(15))                            # primer objetivo, una hora después
        self.assertAlmostEqual(prono[15][0], marcas["15:00"])
        self.assertAlmostEqual(programa[24][0], DER)                           # 23:00–24:00 en el borde derecho
        self.assertAlmostEqual(prono[24][0], marcas["24:00"])
        self.assertEqual(real[1][1], mw(s['readings'][0]['actual']))
        self.assertEqual(prono[15][1], mw(s['forecasts'][14][0]))
        # En 00:00 (borde izquierdo), solo la Hora 24 del día anterior, la que nombran las tarjetas en el corte 00:00.
        antes = previo(v["plot"])
        self.assertEqual(antes["Real"], (IZQ, mw(s["previous"]["actual"])))
        self.assertEqual(sorted(antes), ["Programa vigente", "Real"])
        self.assertEqual(v["plot"].count(f'cx="{IZQ}"'), 2)
        self.assertIn("Cada valor se dibuja al final de su hora, como la gráfica del AMM", v["plot"])
        self.assertNotIn("al inicio", v["plot"])
        # Deslizador y tarjetas: corte en hora de reloj, horas con «Hora N · inicio–fin».
        self.assertEqual(v["time"], "14:00 · hasta la Hora 14 · 13:00–14:00")
        self.assertEqual(v["slider"], "Corte 14:00 · hasta la Hora 14 · 13:00–14:00; siguiente: Hora 15 · 14:00–15:00")
        self.assertEqual(v["forecastKey"], "Proyección del corte")
        self.assertIn(">Emisión 14:00</text>", v["plot"])
        for k in ("actualSub", "planSub", "devSub", "weatherSub"):
            self.assertIn("Hora 14 · 13:00–14:00 GT", v[k], k)
        self.assertTrue(v["devSub"].startswith("Hora 14 · 13:00–14:00 GT · real frente al programa al cierre"), v["devSub"])
        self.assertTrue(v["predSub"].startswith("Para la Hora 15 · 14:00–15:00 GT"), v["predSub"])
        # Mañana y los tres modelos, con la misma convención: el primer valor en 01:00 y el último en 24:00.
        lineas = re.findall(r'<polyline points="([^"]+)"', v["nextPlot"])
        self.assertTrue(lineas)
        for pts in lineas:
            xs = [float(p.split(",")[0]) for p in pts.split()]
            self.assertEqual(len(xs), 24)
            self.assertAlmostEqual(xs[0], 64 + 964 / 24)
            self.assertAlmostEqual(xs[-1], 1028)
        self.assertIn(">01:00</text>", v["nextPlot"])
        self.assertIn(">24:00</text>", v["nextPlot"])
        cuenta = 48 - 14
        caminos = re.findall(r'<path d=" ?(M[^"]+)" fill="none"', v["modelPlot"])
        self.assertTrue(caminos)
        todas = [float(x) for c in caminos for x in re.findall(r"[ML]([\d.]+) ", c)]
        rejilla = [62 + 960 * (i + 1) / cuenta for i in range(cuenta)]              # el valor i en x(i + 1)
        self.assertTrue(all(min(abs(x - r) for r in rejilla) < 1e-6 for x in todas))
        self.assertAlmostEqual(max(todas), 62 + 960)                          # Hora 24 de mañana en 24:00
        ridge = [float(x) for x in re.findall(r"[ML]([\d.]+) ", caminos[0])]
        self.assertAlmostEqual(ridge[0], 62 + 960 / cuenta)                     # Hora 15 de hoy, una hora después del corte
        manana = re.search(r'<path d="M([\d.]+) 26 V200"', v["modelPlot"])
        self.assertAlmostEqual(float(manana.group(1)), 62 + 960 * (24 - 14) / cuenta)   # medianoche = 24:00 de hoy

    def test_f_grafica_con_proyeccion_pendiente(self):
        """Sin emisión en el corte 14: la última emisión válida (corte 13) sigue rotulada por hora y en su fin."""
        s, dia, _ = self.escenario()
        d = json.loads(dia.read_text(encoding="utf-8"))
        d["forecasts"][14] = []
        d["next_issues"] = [e for e in d["next_issues"] if e["cut"] != 14]
        pend = self.tmp / "pendiente.json"
        pend.write_text(json.dumps(d), encoding="utf-8")
        v = self.tablero(pend)
        marcas, corte, puntos = grafica(v["plot"])
        # El rótulo del corte, la leyenda, el <title> y cada punto dicen qué emisión se dibuja (hora y corte).
        emision = next(e for e in s["next_issues"] if e["cut"] == 13)["issued"][11:16]
        self.assertEqual(emision, "13:20")
        self.assertIn(f'>Corte 14:00 pendiente · se muestra la emisión de las {emision} (corte 13:00)</text>', v["plot"])
        self.assertIn(f"Corte 14:00: proyección pendiente; se muestra la emisión de las {emision} (corte 13:00).", v["plot"])
        self.assertEqual(v["forecastKey"], "Última emisión válida (corte 13:00)")
        self.assertIn(f"última emisión válida {D29} {emision}:00 GT (corte 13:00)", v["predSub"])
        self.assertAlmostEqual(corte, X(14))
        self.assertEqual(list(puntos), ["Programa vigente", "Programa al cierre", "Real", f"Última emisión válida ({emision}, corte 13:00)"])
        ultima = puntos[f"Última emisión válida ({emision}, corte 13:00)"]
        self.assertEqual(min(ultima), 15)
        self.assertAlmostEqual(ultima[15][0], X(15))
        self.assertEqual(ultima[15][1], mw(s['forecasts'][13][1]))
        self.assertAlmostEqual(puntos["Real"][14][0], corte)
        # Sin ninguna emisión válida anterior: el rótulo solo dice que está pendiente.
        d["forecasts"] = [[] for _ in d["forecasts"]]
        d["next_issues"] = []
        pend.write_text(json.dumps(d), encoding="utf-8")
        v = self.tablero(pend)
        self.assertIn(">Corte 14:00 · proyección pendiente</text>", v["plot"])
        self.assertEqual(v["forecastKey"], "Proyección del corte")

    def test_g_medicion_pendiente_en_el_corte(self):
        """En vivo, entre HH:00 y la publicación del DEM SNI la última lectura llega sin real: el corte no da por
        cerrada esa hora; las tarjetas y la gráfica siguen en la última hora medida, una hora antes de la línea."""
        s, dia, _ = self.escenario()
        d = json.loads(dia.read_text(encoding="utf-8"))
        d["readings"].append({**d["readings"][-1], "hour": 14, "actual": None, "program": d["program"][14],
                              "program_ref": "vigente", "deviation_text": None, "alert": None})
        d["forecasts"].append([])                                            # corte 15 sin emisión aún
        f = self.tmp / "sin_dem.json"
        f.write_text(json.dumps(d), encoding="utf-8")
        v = self.tablero(f)
        self.assertEqual(v["cut"], "15")
        self.assertEqual(v["time"], "15:00 · Hora 15 · 14:00–15:00 pendiente de DEM SNI")
        self.assertEqual(v["slider"], "Corte 15:00 · Hora 15 · 14:00–15:00 pendiente de DEM SNI; última medida: "
                                      "Hora 14 · 13:00–14:00 GT; siguiente: Hora 16 · 15:00–16:00")
        for k in ("actualSub", "planSub", "devSub"):
            self.assertTrue(v[k].startswith("Hora 14 · 13:00–14:00 GT"), (k, v[k]))
        marcas, corte, puntos = grafica(v["plot"])
        self.assertAlmostEqual(corte, X(15))
        self.assertEqual(max(puntos["Real"]), 14)
        self.assertAlmostEqual(puntos["Real"][14][0], X(14))                  # una hora antes de la línea


@unittest.skipUnless(NODE, "Node no disponible")
class GraficaDemostracion(unittest.TestCase):
    """La fuente «Demostración» (window.DEMO, reproducción histórica) usa la misma gráfica: cada valor al final de
    su hora. Sin servicio: la consulta en vivo falla y el selector pasa a Demostración, como en el navegador."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp())
        dia = cls.tmp / "vacio.json"
        dia.write_text("{}", encoding="utf-8")
        demo = (DIST / "demo.js").read_text(encoding="utf-8")
        cls.demo = json.loads(demo[demo.index("{"):demo.rindex("}") + 1])
        cls.vistas = {c: pintar(cls.tmp, dia, c, "demo") for c in ("", 10, 24)}

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, True)

    def test_corte_10_ultima_real_sobre_el_corte_y_objetivo_en_11(self):
        v = self.vistas[10]
        marcas, corte, puntos = grafica(v["plot"])
        self.assertAlmostEqual(corte, X(10))
        self.assertEqual(sorted(puntos["Real"]), list(range(1, 11)))
        self.assertAlmostEqual(puntos["Real"][1][0], marcas["01:00"])
        self.assertEqual(puntos["Real"][1][1], mw(self.demo['readings'][0]['actual']))
        self.assertAlmostEqual(puntos["Real"][10][0], corte)
        self.assertEqual(min(puntos["Pronóstico"]), 11)
        self.assertAlmostEqual(puntos["Pronóstico"][11][0], X(11))
        self.assertEqual(puntos["Pronóstico"][11][1], mw(self.demo['forecasts'][10][0]))
        self.assertAlmostEqual(puntos["Programa original"][24][0], DER)
        self.assertEqual(v["time"], "10:00 · hasta la Hora 10 · 09:00–10:00")
        self.assertTrue(v["devSub"].startswith("Hora 10 · 09:00–10:00 GT · real frente al programa original"), v["devSub"])
        self.assertTrue(v["predSub"].startswith("Para la Hora 11 · 10:00–11:00 GT"), v["predSub"])

    def test_corte_00_y_24_bordes_del_eje(self):
        v = self.vistas[""]
        _, corte, puntos = grafica(v["plot"])
        self.assertAlmostEqual(corte, IZQ)                                     # 00:00, sin horas cerradas de hoy
        self.assertNotIn("Real", puntos)
        self.assertAlmostEqual(puntos["Pronóstico"][1][0], X(1))
        self.assertEqual(v["time"], "00:00 · sin horas cerradas")
        # Las tarjetas nombran la Hora 24 del día anterior; la gráfica la dibuja sobre la línea de las 00:00.
        antes, previa = previo(v["plot"]), self.demo["previous"]
        self.assertEqual(antes["Real"], (IZQ, mw(previa["actual"])))
        self.assertEqual(antes["Programa original"], (IZQ, mw(previa["program"])))
        for k in ("actualSub", "planSub", "devSub", "weatherSub"):
            self.assertIn("Hora 24 · 23:00–24:00 GT del día anterior", v[k], k)
        self.assertEqual(v["plan"].split()[0], mw(previa["program"]))
        _, corte, puntos = grafica(self.vistas[24]["plot"])
        self.assertIsNone(corte)                                               # jornada cerrada: sin línea
        self.assertEqual(sorted(puntos["Real"]), list(range(1, 25)))
        self.assertAlmostEqual(puntos["Real"][24][0], DER)
        self.assertEqual(self.vistas[24]["time"], "24:00 · hasta la Hora 24 · 23:00–24:00")


if __name__ == "__main__":
    unittest.main()
