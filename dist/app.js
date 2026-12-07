"use strict";
const byId = id => document.getElementById(id);
const hour = h => String(h).padStart(2, "0") + ":00";
const fmt = n => Number.isFinite(n)?n.toLocaleString("es-GT", {maximumFractionDigits:1}):"—";
const signed = n => (n > 0 ? "+" : "") + n.toFixed(2) + " %";
const pct = (real, plan) => (real-plan)/plan*100;
const exceeded = (real, plan) => Math.abs(real-plan)*100-plan*5 > 1e-7;
let data = window.DEMO, cut = 0, timer = null, activeSource = "live", requestSerial = 0;
const archiveDay = () => activeSource.startsWith("archivo:") ? activeSource.slice(8) : null;
const elem = (tag, cls, text) => {const e=document.createElement(tag);if(cls)e.className=cls;if(text!=null)e.textContent=text;return e;};
const fail = message => Object.assign(Error(message), {pulso:true});
const hhmm = stamp => String(stamp||"").slice(11,16);
// Cierre horario de una lectura de hoy (el de 23:00 del día anterior no está en data.cierres).
const closeOf = r => r&&r!==data.previous&&r.program_ref==="cierre"?data.cierres?.[r.hour]:null;
const programName = h => data.source!=="amm"?"Programa original":data.cierres?.[h]?"Programa al cierre":"Programa vigente";

// «Demanda de hoy» con la convención del AMM (como el cubrimiento de Operación): cada valor horario se dibuja al
// FINAL de su hora. El índice h (h:00–(h+1):00 GT, Hora h+1 del AMM) va en x(h+1); el eje es la hora de reloj 0..24.
// El corte es hora de reloj: la línea va en x(cut), donde cae la hora que termina en el corte en cuanto se publica su
// medición; el primer objetivo, en x(cut+1). La Hora 24 del día anterior termina a las 00:00 de hoy: va en x(0).
const PLOT_TICKS=[1,3,6,9,12,15,18,21,24];
// Texto del corte para el deslizador: hora de reloj y la hora que termina en el corte con su rótulo del AMM. Entre
// HH:00 y la publicación del DEM SNI (unos minutos) esa hora aún no tiene real: lo dice en vez de darla por cerrada.
const cutText = (c, readings, amm) => c<=0?"00:00 · sin horas cerradas":hour(c)+" · "+(Number.isFinite(readings[c-1]?.actual)?"hasta la "+hourLabel(c-1):hourLabel(c-1)+" pendiente de "+(amm?"DEM SNI":"medición"));
// Última hora de la jornada a la vista: en una archivada, también las congeladas tras el último guardado (la Hora 24
// cierra a las 00:05 del día siguiente); así abre en «24:00 · cierre» y no da por siguiente una hora ya cerrada.
const dayEnd = () => archiveDay()?knownReadings(data,24,true).length:data.readings.length;
// Emisión que dibuja la curva naranja cuando la del corte está pendiente: la última válida, con su hora y su corte.
const shownIssue = proj => proj.cut==null?"":proj.issue?"la emisión de las "+hhmm(proj.issue.issued)+" (corte "+hour(proj.cut)+")":"la emisión del corte "+hour(proj.cut);
function chart(program, observed, proj, prev) {
  const left=64, right=1028, top=34, bottom=241, issued=proj.values, pending=proj.pending, shown=shownIssue(proj);
  // Banda del 80 % de la proyección (la activa panel.js; sin ella la gráfica queda igual).
  const bands=issued.map((v,i)=>bandOf("hoy",cut-proj.cut+i+1,v)), bandText=i=>bands[i]?' · banda 80 %: '+fmt(bands[i][0])+'–'+fmt(bands[i][1])+' MW':'';
  const all=[...program,...observed,...issued,...bands.flatMap(b=>b||[]),prev?.actual,prev?.program].filter(Number.isFinite);
  if(!all.length){byId("plot").textContent="Pendiente de datos para esta jornada.";return;}
  const step=Math.max(1,Math.ceil((Math.max(...all)-Math.min(...all))/5/50)*50);
  const low=Math.max(0,Math.floor(Math.min(...all)/step)*step);
  const high=Math.max(low+step,Math.ceil(Math.max(...all)/step)*step);
  const x=t=>left+(right-left)*t/24, at=h=>x(h+1), y=v=>bottom-(bottom-top)*(v-low)/(high-low);
  const boundary=x(cut);
  let svg='<svg viewBox="0 0 1060 280" role="img" aria-labelledby="ct"><title id="ct">Demanda por hora en MW. Corte '+hour(cut)+(pending?(shown?': proyección pendiente; se muestra '+shown:': proyección pendiente')+'.':'.')+' Cada valor se dibuja al final de su hora, como la gráfica del AMM: la Hora 1 · 00:00–01:00 en 01:00 y la Hora 24 · 23:00–24:00 en 24:00; en 00:00, la Hora 24 del día anterior. Los valores están en el registro horario.</title>';
  svg+='<rect x="'+boundary+'" y="'+top+'" width="'+(right-boundary)+'" height="'+(bottom-top)+'" fill="#fbf6eb"/>';
  for(let n=low;n<=high;n+=step){
    svg+='<path d="M '+left+' '+y(n)+' H '+right+'" stroke="#dce5df" stroke-dasharray="3 4"/><text x="'+(left-9)+'" y="'+(y(n)+4)+'" text-anchor="end" fill="#55716e" font-size="12">'+fmt(n)+'</text>';
  }
  svg+='<text x="13" y="21" fill="#45605f" font-size="11">MW</text>';
  PLOT_TICKS.forEach(t=>{svg+='<text class="tick" x="'+x(t)+'" y="265" fill="#55716e" font-size="12" text-anchor="middle">'+hour(t)+'</text>';});
  if(cut<24) {
    // Con la proyección pendiente, el rótulo dice qué emisión se dibuja (hora y corte), no solo que falta la del corte.
    const text=!pending?'Emisión '+hour(cut):shown?'Corte '+hour(cut)+' pendiente · se muestra '+shown:'Corte '+hour(cut)+' · proyección pendiente';
    const end=boundary+4+text.length*6.4>1056;
    svg+='<path class="cutLine" d="M '+boundary+' '+top+' V '+bottom+'" stroke="#b79869" stroke-dasharray="4 4"/><text class="cutLabel" x="'+(boundary+(end?-4:4))+'" y="23" text-anchor="'+(end?"end":"start")+'" fill="#835319" font-size="12">'+text+'</text>';
  }
  // Rótulo de cada punto: la hora del AMM y su intervalo; el índice −1 es la Hora 24 del día anterior.
  const when=h=>h<0?hourLabel(23)+" GT del día anterior":hourLabel(h)+" GT";
  const planName=h=>h>=0?programName(h):data.source!=="amm"?"Programa original":prev?.program_ref==="cierre"?"Programa al cierre":"Programa vigente";
  function line(values,start,color,dash,label,extra){
    if(!values.length)return "";
    let path="",previous=false,dots="";
    values.forEach((v,i)=>{
      if(!Number.isFinite(v)){previous=false;return;}
      path+=(previous?" L":" M")+at(i+start)+" "+y(v);
      previous=true;
      dots+='<circle cx="'+at(i+start)+'" cy="'+y(v)+'" r="3" fill="'+color+'"><title>'+(typeof label==="function"?label(start+i):label)+' · '+when(start+i)+' · '+fmt(v)+' MW'+(extra?extra(i):'')+'</title></circle>';
    });
    const seg='<path fill="none" stroke="'+color+'" stroke-width="3" stroke-linejoin="round" stroke-dasharray="'+dash+'" d="'+path+'"/>'+dots;
    return seg;
  }
  const bandPts=bands.map((b,i)=>b&&[at(cut+i),y(b[1]),y(b[0])]).filter(Boolean);
  if(bandPts.length>1)svg+='<path class="band" fill="#b95a13" fill-opacity=".14" stroke="none" d="M '+bandPts.map(p=>p[0]+" "+p[1]).join(" L ")+" L "+bandPts.slice().reverse().map(p=>p[0]+" "+p[2]).join(" L ")+' Z"><title>Banda del 80 %: entre el percentil 10 y el 90 del error histórico de la Ridge para cada horizonte</title></path>';
  // Real y programa empiezan en 00:00 con la Hora 24 del día anterior (la que nombran las tarjetas en el corte 00:00).
  svg+=line([prev?.program,...program],-1,"#687d90","6 5",planName)+line([prev?.actual,...observed],-1,"#007e69","","Real")+line(issued,cut,"#b95a13",pending?"2 4":"",pending?"Última emisión válida"+(proj.cut==null?"":" ("+(proj.issue?hhmm(proj.issue.issued)+", ":"")+"corte "+hour(proj.cut)+")"):"Pronóstico",bandText);
  byId("plot").innerHTML=svg+"</svg>";
  // Leyenda: con la proyección pendiente, la curva naranja es la última emisión válida (su corte), no la del corte.
  byId("forecastKey").replaceChildren(elem("i","line forecast"),pending&&shown?"Última emisión válida (corte "+hour(proj.cut)+")":"Proyección del corte");
}

// Lecturas hasta el corte (next.js knownReadings): en una jornada archivada, también las horas congeladas después del último guardado.
function known(){
  return knownReadings(data,cut,!!archiveDay());
}
function issueStamp(proj){return proj.issue?localLabel(proj.issue.issued)+" GT":intervalStamp(data.date,proj.cut);}
function renderAlerts(readings,proj,amm){
  const hasClose=data.cierres!=null, observed=[], open=[], ahead=[];
  readings.forEach(r=>{
    const d=deviation(r);
    if(!d?.alert)return;
    if(!amm){
      const state=data.simulated?"WhatsApp simulado":(data.notices||[]).filter(n=>n.hour===r.hour).map(n=>n.status+" ("+n.total+")").join(", ");
      observed.push([hourLabel(r.hour)+" · "+d.text,"Real "+fmt(r.actual)+" MW · Programa "+fmt(r.program)+" MW"+(state?" · "+state:"")]);
    }else if(d.closed){
      const c=closeOf(r);
      observed.push([hourLabel(r.hour)+" · "+d.text+" · alerta observada","Real "+fmt(r.actual)+" MW · Programa al cierre "+fmt(r.program)+" MW"+(r.program_file?" ("+r.program_file+")":"")+(c?" · "+closeState(c):"")]);
    }else open.push([hourLabel(r.hour)+" · "+d.text+" · sin cierre","Real "+fmt(r.actual)+" MW · Programa vigente "+fmt(r.program)+" MW · "+(hasClose?"Aún no hay reporte ni WhatsApp de esta hora.":"Esta respuesta no trae el estado del cierre horario.")]);
  });
  proj.values.forEach((v,i)=>{
    const h=cut+i, plan=data.program[h];
    if(Number.isFinite(v)&&plan>0&&exceeded(v,plan))ahead.push([hourLabel(h)+" · Ridge "+pctText(v,plan)+" %","Pronóstico "+fmt(v)+" MW · "+programName(h)+" "+fmt(plan)+" MW"]);
  });
  const out=[];
  const group=(title,items,cls)=>{
    if(!items.length)return;
    out.push(elem("p","alertGroup",title));
    for(const [head,text] of items){const n=elem("div","notice"+(cls?" "+cls:""));n.append(elem("b",null,head),text);out.push(n);}
  };
  group(amm?"Alertas observadas · reporte del cierre":"Avisos observados",observed.reverse());
  group(hasClose?"Horas sin cierre · frente al programa vigente":"Desvíos sin estado de cierre",open.reverse(),"open");
  group("Aviso anticipado · emisión "+(proj.cut==null?"":issueStamp(proj))+(proj.pending?" (última válida)":""),ahead,"ahead");
  if(!out.length)out.push(elem("p",null,amm&&!readings.some(r=>Number.isFinite(r?.actual)&&r.program>0)&&!proj.values.length?"Pendiente de cierres publicados.":"Sin desviaciones mayores al 5 % en las horas cerradas ni avisos anticipados para las horas siguientes."));
  // Umbral de la vista (panel.js): qué horas se marcarían con otro porcentaje. No envía ni cambia ninguna alerta.
  const p=viewPct();
  if(p!==5){
    const view=[];
    readings.forEach(r=>{if(r&&Number.isFinite(r.actual)&&r.program>0&&over(r.actual,r.program,p))view.push([hourLabel(r.hour)+" · real "+deviation(r).text,"Real "+fmt(r.actual)+" MW · Programa "+fmt(r.program)+" MW"]);});
    view.reverse();
    proj.values.forEach((v,i)=>{const h=cut+i, plan=data.program[h];if(Number.isFinite(v)&&plan>0&&over(v,plan,p))view.push([hourLabel(h)+" · pronóstico "+pctText(v,plan)+" %","Pronóstico "+fmt(v)+" MW · "+programName(h)+" "+fmt(plan)+" MW"]);});
    group("Vista con umbral de ±"+p+" % · la alerta oficial sigue en 5 %",view,"view");
    if(!view.length)out.push(elem("p","alertGroup","Vista con umbral de ±"+p+" %: ninguna hora lo supera"));
  }
  byId("alerts").replaceChildren(...out);
}
function render(){
  const live=activeSource==="live", archived=!!archiveDay(), amm=data.source==="amm";
  const max=dayEnd();
  cut=Math.max(0,Math.min(cut,max));
  const readings=known();
  const last=readings.findLast(r=>Number.isFinite(r?.actual))||data.previous||{};
  const proj=projection(data,cut), future=proj.values, p=data.program, c=closeOf(last), dev=deviation(last);
  // Rótulo de la hora: número del AMM e intervalo (cierre_horario.etiqueta); la del día anterior es su hora 24.
  const hourRef=last===data.previous||!Number.isInteger(last.hour)?hourLabel(23)+" GT del día anterior":hourLabel(last.hour)+" GT";
  byId("day").textContent=new Intl.DateTimeFormat("es-GT",{weekday:"long",day:"numeric",month:"long",year:"numeric",timeZone:"UTC"}).format(new Date(data.date+"T12:00:00Z"))+" · "+(amm?"DEM SNI · AMM"+(archived?" · Jornada archivada (solo lectura)":""):data.source==="historical"?"Reproducción de datos históricos":data.source==="synthetic"?"Datos sintéticos de demostración":data.simulated?"Reproducción por API":"Mediciones ingresadas por API");
  byId("mode").textContent=archived?"Jornada archivada":live?(data.connection==="connected"?"Hoy · AMM":"Hoy · "+(data.queried?"Captura guardada":"Pendiente")):data.simulated?"Simulación":"Jornada ingresada";
  byId("planLabel").textContent=amm?(last.program_ref==="cierre"?"Programa al cierre":"Programa vigente"):"Programa original";
  const file=amm?(c?[c.archivo,c.version!=null?"v"+c.version:""].filter(Boolean).join(" · "):last.program_file):"";
  // Como las demás tarjetas, nombra la hora medida («Hora N · HH:00–HH:00 GT»).
  byId("devSub").textContent=(Number.isFinite(last.actual)?hourRef+" · real":"Real")+(!amm?" frente al programa original":last.program_ref==="cierre"?" frente al programa al cierre"+(c?(c.reportado?" · reporte "+hhmm(c.reporte_creado)+" GT":" · reporte pendiente"):""):" frente al programa vigente"+(Number.isFinite(last.actual)&&data.cierres!=null&&last!==data.previous?" · hora sin cierre":""));
  byId("cut").disabled=byId("slider").disabled=false;
  byId("next").hidden=byId("play").hidden=live||archived;
  byId("liveRefresh").hidden=!live;
  byId("liveStatus").hidden=!(live||archived);
  byId("cut").innerHTML=Array.from({length:max+1},(_,i)=>'<option value="'+i+'">'+hour(i)+(i===24?" · cierre":amm?(live&&i===max?" · actual":"")+(data.forecasts[i]?.length?"":" · sin emisión"):"")+'</option>').join("");
  byId("cut").value=cut;
  byId("slider").max=max;
  byId("slider").value=cut;
  byId("time").textContent=cutText(cut,readings,amm);
  byId("slider").setAttribute("aria-valuetext","Corte "+cutText(cut,readings,amm)+(cut>0&&!Number.isFinite(readings[cut-1]?.actual)&&Number.isFinite(last.actual)?"; última medida: "+hourRef:"")+(cut<24?"; siguiente: "+hourLabel(cut):""));
  byId("next").disabled=cut>=max;
  byId("play").disabled=!max;
  byId("actual").innerHTML=fmt(last.actual)+" <em>MW</em>";
  byId("plan").innerHTML=fmt(last.program)+" <em>MW</em>";
  byId("pred").innerHTML=future.length?fmt(future[0])+" <em>MW</em>":"—";
  byId("pred").className=proj.pending&&future.length?"stale":"";
  byId("actualSub").textContent=hourRef+(c?" · DEM SNI congelado "+hhmm(c.congelado)+" GT":"");
  byId("planSub").textContent=hourRef+(file?" · "+file:"")+(c?.revisado&&c.vigente?" · vigente ahora "+fmt(c.vigente.local)+" MW"+(c.vigente.archivo&&c.vigente.archivo!==c.archivo?" ("+c.vigente.archivo+")":""):"");
  if(amm&&!Number.isFinite(last.actual))byId("actualSub").textContent="DEM SNI pendiente de publicación.";
  byId("alertHeading").textContent=amm?"Alertas y avisos frente al programa":"Avisos de desviación";
  const nextBand=future.length?bandOf("hoy",cut-proj.cut+1,future[0]):null;
  byId("predSub").textContent=cut===24?"Jornada cerrada":"Para la "+hourLabel(cut)+" GT"+(proj.cut==null?" · proyección pendiente; sin emisión válida anterior en esta jornada":proj.pending?" · proyección pendiente; última emisión válida "+issueStamp(proj)+" (corte "+hour(proj.cut)+")":amm&&proj.issue?" · emisión "+localLabel(proj.issue.issued).slice(11)+" GT":"")+(cut<24&&nextBand?" · banda 80 %: "+fmt(nextBand[0])+"–"+fmt(nextBand[1])+" MW":"");
  byId("dev").textContent=dev?dev.text:"—";
  byId("dev").className=dev?.alert?(dev.closed||!amm?"warn":"warnOpen"):"";
  if(dev?.alert&&amm&&!dev.closed)byId("devSub").textContent+=" · supera 5 %, sin alerta enviada";
  byId("weatherSub").textContent="Última hora cerrada · "+hourRef;
  if(data.climate_note) byId("weatherSub").textContent+=". "+data.climate_note;
  byId("weather").innerHTML=[["Temperatura",last.temperature,"°C"],["Nubosidad",last.cloud,"%"],["Radiación",last.radiation,"W/m²"],["Viento",last.wind,"m/s"]].map(([k,v,u])=>'<div><small>'+k+'</small><b>'+fmt(v)+' '+u+'</b></div>').join("");
  renderAlerts(readings,proj,amm);
  chart(p,readings.map(r=>r?.actual),proj,data.previous);
  renderNext();
  byId("exportXlsx").disabled=!future.length;
  byId("exportXlsx").title=!future.length?(cut===24?"Jornada cerrada. Selecciona un corte anterior.":"Proyección pendiente: no hay una emisión válida hasta este corte."):proj.pending?"Descargar la última emisión válida (corte "+hour(proj.cut)+"); la del corte "+hour(cut)+" está pendiente.":"Descargar la proyección del corte "+hour(cut)+(proj.issue?" · emisión "+localLabel(proj.issue.issued)+" GT":"");
  byId("refNote").textContent=amm?"Las horas cerradas usan el programa congelado en su cierre (el mismo del reporte y del WhatsApp) y su desvío es el del reporte; las horas sin cierre usan el programa vigente.":"Los desvíos se miden contra el programa original de la jornada.";
  byId("rows").replaceChildren(...p.map((v,h)=>{
    const r=readings[h], issued=h<=cut&&h<data.forecasts.length?data.forecasts[h][0]:null, d=deviation(r), ch=data.cierres?.[h];
    const horizonValue=h>=cut?future[h-cut]:null;
    const ref=!amm?"Original":ch?["Al cierre",ch.archivo,ch.version!=null?"v"+ch.version:"",d?(d.alert?"alerta observada":"sin alerta"):""].filter(Boolean).join(" · "):d&&data.cierres!=null?"Vigente · sin cierre":"Vigente";
    const cells=[hourStamp(data.date,h),fmt(v),ref,horizonValue!=null?fmt(horizonValue):"—",r?fmt(r.actual):"—",issued!=null?fmt(issued):"—",d?d.text:"—",r && Number.isFinite(r.actual) && issued!=null?fmt(Math.abs(r.actual-issued)):"—"];
    const tr=elem("tr");
    const marked=viewPct()!==5&&r&&Number.isFinite(r.actual)&&r.program>0&&over(r.actual,r.program,viewPct());
    tr.append(...cells.map((t,i)=>elem("td",i===6&&d?.alert?(d.closed||!amm?"warn":"warnOpen"):i===6&&marked?"viewMark":null,t)));
    return tr;
  }));
  document.dispatchEvent(new CustomEvent("pulso-render"));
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
byId("rows").closest("table").tHead.rows[0].replaceChildren(...["Hora objetivo (GT)","Programa (MW)","Referencia del programa","Proyección del corte (MW)","Real (MW)","Pronóstico a 1 h (MW)","Desvío real","Error absoluto (MW)"].map(t=>elem("th",null,t)));
byId("registro").querySelector("p").after(Object.assign(elem("p"),{id:"refNote"}));
async function refresh(source,force=false){
  if(source==="live")return refreshLive(force);
  if(source.startsWith("archivo:"))return force?refreshArchive(source.slice(8)):undefined;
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
byId("source").onchange=async e=>{
  stop();const before=activeSource;activeSource=e.target.value;byId("status").textContent="";
  try{await refresh(activeSource,true);}
  catch(err){
    if(archiveDay()&&activeSource===e.target.value){activeSource=before;e.target.value=before;}
    byId("status").textContent=err?.pulso?err.message:"Error de conexión. Se conserva la última lectura disponible.";
  }
};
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
  // Sigue el corte actual salvo que el usuario haya elegido un corte anterior de la misma jornada.
  const follow=data.source!==value.source||data.date!==value.date||cut>=data.readings.length;
  data=value;cut=follow?value.readings.length:Math.min(cut,value.readings.length);render();
  const measured=value.readings.some(r=>Number.isFinite(r.actual));
  byId("liveStatus").textContent=message+(measured&&value.scada_at?" · Medición consultada "+localLabel(value.scada_at)+" GT":"")+(value.connection!=="connected"&&value.queried?" · Consulta guardada "+localLabel(value.queried)+" GT":"");
}
async function refreshLive(force=false){
  const day=gtDay();
  if(pendingLive?.day===day&&pendingLive.epoch===requestSerial)return;
  const wasSlot=Math.floor((lastLive-5*60000)/3600000);
  const nowSlot=Math.floor((Date.now()-5*60000)/3600000);
  if(!force&&data.date===day&&wasSlot===nowSlot&&Date.now()-lastLive<60000)return;
  const epoch=++requestSerial;
  pendingLive={day,epoch};lastLive=Date.now();
  if(data.source!=="amm"||data.date!==day||data.connection==="archived")showLive(localLive(day),"Consultando la jornada de hoy…");
  try{
    const res=await fetch(apiRoot+"/api/pronostico/"+day,{cache:"no-store",signal:AbortSignal.timeout(90000)});
    if(!res.ok)throw fail("El servicio respondió HTTP "+res.status);
    const value=await res.json().catch(()=>{throw fail("Respuesta no válida del servicio");});
    if(value.date!==day||value.source!=="amm")throw fail("La respuesta del servicio no corresponde a la jornada de hoy");
    if(epoch!==requestSerial||activeSource!=="live"||day!==gtDay())return;
    value.connection="connected";
    showLive(value,["Servicio conectado",...(value.warnings||[])].join(" · "));
    document.dispatchEvent(new CustomEvent("pulso-live-connected",{detail:day}));
  }catch(err){
    if(epoch!==requestSerial||activeSource!=="live"||day!==gtDay())return;
    const why=err?.name==="TimeoutError"?"El servicio no respondió en 90 s":err?.pulso?err.message:"Sin conexión al servicio de Pulso";
    showLive({...data,connection:"offline"},why+(data.queried?". Se muestra la captura guardada de hoy":". Esperando datos de hoy"));
  }finally{if(pendingLive?.epoch===epoch)pendingLive=null;}
}
async function refreshArchive(day){
  const epoch=++requestSerial;
  byId("status").textContent="Consultando la jornada archivada del "+day+"…";
  let res;
  try{res=await fetch(apiRoot+"/api/pronostico/"+day,{cache:"no-store",signal:AbortSignal.timeout(30000)});}
  catch(err){throw fail(err?.name==="TimeoutError"?"La jornada archivada no respondió en 30 s.":"Sin conexión al servicio de Pulso.");}
  if(!res.ok)throw fail(res.status===404?"No hay pronóstico guardado para el "+day+".":"El servicio respondió HTTP "+res.status+" para la jornada archivada.");
  const value=await res.json().catch(()=>null);
  if(!value||value.date!==day||value.source!=="amm")throw fail("La respuesta del servicio no corresponde a la jornada "+day+".");
  if(epoch!==requestSerial||archiveDay()!==day)return;
  data={...value,connection:"archived"};cut=dayEnd();render();
  byId("status").textContent="";
  byId("liveStatus").textContent="Jornada archivada · solo lectura · guardada "+(value.queried?localLabel(value.queried)+" GT":"sin hora")+(value.frozen_hours?.length?" · "+value.frozen_hours.length+" horas con cierre":"");
}
async function getJson(url){
  try{const res=await fetch(url,{cache:"no-store"});return res.ok&&res.headers.get("content-type")?.includes("application/json")?await res.json():null;}catch{return null;}
}
async function listDays(){
  if(location.protocol==="file:")return;
  const [days,live]=await Promise.all([getJson("/api/days"),getJson("/api/pronostico/dias")]);
  if(!Array.isArray(days)&&!Array.isArray(live))return;
  const options=[new Option("Hoy · AMM","live"),new Option("Demostración","demo")];
  const past=(Array.isArray(live)?live:[]).filter(d=>d.archived);
  if(past.length){const g=document.createElement("optgroup");g.label="Jornadas archivadas · AMM";g.append(...past.map(d=>new Option(d.date+" · archivada","archivo:"+d.date)));options.push(g);}
  if(Array.isArray(days)&&days.length){const g=document.createElement("optgroup");g.label="Jornadas ingresadas por API";g.append(...days.map(d=>new Option(d,d)));options.push(g);}
  byId("source").replaceChildren(...options);
  byId("source").value=activeSource;
  byId("sourceLabel").hidden=false;
}
// Modelos en uso (GET /api/modelos): el oficial, los comparadores a la vista y los retadores en sombra.
async function showModels(){
  if(location.protocol==="file:")return;
  const m=await getJson("/api/modelos");
  if(!m?.oficial)return;
  const named=n=>m.seleccion?.versions?.[n]?n+" v"+m.seleccion.versions[n]:n;
  const list=a=>a.length>1?a.slice(0,-1).join(", ")+" y "+a.at(-1):a.join("");
  byId("modelStatus").textContent="Modelo en uso: "+named(m.oficial)+" · "+(m.origen==="MLflow"?"registro MLflow, alias operativo":m.origen)
    +(m.comparadores?.length?" · Comparadores: "+list(m.comparadores.map(named)):"")
    +(m.retadores?.length?" · En sombra, sin mostrarse: "+list(m.retadores):"");
}
byId("exportXlsx").onclick=downloadForecast;
byId("edition").onchange=()=>{previousChoice="";renderNext();};
byId("compareIssue").onchange=e=>{previousChoice=e.target.value;renderNext();};
byId("planForm").onsubmit=submitNext;
byId("liveRefresh").onclick=()=>refreshLive(true);
document.addEventListener("visibilitychange",()=>{if(!document.hidden&&activeSource==="live"&&!byId("panel").hidden)refreshLive(true);});
refreshLive(true);listDays();showModels();
setInterval(async()=>{if(activeSource==="live"){if(!byId("panel").hidden)await refreshLive();return;}if(activeSource==="demo"||archiveDay())return;try{await refresh(activeSource);}catch{byId("status").textContent="Conexión interrumpida. Se muestra la última lectura recibida.";}},15000);
