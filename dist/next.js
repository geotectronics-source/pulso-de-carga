"use strict";

function availableIssues(day,cutoff) {
  return (day.next_issues||[]).filter(event=>event.cut===cutoff);
}
function activeIssue(day,cutoff) {
  const list=availableIssues(day,cutoff);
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
    if(curve!=null&&exceeded(curve,program))items.push(label+" "+signed(pct(curve,program)));
  }
  return items;
}
function nextChart(series) {
  const known=series.filter(s=>s.values);
  if(!known.length)return "";
  const vals=known.flatMap(s=>s.values),low=Math.floor(Math.min(...vals)/100)*100;
  const high=Math.max(low+200,Math.ceil(Math.max(...vals)/100)*100);
  const x=h=>64+964*h/23,y=v=>206-168*(v-low)/(high-low);
  let s='<svg viewBox="0 0 1060 244" role="img" aria-label="Pronósticos horarios y programa para mañana">';
  for(let v=low;v<=high;v+=100)s+='<path d="M64 '+y(v)+' H1028" stroke="#dce5df"/><text x="54" y="'+(y(v)+4)+'" text-anchor="end" fill="#496763" font-size="12">'+v+'</text>';
  for(const h of [0,3,6,9,12,15,18,21,23])s+='<text x="'+x(h)+'" y="232" text-anchor="middle" fill="#496763" font-size="12">'+hour(h)+'</text>';
  for(const c of known)s+='<polyline points="'+c.values.map((v,h)=>x(h)+','+y(v)).join(" ")+'" fill="none" stroke="'+c.color+'" stroke-width="3" stroke-dasharray="'+(c.dash||'')+'"/>';
  return s+'</svg>';
}
let lastCutKey="", previousChoice="";
function renderNext() {
  const pane=byId("tomorrow"), list=availableIssues(data,cut);
  pane.hidden=!list.length;
  byId("planForm").hidden=activeSource==="live"||activeSource==="demo"||cut!==data.readings.length||cut===24;
  if(!list.length)return;
  const key=data.date+"-"+cut+"-"+list.length+"-"+activeSource, edition=byId("edition");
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
  byId("horizonCaption").textContent="Emisión "+localLabel(event.issued)+" GT · Objetivos "+data.date+" y "+data.next_date+" · "+(48-cut)+" intervalos.";
  byId("nextHeading").textContent="Demanda del "+data.next_date;
  byId("receipt").textContent=plan?"Programa "+plan.version+" · Recibido "+localLabel(plan.received_at)+" GT"+(data.reception_demo?" (hora simulada)":""):"Programa pendiente de recepción";
  byId("medianSource").textContent=pre?"Preliminar: mediana de la demanda real de la misma hora de las cuatro semanas anteriores.":"Falta historia horaria para calcular la mediana de cuatro semanas.";
  byId("nextPlot").innerHTML=nextChart([{values:pre,color:"#087e77"},{values:plan?.program,color:"#657d91",dash:"6 4"},{values:projection?.every(Number.isFinite)?projection:null,color:"#b95a13"},{values:prior?.every(Number.isFinite)?prior:null,color:"#744a9b",dash:"2 5"}]);
  const affected=[];
  byId("nextRows").innerHTML=Array.from({length:24},(_,h)=>{
    const warnings=advanceNotices(pre?.[h],event.corrected?.[h],plan?.program[h]);
    if(warnings.length)affected.push(hour(h));
    const cells=[intervalStamp(data.next_date,h),pre?.[h],plan?.program[h],event.corrected?.[h],prior?.[h],warnings.join(" · ")||"—"];
    return "<tr>"+cells.map(c=>"<td>"+(typeof c==="number"?fmt(c):c??"—")+"</td>").join("")+"</tr>";
  }).join("");
  byId("advance").textContent=!plan?"El aviso anticipado se evalúa al recibir el programa.":affected.length?"Aviso anticipado >5 % frente al programa de mañana · "+affected.join(", "):"Sin diferencias previstas mayores del 5 % frente al programa de mañana.";
}

function renderModels(event,plan) {
  const box=byId("modelDetails");
  const names=Object.keys(event.models||{});
  box.hidden=names.length===0;
  if(box.hidden)return;
  const count=48-cut, split=24-cut;
  const ridge=[...data.forecasts[cut],...(event.corrected||Array(24).fill(null))];
  const curves=[ridge,...names.map(name=>event.models[name])];
  const labels=["Ridge",...names], colors=["#ae521a","#14796d","#6652a2"];
  byId("modelLegend").textContent=labels.map((n,i)=>n+" ("+["naranja","verde","violeta"][i]+")").join(" · ");
  byId("modelNote").textContent=plan?"Programa disponible para las dos jornadas. Ridge es la proyección vigente.":"Ridge usa el programa de hoy. Para mañana se utiliza SARIMAX cuando hay historia suficiente y la mediana semanal como respaldo.";
  const table=byId("modelRows");
  byId("modelHeader").innerHTML=["Objetivo (GT)","Programa",...labels].map(v=>"<th>"+v+"</th>").join("");
  table.innerHTML=Array.from({length:count},(_,i)=>{
    const cells=[intervalStamp(data.date,cut+i),i<split?data.program[cut+i]:plan?.program[i-split],...curves.map(c=>c[i])];
    return "<tr>"+cells.map(v=>"<td>"+(typeof v==="number"?fmt(v):v??"—")+"</td>").join("")+"</tr>";
  }).join("");
  const values=curves.flat().filter(Number.isFinite);
  if(!values.length){byId("modelPlot").innerHTML="";return;}
  const low=Math.floor(Math.min(...values)/100)*100, high=Math.max(low+100,Math.ceil(Math.max(...values)/100)*100);
  const x=i=>62+960*i/(count-1),y=v=>196-156*(v-low)/(high-low);
  const axis=(v,h)=>'<text x="'+v+'" y="224" text-anchor="middle">'+hour(h%24)+'</text>';
  let svg='<svg viewBox="0 0 1060 242" role="img" aria-label="Pronósticos por modelo, en MW">';
  for(let v=low;v<=high;v+=100)svg+='<path d="M62 '+y(v)+' H1022" stroke="#dce5df"/><text x="52" y="'+(y(v)+4)+'" text-anchor="end">'+v+'</text>';
  svg+='<path d="M'+x(split)+' 26 V200" stroke="#506773" stroke-dasharray="3 3"/><text x="'+(x(split)+4)+'" y="22">Mañana</text>';
  for(let i=0;i<count;i++)if((cut+i)%6===0||i===count-1)svg+=axis(x(i),cut+i);
  curves.forEach((c,k)=>{
    let path="",connected=false;
    c.forEach((v,i)=>{if(Number.isFinite(v)){path+=(connected?" L":" M")+x(i)+" "+y(v);connected=true;}else connected=false;});
    svg+='<path d="'+path+'" fill="none" stroke="'+colors[k]+'" stroke-width="3"/>';
  });
  byId("modelPlot").innerHTML=svg+"</svg>";
}
async function submitNext(e) {
  e.preventDefault();
  try{
    const program=byId("planValues").value.trim().split(/[\s,;]+/).map(Number);
    if(program.length!==24||program.some(v=>!Number.isFinite(v)||v<=0))throw Error("Ingresa 24 valores positivos en MW. Usa punto decimal.");
    const res=await fetch("/api/days/"+encodeURIComponent(data.date)+"/next-program",{method:"PUT",headers:{"Content-Type":"application/json"},body:JSON.stringify({version:byId("planVersion").value.trim(),program})});
    if(!res.ok){const body=await res.json();throw Error(typeof body.detail==="string"?body.detail:"Revisa la versión y los 24 valores.");}
    await refresh(activeSource); byId("planForm").reset();byId("planFeedback").textContent="Versión registrada.";
  }catch(err){byId("planFeedback").textContent=err.message;}
}
