(() => {
  "use strict";
  const el=id=>document.getElementById(id);
  const sources=window.OP_SNAPSHOTS||{};
  const file=location.protocol==="file:";
  const portable=file||document.documentElement.dataset.pulsoPortable==="true";
  const sessionMarks=new Map(), temporaryMarks=new Set(), freshMarks=new Map(), folds=new Set();
  const api=file?"http://127.0.0.1:8000":"";
  const TOKEN="pulso.operador.token";
  const today=()=>new Intl.DateTimeFormat("sv-SE",{timeZone:"America/Guatemala"}).format(new Date());
  // Reloj de respaldo (GT = UTC-6, sin horario de verano): la última hora cerrada es la anterior a la hora en curso.
  const localClock=()=>{const t=new Date(Date.now()-7*3600000);return {dia:today(),dia_cerrada:t.toISOString().slice(0,10),hora:t.getUTCHours(),fuente:"local"};};
  const addDay=d=>new Date(Date.parse(d+"T12:00:00Z")+86400000).toISOString().slice(0,10);
  const hh=n=>String(n).padStart(2,"0");
  const span=h=>hh(h)+":00–"+hh(h+1)+":00";
  // Hora del AMM e intervalo, como next.js hourLabel y cierre_horario.etiqueta: la 9 es «Hora 10 · 09:00–10:00».
  const label=h=>"Hora "+(h+1)+" · "+span(h);
  const hm=t=>String(t||"").slice(11,16);
  // Diferencia con signo: dos decimales bajo 0.1 MW para que un ±0.05 no se lea «0.0».
  const signedMw=d=>(d>0?"+":d<0?"-":"")+new Intl.NumberFormat("es-GT",{minimumFractionDigits:Math.abs(d)<.1?2:1,maximumFractionDigits:Math.abs(d)<.1?2:1}).format(Math.abs(d))+" MW";
  // Valor consolidado del AMM de una hora congelada, solo si difiere del cierre en 0.05 MW o más
  // (el AMM reescribe de 5 a 2 decimales y esas diferencias de redondeo no se muestran).
  function consolidated(h){
    const c=cierre(h), v=model?.consolidado?.[h];
    if(!c||!Number.isFinite(v?.real)||!Number.isFinite(c.real))return null;
    const dif=Number.isFinite(v.dif_real)?v.dif_real:Math.round((v.real-c.real)*100)/100;
    return Math.abs(dif)>=.05-1e-9?{real:v.real,dif,consultado:v.consultado}:null;
  }
  const consolidatedValue=k=>fmt(k.real)+" MW (dif "+signedMw(k.dif)+" frente al cierre)", consolidatedText=k=>"AMM consolidado: "+consolidatedValue(k);
  const nf=new Intl.NumberFormat("es-GT",{maximumFractionDigits:1,minimumFractionDigits:1});
  const fmt=n=>Number.isFinite(n)?nf.format(n):"—";
  const usd=n=>Number.isFinite(n)?n.toFixed(2)+" US$/MWh":"—";
  const palette=[
    ["vapor","Turbinas de vapor","#eac62f"],["geo","Geotérmica","#02a6bf"],["viento","Eólica","#7999a1"],
    ["solar","Fotovoltaica","#c54450"],["hidro","Hidroeléctrica","#387cbd"],["gas","Turbinas de gas","#9864bd"],
    ["motores","Motores reciprocantes","#dc8036"],["inter","Interconexión","#79b946"]
  ];
  const tech=palette.slice(0,7);
  const LABEL={sin:"sin medición",vivo:"en vivo",medida:"medida",congelada:"congelada",reportada:"reportada",alerta:"alerta",tardia:"tardía"};
  const MEANING={sin:"sin dato del AMM",vivo:"medición del AMM sin cierre",medida:"medición de la captura; la captura no registra su cierre",congelada:"valores fijados por el cierre",
    reportada:"reporte creado",alerta:"desvío mayor a ±5 % frente al programa al cierre",tardia:"cerrada tarde; sus mensajes no se enviaron"};
  // Estados de mensaje del cierre (cierre_horario.py) con el texto de §5: simulación, aceptación del proveedor, entrega.
  const MSG={simulado:["SIMULADO","simulado"],pendiente:["pendiente de envío","pendiente"],en_proceso:["en envío","pendiente"],
    aceptado:["aceptado por el proveedor","pendiente"],entregado:["entregado","ok"],leido:["leído","ok"],fallido:["fallido","error"],
    revisar:["por revisar","error"],omitido_tardio:["no enviado (cierre tardío)","simulado"]};
  const TIPO={reporte:"Reporte",alerta:"Alerta de desvío",anticipado:"Aviso anticipado"};
  let markWrites=Promise.resolve();
  let serviceRequested=!portable;
  let model=null, hour=0, serial=0, live=false, kept=[], origin="snapshot", began=false;
  let clock=localClock(), follow=true, pending=0, lastRefresh=0, extra={day:null}, ammSerial=0, memToken="", markNote=null;
  const selected=()=>el("opDate").value;
  const selectedGroup=()=>model?.plan?.groups?.find(g=>g.start<=hour&&hour<=g.end);
  const at=t=>t?String(t).slice(0,16).replace("T"," ")+" GT":"";
  const cierre=h=>model?.cierres?.[h]||null;
  const frozen=h=>cierre(h)||(model?.congeladas?.[h]!=null?{congelado:model.congeladas[h]}:null);
  // Hora cerrada: programa congelado en su cierre; hora abierta: programa vigente.
  const progOf=h=>{const c=cierre(h)?.programa;return c&&Object.values(c).some(v=>v!=null)?c:model?.plan?.hours?.[h]||{};};
  const slot=(d,h)=>d+"T"+hh(h), lastSlot=()=>slot(clock.dia_cerrada,clock.hora);
  const nextSlot=()=>clock.hora===23?slot(addDay(clock.dia_cerrada),0):slot(clock.dia_cerrada,clock.hora+1);
  const isOpen=(d,h)=>slot(d,h)>lastSlot();
  const isToday=d=>d===clock.dia||d===clock.dia_cerrada;
  function node(tag,attrs,...kids){
    const n=document.createElement(tag);
    for(const [k,v] of Object.entries(attrs||{})){
      if(v==null||v===false)continue;
      if(k==="text")n.textContent=String(v);else if(k==="class")n.className=v;else n.setAttribute(k,v===true?"":String(v));
    }
    n.append(...kids.flat().filter(x=>x!=null&&x!==false).map(x=>typeof x==="object"?x:String(x)));
    return n;
  }
  const chip=(text,estado,title)=>node("span",{class:"opChip","data-estado":estado,title,text});
  const note=t=>node("p",{class:"opCaption",text:t});
  const notice=(title,text)=>node("p",{class:"notice"},node("b",{text:title}),text);
  const table=(head,rows)=>node("div",{class:"tableFrame"},node("table",null,node("thead",null,node("tr",null,head.map(t=>node("th",{text:t})))),node("tbody",null,rows)));
  const trow=(cells,cls)=>node("tr",{class:cls},cells.map(c=>c&&typeof c==="object"?node("td",null,c):node("td",{text:c??"—"})));
  function fold(key,summary,...content){
    const d=node("details",{open:folds.has(key)},node("summary",{text:summary}),...content);
    d.addEventListener("toggle",()=>{if(d.open)folds.add(key);else folds.delete(key);});
    return d;
  }
  // Solo reescribe si cambia: los role=status no se anuncian en cada tecla del filtro ni en cada refresco.
  function say(id,text){const n=el(id);if(n&&n.textContent!==text)n.textContent=text;}
  function paint(id,sig,build){const n=el(id);if(n&&n.dataset.sig!==sig){n.dataset.sig=sig;n.replaceChildren(...build());}}
  async function getJson(path,ms){
    const res=await fetch(api+path,{cache:"no-store",signal:AbortSignal.timeout(ms||20000)});
    if(!res.ok)throw Error("HTTP "+res.status);
    return res.json();
  }
  // ---- reloj común: /api/consulta/ahora (el mismo del cierre y del asistente); sin servicio, el reloj GT local
  async function syncClock(){
    if(portable){clock=localClock();return clock;}
    try{
      const v=await getJson("/api/consulta/ahora",8000);
      clock=/^\d{4}-\d\d-\d\d$/.test(v?.dia_cerrada)&&Number.isInteger(v?.hora)&&v.hora>=0&&v.hora<24?{...v,fuente:"servicio"}:localClock();
    }catch{clock=localClock();}
    return clock;
  }
  function lastMeasured(d){
    const rows=(model?.date===d?model:sources[d])?.scada||[];
    const i=rows.map(r=>Number.isFinite(r?.real)).lastIndexOf(true);
    return i>=0?i:hour;
  }
  // Mientras se sigue el reloj: última hora cerrada y su jornada (a las 00:xx, las 23:00 del día anterior).
  // Devuelve 0 sin cambio, 1 si cambió la hora y 2 si cambió la fecha.
  function applyClock(){
    if(!follow)return 0;
    let d=clock.dia_cerrada,h=clock.hora;
    if(portable&&!serviceRequested&&!sources[d]){d=selected()||d;h=lastMeasured(d);}
    const moved=d!==selected(), changed=h!==hour;
    if(moved)el("opDate").value=d;
    if(changed){hour=h;el("opHour").value=String(h);}
    return moved?2:changed?1:0;
  }
  function setHour(h,byHand){
    if(byHand){follow=false;markNote=null;}
    hour=Number(h);el("opHour").value=String(hour);render();
  }
  function key(){
    return "pulso.umd."+selected()+"."+hour+"."+model?.plan?.file;
  }
  function currentMark(){
    if(portable){
      const id=key();
      if(temporaryMarks.has(id))return sessionMarks.get(id);
      try{return JSON.parse(localStorage.getItem(id))||sessionMarks.get(id);}catch{return sessionMarks.get(id);}
    }
    return model?.marks?.find(m=>m.hour===hour&&m.file===model?.plan?.file);
  }
  function sum(row,items){
    if(!items.every(([k])=>Number.isFinite(row?.[k])))return null;
    return items.reduce((v,[k])=>v+row[k],0);
  }
  function mix(row,total){
    el("opMixTitle").textContent="Mix por tecnología · "+label(hour)+" GT";
    const sorted=[...tech].sort((a,b)=>(row?.[b[0]]??-1)-(row?.[a[0]]??-1));
    const max=Math.max(1,...sorted.map(([k])=>row?.[k]??0));
    el("opMix").innerHTML=!row||!Number.isFinite(row.real)?'<p class="opEmpty">Pendiente de medición para esta hora.</p>':sorted.map(([k,label,color])=>{
      const value=row[k];
      return '<div class="opBarRow"><div>'+label+'</div><div class="opTrack"><i style="width:'+100*(value||0)/max+'%;background:'+color+'"></i></div><strong>'+fmt(value)+'</strong><small>'+fmt(total>0&&Number.isFinite(value)?100*value/total:null)+' %</small></div>';
    }).join("");
  }
  // Hora en curso de hoy con la generación parcial del AMM: solo para el gráfico de cubrimiento.
  // Nunca entra en mix(), estado(), los cuadros, los cierres ni los reportes; sin DEM SNI no se dibuja su punto.
  function inProgress(){
    const e=model?.en_curso, h=e?.hora;
    if(!e||!Number.isInteger(h)||h<0||h>23||!model.date)return null;
    if(model.date!==clock.dia&&model.date!==today())return null;
    if(!isOpen(model.date,h)||frozen(h)||Number.isFinite(model.scada?.[h]?.real))return null;
    // El AMM manda 0.0 (no null) en las horas que aún no llena: sin generación positiva, la hora no ha empezado.
    return tech.reduce((s,[k])=>s+(Number.isFinite(e[k])?Math.max(0,e[k]):0),0)>0?e:null;
  }
  function coverage(){
    const pct=el("opScale").value==="%";
    const rows=Array.from({length:24},(_,h)=>model?.scada?.[h]||{});
    const valid=rows.map(r=>Number.isFinite(r.real)&&palette.every(([k])=>Number.isFinite(r[k])));
    const pos=rows.map((r,h)=>valid[h]?palette.reduce((s,[k])=>s+Math.max(0,r[k]),0):0);
    const prog=rows.map((r,h)=>progOf(h).local??r.programada);
    // En curso: aportes parciales (una tecnología sin dato cuenta 0) y su propia suma positiva en la escala %.
    const found=inProgress(), part=k=>Number.isFinite(found?.[k])?found[k]:0;
    const curPos=found?palette.reduce((s,[k])=>s+Math.max(0,part(k)),0):0;
    const cur=found&&(!pct||curPos>0)?found:null, e=cur?.hora;
    const marks=pct?[]:Array.from({length:24},(_,h)=>{const k=consolidated(h);return k&&{h,...k};}).filter(Boolean);
    const min=Math.min(0,...rows.map((r,h)=>valid[h]?(pct&&pos[h]?100*Math.min(0,r.inter)/pos[h]:Math.min(0,r.inter)):0),
      cur?(pct?100*Math.min(0,part("inter"))/curPos:Math.min(0,part("inter"))):0);
    const step=pct?25:500, low=Math.floor(min/step)*step;
    const high=pct?100:Math.max(step,Math.ceil(Math.max(...pos,cur?curPos:0,...prog.filter(Number.isFinite),...rows.map(r=>r.real||0),...marks.map(m=>m.real))/step)*step);
    const x=h=>60+h*680/24,y=v=>214-(v-low)*180/(high-low);
    let svg='<svg viewBox="0 0 755 262" role="img" aria-label="Cubrimiento horario de la demanda en '+(pct?'porcentaje':'megavatios')+'. Cada valor horario se dibuja al final de su intervalo, como la hora del AMM. Para elegir la hora con el teclado usa la cinta de 24 horas.">';
    svg+='<defs><pattern id="opHatch" width="6" height="6" patternUnits="userSpaceOnUse" patternTransform="rotate(45)"><path d="M0 0 V6" stroke="#21333c" stroke-width="1.6" stroke-opacity=".6"/></pattern></defs>';
    svg+='<text x="51" y="20" text-anchor="end">'+(pct?'%':'MW')+'</text>';
    for(let v=low;v<=high;v+=step)svg+='<path d="M60 '+y(v)+' H740" stroke="#cedbd9"/><text x="51" y="'+(y(v)+4)+'" text-anchor="end">'+v+'</text>';
    // Eje en horas del AMM: la hora N cierra el intervalo (N-1):00–N:00 (la 1 es 00:00–01:00; la 24, 23:00–24:00).
    for(const n of [1,3,6,9,12,15,18,21,24])svg+='<text x="'+x(n)+'" y="237" text-anchor="middle">'+n+'</text>';
    svg+='<text class="opAxisCaption" x="'+x(12)+'" y="256" text-anchor="middle">Hora AMM (fin del intervalo)</text>';
    // Cada valor horario va al final de su intervalo (la hora h de Pulso en x(h+1)), como la gráfica del AMM.
    // Todas las fronteras apiladas usan los mismos pesos de interpolación para conservar su orden entre muestras.
    function boundary(values,first,last,direction,command){
      let h=direction===1?first:last;
      let path=command+x(h+1)+" "+y(values[h]);
      while(h!==(direction===1?last:first)){
        const next=h+direction;
        path+=" C"+x(h+1+direction/3)+" "+y(values[h])+" "+x(next+1-direction/3)+" "+y(values[next])+" "+x(next+1)+" "+y(values[next]);
        h=next;
      }
      return path;
    }
    // Tramos de horas consecutivas con dato.
    function runs(values){
      const out=[];
      for(let h=0;h<24;h++){
        if(!Number.isFinite(values[h]))continue;
        const first=h;
        while(h+1<24&&Number.isFinite(values[h+1]))h++;
        out.push([first,h]);
      }
      return out;
    }
    // Una hora aislada es una columna de x(h+2/3) a x(h+1) en las áreas y un punto en las líneas.
    function smoothPath(top,bottom){
      return runs(top).map(([a,b])=>a===b?
        " M"+x(a+2/3)+" "+y(top[a])+" L"+x(a+1)+" "+y(top[a])+" L"+x(a+1)+" "+y(bottom[a])+" L"+x(a+2/3)+" "+y(bottom[a])+" Z":
        boundary(top,a,b,1," M")+boundary(bottom,a,b,-1," L")+" Z").join("");
    }
    function line(vals,color,dash){
      const parts=runs(vals);
      return '<path d="'+parts.filter(([a,b])=>a!==b).map(([a,b])=>boundary(vals,a,b,1," M")).join("")+'" fill="none" stroke="'+color+'" stroke-width="2.5" stroke-dasharray="'+dash+'"/>'+
        parts.filter(([a,b])=>a===b).map(([a])=>'<circle cx="'+x(a+1)+'" cy="'+y(vals[a])+'" r="3" fill="'+color+'"/>').join("");
    }
    const level=Array(24).fill(0), bands=[];
    palette.forEach(([k,,color])=>{
      const upper=[],lower=[],negative=[];
      for(let h=0;h<24;h++){
        if(!valid[h]||(pct&&!pos[h])){upper.push(null);lower.push(null);negative.push(null);continue;}
        const v=pct?100*rows[h][k]/pos[h]:rows[h][k];
        lower.push(level[h]);level[h]+=Math.max(0,v);upper.push(level[h]);
        negative.push(Math.min(0,v));
      }
      bands.push({k,color,upper,lower,negative});
      svg+='<path d="'+smoothPath(upper,lower)+'" fill="'+color+'"/>';
      if(negative.some(v=>v<0))svg+='<path d="'+smoothPath(negative,Array(24).fill(0))+'" fill="'+color+'"/>';
    });
    const tip=cur?label(e)+" GT · en curso · parcial AMM"+(cur.consultado?" · consultado "+hm(cur.consultado)+" GT":""):"";
    if(cur){
      // Desde los niveles de la hora anterior en x(e) (o una columna desde x(e+2/3) si no hay) hasta los parciales en x(e+1).
      const prev=e>0&&valid[e-1]&&(!pct||pos[e-1])?e-1:null, x0=x(prev==null?e+2/3:e), x1=x(e+1);
      const quad=(a,b,c,d)=>'M'+x0+' '+y(a)+' L'+x1+' '+y(b)+' L'+x1+' '+y(c)+' L'+x0+' '+y(d)+' Z';
      let g="", top=0, bottom=0, bottomPrev=0;
      for(const b of bands){
        const v=pct?100*part(b.k)/curPos:part(b.k), lo=top;top+=Math.max(0,v);
        g+='<path d="'+quad(prev==null?top:b.upper[prev],top,lo,prev==null?lo:b.lower[prev])+'" fill="'+b.color+'"/>';
        const n=Math.min(0,v), pn=prev==null?n:b.negative[prev];
        if(n<0||pn<0)g+='<path d="'+quad(0,0,n,pn)+'" fill="'+b.color+'"/>';
        bottom=Math.min(bottom,n);bottomPrev=Math.min(bottomPrev,pn);
      }
      const anchor=e>=20?"end":e<=2?"start":"middle", tx=anchor==="end"?x1:anchor==="start"?x0:(x0+x1)/2;
      svg+='<g class="opEnCurso" data-en-curso="'+e+'"><title>'+tip+'</title><g fill-opacity=".4">'+g+'</g>'+
        '<path d="'+quad(prev==null?top:level[prev],top,bottom,prev==null?bottom:bottomPrev)+'" fill="url(#opHatch)"/>'+
        '<text class="opEnCursoLabel" x="'+tx+'" y="'+Math.max(28,y(top)-6)+'" text-anchor="'+anchor+'">en curso · parcial AMM</text></g>';
    }
    if(!pct)svg+=line(prog,"#172e39","6 4")+line(rows.map(r=>r.real),"#8b2456","");
    // Banda de la hora elegida y zonas de clic: el intervalo completo, de x(h) a x(h+1).
    svg+='<rect x="'+x(hour)+'" y="32" width="'+(680/24)+'" height="182" fill="#21333c" fill-opacity=".06" stroke="#40595a" stroke-dasharray="3 3"/>';
    rows.forEach((r,h)=>{svg+='<rect data-hour="'+h+'" x="'+x(h)+'" y="30" width="'+(680/24)+'" height="185" fill="transparent"><title>'+(h===e?tip+' · Generación parcial '+fmt(tech.reduce((s,[k])=>s+part(k),0))+' MW · Demanda programada '+fmt(prog[h])+' MW':label(h)+' GT · '+LABEL[estado(h)]+' · DEM SNI '+fmt(r.real)+' MW · Demanda programada '+fmt(prog[h])+' MW'+(cierre(h)?' (al cierre)':'')+' · Interconexión '+fmt(r.inter)+' MW')+'</title></rect>';});
    // Valor actual del AMM en las horas congeladas que difieren del cierre (escala MW): el cierre y el reporte no cambian.
    for(const m of marks)svg+='<circle data-consolidado="'+m.h+'" data-hour="'+m.h+'" cx="'+x(m.h+1)+'" cy="'+y(m.real)+'" r="4.5" fill="#fff" stroke="#8b2456" stroke-width="2"><title>'+label(m.h)+' GT · AMM consolidado '+fmt(m.real)+' MW (dif '+signedMw(m.dif)+' frente al cierre)</title></circle>';
    el("opCover").innerHTML=svg+"</svg>";
    const legend=(pct?palette:[...palette,["","DEM SNI","#8b2456"],["","Demanda programada (al cierre en horas cerradas)","#172e39"]]).map(([,name,color])=>'<span><i style="background:'+color+'"></i>'+name+'</span>');
    if(cur)legend.push('<span><i class="opKeyEnCurso"></i>En curso · parcial AMM</span>');
    if(marks.length)legend.push('<span><i class="opKeyConsolidado"></i>AMM consolidado (difiere del cierre)</span>');
    el("opLegend").innerHTML=legend.join("")+(pct?'<small>Porcentaje sobre los aportes positivos de cada hora.</small>':"")+
      (cur?'<small>La hora en curso muestra la generación parcial que publica el AMM; no entra en cierres, reportes ni alertas.</small>':"")+
      (marks.length?'<small>Los cierres y reportes conservan el valor congelado; el círculo marca el DEM SNI que el AMM publica ahora.</small>':"")+
      // De 00:00 a 00:59 se sigue la Hora 24 del día anterior: la hora en curso es la Hora 1 de la jornada nueva.
      (clock?.dia&&clock.dia!==clock.dia_cerrada&&model?.date===clock.dia_cerrada?'<small data-en-curso-otro-dia>La '+label(0)+' GT del '+clock.dia+' está en curso: elige esa fecha para ver su generación parcial.</small>':"");
  }
  const umdText=u=>u?[u.nemo,u.planta,fmt(u.potencia_mw)+" MW",usd(u.costo_usd_mwh)].join(" · "):"pendiente de selección";
  function renderUnits(){
    const group=selectedGroup(), mark=currentMark(), c=cierre(hour);
    // Bloque de la LDM con los números del AMM: «Demanda máxima · Horas 19–21 · 18:00–21:00» (una sola: «Hora N · …»).
    say("opGroup",group?group.label+" · "+(group.start===group.end?label(group.start):"Horas "+(group.start+1)+"–"+(group.end+1)+" · "+hh(group.start)+":00–"+hh(group.end+1)+":00"):"Lista de mérito pendiente");
    say("opFile",model?.plan?model.plan.file+" · "+(group?.units.length??0)+" unidades · LDM del programa vigente"+(c?.archivo&&c.archivo!==model.plan.file?" · el cierre de esta hora usó "+c.archivo:""):"Sin programa para la fecha seleccionada.");
    const picked=mark&&group?.units[mark.position-1];
    const unit=picked&&picked[0]===mark.nemo?picked:null, sent=c?.umd;
    // Como /api/consulta: manda la marca vigente del operador; si no hay, la UMD congelada en el cierre.
    if(el("opUmdValue")){
      el("opUmdValue").textContent=unit?unit[0]:sent?sent.nemo:"Pendiente";
      el("opUmdPlant").textContent=unit?unit[1]:sent?sent.planta:"Sin unidad marcada";
      el("opUmdCost").textContent=unit?"Costo "+usd(unit[3]):sent?"Costo "+usd(sent.costo_usd_mwh)+" · del cierre":"";
    }
    const storageNote=temporaryMarks.has(key())?" · Solo en esta sesión (almacenamiento bloqueado)":portable?" · Marcas locales del navegador":"";
    let text=label(hour)+" GT · "+(unit?"UMD #"+mark.position+" · "+mark.nemo+" · "+unit[1]+" · "+fmt(unit[2])+" MW · "+usd(unit[3])+" · "+at(mark.marked):sent?"UMD del cierre · "+umdText(sent):"UMD pendiente de selección")+storageNote;
    const d=selected();
    if(c&&unit&&sent?.nemo!==unit[0])text+=" · El reporte de esta hora salió con «"+(sent?.nemo||"pendiente de selección")+"» y no se reenvía.";
    else if(!frozen(hour)&&d&&isOpen(d,hour))text+=" · Se reporta con el cierre de las "+hh((hour+1)%24)+":05 GT"+(hour===23?" del día siguiente":"")+".";
    // Guardando… o el error de la última marca de esta hora: un refresco no los borra.
    if(markNote?.d===d&&markNote.h===hour)text=markNote.text;
    say("opMark",text);
    const q=el("opFilter").value.trim().toLocaleLowerCase(), markedCost=group?.units[mark?.position-1]?.[3];
    const rows=(group?.units||[]).map(([n,name,p,cost],i)=>{
      if(q&&!(n+" "+name).toLocaleLowerCase().includes(q))return null;
      const active=mark?.position===i+1&&mark.nemo===n;
      return node("tr",{"data-index":i,class:active?"opPicked":null},node("td",{text:i+1}),node("td",null,node("b",{text:n}),node("small",{text:name})),
        node("td",{text:fmt(p)}),node("td",{text:cost.toFixed(2)}),node("td",{text:Number.isFinite(markedCost)?(cost-markedCost).toFixed(2):"—"}),
        node("td",null,node("button",{type:"button",class:"opPick","aria-label":(active?"UMD marcada: ":"Marcar ")+n+(active?"":" como UMD de la "+label(hour)+" GT"),"aria-pressed":String(active),text:active?"✓ UMD":"Marcar"})));
    }).filter(Boolean);
    el("opUnits").replaceChildren(...(rows.length?rows:[node("tr",null,node("td",{colspan:6,text:"Sin unidades para mostrar."}))]));
  }
  // ---- marca de la UMD: botón explícito, confirmación en horas cerradas o al reemplazar, errores específicos
  function confirmText(h,unit,prev,c){
    const name=unit[0]+" · "+unit[1];
    if(c){
      const sent=c.umd?.nemo?"«"+c.umd.nemo+"»":"«pendiente de selección»";
      return "La "+label(h)+" GT ya se cerró"+(c.congelado?" ("+at(c.congelado)+")":"")+(c.hora==null?"":c.reportado===false?" con UMD "+sent:" y su reporte ya salió con UMD "+sent)+".\n\n"+
        "La marca "+name+" se guarda para el tablero y el asistente (que la informa con una nota), pero el reporte no se reenvía ni cambia.\n\n¿Guardar la marca?";
    }
    if(prev)return "La "+label(h)+" GT ya tiene marcada la UMD "+prev.nemo+".\n\n¿Reemplazarla por "+name+"?";
    return null;
  }
  const token=()=>{try{return sessionStorage.getItem(TOKEN)||memToken;}catch{return memToken;}};
  // Campo enmascarado bajo el aviso de la UMD, como next.js askOperatorToken: prompt() mostraría el token en claro.
  function askToken(){
    memToken="";try{sessionStorage.removeItem(TOKEN);}catch{}
    let input=el("opToken");
    if(!input){
      const label=document.createElement("label");input=document.createElement("input");
      label.className="opToken";label.textContent="Token del operador (PULSO_OPERADOR_TOKEN) ";
      input.setAttribute("id","opToken");input.setAttribute("type","password");input.setAttribute("autocomplete","off");input.setAttribute("spellcheck","false");
      input.oninput=()=>{const v=input.value.trim();memToken=v;try{v?sessionStorage.setItem(TOKEN,v):sessionStorage.removeItem(TOKEN);}catch{}};
      label.append(input);el("opMark").after(label);
    }
    input.value="";input.focus();
  }
  function markError(s,detail,sentToken){
    const extraText=detail?" Detalle: "+detail:"";
    if(s===401)return (sentToken?"El token del operador no coincide (HTTP 401). Escríbelo de nuevo":"Este servicio exige el token del operador (X-Pulso-Token). Escríbelo")+" en «Token del operador», debajo de este aviso, y vuelve a pulsar Marcar. Se conserva solo mientras esta pestaña siga abierta.";
    if(s===403)return "El servicio rechazó la marca (HTTP 403): solo se acepta desde el tablero de Pulso abierto en su propia dirección, con un host permitido en PULSO_HOSTS."+extraText;
    if(s===404)return "Esta dirección no tiene la ruta de marcas de la UMD del servicio de Pulso (HTTP 404).";
    if(s===409)return (detail||"La marca no coincide con el programa vigente.")+" Se vuelve a consultar el programa: revisa la lista y marca de nuevo.";
    if(s===422)return "El servicio no aceptó los datos de la marca (HTTP 422)."+extraText;
    return "El servicio de Pulso devolvió HTTP "+s+"."+extraText;
  }
  async function putMark(d,h,choice){
    const headers={"Content-Type":"application/json"}, t=token();
    if(t)headers["X-Pulso-Token"]=t;
    let res;
    try{res=await fetch(api+"/api/operacion/"+d+"/umd/"+h,{method:"PUT",headers,body:JSON.stringify(choice),signal:AbortSignal.timeout(20000)});}
    catch(e){throw Error(e?.name==="TimeoutError"?"Se agotó el tiempo de espera del servicio de Pulso.":"No se pudo conectar con el servicio de Pulso.");}
    if(res.ok)return res.json();
    const detail=await res.json().then(v=>typeof v?.detail==="string"?v.detail:Array.isArray(v?.detail)?v.detail.map(x=>x?.msg).filter(Boolean).join("; "):"").catch(()=>"");
    if(res.status===401)askToken();
    const err=Error(markError(res.status,detail,Boolean(t)));err.status=res.status;throw err;
  }
  async function selectUnit(i){
    const g=selectedGroup();
    if(!g?.units[i]||!model?.plan)return;
    const d=selected(), h=hour, unit=g.units[i], prev=currentMark();
    if(prev?.position===i+1&&prev.nemo===unit[0]){say("opMark",label(h)+" GT · "+unit[0]+" ya es la UMD marcada.");return;}
    const ask=confirmText(h,unit,prev,frozen(h));
    if(ask&&typeof confirm==="function"&&!confirm(ask))return;
    const choice={nemo:unit[0],position:i+1,file:model.plan.file};
    if(portable){
      const mark={...choice,hour:h,marked:new Date(Date.now()-6*3600000).toISOString().slice(0,19)+"-06:00"};
      const id=key();
      sessionMarks.set(id,mark);
      try{localStorage.setItem(id,JSON.stringify(mark));temporaryMarks.delete(id);}catch{temporaryMarks.add(id);}
      render();return;
    }
    markNote={d,h,text:"Guardando la UMD…"};say("opMark",markNote.text);
    const write=markWrites.then(()=>putMark(d,h,choice));
    markWrites=write.catch(()=>{});
    try{
      const mark=await write;
      markNote=null;
      // Una respuesta de refreshOp pedida antes de este PUT no debe borrar la marca recién guardada.
      for(const [k,v] of freshMarks)if(Date.now()-v.at>300000)freshMarks.delete(k);
      freshMarks.set(d+"|"+h+"|"+choice.file,{day:d,at:Date.now(),mark});
      if(model?.date!==d)return;
      model.marks=(model.marks||[]).filter(v=>v.hour!==h||v.file!==choice.file).concat(mark);
      if(d===selected())render();
    }catch(e){
      markNote={d,h,text:"No se guardó la UMD. "+e.message};
      if(d===selected()&&h===hour)say("opMark",markNote.text);
      if(e.status===409&&d===selected())refreshOp();
    }
  }
  // ---- estado de cada hora: cierres (backend), reportes y mensajes del día
  function estado(h){
    const c=frozen(h), r=extra.day===selected()?extra.reportes?.[h]:null;
    if(c||r){
      const reported=c?.reportado??Boolean(r), alerta=c?.alerta??Boolean(r?.valores?.alerta), late=c?.tardio??Boolean(r?.tardio);
      return reported?(alerta?"alerta":late?"tardia":"reportada"):alerta?"alerta":"congelada";
    }
    return Number.isFinite(model?.scada?.[h]?.real)?(live?"vivo":"medida"):"sin";
  }
  function renderStrip(){
    const d=selected();
    say("opStripTitle","Estado de las 24 horas"+(d?" · "+d:""));
    const focused=document.activeElement?.closest?.("#opHours")?document.activeElement.getAttribute("data-hour"):null;
    el("opHours").replaceChildren(...Array.from({length:24},(_,h)=>{
      // El chip muestra el número de la hora del AMM (1..24); el intervalo va en title y aria-label.
      const s=estado(h), c=frozen(h), bits=[label(h)+" GT",LABEL[s]];
      if(c?.desvio_texto!=null)bits.push("desvío "+c.desvio_texto+" %");
      if(c?.tardio&&s!=="tardia")bits.push("cierre tardío");
      // Sin el estado del cierre (copia sin cierres o servicio sin respuesta) no se afirma que no hubo cierre.
      if(!c&&s!=="sin"&&d&&!isOpen(d,h))bits.push(model?.cierres===undefined?(portable?"cierre no incluido en la copia":"estado del cierre no disponible"):"sin cierre congelado");
      return node("button",{type:"button",class:"opHourChip","data-estado":s,"data-hour":h,"aria-pressed":String(h===hour),title:bits.join(" · "),"aria-label":bits.join(" · ")},
        node("b",{text:String(h+1)}),node("small",{text:LABEL[s]}));
    }));
    if(focused!=null)el("opHours").children[Number(focused)]?.focus();
    el("opFollow").hidden=follow;
    const capture=portable&&!serviceRequested&&!sources[clock.dia_cerrada];
    say("opFollowNote",!follow?"Hora elegida a mano.":capture?"Muestra la última hora con medición de la captura.":
      "Sigue la última hora cerrada ("+label(clock.hora)+" GT"+(clock.dia_cerrada!==clock.dia?" del "+clock.dia_cerrada:"")+")"+(serviceRequested?" y se actualiza cada minuto.":" según el reloj de este equipo."));
  }
  function msgList(list,summary){
    const items=list?list.filter(m=>m.tipo!=="incidencia").map(m=>{const [t,e]=MSG[m.estado]||[m.estado||"sin estado","pendiente"];
      return node("li",null,(TIPO[m.tipo]||m.tipo)+" · "+(m.grupo||m.destinatario||"")+" ",chip(t,e,m.destinatario));})
      :Object.entries(summary||{}).map(([s,n])=>{const [t,e]=MSG[s]||[s,"pendiente"];return node("li",null,chip(t+" × "+n,e));});
    if(!items.length)return "Sin mensajes registrados.";
    const simulated=list?list.some(m=>m.estado==="simulado"):Boolean(summary?.simulado);
    return [node("ul",{class:"opMsgs"},items),simulated?node("small",{text:"SIMULADO: destinatarios de prueba; no sale a WhatsApp."}):null];
  }
  const CLASE={original:"original",V:"nueva versión",R:"redespacho"};
  function renderCard(){
    const d=selected(), h=hour, c=frozen(h), x=extra.day===d?extra:null, r=x?.reportes?.[h], msgs=x?.mensajes?.[h];
    const out=[node("h3",{text:"Cierre de la "+label(h)+" GT"})];
    if(!c&&!r){
      if(!model)out.push(note("Sin datos para esta jornada."));
      else if(model.cierres===undefined&&!x?.ok)out.push(note(portable?"Esta copia no incluye el estado del cierre, del reporte ni de los mensajes: se consultan en el servicio de Pulso (http://localhost:8000).":"El servicio no devolvió el estado del cierre de esta jornada."));
      else if(isOpen(d,h))out.push(note((slot(d,h)===nextSlot()?"Hora en curso.":"Hora futura.")+" Se congela y se reporta con el cierre de las "+hh((h+1)%24)+":05 GT"+(h===23?" del día siguiente":"")+". Hasta entonces los cuadros muestran el programa vigente."));
      else if(slot(d,h)===lastSlot())out.push(note("La hora terminó y espera el cierre de las "+hh((h+1)%24)+":05 GT. Los cuadros muestran la lectura actual con el programa vigente."));
      else out.push(note("Sin cierre congelado: esta hora no tiene reporte ni mensajes. Los cuadros muestran la lectura actual del AMM con el programa vigente."));
      el("opCierre").replaceChildren(...out);return;
    }
    const facts=node("dl",{class:"opFacts"});
    const fact=(k,...v)=>facts.append(node("dt",{text:k}),node("dd",null,...v));
    fact("Congelada",at(c?.congelado)||"—");
    if(c?.hora!=null){
      fact("Programa al cierre",[c.archivo||"archivo sin nombre",c.version!=null?"versión "+c.version:null,CLASE[c.clase]||c.clase,c.recepcion?"recibido "+at(c.recepcion):null].filter(Boolean).join(" · "));
      fact("Demanda","Real "+fmt(c.real)+" MW · programada al cierre "+fmt(c.programa?.local)+" MW");
      // El AMM revisó la hora después del cierre: se informa aparte; el cierre y el reporte conservan el valor congelado.
      const k=consolidated(h);
      if(k)fact("AMM consolidado",consolidatedValue(k)+(k.consultado?" · consultado "+at(k.consultado):"")+" · el cierre y el reporte conservan el valor congelado");
      fact("Desvío real vs programa",c.desvio_texto!=null?chip(c.desvio_texto+" % · "+(c.alerta?"ALERTA: supera ±5 %":"dentro del margen de ±5 %"),c.alerta?"alerta":"ok"):"sin dato");
      fact("UMD en el reporte",umdText(c.umd));
    }
    const reported=c?.reportado??Boolean(r), late=c?.tardio??Boolean(r?.tardio);
    fact("Reporte",reported?"Creado "+(at(c?.reporte_creado||r?.creado)||"—")+(late?" · cierre tardío: sus mensajes no se enviaron":""):"Pendiente");
    fact("Mensajes",...[msgList(msgs,c?.mensajes)].flat());
    out.push(facts);
    if(c?.revisado&&c.vigente)out.push(notice("El programa cambió después del cierre","Vigente ahora: "+(c.vigente.archivo||"—")+" · demanda programada "+fmt(c.vigente.local)+" MW (al cierre: "+fmt(c.programa?.local)+" MW). Esta hora se muestra con el programa al cierre, el mismo que usó el reporte."));
    const m=currentMark();
    if(m&&c?.hora!=null&&m.nemo!==c.umd?.nemo)out.push(notice("UMD marcada después del cierre","Marca actual: "+m.nemo+". El reporte ya salió con «"+(c.umd?.nemo||"pendiente de selección")+"» y no se reenvía; el asistente informa la marca con una nota."));
    if(c?.incidencias>0)out.push(notice(c.incidencias+(c.incidencias===1?" incidencia":" incidencias")+" en el cierre de esta hora","Revisa el detalle del cierre."));
    if(r?.texto)out.push(fold("rep."+d+"."+h,"Ver el texto del reporte",node("pre",{text:r.texto})));
    if(r?.valores?.alerta?.texto)out.push(fold("ale."+d+"."+h,"Ver el texto de la alerta",node("pre",{text:r.valores.alerta.texto})));
    if(reported&&!r)out.push(note(portable?"El texto del reporte se consulta en el servicio de Pulso.":x?"No se pudo consultar el texto del reporte.":"Consultando el texto del reporte…"));
    if(!portable&&d)out.push(node("p",{class:"opCaption"},node("a",{href:api+"/api/cierre/"+d+"T"+hh(h),target:"_blank",rel:"noopener",text:"Detalle del cierre en JSON (etapas, avisos y mensajes)"})));
    el("opCierre").replaceChildren(...out);
  }
  async function loadCierres(day){
    const [rep,msg]=await Promise.allSettled([getJson("/api/reportes/"+day),getJson("/api/mensajes?dia="+day)]);
    if(day!==selected())return;
    const x={day,ok:rep.status==="fulfilled"&&msg.status==="fulfilled",reportes:{},mensajes:{}};
    if(rep.status==="fulfilled"&&Array.isArray(rep.value))for(const r of rep.value)x.reportes[r.hora]=r;
    if(msg.status==="fulfilled"&&Array.isArray(msg.value))for(const m of msg.value)(x.mensajes[m.hora]??=[]).push(m);
    extra=x;renderStrip();renderCard();coverage();
  }
  // ---- recuperación del AMM (solo lectura)
  async function loadAmm(day){
    const body=el("opAmmBody");
    if(portable){body.replaceChildren(notice("Solo con el servicio de Pulso","La recuperación del AMM se consulta en el servicio de Pulso. Para verla, inicia Pulso y abre http://localhost:8000."));return;}
    if(!day)return;
    const id=++ammSerial;
    if(body.dataset.day!==day)body.replaceChildren(note("Consultando la recuperación del AMM…"));
    const [a,e,c]=await Promise.allSettled([getJson("/api/amm/archivos/"+day),getJson("/api/amm/estado"),getJson("/api/amm/conciliacion/"+day)]);
    if(id!==ammSerial||day!==selected())return;
    body.dataset.day=day;
    body.replaceChildren(...ammView(a.value,e.value,c.value,[a,e,c].some(p=>p.status!=="fulfilled")));
  }
  const ESTADO_COLA={completo:"ok",vigilando:"vivo",pendiente:"pendiente",error:"error"};
  function ammView(a,e,c,failed){
    const out=[note("Solo lectura: el servicio vigila el sitio del AMM y guarda cada versión; desde el tablero no se solicitan fechas.")];
    if(failed)out.push(notice("Consulta incompleta","No respondió alguna de las rutas /api/amm/archivos, /api/amm/estado o /api/amm/conciliacion; se muestra lo disponible."));
    const files=a?.archivos||[], pd=files.find(f=>f.sha256===a?.posdespacho_vigente);
    if(a||e)out.push(node("p",{class:"opAmmLine"},chip("Programa vigente: "+(a?.programa_vigente||"sin programa"),a?.programa_vigente?"ok":"pendiente"),
      chip("Posdespacho: "+(pd?pd.nombre+" · versión "+pd.version:"sin posdespacho"),pd?"ok":"pendiente"),
      e?chip("Recuperación automática "+(e.activo?"activa":"detenida"),e.activo?"vivo":"error"):null,e?.consultado?" Consultado "+at(e.consultado):null));
    if(a){
      const used={};
      for(const [h,x] of Object.entries(model?.date===a.fecha&&model.cierres||{}))if(x.archivo)(used[x.archivo]??=[]).push(Number(h)+1);
      out.push(node("h3",{text:"Archivos de la jornada "+a.fecha}));
      out.push(files.length?table(["Tipo","Archivo","Clase y versión","Recibido por Pulso","Tamaño","Estado","Archivo crudo"],files.map(f=>{
        const hora=f.lectura?.hora, cls=f.clase==="R"?"Redespacho R"+f.version+(/^\d{4}$/.test(hora||"")?" · "+hora.slice(0,2)+":"+hora.slice(2):""):f.clase==="V"?"Nueva versión V"+f.version:f.clase==="original"?"Original · versión "+f.version:(f.clase||"—")+" · versión "+f.version;
        const state=f.vigente?chip("Vigente","ok"):chip(f.clase==="R"?"Redespacho (referencia)":"Versión anterior","simulado");
        return trow([f.tipo==="posdespacho"?"Posdespacho":"Programa",f.nombre,cls,at(f.primera_recepcion),Number.isFinite(f.bytes)?(f.bytes/1048576).toFixed(1)+" MB":"—",
          node("span",null,state,used[f.nombre]?" Usado en los cierres de "+(used[f.nombre].length===1?"la hora ":"las horas ")+used[f.nombre].join(", "):null),node("a",{href:api+"/api/amm/archivo/"+f.id,download:f.nombre,text:"Descargar"})],f.vigente?"opPicked":null);
      })):note("Sin archivos recuperados para esta fecha."));
      const cola=a.cola||[];
      out.push(node("h3",{text:"Cola de recuperación"}));
      out.push(cola.length?node("ul",{class:"opMsgs opCola"},cola.map(q=>node("li",null,chip((q.tipo==="posdespacho"?"Posdespacho":"Programa")+" · "+q.estado,ESTADO_COLA[q.estado]||"pendiente"),
        " "+[q.intentos+" intento"+(q.intentos===1?"":"s"),q.proximo?"próximo "+at(q.proximo):null,q.mensaje,q.falta?"falta: "+q.falta:null].filter(Boolean).join(" · ")))):note("Esta fecha no está en la cola."));
    }
    if(e?.resumen)out.push(note("Cola global: "+(Object.entries(e.resumen).map(([k,n])=>n+" "+k).join(" · ")||"vacía")+(e.cola_truncada?" (lista truncada)":"")+"."));
    if(c){
      out.push(node("h3",{text:"Conciliación del posdespacho"}));
      out.push(note(c.definicion||""));
      const vs=c.versiones||[];
      if(!vs.length)out.push(note("Sin posdespacho para esta fecha: el AMM lo publica después de la jornada."));
      for(const v of vs)out.push(node("p",null,v.nombre+" · versión "+v.version+" · recibido "+at(v.primera_recepcion)+" · MAE "+fmt(v.mae_mw)+" MW · máximo "+fmt(v.max_abs_mw)+" MW · "+v.horas_observadas+" horas observadas"),
        fold("conc."+c.fecha+"."+v.sha256_posdespacho,"Ver las 24 horas de "+v.nombre,table(["Hora","DEM SNI observado (MW)","Posdespacho (MW)","Diferencia (MW)","Fuente"],
          (v.horas||[]).map(x=>trow([label(x.hora),fmt(x.observado_dem_sni),fmt(x.posdespacho),fmt(x.diferencia),x.fuente])))));
    }
    const tries=a?.intentos||[];
    if(tries.length)out.push(fold("int."+a.fecha,"Intentos recientes ("+tries.length+")",table(["Consultado","Tipo","Resultado","HTTP","Mensaje","Origen"],
      tries.map(t=>trow([at(t.consultado),t.tipo,t.resultado,t.http_status??"—",t.mensaje,t.origen])))));
    return out;
  }
  function render(){
    const row=model?.scada?.[hour]||{}, c=cierre(hour), plan=progOf(hour);
    const total=sum(row,tech);
    const ref=c?"Programa al cierre · "+(c.archivo||"archivo sin nombre"):"Programa vigente"+(model?.plan?" · "+model.plan.file:"");
    const obs=frozen(hour)?" · al cierre":"", cons=consolidated(hour);
    const cards=[
      ["Demanda local observada",row.real,"DEM SNI · AMM"+obs,cons?consolidatedText(cons):null],
      ["Demanda programada",plan.local,ref+" · DEM/Local"],
      ["Generación nacional",total,"Suma de 7 tecnologías"+obs],
      ["Interconexión observada",row.inter,"INTERCONEXIÓN · AMM"+obs],
      ["SER-I programado",plan.ser,ref],
      ["MEX-I programado",plan.mex,ref]
    ];
    const hasPrice=Number.isFinite(plan.poe);
    el("opCards").replaceChildren(...cards.map(([k,v,s,more])=>node("article",{class:s.startsWith("Programa al cierre")?"opAtClose":null},node("span",{text:k}),node("strong",null,fmt(v)+" ",node("small",{text:"MW"})),node("small",{text:s}),more?node("small",{class:"opConsolidado",text:more}):null)),
      node("article",null,node("span",{text:"Última máquina despachada"}),node("strong",{id:"opUmdValue"}),node("small",{id:"opUmdPlant"}),node("small",{id:"opUmdCost"})),
      node("article",{class:c?"opAtClose":null},node("span",{text:"POE programado"}),node("strong",{id:"opPoeValue"},hasPrice?plan.poe.toFixed(2)+" ":"—",hasPrice?node("small",{text:"US$/MWh"}):null),
        node("small",{text:(hasPrice?plan.poe_plant||"Hoja POE":"Sin dato en el programa")+" · "+(c?"al cierre":"vigente")})));
    const saved=kept.length?" · conserva la captura de "+kept.map(k=>k==="plan"?"programa":"mediciones").join(" y "):"";
    const tag=!model?null:live?chip("En vivo · AMM"+saved,saved?"pendiente":"vivo","Consultado "+at(model.queried)):
      chip("Captura guardada · "+(at(model.scada_at||model.queried)||"sin fecha")+" · AMM"+(origin==="snapshot"?" (copia incluida en el tablero)":" (última consulta al servicio de Pulso)"),"captura");
    const info=label(hour)+" GT"+(model?" · Mediciones: "+(model.scada?at(model.scada_at||model.queried):"pendientes")+" · Programa: "+(model.plan?at(model.plan_at||model.queried):"pendiente"):"");
    paint("opUpdated",(tag?tag.textContent+"|"+tag.title:"")+"|"+info,()=>[tag," "+info].filter(Boolean));
    mix(row,total);coverage();renderUnits();renderStrip();renderCard();
  }
  async function refreshOp(quiet){
    const day=selected(), id=++serial;
    if(!day)return;
    if(model?.date!==day){model=sources[day]||null;origin="snapshot";live=false;kept=[];extra={day:null};el("opFilter").value="";}
    render();
    if(!serviceRequested){
      say("opStatus",model?.plan||model?.scada?"Modo demostración · Datos de la captura guardada para esta jornada.":"Sin captura para esta jornada. Fechas disponibles: "+dates.join(", ")+".");
      return;
    }
    if(!portable)loadCierres(day);
    if(el("opAmm").open)loadAmm(day);
    if(!quiet)say("opStatus","Consultando el AMM…");
    let problem="No se pudo conectar con el servicio de Pulso.";
    const sent=Date.now();lastRefresh=sent;pending++;
    try{
      const res=await fetch(api+"/api/operacion/"+day,{cache:"no-store",signal:AbortSignal.timeout(65000)});
      if(!res.ok){
        problem=res.status===404?"El servicio de operación de Pulso no está disponible en esta dirección.":"El servicio de Pulso devolvió HTTP "+res.status+".";
        throw Error(problem);
      }
      if(!res.headers.get("content-type")?.includes("application/json")){
        problem="Esta dirección no devolvió datos de la API de Pulso.";
        throw Error(problem);
      }
      const value=await res.json();
      if(id!==serial)return;
      if(value.date!==day){problem="La respuesta de Pulso corresponde a otra jornada.";throw Error(problem);}
      // Los avisos del servicio no convierten una consulta en vivo en captura: solo lo conservado de antes.
      const messages=[...(value.warnings||[])], keep=[];
      for(const k of ["plan","scada"]){
        if(value[k]==null&&model?.[k]!=null){value[k]=model[k];value[k+"_at"]=model[k+"_at"]||model.queried;keep.push(k);messages.push("Se conserva la captura de "+(k==="plan"?"programa":"mediciones")+".");}
      }
      for(const m of freshMarks.values())if(m.day===day&&m.at>=sent)value.marks=(value.marks||[]).filter(v=>v.hour!==m.mark.hour||v.file!==m.mark.file).concat(m.mark);
      model=value;origin="service";kept=keep;live=Boolean(value.plan||value.scada);
      say("opStatus",messages.join(" · "));
    }catch(error){
      if(id!==serial)return;
      live=false;
      if(portable)serviceRequested=false;
      if(error.name==="TimeoutError")problem="Se agotó el tiempo de espera de la consulta.";
      say("opStatus",problem+" "+(model?.plan||model?.scada?"Se conservan los datos guardados de esta jornada.":"Sin datos guardados para esta jornada.")+(portable?" Para ver datos en vivo, inicia Pulso y abre http://localhost:8000.":""));
    }finally{pending--;}
    render();
  }
  // Refresco: fecha y hora del reloj común (si se sigue) y la jornada elegida.
  function tick(quiet){
    if(follow&&portable)clock=localClock();
    applyClock();
    refreshOp(quiet);
    if(!portable&&serviceRequested)syncClock().then(()=>{const k=applyClock();if(k===2)refreshOp();else render();});
  }
  function tab(operation){
    el("panel").hidden=operation;el("operacion").hidden=!operation;
    el("tabForecast").setAttribute("aria-pressed",String(!operation));el("tabOperation").setAttribute("aria-pressed",String(operation));
    document.querySelector(".nav").hidden=operation;el("mode").hidden=operation;
    if(!operation&&activeSource==="live")refreshLive(true);
    if(operation&&(!began||serviceRequested)){began=true;tick();}
    if(operation&&typeof stop==="function")stop();
  }
  // ---- contenedores nuevos: cinta de 24 horas y tarjeta de cierre (tras #opCards), panel del AMM (tras .opMerit)
  const strip=node("section",{id:"opStrip",class:"card opStrip","aria-labelledby":"opStripTitle"},
    node("div",{class:"opHead"},node("div",null,node("div",{class:"eyebrow",text:"CIERRE HORARIO"}),node("h2",{id:"opStripTitle",text:"Estado de las 24 horas"}),node("p",{id:"opFollowNote",class:"opCaption"})),
      node("button",{type:"button",class:"secondary",id:"opFollow",hidden:true,text:"Seguir la última hora cerrada"})),
    node("div",{id:"opHours",class:"opHours",role:"group","aria-label":"Horas de la jornada: elige una para ver sus cuadros y su cierre"}),
    node("p",{class:"opHoursLegend"},Object.keys(LABEL).map(s=>node("span",null,node("i",{class:"opHourChip","data-estado":s}),LABEL[s]+": "+MEANING[s]))),
    node("div",{id:"opCierre",class:"opCierre"}));
  el("opCards").after(strip);
  const amm=node("details",{id:"opAmm",class:"card opAmm"},node("summary",{text:"Recuperación del AMM · programas, redespachos, posdespacho y conciliación"+(portable?" · requiere el servicio de Pulso":"")}),node("div",{id:"opAmmBody"}));
  document.querySelector(".opMerit").after(amm);
  amm.addEventListener("toggle",()=>{if(amm.open)loadAmm(selected());});
  const caption=document.querySelector(".opMerit > .opCaption");
  if(caption)caption.textContent="¹ Diferencia de costo contra la unidad marcada, en US$/MWh. Pulsa Marcar en la fila de la unidad para asignar la UMD de esta hora; en una hora ya reportada se pide confirmación.";
  document.addEventListener("pulso-live-connected",()=>{serviceRequested=true;});
  const dates=Object.keys(sources).sort().reverse();
  el("opDate").value=!portable||sources[clock.dia_cerrada]?clock.dia_cerrada:(dates.find(d=>sources[d].scada?.some(r=>Number.isFinite(r?.real)))||clock.dia_cerrada);
  el("opDates").replaceChildren(...dates.map(d=>new Option(d,d)));
  el("opHour").replaceChildren(...Array.from({length:24},(_,h)=>new Option(label(h),h)));
  applyClock();el("opHour").value=String(hour);
  el("opHour").onchange=e=>setHour(e.target.value,true);el("opDate").onchange=()=>{follow=false;refreshOp();};
  el("opCover").onclick=e=>{const h=e.target.getAttribute("data-hour");if(h!==null)setHour(h,true);};
  el("opHours").onclick=e=>{const b=e.target.closest("button[data-hour]");if(b)setHour(b.getAttribute("data-hour"),true);};
  el("opFollow").onclick=()=>{follow=true;tick();};
  el("opScale").onchange=coverage;el("opFilter").oninput=renderUnits;
  el("opUnits").onclick=e=>{const b=e.target.closest("button.opPick");const row=b?.closest("tr[data-index]");if(row)selectUnit(Number(row.dataset.index));};
  el("tabOperation").onclick=()=>tab(true);el("tabForecast").onclick=()=>tab(false);
  if(portable)el("opRefresh").textContent="Consultar en vivo";
  el("opRefresh").onclick=()=>{serviceRequested=true;tick();};
  const due=()=>serviceRequested&&!pending&&Date.now()-lastRefresh>=60000&&(follow||isToday(selected()));
  setInterval(()=>{
    if(el("operacion").hidden||document.hidden)return;
    if(!serviceRequested){
      if(!follow)return;
      clock=localClock();const k=applyClock();
      if(k===2)refreshOp();else if(k)render();
      return;
    }
    if(due())tick(true);
  },15000);
  document.addEventListener("visibilitychange",()=>{if(!document.hidden&&!el("operacion").hidden&&due())tick(true);});
})();
