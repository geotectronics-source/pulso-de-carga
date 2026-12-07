"use strict";
// Demo guiada (F6c): un recorrido por las partes principales del tablero para quien no conoce el tema.
// Resalta una zona de la pantalla, la explica en una tarjeta y avanza con las flechas ← → (o RePág/AvPág, que es
// lo que envía un puntero de presentación). Solo lee la página: cambia de pestaña pulsando los mismos botones
// que el usuario y, al salir, lo deja donde estaba. Se inicia con «Demo guiada» en el encabezado, o al abrir el
// tablero con ?demo en la dirección. El texto de cada paso está en PASOS; **así** se marca un término en negrita.
(()=>{
  const PASOS=[
    {tema:"El problema",titulo:"Qué es Pulso de Carga",pestana:"tabForecast",objetivos:[],texto:[
      "Guatemala consume electricidad todo el tiempo, y esa **demanda** cambia de una hora a otra. Se mide en megavatios (**MW**): en un día normal va de unos 1,300 MW de madrugada a más de 2,300 MW al anochecer.",
      "El **AMM** (Administrador del Mercado Mayorista) publica cada día un **programa**: cuánta demanda espera en cada hora. Con ese plan se decide qué plantas van a generar.",
      "La realidad nunca calza exacto. Pulso sigue la demanda hora por hora, la compara con el programa, pronostica las horas que faltan y avisa cuando la diferencia es grande."]},
    {tema:"Cómo se mira",titulo:"La jornada y el corte",pestana:"tabForecast",objetivos:["#panel .intro"],texto:[
      "Una **jornada** es un día completo, de la Hora 1 (00:00–01:00) a la Hora 24 (23:00–24:00). «Hoy · AMM» lee los datos reales del AMM; también se pueden abrir jornadas pasadas o una demostración que reproduce un día.",
      "El **corte** es el momento desde el que se mira. La pantalla muestra solo lo que se sabía a esa hora y pronostica lo demás. Moverlo hacia atrás permite revisar qué se esperaba y qué pasó después.",
      "Bajo el título se lee qué modelo produce la curva oficial y cuáles solo se comparan."]},
    {tema:"Lo último que pasó",titulo:"Las cifras de la última hora",pestana:"tabForecast",objetivos:["#health",".kpis"],texto:[
      "Una hora se **cierra** unos minutos después de terminar, cuando el AMM publica su medición. Pulso guarda esa cifra y ya no la cambia: es la misma que sale en el reporte.",
      "Las cuatro tarjetas resumen la última hora cerrada: la **demanda real**, lo que decía el **programa**, el **pronóstico** de la hora siguiente y la **desviación**, que es cuánto se alejó lo real del programa, en porcentaje.",
      "En la jornada de hoy, la franja de arriba dice si los datos están al día: el último cierre, el archivo del programa y el estado de la descarga del AMM."]},
    {tema:"El pronóstico",titulo:"La demanda de hoy",pestana:"tabForecast",objetivos:["#panel section.chart .sectionHead","#plot"],texto:[
      "La línea verde es la demanda **real** de las horas ya cerradas. La gris punteada es el **programa** del AMM.",
      "La naranja es la **proyección**: lo que Pulso espera desde el corte hasta la medianoche. Se recalcula cada hora con el último dato real y el clima.",
      "La franja clara es la **banda del 80 %**: según el historial, unas 8 de cada 10 veces la demanda real cae dentro. Se ensancha con las horas, porque pronosticar más lejos es más incierto."]},
    {tema:"La regla del producto",titulo:"Alertas de desviación",pestana:"tabForecast",objetivos:["#panel .details section:last-child"],texto:[
      "Si la demanda real se aleja **más de 5 %** del programa en una hora cerrada, hay **alerta**.",
      "Cada hora, aunque nadie tenga el tablero abierto, el sistema cierra la hora, arma un **reporte** y lo envía por WhatsApp si el envío está activado. También da un **aviso anticipado** cuando el pronóstico de las horas siguientes apunta a un desvío grande.",
      "El **umbral de la vista** permite resaltar aquí desvíos de 3 a 10 % para explorar. No cambia la alerta oficial ni los reportes."]},
    {tema:"Los modelos",titulo:"Cuál se equivoca menos",pestana:"tabForecast",objetivos:["#performance .sectionHead","#performance .tableFrame"],respaldo:["#modelStatus"],texto:[
      "Un **modelo** es una fórmula que aprendió del historial cómo se comporta la demanda. Pulso calcula varios en cada emisión: **Ridge** da la curva oficial; SARIMAX y LightGBM se muestran para comparar (en la jornada de hoy, también ElasticNet), y Ridge v2 se evalúa sin mostrarse.",
      "La tabla mide el error de cada uno en las horas ya cerradas. El **MAE** es el error promedio en MW; una diferencia negativa significa menos error que la curva oficial. La píldora marca el mejor de cada columna.",
      "Ningún modelo se promueve solo: debe ganar durante 14 jornadas completas con respaldo estadístico, y la decisión la toma una persona."]},
    {tema:"Patrones",titulo:"Dónde se repite el desvío",pestana:"tabForecast",objetivos:["#heatmap"],texto:[
      "Cada cuadro es una hora de un día. **Rojo**: la demanda real quedó por encima del programa. **Azul**: quedó por debajo. Gris: casi igual. Cuanto más intenso el color, mayor el desvío.",
      "Sirve para ver lo que una sola jornada no muestra: horas que suelen quedar cortas, días atípicos o semanas enteras con el mismo sesgo.",
      "Los cuadros con borde oscuro superan el umbral elegido. La tabla desplegable resume cada hora."]},
    {tema:"Lo que viene",titulo:"Mañana y la comparación de modelos",pestana:"tabForecast",objetivos:["#tomorrow"],texto:[
      "Pulso también pronostica **mañana**. Mientras el AMM no publica el programa del día siguiente, muestra una proyección **preliminar** basada en las semanas anteriores.",
      "Cuando el programa llega, la curva oficial lo corrige y se recalcula sola. Si el pronóstico se aleja del programa, aparece un aviso anticipado.",
      "Más abajo, «Comparación de modelos» dibuja las curvas de todos los modelos. Los botones de la leyenda ocultan o muestran cada una."]},
    {tema:"Pestaña Operación",titulo:"Cómo se cubre la demanda",pestana:"tabOperation",objetivos:["#opCards","#operacion .opPlots"],respaldo:["#operacion .intro"],texto:[
      "Esta pestaña muestra con qué se genera la electricidad de cada hora: el **mix** por tecnología (hidroeléctrica, solar, térmica y otras) y los intercambios con los países vecinos.",
      "Más abajo, la **lista de mérito** ordena las plantas de la más barata a la más cara. La última que hace falta encender es la **UMD** (última máquina despachada), y su costo sirve de referencia para el precio de la energía en esa hora.",
      "El operador marca la UMD en esa lista; queda guardada en el cierre y en el reporte de la hora."]},
    {tema:"Pestaña Asistente",titulo:"Preguntar en español",pestana:"tabAssistant",objetivos:["#aiForm"],respaldo:["#asistente .aiIntro"],texto:[
      "Aquí se pregunta en lenguaje natural, por ejemplo «¿cuál fue la demanda de la última hora cerrada?». Un **modelo de lenguaje** redacta la respuesta con los datos del servicio y cita su fuente.",
      "Usa las mismas cifras del tablero y del reporte. Es de solo lectura: no cambia ningún dato.",
      "Si el modelo principal falla, responde uno alterno; si fallan los dos, una plantilla con los mismos datos. El tablero y los reportes siguen funcionando sin él.",
      "Fin del recorrido: la flecha → o «Terminar» lo cierran. Se puede repetir en cualquier momento con «Demo guiada»."]},
  ];
  window.PULSO_GUIA={pasos:PASOS,abrir,cerrar};

  let ui=null, paso=0, antes=null, abierta=false, pendiente=0, mostrado=0;
  const $=s=>document.querySelector(s);
  // A la vista y con tamaño: un párrafo vacío (por ejemplo #modelStatus sin servicio) mide 0 de alto y no se resalta.
  const visible=e=>{if(!e)return false;const r=e.getBoundingClientRect();return r.width>0&&r.height>0;};
  const mk=(tag,cls,text)=>{const e=document.createElement(tag);if(cls)e.className=cls;if(text!=null)e.textContent=text;return e;};
  const calm=()=>window.matchMedia?.("(prefers-reduced-motion: reduce)").matches;
  function parrafo(text){
    const p=mk("p");
    text.split("**").forEach((t,i)=>{if(t)p.append(i%2?mk("b",null,t):t);});
    return p;
  }

  function build(){
    const veil=mk("div","tourVeil"), spot=mk("div","tourSpot"), card=mk("section","tourCard");
    card.setAttribute("role","dialog");card.setAttribute("aria-modal","true");card.setAttribute("aria-labelledby","tourTitle");card.tabIndex=-1;
    const head=mk("div","tourHead"), count=mk("span","tourCount"), exit=mk("button","tourExit","Salir ✕");
    const title=mk("h2");title.id="tourTitle";
    const body=mk("div","tourBody");body.setAttribute("aria-live","polite");
    const note=mk("p","tourNote","Esta parte no está a la vista ahora: aparece con el servicio conectado y datos de la jornada.");
    const dots=mk("div","tourDots"), foot=mk("div","tourFoot"), prev=mk("button","secondary","← Anterior"), next=mk("button");
    const hint=mk("small","tourHint","Flechas ← → para avanzar · Esc para salir");
    exit.type=prev.type=next.type="button";exit.setAttribute("aria-label","Salir de la demo guiada");
    PASOS.forEach((p,i)=>{const d=mk("button");d.type="button";d.setAttribute("aria-label","Ir al paso "+(i+1)+": "+p.titulo);d.title=p.titulo;d.onclick=()=>show(i);dots.append(d);});
    prev.onclick=()=>show(paso-1);next.onclick=()=>paso===PASOS.length-1?cerrar():show(paso+1);exit.onclick=cerrar;
    head.append(count,exit);foot.append(prev,dots,next);
    card.append(head,title,body,note,foot,hint);
    document.body.append(veil,spot,card);
    ui={veil,spot,card,count,title,body,note,dots,prev,next,hint,observer:typeof ResizeObserver==="function"?new ResizeObserver(later):null};
  }

  // Objetivos del paso que están a la vista; si no hay ninguno, los de respaldo.
  function objetivos(p){
    for(const group of [p.objetivos,p.respaldo||[]]){const found=group.map($).filter(visible);if(found.length)return found;}
    return [];
  }
  // La tarjeta se coloca dentro de lo que el usuario ve (visualViewport), no del marco de la página: con zoom de
  // pellizco los dos difieren y un elemento fijo al borde de la página queda fuera de la pantalla.
  function place(scroll){
    const p=PASOS[paso], els=objetivos(p), {veil,spot,card}=ui, vv=window.visualViewport, behavior=calm()?"auto":"smooth";
    const vw=vv?.width||document.documentElement.clientWidth, vh=vv?.height||window.innerHeight, ox=vv?.offsetLeft||0, oy=vv?.offsetTop||0;
    const limite="max-height:"+Math.max(160,vh-24)+"px;";               // nunca más alta que la pantalla: el texto se desplaza dentro
    const medir=ancho=>{card.setAttribute("style","top:0;left:0;visibility:hidden;"+limite+"width:"+Math.min(ancho,vw-24)+"px");return [card.offsetWidth,card.offsetHeight];};
    const fijar=(cw,top)=>card.setAttribute("style","position:fixed;"+limite+"width:"+cw+"px;left:"+(ox+(vw-cw)/2)+"px;top:"+top+"px");
    ui.note.hidden=!p.objetivos.length||p.objetivos.map($).some(visible);
    card.className="tourCard";
    if(!els.length){                                  // sin zona que resaltar: tarjeta al centro sobre fondo oscuro
      spot.hidden=true;veil.classList.add("dim");
      const [cw,ch]=medir(540);fijar(cw,oy+Math.max(12,(vh-ch)/2));return;
    }
    const r=els.map(e=>e.getBoundingClientRect()), pad=8, gap=14, ancho=document.documentElement.clientWidth;
    const top=Math.min(...r.map(x=>x.top))+window.scrollY-pad, bottom=Math.max(...r.map(x=>x.bottom))+window.scrollY+pad;
    const left=Math.max(4,Math.min(...r.map(x=>x.left))-pad), right=Math.min(ancho-4,Math.max(...r.map(x=>x.right))+pad);
    spot.hidden=false;veil.classList.remove("dim");
    spot.setAttribute("style","top:"+top+"px;left:"+left+"px;width:"+(right-left)+"px;height:"+(bottom-top)+"px");
    // La tarjeta toma el ancho de la zona (entre 450 y 880 px): más ancha es más baja y cabe debajo más veces.
    const [cw,ch]=medir(Math.min(880,Math.max(450,right-left))), h=bottom-top;
    const alto=document.body.offsetHeight;            // alto de la página sin la tarjeta ni la zona resaltada
    // y: altura de la página que queda arriba de lo visible. Con la tarjeta debajo, la página se alarga hasta contenerla.
    const y=Math.min(Math.max(alto,bottom+gap+ch+12)-vh,Math.max(0,top-Math.max(12,(vh-(h+gap+ch))/2)));
    if(top-y>=0&&bottom+gap+ch-y<=vh-8){              // la zona y la tarjeta caben juntas: tarjeta debajo
      const x=window.scrollX+ox;
      card.setAttribute("style",limite+"width:"+cw+"px;top:"+(bottom+gap)+"px;left:"+Math.max(x+12,Math.min(left,x+vw-cw-12))+"px");
      if(scroll)window.scrollTo({top:Math.max(0,y-oy),behavior});
    }else{                                            // zona alta: tarjeta fija al pie de lo visible; la página se puede desplazar
      fijar(cw,oy+vh-ch-16);
      if(scroll)window.scrollTo({top:Math.max(0,Math.min(Math.max(0,alto-vh),top-12)-oy),behavior});
    }
  }
  // Si la página cambia de alto (una pestaña termina de cargar), la zona se vuelve a medir; en los primeros
  // segundos del paso también se vuelve a encuadrar, después ya no, para no mover a quien se desplazó.
  function later(){if(!pendiente)pendiente=requestAnimationFrame(()=>{pendiente=0;if(abierta)place(Date.now()-mostrado<3000);});}

  function show(i){
    paso=Math.max(0,Math.min(PASOS.length-1,i));
    const p=PASOS[paso], tab=document.getElementById(p.pestana);
    if(tab&&tab.getAttribute("aria-pressed")!=="true")tab.click();
    ui.count.textContent="Paso "+(paso+1)+" de "+PASOS.length+" · "+p.tema;
    ui.title.textContent=p.titulo;
    ui.body.replaceChildren(...p.texto.map(parrafo));
    [...ui.dots.children].forEach((d,k)=>k===paso?d.setAttribute("aria-current","step"):d.removeAttribute("aria-current"));
    if(paso===0&&document.activeElement===ui.prev)ui.next.focus({preventScroll:true});   // el foco no sale del diálogo al deshabilitar «Anterior»
    ui.prev.disabled=paso===0;
    ui.next.textContent=paso===PASOS.length-1?"Terminar":"Siguiente →";
    ui.hint.hidden=paso>0;
    mostrado=Date.now();
    place(true);
  }

  function onKey(e){
    if(e.altKey||e.ctrlKey||e.metaKey)return;
    const step={ArrowRight:1,PageDown:1,ArrowLeft:-1,PageUp:-1}[e.key];
    if(step>0&&paso===PASOS.length-1)cerrar();        // en el último paso, avanzar una vez más termina la demo
    else if(step)show(paso+step);
    else if(e.key==="Home")show(0);
    else if(e.key==="End")show(PASOS.length-1);
    else if(e.key==="Escape")cerrar();
    else if(e.key==="Tab"){                           // el foco no sale de la tarjeta
      const b=[...ui.card.querySelectorAll("button:not([disabled])")], at=b.indexOf(document.activeElement);
      b[(at+(e.shiftKey?-1:1)+b.length)%b.length].focus();
    }else return;
    e.preventDefault();e.stopPropagation();
  }

  function abrir(i=0){
    if(!ui)build();
    if(!abierta){
      abierta=true;
      antes={tab:["tabForecast","tabOperation","tabAssistant"].find(id=>document.getElementById(id)?.getAttribute("aria-pressed")==="true"),y:window.scrollY,foco:document.activeElement};
      ui.veil.hidden=ui.card.hidden=false;
      document.addEventListener("keydown",onKey,true);
      window.addEventListener("resize",later);
      for(const tipo of ["resize","scroll"])window.visualViewport?.addEventListener(tipo,later);
      ui.observer?.observe(document.body);
    }
    show(i);
    ui.card.focus({preventScroll:true});
  }
  function cerrar(){
    if(!abierta)return;
    abierta=false;
    ui.veil.hidden=ui.spot.hidden=ui.card.hidden=true;
    document.removeEventListener("keydown",onKey,true);
    window.removeEventListener("resize",later);
    for(const tipo of ["resize","scroll"])window.visualViewport?.removeEventListener(tipo,later);
    ui.observer?.disconnect();
    const tab=document.getElementById(antes.tab);     // deja al usuario en la pestaña y la altura donde estaba
    if(tab&&tab.getAttribute("aria-pressed")!=="true")tab.click();
    volver(antes.y);
    antes.foco?.focus?.({preventScroll:true});
  }
  // Al volver a una pestaña, esta puede redibujarse y perder la altura: se sostiene un momento, hasta que el usuario toque algo.
  function volver(y){
    const fin=Date.now()+1500;
    let firme=true;
    for(const tipo of ["wheel","touchstart","keydown","mousedown"])window.addEventListener(tipo,()=>{firme=false;},{once:true,passive:true,capture:true});
    (function seguir(){
      if(!firme||abierta||Date.now()>fin)return;
      if(Math.abs(window.scrollY-y)>1)window.scrollTo({top:y,behavior:"auto"});
      requestAnimationFrame(seguir);
    })();
  }

  const start=document.getElementById("tourStart");
  if(start)start.onclick=()=>abrir(0);
  if(start&&(/[?&]demo\b/.test(location.search)||location.hash==="#demo"))setTimeout(()=>abrir(0),600);
})();
