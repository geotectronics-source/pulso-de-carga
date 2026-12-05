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
# DOM mínimo: lo justo para que app.js pinte el Pronóstico; devuelve los textos visibles en JSON.
DOM = r"""
const fs=require('fs'),vm=require('vm'),path=require('path');
const [,,dist,dayFile,cutArg,arch]=process.argv;
class El{constructor(t){this.tag=t;this.children=[];this._t="";this.innerHTML="";this.className="";this.hidden=false;this.disabled=false;this.value="";this.title="";this.attrs={};}
  get textContent(){return this._t||this.children.map(c=>typeof c==="string"?c:c.textContent).join("");}
  set textContent(v){this._t=String(v);this.children=[];}
  append(...n){this.children.push(...n);} prepend(...n){this.children.unshift(...n);} replaceChildren(...n){this.children=n;this._t="";this.innerHTML="";}
  after(n){els[n.id]=n;} closest(){return table;} querySelector(){return new El("p");}
  setAttribute(k,v){this.attrs[k]=v;} focus(){}}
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
ctx.window=ctx;ctx.globalThis=ctx;vm.createContext(ctx);
for(const s of ["vendor/jszip.min.js","demo.js","export.js","next.js","app.js"])vm.runInContext(fs.readFileSync(path.join(dist,s),"utf8"),ctx,{filename:s});
setTimeout(()=>{
  // Jornada archivada: lo mismo que refreshArchive (app.js), con el selector en «archivo:<día>».
  if(arch)vm.runInContext('activeSource="archivo:'+arch+'";data=Object.assign('+fs.readFileSync(dayFile,"utf8")+',{connection:"archived"});cut=data.readings.length;render();',ctx);
  if(cutArg!=="")ctx.selectCut(Number(cutArg));
  const txt=id=>get(id).textContent, html=id=>get(id).innerHTML.replace(/<[^>]+>/g,"");
  console.log(JSON.stringify({mode:txt("mode"),planLabel:txt("planLabel"),plan:html("plan"),planSub:txt("planSub"),dev:txt("dev"),devClass:get("dev").className,
    devSub:txt("devSub"),pred:html("pred"),predSub:txt("predSub"),cutDisabled:get("cut").disabled,cut:String(get("cut").value),excel:get("exportXlsx").title,
    alerts:get("alerts").children.map(n=>({cls:n.className,text:n.textContent})),
    rows:get("rows").children.map(tr=>tr.children.map(td=>[td.textContent,td.className]))}));
},300);
"""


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
        js = self.tmp / "dom.js"
        js.write_text(DOM, encoding="utf-8")
        r = subprocess.run([NODE, str(js), str(DIST), str(dia), str(cut), archivo], capture_output=True, text=True,
                           encoding="utf-8", timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)
        return json.loads(r.stdout)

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
        fila = self.tablero(dia, "", str(D29))["rows"][23]
        self.assertEqual(fila[6], [_texto_reporte(rep) + " %", "warn"])
        self.assertTrue(fila[2][0].startswith("Al cierre · " + T.V0["file"]))


if __name__ == "__main__":
    unittest.main()
