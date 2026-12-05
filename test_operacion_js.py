"""Pestaña Operación (dist/operacion.js) ejecutada en node con un DOM mínimo simulado, sin navegador ni
dependencias nuevas. Cada escenario carga el script real, simula fetch, almacenamiento, confirm/prompt e
intervalos, y comprueba lo que queda en pantalla:

  vivo        abre en la última hora cerrada del reloj común (/api/consulta/ahora); hora cerrada con el
              programa al cierre y hora abierta con el vigente; cinta de 24 horas; tarjeta «Cierre de la
              Hora N · HH:00–HH:00 GT» con desvío, archivo, mensajes (SIMULADO / aceptado por el proveedor / entregado) y
              texto del reporte con textContent; un clic en la fila no marca la UMD.
  encurso     rótulos «Hora N · intervalo»; cubrimiento alineado con la gráfica del AMM (hora N en x(N));
              hora en curso con la generación parcial del AMM, rayada y fuera del mix, los cuadros y la cinta;
              marcas del consolidado del AMM solo con |dif| ≥ 0.05 MW; payload sin los campos nuevos.
  avisos      los avisos del servicio no rotulan como captura una consulta en vivo; sin servicio, captura
              guardada con fecha, hora y fuente.
  medianoche  a las 00:xx muestra las 23:00 del día anterior y a la 01:00 pasa al día nuevo; refresco cada
              60 s; elegir la hora a mano deja de seguir el reloj hasta «Seguir la última hora cerrada».
  umd         confirmación en una hora ya reportada; errores 401/403/404/409/422 específicos; token del
              operador en un campo enmascarado (no prompt()) y guardado solo en sessionStorage.
  carrera     un refresco pedido antes del PUT no borra la marca recién guardada.
  portable    HTML portátil sin servicio: sin red, captura incluida, paneles del servicio con nota.
  amm         panel «Recuperación del AMM» de solo lectura: versiones, redespachos, cola, conciliación y
              enlaces a los archivos crudos.
"""
import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent
SCRIPT = ROOT / "dist" / "operacion.js"
NODE = shutil.which("node")

HARNESS = r'''
// Banco de pruebas de dist/operacion.js en node, sin navegador ni dependencias: DOM mínimo, fetch,
// almacenamiento, confirm/prompt e intervalos simulados. Uso: node harness.js <operacion.js> <escenario>
"use strict";
const fs=require("fs"), vm=require("vm");
const [,,SCRIPT,SCENARIO]=process.argv;
const camel=s=>s.replace(/-(\w)/g,(_,c)=>c.toUpperCase());
const htmlWrites=[];
class Text{constructor(t){this.data=String(t);this.parent=null;}get textContent(){return this.data;}}
function simple(n,sel){
  const m=sel.match(/^([a-z0-9]*)((?:[#.][\w-]+)*)((?:\[[^\]]+\])*)$/i);
  if(!m)throw Error("selector no soportado: "+sel);
  if(m[1]&&n.tagName!==m[1].toUpperCase())return false;
  for(const p of m[2].match(/[#.][\w-]+/g)||[]){
    if(p[0]==="#"&&n.getAttribute("id")!==p.slice(1))return false;
    if(p[0]==="."&&!n.className.split(/\s+/).includes(p.slice(1)))return false;
  }
  for(const a of m[3].match(/\[[^\]]+\]/g)||[]){
    const [k,v]=a.slice(1,-1).split("=");
    const got=n.getAttribute(k);
    if(got==null||(v!==undefined&&got!==v.replace(/"/g,"")))return false;
  }
  return true;
}
function matches(n,sel){
  const parts=sel.split(/\s*>\s*/);
  if(!simple(n,parts.pop()))return false;
  let cur=n;
  while(parts.length){cur=cur.parent;if(!cur||!(cur instanceof El)||!simple(cur,parts.pop()))return false;}
  return true;
}
class El{
  constructor(tag){this.tagName=tag.toUpperCase();this.childNodes=[];this.parent=null;this.attrs={};this.dataset={};this._text="";this._html=null;this.listeners={};this.hidden=false;this.value="";this.open=false;}
  get children(){return this.childNodes.filter(c=>c instanceof El);}
  get childElementCount(){return this.children.length;}
  append(...ns){for(const n of ns){const x=n instanceof El||n instanceof Text?n:new Text(n);if(x.parent)x.parent.childNodes=x.parent.childNodes.filter(c=>c!==x);x.parent=this;this.childNodes.push(x);}}
  replaceChildren(...ns){for(const c of this.childNodes)c.parent=null;this.childNodes=[];this._text="";this._html=null;this.append(...ns);}
  after(n){const p=this.parent;if(n.parent)n.parent.childNodes=n.parent.childNodes.filter(c=>c!==n);n.parent=p;p.childNodes.splice(p.childNodes.indexOf(this)+1,0,n);}
  get textContent(){return this._html!=null?this._html.replace(/<[^>]*>/g,""):this._text+this.childNodes.map(c=>c.textContent).join("");}
  set textContent(v){for(const c of this.childNodes)c.parent=null;this.childNodes=[];this._html=null;this._text=String(v);}
  get innerHTML(){return this._html??"";}
  set innerHTML(v){this.childNodes=[];this._text="";this._html=String(v);htmlWrites.push(String(v));}
  setAttribute(k,v){v=String(v);this.attrs[k]=v;if(k==="hidden")this.hidden=true;if(k==="open")this.open=true;if(k.startsWith("data-"))this.dataset[camel(k.slice(5))]=v;}
  getAttribute(k){if(k.startsWith("data-")){const v=this.dataset[camel(k.slice(5))];return v===undefined?null:v;}return k in this.attrs?this.attrs[k]:null;}
  removeAttribute(k){delete this.attrs[k];}
  get className(){return this.attrs.class||"";}
  set className(v){this.attrs.class=String(v);}
  get id(){return this.attrs.id;}
  addEventListener(t,f){(this.listeners[t]??=[]).push(f);}
  dispatch(t,e={}){e.target??=this;if(typeof this["on"+t]==="function")this["on"+t](e);for(const f of this.listeners[t]||[])f(e);}
  closest(sel){let n=this;while(n instanceof El){if(matches(n,sel))return n;n=n.parent;}return null;}
  querySelectorAll(sel){const out=[];const walk=n=>{for(const c of n.children){if(matches(c,sel))out.push(c);walk(c);}};walk(this);return out;}
  querySelector(sel){return this.querySelectorAll(sel)[0]||null;}
  focus(){document.activeElement=this;}
}
const body=new El("body");
const docListeners={};
global.document={
  createElement:t=>new El(t),
  getElementById:id=>body.querySelector("#"+id),
  querySelector:s=>body.querySelector(s),
  documentElement:{dataset:{}},
  activeElement:null,hidden:false,
  addEventListener:(t,f)=>{(docListeners[t]??=[]).push(f);},
};
global.window=globalThis;
global.Option=function(text,value){const o=new El("option");o.textContent=text;o.value=String(value);return o;};
function mk(tag,id,parent,cls){const e=new El(tag);if(id)e.setAttribute("id",id);if(cls)e.className=cls;(parent||body).append(e);return e;}
mk("a",null,body,"nav");mk("span","mode");mk("button","tabForecast");mk("button","tabOperation");mk("main","panel");
const op=mk("main","operacion");op.hidden=true;
mk("p","opUpdated",op);mk("input","opDate",op);mk("datalist","opDates",op);mk("select","opHour",op);mk("button","opRefresh",op);
mk("p","opStatus",op);mk("div","opCards",op);
const plots=mk("div",null,op,"opPlots");
const s1=mk("section",null,plots,"card");mk("h2","opMixTitle",s1);mk("div","opMix",s1);
const s2=mk("section",null,plots,"card");const scale=mk("select","opScale",s2);scale.value="MW";mk("div","opCover",s2);mk("div","opLegend",s2);
const merit=mk("section",null,op,"card opMerit");
mk("h2","opGroup",merit);mk("p","opFile",merit);const filter=mk("input","opFilter",merit);filter.value="";mk("p","opMark",merit);
mk("tbody","opUnits",merit);mk("p",null,merit,"opCaption").textContent="¹ Selecciona una fila o pulsa Marcar";
// ---- navegador simulado
const store=()=>{const m=new Map();return {getItem:k=>m.has(k)?m.get(k):null,setItem:(k,v)=>m.set(k,String(v)),removeItem:k=>m.delete(k),_m:m};};
global.localStorage=store();global.sessionStorage=store();
const confirms=[],prompts=[];let confirmAnswer=true,promptAnswer=null;
global.confirm=t=>{confirms.push(t);return confirmAnswer;};
global.prompt=t=>{prompts.push(t);return promptAnswer;};
const intervals=[];global.setInterval=f=>{intervals.push(f);return intervals.length;};
const realNow=Date.now;let offset=0;Date.now=()=>realNow()+offset;
global.activeSource="demo";global.refreshLive=()=>{};global.stop=()=>{};
const calls=[];let routes={};
global.fetch=async(url,opts={})=>{
  const method=opts.method||"GET";calls.push({url,method,headers:opts.headers||{},body:opts.body});
  const path=url.replace(/^https?:\/\/[^/]+/,"");
  const key=Object.keys(routes).sort((a,b)=>b.length-a.length).find(k=>(method+" "+path).startsWith(k));
  if(!key)return resp(404,{detail:"Not Found"});
  const r=await routes[key]({path,method,headers:opts.headers||{},body:opts.body});
  if(r instanceof Error)throw r;
  return resp(r.status??200,r.body);
};
function resp(status,body){return {ok:status>=200&&status<300,status,headers:{get:()=>"application/json"},json:async()=>body};}
const flush=async(n=30)=>{for(let i=0;i<n;i++)await new Promise(r=>setImmediate(r));};
const $=id=>document.getElementById(id);
const results=[];
const check=(name,ok,detail)=>results.push({name,ok:Boolean(ok),detail:ok?undefined:String(detail??"").slice(0,600)});
// ---- datos de prueba
const D="2026-12-04", TECH=["vapor","geo","viento","solar","hidro","gas","motores"];
const plan={file:"WEB04122026V1.xlsx",url:"x",
  groups:[{label:"Demanda media",start:0,end:17,units:[["AAA","PLANTA A",10,100]]},
          {label:"Demanda máxima",start:18,end:20,units:[["PAL-5","LAS PALMAS 5",80,167.11],["ESC-G3","ESCUINTLA GAS 3",40,180.5]]},
          {label:"Demanda mínima",start:21,end:23,units:[["BBB","PLANTA B",5,90]]}],
  hours:Array.from({length:24},(_,h)=>({local:2000+h,ser:20,mex:-100,poe:150,poe_plant:"VIGENTE"}))};
const scada=Array.from({length:24},(_,h)=>h<=20?Object.fromEntries([["real",1800+h],["inter",100],...TECH.map(k=>[k,200])]):{});
function cierresFixture(){
  const out={};
  for(let h=7;h<=19;h++){
    const prog={local:h===19?2260.09:1900+h,ser:27.521,mex:-134,poe:167.1089,poe_plant:"LAS PALMAS 5"};
    out[h]={hora:h,congelado:D+"T"+String(h+1).padStart(2,"0")+":10:12-06:00",archivo:"WEB04122026.xlsx",version:0,clase:"original",
      recepcion:D+"T08:51:06-06:00",programa:prog,real:h===19?2323.33627:1800+h,desvio_pct:h===19?2.8:1,desvio_texto:h===19?"+2.80":h===13?"+5.34":"+1.00",
      alerta:h===13,umd:null,reportado:true,tardio:h===7,reporte_creado:D+"T"+String(h+1).padStart(2,"0")+":10:12-06:00",
      mensajes:h===7?{omitido_tardio:2}:{simulado:2},incidencias:0,vigente:{archivo:plan.file,...plan.hours[h]},revisado:true};
  }
  return out;
}
const opPayload=(extra={})=>({date:D,queried:D+"T20:30:00-06:00",warnings:[],plan,scada,scada_at:D+"T20:30:00-06:00",plan_at:D+"T08:51:06-06:00",
  congeladas:Object.fromEntries(Object.entries(cierresFixture()).map(([h,c])=>[h,c.congelado])),cierres:cierresFixture(),marks:[],...extra});
const reportes=()=>Array.from({length:13},(_,i)=>{const h=i+7;return {dia:D,hora:h,texto:"Pulso · Reporte horario del SNI\nHora "+h+(h===19?"\nNota <b>inyección</b> & <script>x</script>":""),
  valores:{alerta:h===13?{texto:"Pulso · ALERTA de desvío · 13:00–14:00"}:null},creado:D+"T20:10:12-06:00",tardio:h===7?1:0};});
const mensajes=()=>[{id:1,tipo:"reporte",dia:D,hora:19,grupo:"coordinadores",destinatario:"simulado:coordinadores",estado:"simulado"},
  {id:2,tipo:"reporte",dia:D,hora:19,grupo:"gerentes",destinatario:"simulado:gerentes",estado:"simulado"},
  {id:3,tipo:"alerta",dia:D,hora:13,grupo:"coordinadores",destinatario:"+502",estado:"aceptado"},
  {id:4,tipo:"alerta",dia:D,hora:13,grupo:"gerentes",destinatario:"+502",estado:"entregado"}];
let ahora={dia:D,dia_cerrada:D,hora:19,estado:"reportada"};
function liveRoutes(){
  routes={
    "GET /api/consulta/ahora":()=>({body:ahora}),
    "GET /api/operacion/":({path})=>({body:{...opPayload(),date:path.split("/").pop()}}),
    "GET /api/reportes/":()=>({body:reportes()}),
    "GET /api/mensajes":()=>({body:mensajes()}),
    "GET /api/amm/archivos/":()=>({body:{fecha:D,programa_vigente:"WEB04122026.xlsx",posdespacho_vigente:null,
      cola:[{tipo:"programa",fecha:D,estado:"vigilando",intentos:0,proximo:D+"T20:57:47-06:00",mensaje:"3 libro(s) listados; 0 nuevo(s)",falta:null}],
      archivos:[{id:1,tipo:"programa",nombre:"WEB04122026.xlsx",clase:"original",version:0,bytes:1712107,primera_recepcion:D+"T08:51:06-06:00",lectura:{hora:null},vigente:true},
                {id:2,tipo:"programa",nombre:"WEB04122026R1_0501.xlsx",clase:"R",version:1,bytes:1715078,primera_recepcion:D+"T08:51:07-06:00",lectura:{hora:"0501"},vigente:false}],
      intentos:[{tipo:"programa",url:"u",consultado:D+"T20:52:47-06:00",resultado:"ok",http_status:null,mensaje:"3 libro(s)",origen:"ciclo"}]}}),
    "GET /api/amm/estado":()=>({body:{consultado:D+"T20:55:00-06:00",activo:true,resumen:{vigilando:3,completo:1},cola:[],cola_truncada:false,ultimos_archivos:[]}}),
    "GET /api/amm/conciliacion/":()=>({body:{fecha:D,definicion:"diferencia = posdespacho − DEM SNI observado (MW)",versiones:[{sha256_posdespacho:"ab",version:1,nombre:"PD20261204.zip",
      primera_recepcion:"2026-12-05T12:26:28-06:00",horas_observadas:24,mae_mw:7.645,max_abs_mw:50.758,horas:[{hora:0,observado_dem_sni:1498.82,posdespacho:1498.82,diferencia:0,fuente:"operation_day"}]}]}}),
  };
}
function load(protocol,snapshots){
  global.location={protocol};
  window.OP_SNAPSHOTS=snapshots||{};
  vm.runInThisContext(fs.readFileSync(SCRIPT,"utf-8"),{filename:SCRIPT});
}
const chips=()=>$("opHours").children.map(b=>b.getAttribute("data-estado"));
const clickPick=i=>{const b=$("opUnits").children[i].querySelector("button.opPick");$("opUnits").dispatch("click",{target:b});};
const setHourByHand=h=>{$("opHour").value=String(h);$("opHour").dispatch("change",{target:$("opHour")});};
const serverTextInHtml=()=>htmlWrites.some(w=>/LAS PALMAS|inyección|WEB04122026|simulado:|PLANTA/.test(w));

const scenarios={
  async vivo(){
    liveRoutes();load("http:");
    $("tabOperation").dispatch("click");await flush();
    check("abre en la fecha del reloj común",$("opDate").value===D,$("opDate").value);
    check("abre en la última hora cerrada (19)",$("opHour").value==="19",$("opHour").value);
    const cards=$("opCards").textContent;
    check("M12 Demanda programada",cards.includes("Demanda programada")&&!cards.includes("Demanda Programada"),cards);
    check("hora cerrada usa el programa al cierre",cards.includes("2,260.1")&&!cards.includes("2,019.0")&&cards.includes("Programa al cierre · WEB04122026.xlsx"),cards);
    check("SER-I, MEX-I y POE al cierre",cards.includes("27.5")&&cards.includes("-134.0")&&cards.includes("167.11")&&cards.includes("LAS PALMAS 5 · al cierre"),cards);
    check("chip en vivo",$("opUpdated").textContent.startsWith("En vivo · AMM"),$("opUpdated").textContent);
    const c=chips();
    check("cinta: 19 reportada, 13 alerta, 7 tardía, 20 en vivo, 21 sin medición",c[19]==="reportada"&&c[13]==="alerta"&&c[7]==="tardia"&&c[20]==="vivo"&&c[21]==="sin"&&c[3]==="vivo",c.join(","));
    check("cinta: botón de la hora elegida",$("opHours").children[19].getAttribute("aria-pressed")==="true");
    check("cinta: aria-label con desvío del reporte",$("opHours").children[19].getAttribute("aria-label").includes("desvío +2.80 %"),$("opHours").children[19].getAttribute("aria-label"));
    const card=$("opCierre").textContent;
    check("tarjeta: título",card.includes("Cierre de la Hora 20 · 19:00–20:00 GT"),card);
    check("tarjeta: desvío del reporte",card.includes("+2.80 % · dentro del margen de ±5 %"),card);
    check("tarjeta: archivo y versión al cierre",card.includes("WEB04122026.xlsx · versión 0 · original · recibido 2026-12-04 08:51 GT"),card);
    check("tarjeta: mensajes SIMULADO",card.includes("Reporte · coordinadores SIMULADO")&&card.includes("no sale a WhatsApp"),card);
    check("tarjeta: aviso de programa revisado",card.includes("El programa cambió después del cierre")&&card.includes("WEB04122026V1.xlsx"),card);
    check("tarjeta: UMD del reporte",card.includes("UMD en el reporteUMD")||card.includes("pendiente de selección"),card);
    check("texto del reporte literal (textContent)",card.includes("Nota <b>inyección</b> & <script>x</script>"),card);
    check("ningún texto del servidor pasa por innerHTML",!serverTextInHtml(),htmlWrites.filter(w=>/LAS PALMAS|inyección|WEB0412/.test(w)).join("\n").slice(0,300));
    check("pie de la LDM sin «Selecciona una fila»",!document.querySelector(".opMerit > .opCaption").textContent.includes("Selecciona una fila"));
    check("sigue la hora: botón oculto",$("opFollow").hidden===true);
    $("opHour").value="13";$("opHour").dispatch("change",{target:$("opHour")});
    const c13=$("opCierre").textContent;
    check("alerta: estados por mensaje del §5",c13.includes("aceptado por el proveedor")&&c13.includes("entregado")&&c13.includes("ALERTA: supera ±5 %")&&c13.includes("Ver el texto de la alerta"),c13);
    check("elegir a mano muestra «Seguir la última hora cerrada»",$("opFollow").hidden===false&&$("opFollowNote").textContent==="Hora elegida a mano.");
    setHourByHand(20);
    const cards20=$("opCards").textContent;
    check("hora abierta usa el programa vigente",cards20.includes("2,020.0")&&cards20.includes("Programa vigente · WEB04122026V1.xlsx")&&cards20.includes("VIGENTE · vigente"),cards20);
    check("hora en curso en la tarjeta",$("opCierre").textContent.includes("Hora en curso. Se congela y se reporta con el cierre de las 21:05 GT"),$("opCierre").textContent);
    setHourByHand(5);
    check("hora pasada sin cierre",$("opCierre").textContent.includes("Sin cierre congelado"),$("opCierre").textContent);
    check("hora pasada sin cierre: aria-label",$("opHours").children[5].getAttribute("aria-label").includes("sin cierre congelado"));
    check("LDM con las horas del AMM (bloque media)",$("opGroup").textContent==="Demanda media · Horas 1–18 · 00:00–18:00",$("opGroup").textContent);
    setHourByHand(23);
    check("LDM con las horas del AMM (bloque mínima, hasta 24:00)",$("opGroup").textContent==="Demanda mínima · Horas 22–24 · 21:00–24:00",$("opGroup").textContent);
    check("Hora 24: se reporta a las 00:05 del día siguiente",$("opMark").textContent.includes("Se reporta con el cierre de las 00:05 GT del día siguiente."),$("opMark").textContent);
    $("opHours").dispatch("click",{target:$("opHours").children[19].children[0]});
    check("clic en la cinta elige la hora",$("opHour").value==="19");
    check("LDM con las horas del AMM (bloque máxima)",$("opGroup").textContent==="Demanda máxima · Horas 19–21 · 18:00–21:00",$("opGroup").textContent);
    const before=calls.filter(x=>x.method==="PUT").length;
    const tdText=$("opUnits").children[0].children[1];
    $("opUnits").dispatch("click",{target:tdText});await flush();
    check("clic en la fila (fuera del botón) no marca",calls.filter(x=>x.method==="PUT").length===before&&confirms.length===0);
    check("solo GET al servicio",calls.every(x=>x.method==="GET"),calls.map(x=>x.method+" "+x.url).join(","));
    check("consulta reportes y mensajes",calls.some(x=>x.url==="/api/reportes/"+D)&&calls.some(x=>x.url==="/api/mensajes?dia="+D));
  },
  async encurso(){
    // Hora en curso (20:00–21:00, parcial del AMM) y valores consolidados del AMM de horas congeladas.
    liveRoutes();
    const X=h=>60+h*680/24, sc=scada.map((r,h)=>h<=19?r:{});
    const en_curso={hora:20,hora_amm:21,etiqueta:"Hora 21 · 20:00–21:00 GT",consultado:D+"T20:35:12-06:00",parcial:true,
      vapor:90,geo:80,viento:30,solar:0,hidro:400,gas:20,motores:300,inter:-40,programada:2020};
    const k=(real,dif)=>({real,dif_real:dif,inter:100,consultado:D+"T20:35:00-06:00"});
    const consolidado={"10":k(1810.004,0.004),"11":k(1811.05,0.05),"12":k(1804.6,-7.4),"13":k(1813.049,0.049),"19":k(2384.73627,61.4),"5":k(1900,95)};
    routes["GET /api/operacion/"]=()=>({body:opPayload({scada:sc,en_curso,consolidado})});
    load("http:");$("tabOperation").dispatch("click");await flush();
    const opts=$("opHour").children.map(o=>o.textContent);
    check("selector: número del AMM e intervalo",opts[19]==="Hora 20 · 19:00–20:00"&&opts[0]==="Hora 1 · 00:00–01:00"&&opts[23]==="Hora 24 · 23:00–24:00",opts.join("|"));
    const chip19=$("opHours").children[19];
    check("cinta: el chip muestra la hora del AMM",chip19.children[0].textContent==="20"&&$("opHours").children[0].children[0].textContent==="1"&&$("opHours").children[23].children[0].textContent==="24",chip19.children[0].textContent);
    check("cinta: title y aria-label con el intervalo",chip19.getAttribute("title").startsWith("Hora 20 · 19:00–20:00 GT · reportada")&&chip19.getAttribute("aria-label").startsWith("Hora 20 · 19:00–20:00 GT"),chip19.getAttribute("title"));
    check("título del mix",$("opMixTitle").textContent==="Mix por tecnología · Hora 20 · 19:00–20:00 GT",$("opMixTitle").textContent);
    check("hora en curso: estado «sin» en la cinta",chips()[20]==="sin",chips().join(","));
    let html=$("opCover").innerHTML;
    const g=(html.match(/<g class="opEnCurso"[^]*?<\/text><\/g>/)||[""])[0];
    check("cubrimiento: hora en curso marcada",/data-en-curso="20"/.test(html)&&g.includes("en curso · parcial AMM")&&html.includes('id="opHatch"')&&g.includes('fill="url(#opHatch)"')&&g.includes('fill-opacity=".4"'),g.slice(0,300));
    check("cubrimiento: en curso desde la hora anterior en x(20) hasta x(21)",g.includes("M"+X(20)+" ")&&g.includes("L"+X(21)+" "),g.slice(0,300));
    check("cubrimiento: tooltip de la hora en curso",html.includes("Hora 21 · 20:00–21:00 GT · en curso · parcial AMM · consultado 20:35 GT"),html.slice(-1500));
    const real=(html.match(/<path d="([^"]*)" fill="none" stroke="#8b2456"/)||[])[1]||"";
    check("cubrimiento: DEM SNI al final del intervalo (hora AMM)",real.startsWith(" M"+X(1)+" ")&&real.includes(" "+X(20)+" ")&&!real.includes(" "+X(21)+" "),real.slice(0,120));
    check("cubrimiento: eje en horas del AMM",html.includes(">1</text>")&&html.includes(">24</text>")&&!html.includes(">00</text>")&&html.includes("Hora AMM (fin del intervalo)"),html.slice(0,600));
    const marks=[...html.matchAll(/data-consolidado="(\d+)"/g)].map(m=>m[1]);
    check("consolidado: marcas solo con |dif| ≥ 0.05 MW y cierre",marks.join(",")==="11,12,19",marks.join(","));
    check("consolidado: título de la marca",html.includes("AMM consolidado 2,384.7 MW (dif +61.4 MW frente al cierre)")&&html.includes("(dif -7.4 MW frente al cierre)")&&html.includes("(dif +0.05 MW frente al cierre)"),html.slice(-1200));
    check("consolidado: marca en x(h+1)",html.includes('data-consolidado="19" data-hour="19" cx="'+X(20)+'"'));
    const legend=$("opLegend").innerHTML;
    check("leyenda: en curso y consolidado",legend.includes("En curso · parcial AMM")&&legend.includes("AMM consolidado"),legend);
    check("tarjeta: nota del consolidado",$("opCierre").textContent.includes("AMM consolidado2,384.7 MW (dif +61.4 MW frente al cierre)")&&$("opCierre").textContent.includes("conservan el valor congelado"),$("opCierre").textContent);
    check("cuadro DEM SNI: congelado y nota del consolidado",$("opCards").textContent.includes("1,819.0")&&$("opCards").textContent.includes("AMM consolidado: 2,384.7 MW (dif +61.4 MW frente al cierre)"),$("opCards").textContent);
    setHourByHand(10);
    check("diferencia de redondeo: sin nota",!$("opCierre").textContent.includes("AMM consolidado")&&!$("opCards").textContent.includes("AMM consolidado"),$("opCierre").textContent);
    setHourByHand(20);
    check("hora en curso fuera del mix y de los cuadros",$("opMix").innerHTML.includes("Pendiente de medición")&&$("opCards").textContent.includes("Generación nacional— MW")&&$("opCards").textContent.includes("Demanda local observada— MW"),$("opCards").textContent);
    check("hora en curso: tarjeta sin cierre",$("opCierre").textContent.startsWith("Cierre de la Hora 21 · 20:00–21:00 GT")&&$("opCierre").textContent.includes("Hora en curso."),$("opCierre").textContent);
    $("opScale").value="%";$("opScale").dispatch("change");
    html=$("opCover").innerHTML;
    check("escala %: en curso sin marcas del consolidado",/data-en-curso="20"/.test(html)&&!/data-consolidado/.test(html),html.slice(0,200));
    $("opScale").value="MW";
    // Una captura o un servicio anterior sin los campos nuevos se dibuja igual.
    routes["GET /api/operacion/"]=()=>({body:opPayload()});
    $("opRefresh").dispatch("click");await flush();
    html=$("opCover").innerHTML;
    check("sin en_curso ni consolidado: se dibuja sin marcas",html.includes("<svg")&&!/data-en-curso|data-consolidado/.test(html)&&!$("opLegend").innerHTML.includes("En curso"),html.slice(0,200));
    // La hora 20 ya cerró en el reloj común: un en_curso viejo de la caché no se dibuja.
    routes["GET /api/operacion/"]=()=>({body:opPayload({scada:sc,en_curso,consolidado})});
    ahora={dia:D,dia_cerrada:D,hora:20,estado:"pendiente"};
    $("opRefresh").dispatch("click");await flush();
    check("en curso vencido: no se dibuja",!/data-en-curso/.test($("opCover").innerHTML)&&/data-consolidado="19"/.test($("opCover").innerHTML),$("opCover").innerHTML.slice(0,200));
    // El AMM manda 0.0 (no null) en la hora que aún no llena: sin generación positiva no hay hora en curso.
    const sinLlenar={...en_curso,vapor:0,geo:0,viento:0,solar:0,hidro:0,gas:0,motores:0,inter:0};
    routes["GET /api/operacion/"]=()=>({body:opPayload({scada:sc,en_curso:sinLlenar,consolidado})});
    ahora={dia:D,dia_cerrada:D,hora:19,estado:"reportada"};
    $("opRefresh").dispatch("click");await flush();
    html=$("opCover").innerHTML;
    check("en curso con todo en 0.0: no se dibuja ni se anuncia",!/data-en-curso/.test(html)&&!html.includes("en curso · parcial AMM")&&!$("opLegend").innerHTML.includes("En curso"),html.slice(0,200));
    routes["GET /api/operacion/"]=()=>({body:opPayload({scada:sc,en_curso:{...sinLlenar,hidro:250.5},consolidado})});
    $("opRefresh").dispatch("click");await flush();
    check("en curso con generación positiva y ceros verdaderos: se dibuja",/data-en-curso="20"/.test($("opCover").innerHTML),$("opCover").innerHTML.slice(0,200));
    check("solo GET al servicio",calls.every(x=>x.method==="GET"));
  },
  async avisos(){
    liveRoutes();
    routes["GET /api/operacion/"]=()=>({body:opPayload({warnings:["Generación real: sin dato de una tecnología."]})});
    load("http:");$("tabOperation").dispatch("click");await flush();
    check("aviso no convierte en captura",$("opUpdated").textContent.startsWith("En vivo · AMM"),$("opUpdated").textContent);
    check("aviso visible",$("opStatus").textContent.includes("Generación real"),$("opStatus").textContent);
    routes["GET /api/operacion/"]=()=>({body:opPayload({plan:null,warnings:[]})});
    $("opRefresh").dispatch("click");await flush();
    check("programa conservado: en vivo con nota",$("opUpdated").textContent.startsWith("En vivo · AMM · conserva la captura de programa"),$("opUpdated").textContent);
    routes["GET /api/operacion/"]=()=>new TypeError("Failed to fetch");
    $("opRefresh").dispatch("click");await flush();
    check("sin servicio: captura guardada con fecha, hora y fuente",$("opUpdated").textContent.startsWith("Captura guardada · 2026-12-04 20:30 GT · AMM (última consulta al servicio de Pulso)"),$("opUpdated").textContent);
    check("sin servicio: mensaje",$("opStatus").textContent.includes("No se pudo conectar"),$("opStatus").textContent);
  },
  async medianoche(){
    liveRoutes();ahora={dia:"2026-12-05",dia_cerrada:D,hora:23,estado:"pendiente"};
    load("http:");$("tabOperation").dispatch("click");await flush();
    check("00:xx → 23:00 del día anterior",$("opDate").value===D&&$("opHour").value==="23",$("opDate").value+" "+$("opHour").value);
    check("nota de seguimiento con la fecha",$("opFollowNote").textContent.includes("23:00–24:00 GT del 2026-12-04"),$("opFollowNote").textContent);
    check("00:xx: la leyenda avisa que la Hora 1 de hoy está en curso",$("opLegend").innerHTML.includes("La Hora 1 · 00:00–01:00 GT del 2026-12-05 está en curso"),$("opLegend").innerHTML.slice(-400));
    ahora={dia:"2026-12-05",dia_cerrada:"2026-12-05",hora:0,estado:"pendiente"};
    offset+=61000;intervals.forEach(f=>f());await flush();
    check("01:00 → cambia de fecha y hora 00",$("opDate").value==="2026-12-05"&&$("opHour").value==="0",$("opDate").value+" "+$("opHour").value);
    check("01:00: sin aviso de otra jornada en curso",!$("opLegend").innerHTML.includes("data-en-curso-otro-dia"),$("opLegend").innerHTML.slice(-400));
    check("consulta la jornada nueva",calls.some(x=>x.url==="/api/operacion/2026-12-05"));
    check("refresco periódico sin «Consultando el AMM…»",$("opStatus").textContent!=="Consultando el AMM…",$("opStatus").textContent);
    setHourByHand(0);
    ahora={dia:"2026-12-05",dia_cerrada:"2026-12-05",hora:1,estado:"pendiente"};
    const n=calls.length;offset+=30000;intervals.forEach(f=>f());await flush();
    check("no consulta antes de 60 s",calls.length===n);
    offset+=31000;intervals.forEach(f=>f());await flush();
    check("elegida a mano: la hora no se mueve",$("opHour").value==="0",$("opHour").value);
    check("elegida a mano en hoy: sigue refrescando",calls.length>n);
    $("opFollow").dispatch("click");await flush();
    check("Seguir la última hora cerrada vuelve al reloj",$("opHour").value==="1"&&$("opFollow").hidden===true,$("opHour").value);
    $("operacion").hidden=true;const m=calls.length;offset+=61000;intervals.forEach(f=>f());await flush();
    check("pestaña oculta: no consulta",calls.length===m);
  },
  async umd(){
    liveRoutes();let put=()=>({status:409,body:{detail:"La unidad no coincide con la lista vigente."}});
    routes["PUT /api/operacion/"]=(r)=>put(r);
    load("http:");$("tabOperation").dispatch("click");await flush();
    confirmAnswer=false;clickPick(0);await flush();
    check("hora reportada: pide confirmación",confirms.length===1&&confirms[0].includes("ya se cerró")&&confirms[0].includes("«pendiente de selección»")&&confirms[0].includes("no se reenvía"),confirms[0]);
    check("cancelar no envía",!calls.some(x=>x.method==="PUT"));
    confirmAnswer=true;const gets=calls.filter(x=>x.url==="/api/operacion/"+D).length;clickPick(0);await flush();
    check("409: detalle del servidor",$("opMark").textContent.includes("No se guardó la UMD. La unidad no coincide con la lista vigente.")&&$("opMark").textContent.includes("Se vuelve a consultar el programa"),$("opMark").textContent);
    check("409: vuelve a consultar el programa",calls.filter(x=>x.url==="/api/operacion/"+D).length>gets);
    put=()=>({status:403,body:{detail:"Host no permitido para esta acción (configure PULSO_HOSTS)."}});clickPick(0);await flush();
    check("403: mensaje específico",$("opMark").textContent.includes("HTTP 403")&&$("opMark").textContent.includes("PULSO_HOSTS"),$("opMark").textContent);
    put=()=>({status:422,body:{detail:[{msg:"Input should be greater than or equal to 1"}]}});clickPick(0);await flush();
    check("422: detalle de validación",$("opMark").textContent.includes("HTTP 422")&&$("opMark").textContent.includes("greater than"),$("opMark").textContent);
    put=()=>({status:404,body:{detail:"Not Found"}});clickPick(0);await flush();
    check("404: ruta inexistente",$("opMark").textContent.includes("HTTP 404"),$("opMark").textContent);
    let n401=0;promptAnswer="no-usar";
    put=({headers})=>headers["X-Pulso-Token"]==="secreto"?{body:{hour:19,file:plan.file,position:1,nemo:"PAL-5",marked:D+"T20:40:00-06:00"}}:(n401++,{status:401,body:{detail:"Falta o no coincide X-Pulso-Token del operador."}});
    clickPick(0);await flush();
    const tok=$("opToken");
    check("401: campo enmascarado, sin prompt()",prompts.length===0&&n401===1&&tok&&tok.getAttribute("type")==="password"&&tok.getAttribute("autocomplete")==="off"&&document.activeElement===tok&&tok.parent.textContent.includes("Token del operador"),prompts.length+" "+n401+" "+(tok&&JSON.stringify(tok.attrs)));
    check("401: aviso indica dónde escribirlo",$("opMark").textContent.includes("HTTP")===false&&$("opMark").textContent.includes("«Token del operador»")&&$("opMark").textContent.includes("vuelve a pulsar Marcar"),$("opMark").textContent);
    tok.value="secreto";tok.dispatch("input");clickPick(0);await flush();
    check("401: reintento con el token escrito",n401===1&&calls.filter(x=>x.method==="PUT").pop().headers["X-Pulso-Token"]==="secreto"&&prompts.length===0);
    check("token solo en sessionStorage",sessionStorage.getItem("pulso.operador.token")==="secreto"&&localStorage._m.size===0);
    check("marca guardada visible",$("opMark").textContent.includes("UMD #1 · PAL-5")&&$("opMark").textContent.includes("no se reenvía"),$("opMark").textContent);
    check("tarjeta: UMD marcada después del cierre",$("opCierre").textContent.includes("UMD marcada después del cierre"),$("opCierre").textContent);
    check("cuadro de la UMD",$("opUmdValue").textContent==="PAL-5"&&$("opUmdCost").textContent.includes("167.11"),$("opUmdValue").textContent);
    const c0=confirms.length;clickPick(0);await flush();
    check("misma unidad: no vuelve a enviar",confirms.length===c0&&$("opMark").textContent.includes("ya es la UMD marcada"),$("opMark").textContent);
    clickPick(1);await flush();
    check("hora cerrada con marca: confirma",confirms.length===c0+1&&confirms.at(-1).includes("ya se cerró"),confirms.at(-1));
  },
  async carrera(){
    liveRoutes();load("http:");$("tabOperation").dispatch("click");await flush();
    setHourByHand(20);
    let release;routes["GET /api/operacion/"]=()=>new Promise(r=>{release=()=>r({body:opPayload()});});
    routes["PUT /api/operacion/"]=()=>({body:{hour:20,file:plan.file,position:2,nemo:"ESC-G3",marked:D+"T20:41:00-06:00"}});
    $("opRefresh").dispatch("click");await flush();
    clickPick(1);await flush();
    check("hora abierta sin marca previa: sin confirmación",confirms.length===0,confirms[0]);
    check("marca aplicada",$("opMark").textContent.includes("UMD #2 · ESC-G3"),$("opMark").textContent);
    release();await flush();
    check("refresco tardío no borra la marca",$("opMark").textContent.includes("UMD #2 · ESC-G3"),$("opMark").textContent);
    check("hora abierta: se reporta a las 21:05",$("opMark").textContent.includes("Se reporta con el cierre de las 21:05 GT"),$("opMark").textContent);
    routes["PUT /api/operacion/"]=()=>({body:{hour:20,file:plan.file,position:1,nemo:"PAL-5",marked:D+"T20:42:00-06:00"}});
    clickPick(0);await flush();
    check("reemplazar la marca pide confirmación",confirms.length===1&&confirms[0].includes("¿Reemplazarla por PAL-5"),confirms[0]);
  },
  async portable(){
    routes={};
    const snap={date:"2026-12-03",queried:"2026-12-03T20:41:08-06:00",warnings:[],plan,scada:scada.map((r,h)=>h<=15?r:{}),scada_at:"2026-12-03T20:41:08-06:00",plan_at:"2026-12-03T08:00:00-06:00"};
    load("file:",{"2026-12-03":snap});
    $("tabOperation").dispatch("click");await flush();
    check("portátil: sin red",calls.length===0,calls.map(x=>x.url).join(","));
    check("portátil: fecha de la captura y última hora medida",$("opDate").value==="2026-12-03"&&$("opHour").value==="15",$("opDate").value+" "+$("opHour").value);
    check("portátil: chip de captura con fecha, hora y fuente",$("opUpdated").textContent.startsWith("Captura guardada · 2026-12-03 20:41 GT · AMM (copia incluida en el tablero)"),$("opUpdated").textContent);
    check("portátil: cinta «medida»",chips()[10]==="medida"&&chips()[20]==="sin",chips().join(","));
    check("portátil: tarjeta explica que falta el servicio",$("opCierre").textContent.includes("Esta copia no incluye el estado del cierre"),$("opCierre").textContent);
    const chip10=$("opHours").children[10].getAttribute("aria-label");
    check("portátil sin cierres: la cinta no afirma «sin cierre congelado»",chip10.includes("cierre no incluido en la copia")&&!chip10.includes("sin cierre congelado"),chip10);
    const amm=$("opAmm");amm.open=true;amm.dispatch("toggle");await flush();
    check("portátil: AMM con nota y sin consultas",$("opAmmBody").textContent.includes("Solo con el servicio de Pulso")&&calls.length===0,$("opAmmBody").textContent);
    confirmAnswer=true;clickPick(0);await flush();
    check("portátil: marca local",$("opMark").textContent.includes("Marcas locales del navegador")&&[...localStorage._m.keys()].some(k=>k.startsWith("pulso.umd.2026-12-03.15.")),$("opMark").textContent);
  },
  async amm(){
    liveRoutes();load("http:");$("tabOperation").dispatch("click");await flush();
    const amm=$("opAmm");
    check("panel AMM tras la LDM",document.querySelector(".opMerit").parent.children.indexOf(amm)===document.querySelector(".opMerit").parent.children.indexOf(document.querySelector(".opMerit"))+1);
    check("cinta tras los cuadros",$("opCards").parent.children.indexOf($("opStrip"))===$("opCards").parent.children.indexOf($("opCards"))+1);
    amm.open=true;amm.dispatch("toggle");await flush();
    const t=$("opAmmBody").textContent;
    check("archivos y redespacho",t.includes("Redespacho R1 · 05:01")&&t.includes("Original · versión 0")&&t.includes("Vigente")&&t.includes("Usado en los cierres de las horas 8, 9, 10"),t);
    check("enlace al archivo crudo",$("opAmmBody").querySelectorAll("a").some(a=>a.getAttribute("href")==="/api/amm/archivo/2"&&a.getAttribute("download")==="WEB04122026R1_0501.xlsx"));
    check("cola y estado",t.includes("Programa · vigilando")&&t.includes("Recuperación automática activa")&&t.includes("Cola global: 3 vigilando · 1 completo"),t);
    check("conciliación",t.includes("MAE 7.6 MW · máximo 50.8 MW · 24 horas observadas"),t);
    check("solo lectura, sin POST",t.includes("Solo lectura")&&calls.every(x=>x.method==="GET"));
    const fold=$("opAmmBody").querySelectorAll("details")[0];fold.open=true;fold.dispatch("toggle");
    offset+=61000;intervals.forEach(f=>f());await flush();
    check("refresco conserva desplegado",$("opAmmBody").querySelectorAll("details")[0].open===true);
  },
};
(async()=>{
  try{await scenarios[SCENARIO]();}catch(e){results.push({name:"excepción",ok:false,detail:e.stack});}
  process.stdout.write(JSON.stringify(results));
})();
'''


@unittest.skipUnless(NODE, "node no está instalado")
class OperacionJs(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.harness = Path(cls.tmp.name) / "harness.js"
        cls.harness.write_text(HARNESS, encoding="utf-8")

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def escenario(self, nombre):
        r = subprocess.run([NODE, str(self.harness), str(SCRIPT), nombre], capture_output=True,
                           text=True, encoding="utf-8", timeout=120)
        self.assertEqual(r.returncode, 0, r.stderr[-1500:])
        resultados = json.loads(r.stdout)
        self.assertTrue(resultados, "el escenario no hizo comprobaciones")
        fallas = [f"{x['name']}: {x.get('detail')}" for x in resultados if not x["ok"]]
        self.assertEqual(fallas, [], "\n".join(fallas))

    def test_vivo_hora_cerrada_y_cinta(self):
        self.escenario("vivo")

    def test_hora_en_curso_y_consolidado_del_amm(self):
        self.escenario("encurso")

    def test_avisos_no_son_captura(self):
        self.escenario("avisos")

    def test_medianoche_y_seguimiento(self):
        self.escenario("medianoche")

    def test_marca_umd_confirmacion_y_errores(self):
        self.escenario("umd")

    def test_refresco_tardio_no_borra_la_marca(self):
        self.escenario("carrera")

    def test_portatil_sin_servicio(self):
        self.escenario("portable")

    def test_panel_recuperacion_amm(self):
        self.escenario("amm")


class OperacionJsEstatico(unittest.TestCase):
    JS = SCRIPT.read_text(encoding="utf-8")

    def test_sin_post_ni_token_persistente(self):
        self.assertNotIn('method:"POST"', self.JS, "Operación no hace POST (el panel del AMM es de solo lectura)")
        self.assertNotIn("/api/amm/solicitar", self.JS)
        self.assertNotIn("localStorage.setItem(TOKEN", self.JS)
        self.assertIn('headers["X-Pulso-Token"]', self.JS)

    def test_rotulos(self):
        self.assertNotIn("Demanda Programada", self.JS)
        for rotulo in ("Programa al cierre", "Programa vigente", "En vivo · AMM", "Captura guardada"):
            self.assertIn(rotulo, self.JS)


if __name__ == "__main__":
    unittest.main()
