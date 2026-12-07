"use strict";
// Lecturas de detalle del Pronóstico (F6b). Todo es de solo lectura: nada de aquí cambia la curva oficial, los
// cierres, las alertas ni los reportes. Usa lo que app.js y next.js ya exponen (data, cut, render, hourLabel…) y
// tres rutas del servicio: /api/modelos/banda, /api/modelos/desempeno y /api/desvios/mapa. La franja de estado
// suma /api/amm/estado y /api/modelos/deriva. En la copia portátil (file:) no hay servicio: quedan el umbral de la
// vista y los botones de las curvas, que no lo necesitan. El texto del servidor entra con textContent.
(()=>{
  const el=id=>document.getElementById(id);
  const portable=location.protocol==="file:";
  const SVG="http://www.w3.org/2000/svg";
  const node=(tag,cls,text)=>{const e=document.createElement(tag);if(cls)e.className=cls;if(text!=null)e.textContent=text;return e;};
  const shape=(tag,attrs)=>{const e=document.createElementNS(SVG,tag);for(const [k,v] of Object.entries(attrs))e.setAttribute(k,v);return e;};
  const num=(n,d=1,fixed=false)=>Number.isFinite(n)?n.toLocaleString("es-GT",{maximumFractionDigits:d,minimumFractionDigits:fixed?d:0}):"—";
  const signedNum=(n,d=1)=>Number.isFinite(n)?(n>0?"+":n<0?"−":"")+num(Math.abs(n),d,true):"—";
  const clock=stamp=>String(stamp||"").slice(11,16);
  // Mejor valor de una columna: «mejor» lo define cada métrica con score (menor es mejor). Marca los empates; sin al menos dos valores, o si todos empatan, no marca nada.
  const bestOf=(values,score)=>{const s=values.map(v=>Number.isFinite(v)?Math.round(score(v)*100)/100:NaN), f=s.filter(Number.isFinite), m=Math.min(...f);return new Set(f.length<2||f.every(x=>x===m)?[]:s.flatMap((x,i)=>x===m?[i]:[]));};
  const pill=(text,why)=>{const s=node("span","bestPill",text);s.title=why;s.append(node("span","srOnly"," (mejor)"));return s;};
  async function getData(url){
    try{const r=await fetch(url,{cache:"no-store",signal:AbortSignal.timeout(30000)});return r.ok?await r.json():null;}catch{return null;}
  }

  // ---- 5 · Umbral de la vista: resalta horas con otro porcentaje; la alerta oficial sigue en 5 %
  el("viewThreshold").onchange=e=>{window.PULSO_UMBRAL=Number(e.target.value);render();drawHeat();};

  // ---- 2 · Banda de incertidumbre del pronóstico oficial
  let band=null;
  function applyBand(){
    window.PULSO_BANDA=band&&el("bandToggle").checked?band:null;
    el("bandKey").hidden=!window.PULSO_BANDA;
    render();
  }
  async function loadBand(){
    const b=await getData("/api/modelos/banda");
    if(!b?.disponible||!b.hoy)return;
    band=b;
    const pct=v=>Number.isFinite(v)?Math.round(v*100)+" %":"—", c=b.cobertura_prueba||{};
    el("bandCaption").textContent="Banda del 80 %: entre los percentiles 10 y 90 del error de "+b.modelo+" para cada horizonte, calibrada con la validación ("+b.calibracion.desde+" a "+b.calibracion.hasta_exclusivo+", sin incluir este último día). En la prueba de noviembre contuvo el "+pct(c.hoy?.cobertura)+" de los reales de hoy y el "+pct(c.manana?.cobertura)+" de los de mañana con programa. Describe el error histórico; no es un intervalo garantizado.";
    el("bandLabel").hidden=el("bandCaption").hidden=false;
    applyBand();
  }
  el("bandToggle").onchange=applyBand;

  // ---- 7 · Preguntar al asistente por una hora: llena la pregunta y abre la pestaña; no la envía
  function fillAsk(){
    const hours=(data.readings||[]).map((r,h)=>Number.isFinite(r?.actual)?h:null).filter(h=>h!=null);
    const box=el("askBox");
    box.hidden=portable||data.source!=="amm"||!hours.length;
    if(box.hidden)return;
    const sel=el("askHour"), key=data.date+":"+hours.join(",");
    if(sel.dataset.key===key)return;
    const keep=sel.dataset.key?.startsWith(data.date+":")?sel.value:"";
    sel.replaceChildren(...hours.map(h=>new Option(hourLabel(h),String(h))));
    sel.dataset.key=key;
    sel.value=hours.includes(Number(keep))&&keep!==""?keep:String(hours.at(-1));
  }
  el("askButton").onclick=()=>{
    const h=Number(el("askHour").value), q=el("aiQuestion");
    q.value="¿Cuál fue la demanda real y cuánto se desvió frente al programa en la hora "+(h+1)+" del "+data.date+"?";
    q.dispatchEvent(new Event("input",{bubbles:true}));
    el("tabAssistant").click();
    q.focus();
  };
  // Un punto de la gráfica de hoy elige su hora en el selector («… · Hora 10 · 09:00–10:00 GT · …»).
  el("plot").addEventListener("click",e=>{
    const text=e.target.closest?.("circle")?.querySelector("title")?.textContent||"", m=/ · Hora (\d+) · /.exec(text);
    if(!m||text.includes("día anterior"))return;
    const sel=el("askHour"), v=String(Number(m[1])-1);
    if([...sel.options].some(o=>o.value===v))sel.value=v;
  });

  // ---- 8 · Franja de estado del sistema (solo en la jornada de hoy con el servicio conectado)
  let recovery=null, drift=null, healthAt=0;
  function chip(title,value,detail,warn){
    const c=node("div","healthChip"+(warn?" warn":""));
    c.append(node("small",null,title),node("b",null,value));
    if(detail)c.append(node("span",null,detail));
    return c;
  }
  function drawHealth(){
    const box=el("health"), live=activeSource==="live"&&data.source==="amm"&&data.connection==="connected";
    if(portable||!live){box.hidden=true;return;}
    const keys=Object.keys(data.cierres||{}).map(Number).sort((a,b)=>a-b), c=keys.length?data.cierres[keys.at(-1)]:null;
    const chips=[chip("Último cierre",c?hourLabel(c.hora):"Sin cierres hoy",
      c?"Congelado "+clock(c.congelado)+" GT · "+(c.reportado?"reporte "+clock(c.reporte_creado)+" GT":"reporte pendiente"):"El cierre de cada hora llega unos minutos después de que termina",c&&!c.reportado)];
    chips.push(chip("Programa de hoy",data.today_version||"Pendiente",
      c?"Al cierre: "+[c.archivo,c.version!=null?"v"+c.version:""].filter(Boolean).join(" · ")+(c.revisado?" · el AMM lo revisó después":""):"",!data.today_version));
    if(recovery)chips.push(chip("Recuperación del AMM",recovery.activo?"Activa":"Detenida",
      Object.entries(recovery.resumen||{}).map(([k,n])=>k+": "+n).join(" · ")+(recovery.consultado?" · consultado "+clock(recovery.consultado)+" GT":""),!recovery.activo));
    if(drift?.ventana){
      const done=drift.resumen?.dias_completos??0, total=drift.ventana.dias;
      chips.push(chip("Deriva del pronóstico · informativo",drift.alarma?"Con aviso":"Sin aviso",
        done+" de "+total+" días completos"+(drift.alarma&&drift.motivos?.length?" · "+drift.motivos[0]:done<total?" · solo se evalúa con la ventana completa":""),drift.alarma));
    }
    box.replaceChildren(...chips);box.hidden=false;
  }
  async function loadHealth(){
    if(portable||Date.now()-healthAt<60000)return;
    healthAt=Date.now();
    [recovery,drift]=await Promise.all([getData("/api/amm/estado"),getData("/api/modelos/deriva")]);
    drawHealth();
  }

  // ---- 1 · Desempeño en vivo de los modelos frente a la curva oficial
  let perfAt=0;
  function criterionBox(m,minDays,minCuts){
    const k=m.criterio, box=node("div","perfCriterion");
    box.append(node("h3",null,"Criterio para proponer a "+m.nombre+" como curva oficial"));
    const bar=document.createElement("progress");
    bar.max=k.minimo_jornadas||minDays;bar.value=Math.min(k.jornadas_completas,bar.max);
    bar.setAttribute("aria-label","Jornadas completas en vivo");
    box.append(bar,node("p",null,k.jornadas_completas+" de "+(k.minimo_jornadas||minDays)+" jornadas completas en vivo (una jornada cuenta con "+(k.minimo_cortes_por_jornada||minCuts)+" cortes o más)."));
    const list=node("ul"), p=k.dm_p_unilateral_hoy, dif=k.diferencia_mw?.hoy, worse=k.escenarios_peores_por_mas_de_1_mw||[];
    list.append(node("li",null,"Menos error que la oficial en «resto de hoy» con p < "+k.alfa+": "+(p==null?"todavía no hay jornadas suficientes para la prueba.":"diferencia "+signedNum(dif,2)+" MW, p = "+num(p,4)+".")));
    list.append(node("li",null,"Ningún escenario peor por más de 1 MW: "+(k.jornadas_completas?(worse.length?"no se cumple.":"se cumple."):"sin jornadas completas todavía.")));
    box.append(list,node("p","perfVerdict"+(k.cumple?" ok":""),k.cumple?"Cumple el criterio: ya se puede proponer al equipo. La promoción la decide una persona.":"Aún no cumple: sigue como "+m.papel+"."));
    return box;
  }
  async function loadPerf(force){
    if(portable||(!force&&Date.now()-perfAt<300000))return;
    perfAt=Date.now();
    const d=await getData("/api/modelos/desempeno");
    if(!d?.modelos?.length)return;
    const scopes=Object.entries(d.escenarios||{}), days=d.jornadas_en_vivo||[];
    el("perfNote").textContent=(days.length?days.length+(days.length>1?" jornadas en vivo, del "+days[0]+" al "+days.at(-1):" jornada en vivo, "+days[0]):"Todavía no hay jornadas en vivo")
      +". Cada modelo se mide contra "+d.oficial+" (la curva oficial) en las mismas horas ya cerradas. Una diferencia negativa es menos error que la oficial. Es evidencia para decidir: nada se promueve solo.";
    el("perfHeader").replaceChildren(...["Modelo","Papel",...scopes.map(s=>s[1])].map(t=>node("th",null,t)));
    // Por escenario gana la diferencia más baja. La oficial entra como referencia (0): si ningún modelo la mejora, la píldora es suya.
    const why="Menor error del escenario frente a la curva oficial, en las mismas horas cerradas";
    const best=Object.fromEntries(scopes.map(([key])=>{
      const diffs=d.modelos.map(m=>m.acumulado?.[key]?.n?m.acumulado[key].diferencia_mw:NaN);
      return [key,bestOf([diffs.some(Number.isFinite)?0:NaN,...diffs],v=>v)];
    }));
    const official=node("tr");
    official.append(node("td",null,d.oficial),node("td",null,"curva oficial"));
    for(const [key] of scopes){
      const td=node("td"), b=node("b"), measured=d.modelos.some(m=>m.acumulado?.[key]?.n), wins=best[key].has(0);
      if(!measured)td.textContent="Sin horas cerradas";
      else{
        wins?b.append(pill("Referencia",why)):b.textContent="Referencia";
        td.append(b,node("small",null,wins?"Ningún modelo tuvo menos error":"Cada modelo se mide contra ella"));
      }
      official.append(td);
    }
    el("perfRows").replaceChildren(official,...d.modelos.map((m,i)=>{
      const tr=node("tr");
      tr.append(node("td",null,m.nombre),node("td",null,m.papel));
      for(const [key] of scopes){
        const a=m.acumulado?.[key], td=node("td");
        if(!a?.n)td.textContent="Sin horas cerradas";
        else{
          const b=node("b"), text=signedNum(a.diferencia_mw,2)+" MW";
          best[key].has(i+1)?b.append(pill(text,why)):b.textContent=text;
          td.className=a.diferencia_mw<0?"perfBetter":a.diferencia_mw>0?"perfWorse":"";
          td.append(b,node("small",null,"MAE "+num(a.mae_modelo_mw,2,true)+" frente a "+num(a.mae_oficial_mw,2,true)+" MW · "+a.n+" pares"));
        }
        tr.append(td);
      }
      return tr;
    }));
    el("perfCriteria").replaceChildren(...d.modelos.filter(m=>m.criterio).map(m=>criterionBox(m,d.minimo_jornadas,d.minimo_cortes_por_jornada)));
    el("performance").hidden=false;
  }

  // ---- 3 · Mapa de calor día × hora del desvío real frente al programa
  // Escala divergente por tramos: azul = real por debajo del programa, rojo = por encima, gris = casi sin desvío.
  const EDGES=[1,3,5,8], NEUTRAL="#efefef";
  const BELOW=["#cfe0f1","#9cc0e3","#5f97cf","#2a6aae"], ABOVE=["#f6d3cb","#eda594","#dc6f5a","#b93a2a"];
  const tone=v=>{const a=Math.abs(v), i=EDGES.findLastIndex(e=>a>=e);return i<0?NEUTRAL:(v<0?BELOW:ABOVE)[i];};
  let heat=null, heatAt=0;
  function drawLegend(){
    const names=["menos de 1 %","1 a 3 %","3 a 5 %","5 a 8 %","más de 8 %"], box=el("heatLegend"), item=(color,text)=>{
      const s=node("span");const i=node("i");i.setAttribute("style","background:"+color);s.append(i,text);return s;};
    box.replaceChildren(node("b",null,"Real por debajo del programa"),...BELOW.slice().reverse().map((c,i)=>item(c,names[4-i])),item(NEUTRAL,names[0]),
      ...ABOVE.map((c,i)=>item(c,names[i+1])),node("b",null,"Real por encima"),
      (()=>{const s=node("span");s.append(node("i","heatMark"),"supera el umbral de la vista (±"+viewPct()+" %)");return s;})());
  }
  function drawHeat(){
    if(!heat?.dias?.length)return;
    const days=heat.dias.slice().reverse(), p=viewPct();
    const left=118, right=64, top=22, w=(1060-left-right)/24, rowH=20, gap=2, bodyH=days.length*rowH, height=top+bodyH+10+rowH+8;
    const svg=shape("svg",{viewBox:"0 0 1060 "+height,role:"img","aria-label":"Desvío real frente al programa por día y hora, del "+heat.desde+" al "+heat.hasta+". Los valores por hora están en la tabla de abajo."});
    for(let h=0;h<24;h++)svg.append(Object.assign(shape("text",{x:left+w*(h+.5),y:14,"text-anchor":"middle","font-size":11,fill:"#55716e"}),{textContent:String(h+1)}));
    const sums=Array.from({length:24},()=>({n:0,sum:0,abs:0,over:0}));
    days.forEach((d,i)=>{
      const y=top+i*rowH, label=shape("text",{x:left-8,y:y+rowH/2+4,"text-anchor":"end","font-size":11,fill:"#142e39"});
      label.textContent=d.dia_semana.slice(0,3)+" "+d.dia.slice(8)+"/"+d.dia.slice(5,7);
      svg.append(label,Object.assign(shape("text",{x:1060-right+8,y:y+rowH/2+4,"font-size":10,fill:"#55716e"}),{textContent:d.fuente}));
      for(let h=0;h<24;h++){
        const v=d.desvio_pct[h], x=left+w*h;
        if(!Number.isFinite(v)){svg.append(shape("rect",{x:x+gap/2,y:y+gap/2,width:w-gap,height:rowH-gap,rx:2,fill:"none",stroke:"#dce5df","stroke-dasharray":"2 3"}));continue;}
        const s=sums[h], marked=over(d.real[h],d.programa[h],p);
        s.n++;s.sum+=v;s.abs+=Math.abs(v);s.over+=marked?1:0;
        const cell=shape("rect",{class:"heatCell",x:x+gap/2,y:y+gap/2,width:w-gap,height:rowH-gap,rx:2,fill:tone(v)});
        if(marked){cell.setAttribute("stroke","#142e39");cell.setAttribute("stroke-width","1.5");}
        const tip=shape("title",{});
        tip.textContent=d.dia+" · "+hourLabel(h)+" GT · "+signedNum(v,2)+" % · real "+num(d.real[h])+" MW · programa "+num(d.programa[h])+" MW · "+(d.cerrada[h]?"programa al cierre"+(d.alerta[h]?" · alerta oficial":""):"histórico");
        cell.append(tip);svg.append(cell);
      }
    });
    const y=top+bodyH+10;
    svg.append(Object.assign(shape("text",{x:left-8,y:y+rowH/2+4,"text-anchor":"end","font-size":11,"font-weight":650,fill:"#142e39"}),{textContent:"Media"}));
    sums.forEach((s,h)=>{
      if(!s.n)return;
      const mean=s.sum/s.n, cell=shape("rect",{class:"heatCell",x:left+w*h+gap/2,y:y+gap/2,width:w-gap,height:rowH-gap,rx:2,fill:tone(mean)}), tip=shape("title",{});
      tip.textContent="Media de "+s.n+" días · "+hourLabel(h)+" GT · "+signedNum(mean,2)+" %";
      cell.append(tip);svg.append(cell);
    });
    el("heatPlot").replaceChildren(svg);
    // Mejor hora de cada columna: desvío medio más cercano a cero, desvío absoluto medio más bajo y menos horas sobre el umbral.
    const col=f=>sums.map(s=>s.n?f(s):NaN);
    const marks=[[bestOf(col(s=>s.sum/s.n),Math.abs),"Desvío medio más cercano a cero"],[bestOf(col(s=>s.abs/s.n),v=>v),"Desvío absoluto medio más bajo"],[bestOf(col(s=>s.over),v=>v),"Menos horas sobre el umbral de la vista"]];
    el("heatRows").replaceChildren(...sums.map((s,h)=>{
      const tr=node("tr"), texts=[s.n?signedNum(s.sum/s.n,2)+" %":"—",s.n?num(s.abs/s.n,2,true)+" %":"—",s.n?String(s.over):"—"];
      tr.append(node("td",null,hourLabel(h)),...texts.map((t,k)=>{const td=node("td");marks[k][0].has(h)?td.append(pill(t,marks[k][1])):td.textContent=t;return td;}),node("td",null,String(s.n)));
      return tr;
    }));
    el("heatNote").textContent="Del "+heat.desde+" al "+heat.hasta+", con el día más reciente arriba. Cada celda es el desvío de la demanda real frente al programa en esa hora; las columnas son las horas del AMM (1 a 24).";
    el("heatCaption").textContent=heat.nota||"";
    drawLegend();
    el("heatmap").hidden=false;
  }
  async function loadHeat(force){
    if(portable||(!force&&Date.now()-heatAt<300000))return;
    heatAt=Date.now();
    const d=await getData("/api/desvios/mapa?dias="+encodeURIComponent(el("heatDays").value));
    if(d?.dias){heat=d;drawHeat();}
  }
  el("heatDays").onchange=()=>loadHeat(true);

  // app.js avisa cada vez que repinta; al conectar con el servicio se refrescan las lecturas que cambian con cada cierre.
  document.addEventListener("pulso-render",()=>{fillAsk();drawHealth();});
  document.addEventListener("pulso-live-connected",()=>{loadHealth();loadPerf();loadHeat();});
  fillAsk();drawHealth();
  if(!portable){loadBand();loadHealth();loadPerf(true);loadHeat(true);}
})();
