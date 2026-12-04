"use strict";
const byId = id => document.getElementById(id);
const hour = h => String(h).padStart(2, "0") + ":00";
const fmt = n => Number.isFinite(n)?n.toLocaleString("es-GT", {maximumFractionDigits:1}):"—";
const signed = n => (n > 0 ? "+" : "") + n.toFixed(2) + " %";
const pct = (real, plan) => (real-plan)/plan*100;
const exceeded = (real, plan) => Math.abs(real-plan)*100-plan*5 > 1e-7;
let data = window.DEMO, cut = 0, timer = null, activeSource = "live", requestSerial = 0;

function chart(program, observed, issued) {
  const left=64, right=1028, top=34, bottom=241;
  const all=[...program,...observed,...issued].filter(Number.isFinite);
  if(!all.length){byId("plot").textContent="Pendiente de datos para esta jornada.";return;}
  const step=Math.max(1,Math.ceil((Math.max(...all)-Math.min(...all))/5/50)*50);
  const low=Math.max(0,Math.floor(Math.min(...all)/step)*step);
  const high=Math.max(low+step,Math.ceil(Math.max(...all)/step)*step);
  const x=h=>left+(right-left)*h/23, y=v=>bottom-(bottom-top)*(v-low)/(high-low);
  const boundary=cut===24?right:cut===0?left:x(cut-.5);
  let svg='<svg viewBox="0 0 1060 280" role="img" aria-labelledby="ct"><title id="ct">Demanda por hora en MW. Corte '+hour(cut)+'. Los valores están en el registro horario.</title>';
  svg+='<rect x="'+boundary+'" y="'+top+'" width="'+(right-boundary)+'" height="'+(bottom-top)+'" fill="#fbf6eb"/>';
  for(let n=low;n<=high;n+=step){
    svg+='<path d="M '+left+' '+y(n)+' H '+right+'" stroke="#dce5df" stroke-dasharray="3 4"/><text x="'+(left-9)+'" y="'+(y(n)+4)+'" text-anchor="end" fill="#55716e" font-size="12">'+fmt(n)+'</text>';
  }
  svg+='<text x="13" y="21" fill="#45605f" font-size="11">MW</text>';
  [0,3,6,9,12,15,18,21,23].forEach(h=>{svg+='<text x="'+x(h)+'" y="265" fill="#55716e" font-size="12" text-anchor="middle">'+hour(h)+'</text>';});
  if(cut<24) {
    let anchor=cut>19?"end":"start";
    svg+='<path d="M '+boundary+' '+top+' V '+bottom+'" stroke="#b79869" stroke-dasharray="4 4"/><text x="'+(boundary+(cut>19?-4:4))+'" y="23" text-anchor="'+anchor+'" fill="#835319" font-size="12">Emisión '+hour(cut)+'</text>';
  }
  function line(values,start,color,dash,label){
    if(!values.length)return "";
    let path="",previous=false,dots="";
    values.forEach((v,i)=>{
      if(!Number.isFinite(v)){previous=false;return;}
      path+=(previous?" L":" M")+x(i+start)+" "+y(v);
      previous=true;
      dots+='<circle cx="'+x(i+start)+'" cy="'+y(v)+'" r="3" fill="'+color+'"><title>'+label+' · '+hour(start+i)+' · '+fmt(v)+' MW</title></circle>';
    });
    const seg='<path fill="none" stroke="'+color+'" stroke-width="3" stroke-linejoin="round" stroke-dasharray="'+dash+'" d="'+path+'"/>'+dots;
    return seg;
  }
  svg+=line(program,0,"#687d90","6 5","Programada")+line(observed,0,"#007e69","","Real")+line(issued,cut,"#b95a13","","Pronóstico");
  byId("plot").innerHTML=svg+"</svg>";
}

function render(){
  const live=activeSource==="live";
  const max=data.readings.length;
  cut=Math.max(0,Math.min(cut,max));
  const readings=data.readings.slice(0,cut);
  const last=readings.findLast(r=>Number.isFinite(r.actual))||data.previous||{};
  const future=data.forecasts[cut], p=data.program;
  const hourRef=last===data.previous||!Number.isInteger(last.hour)?("23:00 del día anterior"):hour(last.hour);
  byId("day").textContent=new Intl.DateTimeFormat("es-GT",{weekday:"long",day:"numeric",month:"long",year:"numeric",timeZone:"UTC"}).format(new Date(data.date+"T12:00:00Z"))+" · "+(live?"DEM SNI · AMM":data.source==="historical"?"Reproducción de datos históricos":data.source==="synthetic"?"Datos sintéticos de demostración":data.simulated?"Reproducción por API":"Mediciones ingresadas por API");
  byId("mode").textContent=live?(data.connection==="connected"?"Hoy · AMM":"Hoy · "+(data.queried?"Captura guardada":"Pendiente")):data.simulated?"Simulación":"Jornada ingresada";
  byId("planLabel").textContent=live?"Programa vigente":"Programa original";
  byId("devSub").textContent=live?"Real frente al programa vigente":"Real frente al programa original";
  byId("cut").disabled=byId("slider").disabled=live;
  byId("next").hidden=byId("play").hidden=live;
  byId("liveRefresh").hidden=!live;
  byId("liveStatus").hidden=!live;
  byId("cut").innerHTML=Array.from({length:max+1},(_,i)=>'<option value="'+i+'">'+hour(i)+(i===24?" · cierre":"")+'</option>').join("");
  byId("cut").value=cut;
  byId("slider").max=max;
  byId("slider").value=cut;
  byId("time").textContent=hour(cut);
  byId("next").disabled=cut>=max;
  byId("play").disabled=!max;
  byId("actual").innerHTML=fmt(last.actual)+" <em>MW</em>";
  byId("plan").innerHTML=fmt(last.program)+" <em>MW</em>";
  byId("pred").innerHTML=future.length?fmt(future[0])+" <em>MW</em>":"—";
  byId("actualSub").textContent=byId("planSub").textContent="Intervalo de las "+hourRef;
  if(live&&!Number.isFinite(last.actual))byId("actualSub").textContent="DEM SNI pendiente de publicación.";
  byId("alertHeading").textContent=live?"Desvíos frente al programa vigente":"Avisos de desviación";
  byId("predSub").textContent=cut===24?"Jornada cerrada":"Para la hora "+hour(cut);
  byId("dev").textContent=Number.isFinite(last.actual)&&last.program>0?signed(pct(last.actual,last.program)):"—";
  byId("dev").className=Number.isFinite(last.actual)&&last.program>0&&exceeded(last.actual,last.program)?"warn":"";
  byId("weatherSub").textContent="Última hora cerrada · "+hourRef;
  if(data.climate_note) byId("weatherSub").textContent+=". "+data.climate_note;
  byId("weather").innerHTML=[["Temperatura",last.temperature,"°C"],["Nubosidad",last.cloud,"%"],["Radiación",last.radiation,"W/m²"],["Viento",last.wind,"m/s"]].map(([k,v,u])=>'<div><small>'+k+'</small><b>'+fmt(v)+' '+u+'</b></div>').join("");
  const alerts=readings.filter(r=>Number.isFinite(r.actual)&&r.program>0&&exceeded(r.actual,r.program)).reverse();
  byId("alerts").innerHTML=alerts.map(r=>{
    const state=live?"Comparación con programa vigente":data.simulated?"WhatsApp simulado":(data.notices||[]).filter(n=>n.hour===r.hour).map(n=>n.status+" ("+n.total+")").join(", ");
    return '<div class="notice"><b>'+hour(r.hour)+' · '+signed(pct(r.actual,r.program))+'</b>Real '+fmt(r.actual)+' MW · Programa '+fmt(r.program)+' MW · '+state+'</div>';
  }).join("")||(live&&!readings.some(r=>Number.isFinite(r.actual)&&r.program>0)?"<p>Pendiente de cierres publicados.</p>":'<p>Sin desviaciones mayores al 5 % en las horas cerradas de esta jornada.</p>');
  chart(p,readings.map(r=>r.actual),future);
  renderNext();
  byId("exportXlsx").disabled=!future.length;
  byId("exportXlsx").title=future.length?"Descargar la proyección seleccionada":"Jornada cerrada. Selecciona un corte anterior.";
  byId("rows").innerHTML=p.map((v,h)=>{
    const r=readings[h], issued=h<=cut&&h<data.forecasts.length?data.forecasts[h][0]:null;
    const horizonValue=h>=cut?future[h-cut]:null;
    const cells=[intervalStamp(data.date,h),fmt(v),horizonValue!=null?fmt(horizonValue):"—",r?fmt(r.actual):"—",issued!=null?fmt(issued):"—",r&&Number.isFinite(r.actual)&&v>0?signed(pct(r.actual,v)):"—",r && Number.isFinite(r.actual) && issued!=null?fmt(Math.abs(r.actual-issued)):"—"];
    return "<tr>"+cells.map(c=>"<td>"+c+"</td>").join("")+"</tr>";
  }).join("");
}
function stop(){clearInterval(timer);timer=null;byId("play").textContent="▶ Reproducir";}
function selectCut(n){stop();cut=Number(n);render();}
byId("cut").onchange=e=>selectCut(e.target.value);
byId("slider").oninput=e=>selectCut(e.target.value);
byId("next").onclick=()=>selectCut(cut+1);
byId("play").onclick=()=>{
  if(timer){stop();return;}
  if(cut>=data.readings.length){cut=0;render();}
  byId("play").textContent="Ⅱ Pausar";
  timer=setInterval(()=>{cut++;render();if(cut>=data.readings.length)stop();},1100);
};
document.querySelector(".nav").onclick=()=>{byId("registro").open=true;};
async function refresh(source,force=false){
  if(source==="live")return refreshLive(force);
  const epoch=++requestSerial;
  const following=cut===data.readings.length;
  if(source==="demo"){data=window.DEMO;if(force)cut=0;render();return;}
  const res=await fetch("/api/days/"+encodeURIComponent(source),{cache:"no-store"});
  if(!res.ok) throw Error("La jornada no está disponible.");
  const updated=await res.json();
  if(epoch!==requestSerial||activeSource!==source)return;
  data=updated;if(force||following)cut=data.readings.length;render();
  byId("status").textContent="Jornada conectada · Actualización cada 15 segundos.";
}
byId("source").onchange=async e=>{stop();activeSource=e.target.value;byId("status").textContent="";try{await refresh(activeSource,true);}catch{byId("status").textContent="Error de conexión. Se conserva la última lectura disponible.";}};
const apiRoot=location.protocol==="file:"?"http://127.0.0.1:8000":"";
const gtDay=()=>new Intl.DateTimeFormat("sv-SE",{timeZone:"America/Guatemala"}).format(new Date());
let pendingLive=null, lastLive=0;
function localLive(day){
  if(window.LIVE_CAPTURE?.date===day)return {...window.LIVE_CAPTURE};
  const op=window.OP_SNAPSHOTS?.[day], program=op?.plan?.hours.map(r=>r.local)||Array(24).fill(null);
  const sc=op?.scada||[], n=sc.reduce((last,r,h)=>Number.isFinite(r.real)?h+1:last,0);
  return {source:"amm",date:day,readings:sc.slice(0,n).map((r,h)=>({hour:h,actual:r.real??null,program:program[h]})),
    previous:{},program,forecasts:Array.from({length:n+1},()=>[]),next_issues:[],next_plans:[],
    queried:op?.queried,scada_at:op?.scada_at||op?.queried};
}
function showLive(value,message){
  data=value;cut=value.readings.length;render();
  byId("liveStatus").textContent=message+(value.scada_at?" · Medición consultada "+localLabel(value.scada_at)+" GT":"");
}
async function refreshLive(force=false){
  const day=gtDay();
  if(pendingLive?.day===day&&pendingLive.epoch===requestSerial)return;
  const wasSlot=Math.floor((lastLive-5*60000)/3600000);
  const nowSlot=Math.floor((Date.now()-5*60000)/3600000);
  if(!force&&data.date===day&&wasSlot===nowSlot&&Date.now()-lastLive<60000)return;
  const epoch=++requestSerial;
  pendingLive={day,epoch};lastLive=Date.now();
  if(data.source!=="amm"||data.date!==day)showLive(localLive(day),"Consultando la jornada de hoy…");
  try{
    const res=await fetch(apiRoot+"/api/pronostico/"+day,{cache:"no-store",signal:AbortSignal.timeout(90000)});
    if(!res.ok)throw Error();
    const value=await res.json();
    if(value.date!==day||value.source!=="amm")throw Error();
    if(epoch!==requestSerial||activeSource!=="live"||day!==gtDay())return;
    value.connection="connected";
    showLive(value,["Servicio conectado",...(value.warnings||[])].join(" · "));
    document.dispatchEvent(new CustomEvent("pulso-live-connected",{detail:day}));
  }catch{
    if(epoch!==requestSerial||activeSource!=="live"||day!==gtDay())return;
    showLive({...data,connection:"offline"},data.queried?"Sin conexión al servicio. Captura guardada de hoy":"Sin conexión al servicio de Pulso. Esperando datos de hoy");
  }finally{if(pendingLive?.epoch===epoch)pendingLive=null;}
}
async function listDays(){
  if(location.protocol==="file:")return;
  try{
    const res=await fetch("/api/days",{cache:"no-store"});
    if(!res.ok||!res.headers.get("content-type")?.includes("application/json"))return;
    const days=await res.json();
    byId("source").replaceChildren(new Option("Hoy · AMM","live"),new Option("Demostración","demo"),...days.map(d=>new Option(d,d)));
    byId("source").value=activeSource;
    byId("sourceLabel").hidden=false;
  } catch{}
}
byId("exportXlsx").onclick=downloadForecast;
byId("edition").onchange=()=>{previousChoice="";renderNext();};
byId("compareIssue").onchange=e=>{previousChoice=e.target.value;renderNext();};
byId("planForm").onsubmit=submitNext;
byId("liveRefresh").onclick=()=>refreshLive(true);
document.addEventListener("visibilitychange",()=>{if(!document.hidden&&activeSource==="live")refreshLive(true);});
refreshLive(true);listDays();
setInterval(async()=>{if(activeSource==="live"){if(!byId("panel").hidden)await refreshLive();return;}if(activeSource==="demo")return;try{await refresh(activeSource);}catch{byId("status").textContent="Conexión interrumpida. Se muestra la última lectura recibida.";}},15000);

