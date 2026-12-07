"use strict";

// Lecturas de detalle que activa panel.js (F6b). Sin panel.js (copia portátil sin servicio, pruebas con Node) no
// hay banda, el umbral de la vista es el oficial y no hay modelos ocultos: el tablero queda como siempre.
// Banda del 80 % (GET /api/modelos/banda): el real esperado va de pronóstico − p90 a pronóstico − p10 del
// horizonte (lead = horas desde el último cierre de la emisión hasta el final de la hora objetivo).
function bandOf(scope,lead,v) {
  const q=window.PULSO_BANDA?.[scope]?.[lead];
  return q&&Number.isFinite(v)?[v-q.p90,v-q.p10]:null;
}
// Umbral de la vista, en %: solo resalta horas en el tablero. La alerta oficial (exceeded, 5 %) no cambia.
function viewPct() {
  const v=Number(window.PULSO_UMBRAL);
  return v>0?v:5;
}
function over(real,plan,p) {
  return Math.abs(real-plan)*100-plan*p>1e-7;
}
function hiddenModels() {
  return window.PULSO_OCULTOS||(window.PULSO_OCULTOS=new Set());
}
function availableIssues(day,cutoff) {
  return (day.next_issues||[]).filter(event=>event.cut===cutoff);
}
// Proyección pendiente: si el corte aún no tiene emisión se usa la última emisión válida de un corte anterior.
function issueCut(day,cutoff) {
  for(let k=cutoff;k>=0;k--)if(availableIssues(day,k).length)return k;
  return null;
}
function projection(day,cutoff) {
  let k=day.forecasts[cutoff]?.length?cutoff:null;
  if(k==null&&cutoff<24)for(let j=cutoff-1;j>=0;j--)if(day.forecasts[j]?.length>cutoff-j){k=j;break;}
  if(k==null)return {cut:null,values:[],pending:cutoff<24};
  // La curva de hoy es la última emisión de su corte (cierre_horario._emision), no la primera.
  return {cut:k,values:day.forecasts[k].slice(cutoff-k),pending:k!==cutoff,issue:availableIssues(day,k).at(-1)};
}
function activeIssue(day,cutoff) {
  const k=issueCut(day,cutoff), list=k==null?[]:availableIssues(day,k);
  const selected=Number(document.getElementById("edition").value);
  return list[selected]||list.at(-1);
}
function localLabel(stamp) {
  return stamp.slice(0,19).replace("T"," ");
}
function dayOffset(date,offset) {
  const d=new Date(date+"T12:00:00Z");
  d.setUTCDate(d.getUTCDate()+offset);
  return d.toISOString().slice(0,10);
}
function intervalStamp(date,h) {
  return dayOffset(date,Math.floor(h/24))+" "+hour(h%24);
}
// Hora del AMM (1..24, fin del intervalo) y rótulo «Hora N · HH:00–HH:00», el de cierre_horario.etiqueta sin « GT».
// El índice h de Pulso (inicio del intervalo) es la hora h+1 del AMM: la 23 es «Hora 24 · 23:00–24:00».
function ammHour(h) {
  return h%24+1;
}
function hourLabel(h) {
  const k=h%24;
  return "Hora "+(k+1)+" · "+hour(k)+"–"+(k===23?"24:00":hour(k+1));
}
// Solo para tablas a la vista: «AAAA-MM-DD · Hora N · HH:00–HH:00». El Excel y el cotejo leen intervalStamp.
function hourStamp(date,h) {
  return dayOffset(date,Math.floor(h/24))+" · "+hourLabel(h);
}
// Mismo texto que cierre_horario._pct_texto: con alerta (más de 5 % estricto) nunca se lee «±5.00».
function pctText(real,plan) {
  const exact=(real-plan)*100/plan, alert=exceeded(real,plan), sign=exact<0?"-":"+", a=Math.abs(exact);
  for(let n=2;n<=6;n++){
    const f=10**n, m=a*f, low=Math.floor(m), q=(Math.abs(m-low-.5)<1e-9?(low%2?low+1:low):Math.round(m))/f;
    if(!alert||q>5)return sign+q.toFixed(n);
  }
  return sign+(Math.ceil(a*1e6)/1e6).toFixed(6);
}
// Desvío de una lectura: el del reporte si la hora está congelada (program_ref «cierre»); si no, contra su programa.
function deviation(r) {
  if(!r||!Number.isFinite(r.actual)||!(r.program>0))return null;
  return {text:(r.deviation_text??pctText(r.actual,r.program))+" %",alert:r.alert??exceeded(r.actual,r.program),closed:r.program_ref==="cierre"};
}
// Lecturas hasta el corte. En una jornada archivada se agregan las horas congeladas después del último guardado
// (la 23 cierra a las 00:05 del día siguiente): en la pestaña, solo las anteriores al corte (el corte 24:00 las
// incluye todas y el 23:00 no da por medida la Hora 24); en el Excel (whole), todas desde el último guardado.
function knownReadings(day,cut,archived,whole=false) {
  const n=day.readings.length, list=day.readings.slice(0,cut);
  if(archived&&cut>=n)for(let h=n;h<(whole?24:cut);h++){
    const c=day.cierres?.[h];
    if(c)list[h]={hour:h,actual:c.real,program:c.programa?.local,program_ref:"cierre",program_file:c.archivo,deviation_text:c.desvio_texto,alert:c.alerta};
  }
  return Array.from(list);
}
const MESSAGE_STATES={simulado:"WhatsApp simulado",pendiente:"en cola de envío",en_proceso:"enviando",aceptado:"aceptado por el proveedor",entregado:"entregado",leido:"leído",fallido:"fallido",revisar:"por revisar",omitido_tardio:"omitido por cierre tardío"};
function closeState(c) {
  if(!c)return "";
  const parts=[c.reportado?"Reporte "+String(c.reporte_creado||"").slice(11,16)+" GT"+(c.tardio?" (tardío)":""):"Reporte pendiente"];
  const sent=Object.entries(c.mensajes||{}).map(([k,n])=>(MESSAGE_STATES[k]||k)+" ("+n+")");
  if(sent.length)parts.push("Mensajes: "+sent.join(", "));
  if(c.incidencias)parts.push(c.incidencias+(c.incidencias>1?" incidencias":" incidencia"));
  return parts.join(" · ");
}
function nextValues(day,event) {
  const plan=(day.next_plans||[]).find(p=>p.version===event?.version);
  const seasonal=event?.models?.SARIMAX?.slice(24-event.cut);
  const early=seasonal?.map((v,h)=>v??day.preliminary?.[h])||day.preliminary;
  return {plan,pre:day.preliminary,projection:event?.corrected||early};
}
function advanceNotices(pre,adjusted,program) {
  if(!program)return [];
  const items=[];
  for(const [label,curve] of [["Preliminar",pre],["Ridge",adjusted]]){
    if(curve!=null&&exceeded(curve,program))items.push(label+" "+pctText(curve,program)+" %");
  }
  return items;
}
// Las gráficas de mañana y de los modelos siguen la convención de «Demanda de hoy» (app.js) y del AMM: cada valor
// horario se dibuja al final de su hora (la Hora N del AMM en N:00); el eje es la hora de reloj.
function nextChart(series) {
  const known=series.filter(s=>s.values);
  if(!known.length)return "";
  const vals=known.flatMap(s=>[...s.values,...(s.band||[]).flatMap(b=>b||[])]),low=Math.floor(Math.min(...vals)/100)*100;
  const high=Math.max(low+200,Math.ceil(Math.max(...vals)/100)*100);
  const x=t=>64+964*t/24,y=v=>206-168*(v-low)/(high-low);
  let s='<svg viewBox="0 0 1060 244" role="img" aria-label="Pronósticos horarios y programa para mañana; cada valor al final de su hora (la Hora 1 · 00:00–01:00 en 01:00)">';
  for(let v=low;v<=high;v+=100)s+='<path d="M64 '+y(v)+' H1028" stroke="#dce5df"/><text x="54" y="'+(y(v)+4)+'" text-anchor="end" fill="#496763" font-size="12">'+v+'</text>';
  for(const t of [1,3,6,9,12,15,18,21,24])s+='<text class="tick" x="'+x(t)+'" y="232" text-anchor="middle" fill="#496763" font-size="12">'+hour(t)+'</text>';
  for(const c of known){
    const pts=(c.band||[]).map((b,h)=>b&&[x(h+1),y(b[1]),y(b[0])]).filter(Boolean);
    if(pts.length>1)s+='<path class="band" fill="'+c.color+'" fill-opacity=".14" stroke="none" d="M '+pts.map(p=>p[0]+" "+p[1]).join(" L ")+" L "+pts.slice().reverse().map(p=>p[0]+" "+p[2]).join(" L ")+' Z"><title>Banda del 80 %: entre el percentil 10 y el 90 del error histórico de la Ridge para cada horizonte</title></path>';
  }
  for(const c of known)s+='<polyline points="'+c.values.map((v,h)=>x(h+1)+','+y(v)).join(" ")+'" fill="none" stroke="'+c.color+'" stroke-width="3" stroke-dasharray="'+(c.dash||'')+'"/>';
  return s+'</svg>';
}
let lastCutKey="", previousChoice="";
function renderNext() {
  const pane=byId("tomorrow"), k=issueCut(data,cut), list=k==null?[]:availableIssues(data,k);
  pane.hidden=!list.length;
  byId("planForm").hidden=activeSource==="live"||activeSource==="demo"||activeSource.startsWith("archivo:")||cut!==data.readings.length||cut===24;
  if(!list.length)return;
  const key=data.date+"-"+cut+"-"+k+"-"+list.length+"-"+activeSource, edition=byId("edition");
  if(key!==lastCutKey){
    edition.replaceChildren(...list.map((s,i)=>new Option(localLabel(s.issued)+(s.version?" · "+s.version:" · preliminar"),i)));
    edition.value=String(list.length-1);lastCutKey=key;previousChoice="";
  }
  const event=activeIssue(data,cut),{pre,plan,projection}=nextValues(data,event);
  renderModels(event,plan);
  const older=data.next_issues.slice(0,data.next_issues.indexOf(event));
  const cmp=byId("compareIssue");
  cmp.replaceChildren(new Option("Sin comparación",""),...older.map((s,i)=>new Option(localLabel(s.issued)+(s.version?" · "+s.version:" · preliminar"),String(i))));
  cmp.value=previousChoice!==""&&older[Number(previousChoice)]?previousChoice:"";
  const prior=cmp.value===""?null:nextValues(data,older[Number(cmp.value)]).projection;
  byId("horizonCaption").textContent="Emisión "+localLabel(event.issued)+" GT"+(k===cut?"":cut===24?" · Última emisión de la jornada (corte "+hour(k)+")":" · Proyección pendiente en el corte "+hour(cut)+": se muestra la última emisión válida (corte "+hour(k)+")")+" · Objetivos "+data.date+" y "+data.next_date+" · "+(48-event.cut)+" intervalos.";
  byId("nextHeading").textContent="Demanda del "+data.next_date;
  byId("receipt").textContent=plan?"Programa "+plan.version+" · Recibido "+localLabel(plan.received_at)+" GT"+(data.reception_demo?" (hora simulada)":""):"Programa pendiente de recepción";
  byId("medianSource").textContent=pre?"Preliminar: mediana de la demanda real de la misma hora de las cuatro semanas anteriores.":"Falta historia horaria para calcular la mediana de cuatro semanas.";
  byId("nextPlot").innerHTML=nextChart([{values:pre,color:"#087e77"},{values:plan?.program,color:"#657d91",dash:"6 4"},{values:projection?.every(Number.isFinite)?projection:null,color:"#b95a13",band:event.corrected?projection.map((v,h)=>bandOf("manana",24-event.cut+h+1,v)):null},{values:prior?.every(Number.isFinite)?prior:null,color:"#744a9b",dash:"2 5"}]);
  const affected=[];
  byId("nextRows").innerHTML=Array.from({length:24},(_,h)=>{
    const warnings=advanceNotices(pre?.[h],event.corrected?.[h],plan?.program[h]);
    if(warnings.length)affected.push(hourLabel(h));
    const cells=[hourStamp(data.next_date,h),pre?.[h],plan?.program[h],event.corrected?.[h],prior?.[h],warnings.join(" · ")||"—"];
    return "<tr>"+cells.map(c=>"<td>"+(typeof c==="number"?fmt(c):c??"—")+"</td>").join("")+"</tr>";
  }).join("");
  byId("advance").textContent=!plan?"El aviso anticipado se evalúa al recibir el programa.":affected.length?"Aviso anticipado >5 % frente al programa de mañana · "+affected.join(", "):"Sin diferencias previstas mayores del 5 % frente al programa de mañana.";
}

function renderModels(event,plan) {
  const box=byId("modelDetails");
  const names=Object.keys(event.models||{});
  box.hidden=names.length===0;
  if(box.hidden)return;
  const from=event.cut, count=48-from, split=24-from;
  const today=data.forecasts[from]?.length===split?data.forecasts[from]:Array(split).fill(null);
  const ridge=[...today,...(event.corrected||Array(24).fill(null))];
  const curves=[ridge,...names.map(name=>event.models[name])];
  const labels=["Ridge",...names], colors=["#ae521a","#14796d","#6652a2","#1f6fb5","#8a6d1c"];
  // Leyenda con un botón por curva: apagarla la quita de la gráfica (no de la tabla ni del Excel). Los botones se
  // crean una vez por juego de curvas y luego solo cambia su estado: así el foco del teclado no se pierde al pulsar
  // uno ni en cada repintado (reproducción, refresco en vivo o cambio de corte).
  const hidden=hiddenModels(), legend=byId("modelLegend");
  const texts=labels.map((n,i)=>n+" ("+(["naranja","verde","violeta","azul","ocre"][i]||"gris")+")");
  if([...legend.children].map(b=>b.textContent).join("\n")!==texts.join("\n"))legend.replaceChildren(...labels.map((n,i)=>{
    const b=document.createElement("button");
    b.type="button";b.className="modelToggle";b.textContent=texts[i];b.setAttribute("style","--c:"+(colors[i]||"#506773"));
    b.onclick=()=>{hidden.has(n)?hidden.delete(n):hidden.add(n);renderNext();};
    return b;
  }));
  [...legend.children].forEach((b,i)=>{b.setAttribute("aria-pressed",String(!hidden.has(labels[i])));b.title=(hidden.has(labels[i])?"Mostrar ":"Ocultar ")+labels[i]+" en la gráfica";});
  byId("modelNote").textContent=plan?"Programa disponible para las dos jornadas. Ridge es la proyección vigente; los demás modelos se muestran para comparar y no generan avisos.":"Ridge usa el programa de hoy. Para mañana se utiliza SARIMAX cuando hay historia suficiente y la mediana semanal como respaldo.";
  const table=byId("modelRows");
  byId("modelHeader").replaceChildren(...["Hora objetivo (GT)","Programa",...labels].map(v=>{const th=document.createElement("th");th.textContent=v;return th;}));
  table.innerHTML=Array.from({length:count},(_,i)=>{
    const cells=[hourStamp(data.date,from+i),i<split?data.program[from+i]:plan?.program[i-split],...curves.map(c=>c[i])];
    return "<tr>"+cells.map(v=>"<td>"+(typeof v==="number"?fmt(v):v??"—")+"</td>").join("")+"</tr>";
  }).join("");
  const values=curves.filter((_,k)=>!hidden.has(labels[k])).flat().filter(Number.isFinite);
  if(!values.length){byId("modelPlot").innerHTML="";return;}
  const low=Math.floor(Math.min(...values)/100)*100, high=Math.max(low+100,Math.ceil(Math.max(...values)/100)*100);
  // Eje en horas de reloj desde el corte (t = 0) hasta las 24:00 de mañana (t = count); el valor i (hora from+i) va en x(i+1).
  const x=t=>62+960*t/count,y=v=>196-156*(v-low)/(high-low);
  const axis=t=>'<text x="'+x(t)+'" y="224" text-anchor="middle">'+(t===count?"24:00":hour((from+t)%24))+'</text>';
  let svg='<svg viewBox="0 0 1060 242" role="img" aria-label="Pronósticos por modelo, en MW; cada valor al final de su hora">';
  for(let v=low;v<=high;v+=100)svg+='<path d="M62 '+y(v)+' H1022" stroke="#dce5df"/><text x="52" y="'+(y(v)+4)+'" text-anchor="end">'+v+'</text>';
  svg+='<path d="M'+x(split)+' 26 V200" stroke="#506773" stroke-dasharray="3 3"/><text x="'+(x(split)+4)+'" y="22">Mañana</text>';
  for(let t=0;t<=count;t++)if((from+t)%6===0||t===count)svg+=axis(t);
  curves.forEach((c,k)=>{
    if(hidden.has(labels[k]))return;
    let path="",connected=false;
    c.forEach((v,i)=>{if(Number.isFinite(v)){path+=(connected?" L":" M")+x(i+1)+" "+y(v);connected=true;}else connected=false;});
    svg+='<path d="'+path+'" fill="none" stroke="'+(colors[k]||"#506773")+'" stroke-width="3"/>';
  });
  byId("modelPlot").innerHTML=svg+"</svg>";
}
// Token opcional de operador (PULSO_OPERADOR_TOKEN → X-Pulso-Token): solo en sessionStorage, nunca en la URL.
const OPERATOR_TOKEN="pulso.operador.token";
function operatorToken() {
  try{return sessionStorage.getItem(OPERATOR_TOKEN)||"";}catch{return byId("planToken")?.value.trim()||"";}
}
function askOperatorToken() {
  if(byId("planToken"))return byId("planToken").focus();
  const label=document.createElement("label"), input=document.createElement("input");
  label.textContent="Token de operador ";input.id="planToken";input.type="password";input.autocomplete="off";
  input.oninput=()=>{try{input.value.trim()?sessionStorage.setItem(OPERATOR_TOKEN,input.value.trim()):sessionStorage.removeItem(OPERATOR_TOKEN);}catch{}};
  label.append(input);byId("planForm").querySelector(".controls").prepend(label);input.focus();
}
async function submitNext(e) {
  e.preventDefault();
  try{
    const program=byId("planValues").value.trim().split(/[\s,;]+/).map(Number);
    if(program.length!==24||program.some(v=>!Number.isFinite(v)||v<=0))throw Error("Ingresa 24 valores positivos en MW. Usa punto decimal.");
    const headers={"Content-Type":"application/json"}, token=operatorToken();
    if(token)headers["X-Pulso-Token"]=token;
    let res;
    try{res=await fetch("/api/days/"+encodeURIComponent(data.date)+"/next-program",{method:"PUT",headers,body:JSON.stringify({version:byId("planVersion").value.trim(),program})});}
    catch{throw Error("Sin conexión al servicio de Pulso. La versión no se registró.");}
    if(!res.ok){
      const body=await res.json().catch(()=>null);
      if(res.status===401){askOperatorToken();throw Error("El servicio exige el token de operador. Escríbelo y vuelve a registrar.");}
      if(res.status===403)throw Error("El servicio rechazó la solicitud: abre el tablero desde la dirección del servicio de Pulso.");
      throw Error(typeof body?.detail==="string"?body.detail:"Revisa la versión y los 24 valores.");
    }
    await refresh(activeSource); byId("planForm").reset();byId("planFeedback").textContent="Versión registrada.";
  }catch(err){byId("planFeedback").textContent=err.message;}
}
