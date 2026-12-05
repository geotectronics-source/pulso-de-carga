(() => {
  "use strict";
  // Pestaña «Asistente»: consulta gerencial de solo lectura contra POST /api/asistente (asistente.py).
  // Todo texto del servidor o del modelo se pinta con textContent, nunca como HTML.
  const el=id=>document.getElementById(id);
  const main=el("asistente"),tabA=el("tabAssistant");
  if(!main||!tabA)return;
  const portable=location.protocol==="file:"||document.documentElement.dataset.pulsoPortable==="true";
  const MAX=500,TIMEOUT=120000,TOKEN="pulso.asistente.token";
  const nf=new Intl.NumberFormat("es-GT",{maximumFractionDigits:1});
  const cf=new Intl.NumberFormat("es-GT",{maximumSignificantDigits:3});
  const gtDay=()=>new Intl.DateTimeFormat("sv-SE",{timeZone:"America/Guatemala"}).format(new Date());
  const gtTime=()=>new Intl.DateTimeFormat("es-GT",{timeZone:"America/Guatemala",hour:"2-digit",minute:"2-digit",hourCycle:"h23"}).format(new Date());
  const MODOS={real:"Real",simulado:"Simulado",plantilla:"Plantilla"};
  const q=el("aiQuestion"),send=el("aiSend"),form=el("aiForm"),conv=el("aiConversation"),tokenBox=el("aiTokenBox"),tokenIn=el("aiToken");
  let busy=false,opened=false,statusAsked=false;
  const node=(tag,cls,text)=>{const n=document.createElement(tag);if(cls)n.className=cls;if(text!=null)n.textContent=String(text);return n;};
  const say=t=>{el("aiStatus").textContent=t||"";};

  // ---- token opcional (X-Pulso-Token): solo en sessionStorage (no persiste al cerrar la pestaña) y nunca en la URL
  const getToken=()=>{try{return sessionStorage.getItem(TOKEN)||"";}catch{return tokenIn.value.trim();}};
  const setToken=v=>{try{v?sessionStorage.setItem(TOKEN,v):sessionStorage.removeItem(TOKEN);}catch{}};
  const askToken=(focus)=>{tokenBox.hidden=false;if(focus)tokenIn.focus();};
  tokenIn.value=getToken();if(tokenIn.value)tokenBox.hidden=false;
  tokenIn.addEventListener("input",()=>setToken(tokenIn.value.trim()));
  function headers(json){
    const h={Accept:"application/json"};
    if(json)h["Content-Type"]="application/json";
    const t=getToken()||tokenIn.value.trim();
    if(t)h["X-Pulso-Token"]=t;
    return h;
  }
  async function readJson(res){
    if(!res.headers.get("content-type")?.includes("application/json"))return null;
    try{return await res.json();}catch{return null;}
  }
  function problem(res,body,sentToken){
    const s=res.status,detail=typeof body?.detail==="string"?body.detail:"";
    if(s===401){
      if(sentToken){setToken("");tokenIn.value="";}
      askToken(true);
      return sentToken?"El token del asistente no coincide. Escríbelo de nuevo y vuelve a enviar.":"El servicio exige el token del asistente. Escríbelo en el campo «Token del asistente» y vuelve a enviar.";
    }
    if(s===403)return "El servicio rechazó la consulta por la dirección o el origen de esta página"+(detail?" ("+detail+")":"")+". Abre el tablero en http://localhost:8000 o pide que se agregue esta dirección a PULSO_HOSTS.";
    if(s===422)return "La pregunta debe tener entre 1 y "+MAX+" caracteres.";
    if(s===429){const r=Number(res.headers.get("retry-after"));return "El asistente está atendiendo otras consultas. Intenta de nuevo en "+(Number.isFinite(r)&&r>0?r:10)+" s.";}
    if(s===503)return "El asistente no está disponible por ahora (HTTP 503). El tablero sigue operando.";
    if(s===404)return "El servicio del asistente no está disponible en esta dirección. El tablero sigue operando.";
    return "El servicio de Pulso devolvió HTTP "+s+". El tablero sigue operando.";
  }
  const failure=e=>e?.name==="AbortError"||e?.name==="TimeoutError"?"Se agotó el tiempo de espera (2 minutos) sin respuesta del asistente. Intenta de nuevo; el tablero sigue operando."
    :e?.pulso?e.message:"Asistente no disponible: no se pudo conectar con el servicio de Pulso. El tablero sigue operando.";
  async function getJson(path,timeout){
    const sent=Boolean(headers()["X-Pulso-Token"]);
    const res=await fetch(path,{headers:headers(),cache:"no-store",signal:AbortSignal.timeout(timeout||20000)});
    const body=await readJson(res);
    if(!res.ok)throw Object.assign(Error(problem(res,body,sent)),{pulso:true,status:res.status});
    if(!body)throw Object.assign(Error("Esta dirección no devolvió datos de la API de Pulso."),{pulso:true});
    return body;
  }

  // ---- tarjeta de respuesta (POST /api/asistente o fila de /api/asistente/consultas)
  function split(r){
    const text=String(r.respuesta??"").replace(/\s+$/,"");
    let src=typeof r.fuente==="string"?r.fuente.trim():"";
    if(src&&text.endsWith(src))return [text.slice(0,-src.length).replace(/\s+$/,""),src];
    const i=text.lastIndexOf("\nFuente:");
    if(i>=0)return [text.slice(0,i).replace(/\s+$/,""),text.slice(i+1)];
    if(text.startsWith("Fuente:"))return ["",text];
    return [text,src];
  }
  function cost(r){
    if(!Number.isFinite(r.costo_usd))return r.costo_tipo||"no disponible";
    return "US$ "+(r.costo_usd===0?"0":cf.format(r.costo_usd))+(r.costo_tipo?" ("+r.costo_tipo+")":"");
  }
  function answer(r){
    const box=node("div","aiA"),[body,src]=split(r);
    box.append(node("div","aiText",body||"(Sin texto de respuesta.)"));
    if(src){const p=node("p","aiSource");p.append(node("b",null,"Fuente:")," "+src.replace(/^Fuente:\s*/,""));box.append(p);}
    const loose=Array.isArray(r.cifras_sin_respaldo)?r.cifras_sin_respaldo.filter(x=>x!=null&&x!==""):[];
    if(loose.length||r.cifras_verificadas===false){
      const n=node("p","notice aiFlag");n.append(node("b",null,"Cifras sin respaldo en los datos consultados"),loose.length?loose.join(", ")+". Verifícalas en las pestañas Pronóstico y Operación.":"Verifica las cifras en las pestañas Pronóstico y Operación.");
      box.append(n);
    }
    const meta=node("ul","aiMeta"),item=(k,v,cls)=>{const li=node("li",cls);li.append(node("b",null,k+": "),String(v));meta.append(li);return li;};
    const modo=String(r.modo||"");
    item("Modo",MODOS[modo]||modo||"—","aiMode").dataset.modo=modo;
    item("Modelo efectivo",r.modelo_efectivo||"—");
    if(r.cambio_alterno)item("Cambio al alterno",r.motivo_cambio||"sí","aiSwitch");
    item("Latencia",Number.isFinite(r.latencia_ms)?nf.format(r.latencia_ms)+" ms":"—");
    item("Costo",cost(r));
    const tools=Array.isArray(r.herramientas)?r.herramientas.map(h=>h?.nombre).filter(Boolean):[];
    if(tools.length)item("Herramientas",[...new Set(tools)].join(", "));
    return {box,meta,warn:Boolean(loose.length||r.cifras_verificadas===false)};
  }
  function turn(question,when){
    const art=node("article","card aiTurn");
    const head=node("div","aiQ");head.append(node("small",null,"Pregunta · "+when+" GT"),node("span",null,question));
    art.append(head);return art;
  }
  function fill(art,r){
    const a=answer(r);art.querySelector(".aiA")?.remove();art.classList.remove("aiPending");art.classList.toggle("aiWarn",a.warn);
    art.append(a.box,a.meta);art.removeAttribute("aria-busy");
  }
  function fail(art,msg){
    art.querySelector(".aiA")?.remove();art.classList.remove("aiPending");art.removeAttribute("aria-busy");
    const a=node("div","aiA");a.append(node("p","notice aiError",msg));art.append(a);
  }

  // ---- envío
  function count(){
    const n=q.value.length;el("aiCount").textContent=nf.format(n)+" / "+MAX;
    el("aiCount").classList.toggle("warn",n>MAX-50);
  }
  function lock(on){
    busy=on;send.disabled=on||portable;conv.setAttribute("aria-busy",String(on));
    send.textContent=on?"Consultando…":"Enviar";
    for(const b of document.querySelectorAll("#aiChips button"))b.disabled=on||portable;
  }
  async function ask(text){
    if(busy||portable)return;
    const pregunta=String(text??q.value).trim();
    if(!pregunta){say("Escribe una pregunta antes de enviar.");q.focus();return;}
    if(pregunta.length>MAX){say("La pregunta debe tener como máximo "+MAX+" caracteres.");q.focus();return;}
    q.value=pregunta;count();lock(true);say("Consultando al asistente… puede tardar hasta 2 minutos.");
    const art=turn(pregunta,gtTime());art.classList.add("aiPending");art.setAttribute("aria-busy","true");
    art.append(node("div","aiA","Consultando los datos del servicio…"));
    conv.append(art);art.scrollIntoView({block:"nearest",behavior:"smooth"});
    const ctrl=new AbortController(),timer=setTimeout(()=>ctrl.abort(),TIMEOUT);
    const h=headers(true),sent=Boolean(h["X-Pulso-Token"]);
    try{
      const res=await fetch("/api/asistente",{method:"POST",headers:h,body:JSON.stringify({pregunta}),cache:"no-store",signal:ctrl.signal});
      const body=await readJson(res);
      if(!res.ok)throw Object.assign(Error(problem(res,body,sent)),{pulso:true});
      if(!body||typeof body.respuesta!=="string")throw Object.assign(Error("Esta dirección no devolvió una respuesta del asistente de Pulso."),{pulso:true});
      fill(art,body);q.value="";count();
      say("Respuesta recibida"+(body.modo?" · modo "+(MODOS[body.modo]||body.modo).toLowerCase():"")+".");
      if(el("aiLog").open)loadLog();
    }catch(e){
      const msg=failure(e);fail(art,msg);say(msg);
    }finally{
      clearTimeout(timer);lock(false);
      if(document.activeElement!==tokenIn)q.focus();
    }
  }
  form.addEventListener("submit",e=>{e.preventDefault();ask();});
  q.addEventListener("keydown",e=>{if(e.key==="Enter"&&!e.shiftKey&&!e.isComposing){e.preventDefault();ask();}});
  q.addEventListener("input",count);
  el("aiChips").addEventListener("click",e=>{const b=e.target.closest("button[data-q]");if(b){q.value=b.dataset.q;count();ask(b.dataset.q);}});

  // ---- estado de modelos (GET /api/asistente/estado): ids y si hay clave, nunca su valor
  async function loadStatus(){
    statusAsked=true;el("aiState").textContent="Consultando el estado del asistente…";
    try{
      const s=await getJson("/api/asistente/estado");
      const p=el("aiModels");p.replaceChildren();
      const part=(k,v)=>{const sp=node("span");sp.append(node("b",null,k+": "),String(v));p.append(sp);};
      part("Modelo principal",s.principal||"—");part("Alterno",s.alterno||"—");
      part("Clave del proveedor",s.clave?"configurada":"no configurada");
      if(Number.isFinite(s.timeout_s))part("Tiempo máximo por modelo",nf.format(s.timeout_s)+" s");
      el("aiState").textContent=s.clave?"Asistente disponible.":"Sin clave del proveedor: responde con la plantilla de datos del servicio, sin modelo de lenguaje.";
      if(s.aviso)el("aiState").textContent+=" "+s.aviso;
      if(s.token_requerido)askToken(false);
    }catch(e){
      el("aiState").textContent=e?.pulso?"Estado del asistente: "+e.message:"No se pudo consultar el estado del asistente. "+failure(e);
    }
  }

  // ---- consultas de hoy (GET /api/asistente/consultas?dia=AAAA-MM-DD, hora de Guatemala)
  async function loadLog(){
    const day=gtDay(),status=el("aiLogStatus"),list=el("aiLogList");
    status.textContent="Cargando las consultas de "+day+"…";
    try{
      const data=await getJson("/api/asistente/consultas?dia="+encodeURIComponent(day));
      const rows=Array.isArray(data.consultas)?[...data.consultas].reverse():[];
      list.replaceChildren(...rows.map(r=>{
        const d=node("details","aiLogItem"),s=node("summary");
        s.append(node("small",null,String(r.creado||"").slice(11,16)+" GT · "+(MODOS[r.modo]||r.modo||"—")),node("span",null,r.pregunta||""));
        const a=answer(r),wrap=node("div","aiTurn aiLogBody"+(a.warn?" aiWarn":""));wrap.append(a.box,a.meta);
        d.append(s,wrap);return d;
      }));
      status.textContent=rows.length?nf.format(rows.length)+(rows.length===1?" consulta registrada":" consultas registradas")+" el "+day+" (GT).":"Aún no hay consultas registradas el "+day+" (GT).";
    }catch(e){status.textContent=failure(e);}
  }
  el("aiLog").addEventListener("toggle",()=>{if(el("aiLog").open&&!portable)loadLog();});
  el("aiLogRefresh").addEventListener("click",loadLog);

  // ---- pestañas: Pronóstico y Operación las alterna tab() de operacion.js; aquí solo se agrega la tercera
  const native=f=>/\[native code\]/.test(Function.prototype.toString.call(f));
  function show(){
    el("panel").hidden=true;el("operacion").hidden=true;main.hidden=false;
    el("tabForecast").setAttribute("aria-pressed","false");el("tabOperation").setAttribute("aria-pressed","false");tabA.setAttribute("aria-pressed","true");
    const nav=document.querySelector(".nav");if(nav)nav.hidden=true;
    if(el("mode"))el("mode").hidden=true;
    if(typeof window.stop==="function"&&!native(window.stop))window.stop();   // detiene la reproducción del Pronóstico (app.js)
    if(!opened){opened=true;if(!portable&&!statusAsked)loadStatus();}
  }
  function hide(){main.hidden=true;tabA.setAttribute("aria-pressed","false");}
  tabA.addEventListener("click",show);
  for(const id of ["tabForecast","tabOperation"])el(id)?.addEventListener("click",hide);

  // ---- copia portátil: sin servicio no hay asistente
  if(portable){
    el("aiPortable").hidden=false;el("aiLog").hidden=true;
    q.disabled=true;tokenIn.disabled=true;lock(false);
    el("aiState").textContent="Desactivado en la copia portátil.";
  }
  count();
  if(location.hash==="#asistente")show();
})();
