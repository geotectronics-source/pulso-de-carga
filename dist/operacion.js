(() => {
  "use strict";
  const el=id=>document.getElementById(id);
  const sources=window.OP_SNAPSHOTS||{};
  const file=location.protocol==="file:";
  const portable=file||document.documentElement.dataset.pulsoPortable==="true";
  const sessionMarks=new Map(), temporaryMarks=new Set();
  const api=file?"http://127.0.0.1:8000":"";
  const today=()=>new Intl.DateTimeFormat("sv-SE",{timeZone:"America/Guatemala"}).format(new Date());
  const hh=n=>String(n).padStart(2,"0");
  const span=h=>hh(h)+":00–"+hh(h+1)+":00";
  const nf=new Intl.NumberFormat("es-GT",{maximumFractionDigits:1,minimumFractionDigits:1});
  const fmt=n=>Number.isFinite(n)?nf.format(n):"—";
  const esc=s=>String(s??"").replace(/[&<>"']/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
  const palette=[
    ["vapor","Turbinas de vapor","#eac62f"],["geo","Geotérmica","#02a6bf"],["viento","Eólica","#7999a1"],
    ["solar","Fotovoltaica","#c54450"],["hidro","Hidroeléctrica","#387cbd"],["gas","Turbinas de gas","#9864bd"],
    ["motores","Motores reciprocantes","#dc8036"],["inter","Interconexión","#79b946"]
  ];
  const tech=palette.slice(0,7);
  let markWrites=Promise.resolve();
  let serviceRequested=!portable;
  let model=null, hour=0, serial=0, live=false, refreshed="", began=false;
  const selected=()=>el("opDate").value;
  const selectedGroup=()=>model?.plan?.groups.find(g=>g.start<=hour&&hour<=g.end);
  const at=t=>t?t.slice(0,16).replace("T"," ")+" GT":"";
  function setHour(h){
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
    el("opMixTitle").textContent="Mix de la hora "+hh(hour)+" por tecnología";
    const sorted=[...tech].sort((a,b)=>(row?.[b[0]]??-1)-(row?.[a[0]]??-1));
    const max=Math.max(1,...sorted.map(([k])=>row?.[k]??0));
    el("opMix").innerHTML=!row||!Number.isFinite(row.real)?'<p class="opEmpty">Pendiente de medición para esta hora.</p>':sorted.map(([k,label,color])=>{
      const value=row[k];
      return '<div class="opBarRow"><div>'+label+'</div><div class="opTrack"><i style="width:'+100*(value||0)/max+'%;background:'+color+'"></i></div><strong>'+fmt(value)+'</strong><small>'+fmt(total>0&&Number.isFinite(value)?100*value/total:null)+' %</small></div>';
    }).join("");
  }
  function coverage(){
    const pct=el("opScale").value==="%";
    const rows=Array.from({length:24},(_,h)=>model?.scada?.[h]||{});
    const valid=rows.map(r=>Number.isFinite(r.real)&&palette.every(([k])=>Number.isFinite(r[k])));
    const pos=rows.map((r,h)=>valid[h]?palette.reduce((s,[k])=>s+Math.max(0,r[k]),0):0);
    const prog=rows.map((r,h)=>model?.plan?.hours[h]?.local??r.programada);
    const min=Math.min(0,...rows.map((r,h)=>valid[h]?(pct&&pos[h]?100*Math.min(0,r.inter)/pos[h]:Math.min(0,r.inter)):0));
    const step=pct?25:500, low=Math.floor(min/step)*step;
    const high=pct?100:Math.max(step,Math.ceil(Math.max(...pos,...prog.filter(Number.isFinite),...rows.map(r=>r.real||0))/step)*step);
    const x=h=>60+h*680/24,y=v=>214-(v-low)*180/(high-low);
    let svg='<svg viewBox="0 0 755 248" role="img" aria-label="Cubrimiento horario de la demanda en '+(pct?'porcentaje':'megavatios')+'">';
    for(let v=low;v<=high;v+=step)svg+='<path d="M60 '+y(v)+' H740" stroke="#cedbd9"/><text x="51" y="'+(y(v)+4)+'" text-anchor="end">'+v+'</text>';
    for(let h=0;h<=24;h+=3)svg+='<text x="'+x(h)+'" y="237" text-anchor="middle">'+hh(h)+'</text>';
    // Anchor hourly averages at the interval centers. All stacked boundaries use
    // the same interpolation weights to preserve their ordering between samples.
    function boundary(values,first,last,direction,command){
      const edge=direction===1?first:last+1;
      let h=direction===1?first:last;
      let path=command+x(edge)+" "+y(values[h])+" L"+x(h+.5)+" "+y(values[h]);
      while(h!==(direction===1?last:first)){
        const next=h+direction;
        path+=" C"+x(h+.5+direction/3)+" "+y(values[h])+" "+x(next+.5-direction/3)+" "+y(values[next])+" "+x(next+.5)+" "+y(values[next]);
        h=next;
      }
      return path+" L"+x(direction===1?last+1:first)+" "+y(values[h]);
    }
    function smoothPath(top,bottom){
      let path="";
      for(let h=0;h<24;h++){
        if(!Number.isFinite(top[h]))continue;
        const first=h;
        while(h+1<24&&Number.isFinite(top[h+1]))h++;
        path+=boundary(top,first,h,1," M");
        if(bottom)path+=boundary(bottom,first,h,-1," L")+" Z";
      }
      return path;
    }
    function line(vals,color,dash){
      return '<path d="'+smoothPath(vals)+'" fill="none" stroke="'+color+'" stroke-width="2.5" stroke-dasharray="'+dash+'"/>';
    }
    const level=Array(24).fill(0);
    palette.forEach(([k,,color])=>{
      const upper=[],lower=[],negative=[];
      for(let h=0;h<24;h++){
        if(!valid[h]||(pct&&!pos[h])){upper.push(null);lower.push(null);negative.push(null);continue;}
        const v=pct?100*rows[h][k]/pos[h]:rows[h][k];
        lower.push(level[h]);level[h]+=Math.max(0,v);upper.push(level[h]);
        negative.push(Math.min(0,v));
      }
      svg+='<path d="'+smoothPath(upper,lower)+'" fill="'+color+'"/>';
      if(negative.some(v=>v<0))svg+='<path d="'+smoothPath(negative,Array(24).fill(0))+'" fill="'+color+'"/>';
    });
    if(!pct)svg+=line(prog,"#172e39","6 4")+line(rows.map(r=>r.real),"#8b2456","");
    svg+='<rect x="'+x(hour)+'" y="32" width="'+(680/24)+'" height="182" fill="#21333c" fill-opacity=".06" stroke="#40595a" stroke-dasharray="3 3"/>';
    rows.forEach((r,h)=>{svg+='<rect data-hour="'+h+'" x="'+x(h)+'" y="30" width="'+(680/24)+'" height="185" fill="transparent"><title>'+span(h)+' GT · DEM SNI '+fmt(r.real)+' MW · Interconexión '+fmt(r.inter)+' MW</title></rect>';});
    el("opCover").innerHTML=svg+"</svg>";
    const legend=pct?palette:[...palette,["","DEM SNI","#8b2456"],["","DEM Local programada","#172e39"]];
    el("opLegend").innerHTML=legend.map(([,label,color])=>'<span><i style="background:'+color+'"></i>'+label+'</span>').join("")+
      (pct?'<small>Porcentaje sobre los aportes positivos de cada hora.</small>':"");
  }
  function renderUnits(){
    const group=selectedGroup(), mark=currentMark();
    el("opGroup").textContent=group?group.label+" · "+hh(group.start)+":00–"+hh(group.end)+":59":"Lista de mérito pendiente";
    el("opFile").textContent=model?.plan?model.plan.file+" · "+(group?.units.length??0)+" unidades · LDM":"Sin programa para la fecha seleccionada.";
    const picked=mark&&group?.units[mark.position-1];
    const unit=picked&&picked[0]===mark.nemo?picked:null;
    el("opUmdValue").textContent=unit?unit[0]:"Pendiente";
    el("opUmdPlant").textContent=unit?unit[1]:"Sin unidad marcada";
    el("opUmdCost").textContent=unit?"Costo "+unit[3].toFixed(2)+" US$/MWh":"";
    const storageNote=temporaryMarks.has(key())?" · Solo en esta sesión (almacenamiento bloqueado)":portable?" · Marcas locales del navegador":"";
    el("opMark").textContent="Hora "+hh(hour)+" · "+(picked&&picked[0]===mark.nemo?"UMD #"+mark.position+" · "+mark.nemo+" · "+picked[1]+" · "+fmt(picked[2])+" MW · "+picked[3].toFixed(2)+" US$/MWh · "+at(mark.marked):"UMD pendiente de selección")+storageNote;
    const q=el("opFilter").value.trim().toLocaleLowerCase(), markedCost=group?.units[mark?.position-1]?.[3];
    el("opUnits").innerHTML=(group?.units||[]).map(([n,name,p,c],i)=>{
      if(q&&!(n+" "+name).toLocaleLowerCase().includes(q))return "";
      const active=mark?.position===i+1&&mark.nemo===n;
      return '<tr data-index="'+i+'" class="'+(active?"opPicked":"")+'"><td>'+(i+1)+'</td><td><b>'+esc(n)+'</b><small>'+esc(name)+'</small></td><td>'+fmt(p)+'</td><td>'+c.toFixed(2)+'</td><td>'+(Number.isFinite(markedCost)?(c-markedCost).toFixed(2):"—")+'</td><td><button type="button" class="opPick" aria-label="Marcar '+esc(n)+' como UMD" aria-pressed="'+active+'">'+(active?"✓ UMD":"Marcar")+'</button></td></tr>';
    }).join("")||'<tr><td colspan="6">Sin unidades para mostrar.</td></tr>';
  }
  async function selectUnit(i){
    const g=selectedGroup();
    if(!g?.units[i])return;
    const d=selected(), h=hour;
    const choice={nemo:g.units[i][0],position:i+1,file:model.plan.file};
    try{
      if(portable){
        const mark={...choice,hour:h,marked:new Date(Date.now()-6*3600000).toISOString().slice(0,19)+"-06:00"};
        const id=key();
        sessionMarks.set(id,mark);
        try{localStorage.setItem(id,JSON.stringify(mark));temporaryMarks.delete(id);}catch{temporaryMarks.add(id);}
      }else{
        el("opMark").textContent="Guardando la UMD…";
        const write=markWrites.then(async()=>{
          const res=await fetch(api+"/api/operacion/"+d+"/umd/"+h,{method:"PUT",headers:{"Content-Type":"application/json"},body:JSON.stringify(choice)});
          if(!res.ok)throw Error("Actualiza el programa y vuelve a seleccionar.");
          return res.json();
        });
        markWrites=write.catch(()=>{});
        const mark=await write;
        if(d!==selected())return;
        model.marks=(model.marks||[]).filter(v=>v.hour!==h||v.file!==choice.file).concat(mark);
      }
      renderUnits();
    }catch(e){if(d===selected()&&h===hour)el("opMark").textContent="No se guardó la UMD. "+e.message;}
  }
  function render(){
    const row=model?.scada?.[hour]||{}, plan=model?.plan?.hours?.[hour]||{};
    const total=sum(row,tech);
    const cards=[
      ["Demanda local observada",row.real,"DEM SNI · AMM"],
      ["Demanda Programada",plan.local,"PROGRAMA · DEM/Local"],
      ["Generación nacional",total,"Suma de 7 tecnologías"],
      ["Interconexión observada",row.inter,"INTERCONEXIÓN · AMM"],
      ["SER-I programado",plan.ser,"Programa diario"],
      ["MEX-I programado",plan.mex,"Programa diario"]
    ];
    const hasPrice=Number.isFinite(plan.poe);
    el("opCards").innerHTML=cards.map(([k,v,s])=>'<article><span>'+k+'</span><strong>'+fmt(v)+' <small>MW</small></strong><small>'+s+'</small></article>').join("")+
      '<article><span>Última máquina despachada</span><strong id="opUmdValue"></strong><small id="opUmdPlant"></small><small id="opUmdCost"></small></article>'+
      '<article><span>POE programado</span><strong id="opPoeValue">'+(hasPrice?plan.poe.toFixed(2)+' <small>US$/MWh</small>':'—')+'</strong><small>'+(hasPrice?esc(plan.poe_plant||"Hoja POE"):"Sin dato en el programa")+'</small></article>';
    el("opUpdated").textContent=span(hour)+" GT"+(model?" · "+(live?"Consulta AMM":"Captura AMM")+" · Mediciones: "+(model.scada?at(model.scada_at||model.queried):"pendientes")+" · Programa: "+(model.plan?at(model.plan_at||model.queried):"pendiente"):"");
    mix(row,total);coverage();renderUnits();
  }
  async function refreshOp(){
    const day=selected(), id=++serial;
    if(!day)return;
    if(model?.date!==day){model=sources[day]||null;live=false;el("opFilter").value="";}
    render();
    if(!serviceRequested){
      el("opStatus").textContent=model?.plan||model?.scada?"Modo demostración · Datos de la captura guardada para esta jornada.":"Sin captura para esta jornada. Fechas disponibles: "+dates.join(", ")+".";
      return;
    }
    el("opStatus").textContent="Consultando el AMM…";
    let problem="No se pudo conectar con el servicio de Pulso.";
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
      const messages=[...(value.warnings||[])];
      for(const k of ["plan","scada"]){
        if(value[k]==null&&model?.[k]!=null){value[k]=model[k];value[k+"_at"]=model[k+"_at"]||model.queried;messages.push("Se conserva la captura de "+(k==="plan"?"programa":"mediciones")+".");}
      }
      model=value;live=Boolean((value.plan||value.scada)&&!messages.length);
      el("opStatus").textContent=messages.join(" · ");
    }catch(error){
      if(id!==serial)return;
      live=false;
      if(portable)serviceRequested=false;
      if(error.name==="TimeoutError")problem="Se agotó el tiempo de espera de la consulta.";
      el("opStatus").textContent=problem+" "+(model?.plan||model?.scada?"Se conservan los datos guardados de esta jornada.":"Sin datos guardados para esta jornada.")+(portable?" Para ver datos en vivo, inicia Pulso y abre http://localhost:8000.":"");
    }
    render();
  }
  function tab(operation){
    el("panel").hidden=operation;el("operacion").hidden=!operation;
    el("tabForecast").setAttribute("aria-pressed",String(!operation));el("tabOperation").setAttribute("aria-pressed",String(operation));
    document.querySelector(".nav").hidden=operation;el("mode").hidden=operation;
    if(!operation&&activeSource==="live")refreshLive(true);
    if(operation&&(!began||serviceRequested)){began=true;refreshOp();}
    if(operation&&typeof stop==="function")stop();
  }
  document.addEventListener("pulso-live-connected",()=>{serviceRequested=true;});
  const initial=today();
  const dates=Object.keys(sources).sort().reverse();
  el("opDate").value=portable&&!sources[initial]?(dates.find(d=>sources[d].scada?.some(r=>Number.isFinite(r.real)))||initial):initial;
  el("opDates").replaceChildren(...dates.map(d=>new Option(d,d)));
  el("opHour").replaceChildren(...Array.from({length:24},(_,h)=>new Option(span(h),h)));
  el("opHour").onchange=e=>setHour(e.target.value);el("opDate").onchange=refreshOp;
  el("opCover").onclick=e=>{const h=e.target.getAttribute("data-hour");if(h!==null)setHour(h);};
  el("opScale").onchange=coverage;el("opFilter").oninput=renderUnits;
  el("opUnits").onclick=e=>{const row=e.target.closest("tr[data-index]");if(row)selectUnit(Number(row.dataset.index));};
  el("tabOperation").onclick=()=>tab(true);el("tabForecast").onclick=()=>tab(false);
  if(portable)el("opRefresh").textContent="Consultar en vivo";
  el("opRefresh").onclick=()=>{serviceRequested=true;refreshOp();};
  setInterval(()=>{
    if(!serviceRequested||el("operacion").hidden||selected()!==today())return;
    const now=new Date(),bucket=Math.floor((now.getTime()-5*60000)/3600000);
    if(refreshed===""){refreshed=bucket;return;}
    if(refreshed!==bucket){refreshed=bucket;refreshOp();}
  },15000);
})();
