"""Operational API and durable hourly snapshots. Run one process per SQLite database."""
import asyncio
from contextlib import asynccontextmanager, contextmanager
from datetime import date, datetime, timedelta
from functools import lru_cache
import json
import logging
import os
from pathlib import Path
import sqlite3
import threading
import time
from urllib import request, error
from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, ConfigDict
from engine import ROOT, load_weights, predict, breach
from horizon import GT, issue_next, load_next, preliminary, stamp
from multi_model import alternatives, EPOCH
from model_release import current_release, model_root
import ridge_v2
import elastic_net

DB = Path(os.getenv("DB_PATH", str(ROOT / "data" / "pulso.db")))
DB.parent.mkdir(parents=True, exist_ok=True)


@contextmanager
def connect():
    db = sqlite3.connect(DB, timeout=10)
    db.row_factory = sqlite3.Row
    try:
        with db:
            yield db
    finally:
        db.close()


class Reading(BaseModel):
    model_config = ConfigDict(allow_inf_nan=False, extra="forbid")
    actual: float = Field(ge=0, description="Demanda promedio del intervalo cerrado, MW")
    temperature: float = Field(description="Temperatura en grados Celsius")
    cloud: float = Field(ge=0, le=100, description="Nubosidad media, %")
    radiation: float = Field(ge=0, description="Radiación media, W/m²")
    wind: float = Field(ge=0, description="Viento medio, m/s")


class Previous(Reading):
    program: float = Field(gt=0, description="Programa original de las 23 h del día anterior")


class Opening(BaseModel):
    model_config = ConfigDict(allow_inf_nan=False, extra="forbid")
    program: list[float] = Field(min_length=24, max_length=24, description="00–23 h en MW")
    previous: Previous
    simulated: bool = Field(default=False, description="Jornada de práctica. Sus avisos se registran en modo simulado.")


class NextPlan(BaseModel):
    model_config = ConfigDict(allow_inf_nan=False, extra="forbid", str_strip_whitespace=True)
    version: str = Field(min_length=1,max_length=48)
    program: list[float] = Field(min_length=24,max_length=24)
    received_at: datetime | None = None


@lru_cache
def archive():
    path=ROOT/"history_actual.json"
    return json.loads(path.read_text()) if path.exists() else {}


def init_next(db,state,day):
    from amm_recuperacion import real_amm
    def lookup(d):
        row=db.execute("SELECT state FROM days WHERE day=?",(str(d),)).fetchone()
        if row:
            readings=json.loads(row[0])["readings"]
            if len(readings)==24:
                return [r["actual"] for r in readings]
        # Respaldo F3: posdespacho recuperado del AMM si el histórico local no tiene la fecha.
        return archive().get(str(d)) or real_amm(d,db)
    state.update(next_date=str(day+timedelta(days=1)),preliminary=preliminary(day,lookup),
                 next_plans=[],next_issues=[],next_model=load_next(model_root(state.get("model_release"))))


@lru_cache
def program_archive():
    return json.loads((ROOT/"models"/"program_history.json").read_text())


def emit(db,state,cut,plan=None,issued=None):
    issue_next(state,cut,state["next_model"],plan,issued)
    @lru_cache
    def day_data(key):
        row=db.execute("SELECT state FROM days WHERE day=?",(key,)).fetchone()
        return json.loads(row[0]) if row else None
    @lru_cache
    def recovered(key):
        # Respaldo: libros del AMM recuperados (F3) para fechas fuera del histórico local.
        from amm_recuperacion import real_amm, programa_amm
        return real_amm(key,db),programa_amm(key,db)
    def past(index):
        key=str(EPOCH+timedelta(days=index//24))
        hour=index%24
        history=day_data(key)
        if history:
            if hour<len(history["readings"]):
                r=history["readings"][hour]
                return r["actual"],r["program"]
            return float("nan"),float("nan")
        real=archive().get(key)
        program=program_archive().get(key)
        if real is None or program is None:
            amm_real,amm_program=recovered(key)
            real,program=real or amm_real,program or amm_program
        return (real[hour] if real else float("nan"), program[hour] if program else float("nan"))
    root=model_root(state.get("model_release"))
    modelos=alternatives(state,cut,plan,past,root)
    if modelos:  # mismas fechas que SARIMAX y LightGBM: antes de su vigencia no hay comparadores
        modelos.update(elastic_net.comparador(state,cut,plan,past,root))
    state["next_issues"][-1]["models"]=modelos
    state["next_issues"][-1]["sombra"]=shadow(state,cut,plan,past)


@lru_cache
def shadow_model():
    return ridge_v2.load(), ridge_v2.feriados()


EVALUABLES=(ridge_v2.NOMBRE,elastic_net.NOMBRE)  # modelos que /api/sombra compara con la curva oficial


def shadow(state,cut,plan,past):
    """Retador en sombra (Ridge v2): se archiva aparte de "models" para que tablero, Excel y reporte
    no lo muestren. Cualquier fallo queda registrado y nunca impide la emisión oficial. El ElasticNet
    ya no va aquí: es un comparador a la vista y se archiva en "models" (elastic_net.comparador)."""
    try:
        pesos,dias=shadow_model()
        if not pesos:
            return {}
        return {ridge_v2.NOMBRE:ridge_v2.sombra(state,cut,plan,past,pesos,dias)}
    except Exception as exc:
        return {"error":f"{type(exc).__name__}: {exc}"}


def issue_time(day,cut,simulated):
    return stamp(day,cut) if simulated else datetime.now(GT).isoformat(timespec="seconds")


def setup():
    with connect() as db:
        from operacion_api import setup_operation
        setup_operation(db)
        from pronostico_vivo import setup_live
        setup_live(db)
        from amm_recuperacion import setup_recuperacion
        setup_recuperacion(db)
        from cierre_horario import setup_cierre
        setup_cierre(db)
        from asistente import setup_asistente
        setup_asistente(db)
        db.executescript("""
        CREATE TABLE IF NOT EXISTS days (day TEXT PRIMARY KEY, state TEXT NOT NULL, weights TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS notices (day TEXT, hour INTEGER, recipient TEXT, message TEXT,
          status TEXT, attempts INTEGER DEFAULT 0, due REAL DEFAULT 0,
          PRIMARY KEY(day,hour,recipient));
        UPDATE notices SET status='revisar' WHERE status='en proceso';
        """)


def plantilla_wa(tipo=None):
    """Plantilla por tipo de mensaje (WA_TEMPLATE_REPORTE, WA_TEMPLATE_ALERTA, WA_TEMPLATE_ANTICIPADO,
    WA_TEMPLATE_INCIDENCIA); sin la variable del tipo se usa WA_TEMPLATE."""
    return (tipo and os.getenv(f"WA_TEMPLATE_{tipo.upper()}","").strip()) or os.environ["WA_TEMPLATE"]


def send_whatsapp(to,text,tipo=None):
    """Envía una plantilla aprobada de WhatsApp con un único parámetro de texto (Graph API de Meta)
    y devuelve la respuesta JSON. Los parámetros de plantilla no admiten saltos de línea ni
    espacios repetidos: el texto almacenado puede ser multilínea y aquí se aplana con " | ".
    Propaga HTTPError (p. ej. 429) y errores de red para que quien llama clasifique el resultado."""
    flat=" | ".join(" ".join(line.split()) for line in str(text).splitlines() if line.strip())
    payload={"messaging_product":"whatsapp","to":to,"type":"template",
       "template":{"name":plantilla_wa(tipo),"language":{"code":os.getenv("WA_LANGUAGE","es")},
       "components":[{"type":"body","parameters":[{"type":"text","text":flat}]}]}}
    url="https://graph.facebook.com/{}/{}/messages".format(os.environ["WA_VERSION"],os.environ["WA_PHONE_ID"])
    req=request.Request(url,data=json.dumps(payload).encode(),method="POST",headers={
        "Authorization":"Bearer "+os.environ["WA_TOKEN"],"Content-Type":"application/json"})
    with request.urlopen(req,timeout=8) as response:
        return json.load(response)


def dispatch_one():
    with connect() as db:
        db.execute("BEGIN IMMEDIATE")
        row=db.execute("SELECT * FROM notices WHERE status='pendiente' AND due<=? ORDER BY day,hour LIMIT 1",
                       (time.time(),)).fetchone()
        if not row:
            return False
        key=(row["day"],row["hour"],row["recipient"])
        db.execute("UPDATE notices SET status='en proceso', attempts=attempts+1 WHERE day=? AND hour=? AND recipient=?",key)
    status="revisar"
    try:
        if send_whatsapp(row["recipient"],row["message"]).get("messages"):
            status="aceptado por Meta"
    except error.HTTPError as exc:
        if exc.code==429 and row["attempts"]<4:
            status="pendiente"
    except (OSError, ValueError, KeyError):
        pass  # Ambiguous provider outcome requires review before re-sending.
    with connect() as db:
        db.execute("UPDATE notices SET status=?,due=? WHERE day=? AND hour=? AND recipient=?",
                   (status,time.time()+60*2**row["attempts"],*key))
    return True


async def worker():
    import cierre_horario
    while True:
        try:
            processed=await asyncio.to_thread(dispatch_one)
            # Mensajes del cierre horario (reporte, alerta, aviso anticipado, incidencia).
            processed=await asyncio.to_thread(cierre_horario.despachar_uno) or processed
        except Exception:  # p. ej. «database is locked»: el trabajador no debe morir en silencio
            logging.getLogger("pulso.whatsapp").exception("Trabajador de WhatsApp")
            processed=False
        await asyncio.sleep(.1 if processed else 3)


def whatsapp_incompleto():
    """Con WA_ENABLED=true: credenciales y plantilla, y cada grupo del reporte horario (coordinadores
    y gerentes) con lista propia o WA_RECIPIENTS de respaldo. Devuelve lo que falta."""
    falta=[k for k in ("WA_TOKEN","WA_TEMPLATE","WA_VERSION","WA_PHONE_ID") if not os.getenv(k,"").strip()]
    respaldo=os.getenv("WA_RECIPIENTS","").strip()
    return falta+[k for k in ("WA_COORDINADORES","WA_GERENTES") if not (os.getenv(k,"").strip() or respaldo)]


def enabled():
    return os.getenv("WA_ENABLED","false").lower()=="true"


@asynccontextmanager
async def lifespan(app):
    setup()
    if enabled() and whatsapp_incompleto():
        raise RuntimeError("Configuración de WhatsApp incompleta: "+", ".join(whatsapp_incompleto()))
    job=asyncio.create_task(worker()) if enabled() else None
    import cierre_horario
    cierre=None
    if cierre_horario.interno_activo():
        # Demo sin Airflow: el propio servicio ejecuta las cinco etapas a las HH:05 GT.
        cierre_horario.iniciar()
        cierre=asyncio.create_task(cierre_horario.planificador())
    import amm_recuperacion
    recovery=None
    if amm_recuperacion.recuperacion_activa():
        # Recuperación del AMM: faltantes al arrancar sin bloquear el inicio y un ciclo cada 300 s.
        amm_recuperacion.iniciar()
        threading.Thread(target=amm_recuperacion.arranque,name="amm-arranque",daemon=True).start()
        recovery=asyncio.create_task(amm_recuperacion.trabajador())
    try:
        yield
    finally:
        if recovery:
            amm_recuperacion.detener()  # corta reintentos y descargas en curso antes de cancelar
        if cierre:
            cierre_horario.detener()
        for task in (job,recovery,cierre):
            if task:
                task.cancel()
                try:
                    await task
                except asyncio.CancelledError:
                    pass


app=FastAPI(title="Pulso · Demanda eléctrica",version="1.0",lifespan=lifespan)


@app.get("/api/modelos",summary="Consultar versiones seleccionadas para jornadas nuevas")
def versiones():
    """Además de las versiones seleccionadas, dice qué papel tiene cada modelo: el oficial (la curva que
    ve el operador y que alerta), los comparadores a la vista en «Comparación de modelos» y en el
    Excel, y los retadores en sombra (se calculan y archivan, pero no se muestran)."""
    release=current_release()
    root=model_root(release)
    try:
        arboles=json.loads((root/"models"/"config.json").read_text(encoding="utf8"))["winner"]
    except (OSError,ValueError,KeyError):
        arboles=None
    def hay(cargar):
        try:
            return bool(cargar())
        except Exception:
            return False
    comparadores=["SARIMAX"]+([arboles] if arboles else [])+([elastic_net.NOMBRE] if hay(lambda:elastic_net.pesos_de(root)) else [])
    return {"origen":"MLflow" if release else "archivos locales","seleccion":release,"oficial":"Ridge",
            "comparadores":comparadores,"retadores":[ridge_v2.NOMBRE] if hay(lambda:shadow_model()[0]) else []}


@app.get("/api/days",summary="Listar jornadas ingresadas")
def days():
    with connect() as db:
        return [r[0] for r in db.execute("SELECT day FROM days ORDER BY day DESC")]


def operador(request:Request):
    """PUT de jornadas: mismas reglas que la marca de la UMD (operacion_api.autorizar_operador)."""
    from operacion_api import autorizar_operador
    autorizar_operador(request)


@app.put("/api/days/{day}",summary="Abrir jornada con el programa original y la lectura previa",dependencies=[Depends(operador)])
def opening(day:date, data:Opening):
    if min(data.program)<=0:
        raise HTTPException(422,"El programa debe ser positivo en las 24 horas")
    previous=data.previous.model_dump()
    with connect() as db:
        db.execute("BEGIN IMMEDIATE")
        row=db.execute("SELECT state FROM days WHERE day=?",(day.isoformat(),)).fetchone()
        if row:
            existing=json.loads(row[0])
            if existing["program"]!=data.program or existing["previous"]!=previous or existing["simulated"]!=data.simulated:
                raise HTTPException(409,"Ya existe un programa original para esta fecha")
        else:
            release=current_release()
            weights=load_weights(model_root(release))
            state=dict(date=day.isoformat(),program=data.program,previous=previous,readings=[],
                       forecasts=[predict(weights,previous,data.program,0)],simulated=data.simulated,
                       model_release=release)
            init_next(db,state,day)
            emit(db,state,0,issued=issue_time(day,0,state["simulated"]))
            db.execute("INSERT INTO days VALUES(?,?,?)",(day.isoformat(),json.dumps(state),json.dumps(weights)))
    return {"date":day,"initialized":True}


@app.put("/api/days/{day}/hours/{hour}",summary="Cerrar una hora, emitir proyección y evaluar alerta",dependencies=[Depends(operador)])
def observe(day:date,hour:int,data:Reading):
    if not 0<=hour<24:
        raise HTTPException(422,"La hora debe estar entre 0 y 23")
    with connect() as db:
        db.execute("BEGIN IMMEDIATE")
        row=db.execute("SELECT state,weights FROM days WHERE day=?",(day.isoformat(),)).fetchone()
        if not row:
            raise HTTPException(404,"Primero se debe abrir la jornada")
        state=json.loads(row["state"])
        n=len(state["readings"])
        reading=dict(**data.model_dump(),hour=hour,program=state["program"][hour])
        if hour<n and state["readings"][hour]==reading:
            return {"received":True,"duplicate":True}
        if hour!=n:
            raise HTTPException(409,f"Se esperaba el cierre de la hora {n:02d}")
        state["readings"].append(reading)
        state["forecasts"].append(predict(json.loads(row["weights"]),reading,state["program"],hour+1))
        if "next_issues" not in state:
            init_next(db,state,day)
        if hour+1<24:
            plan=state["next_plans"][-1] if state["next_plans"] else None
            emit(db,state,hour+1,plan,issue_time(day,hour+1,state["simulated"]))
        trigger=breach(data.actual,reading["program"])
        if trigger:
            p=reading["program"]
            msg=(f"{day} {hour:02d} h GT | Real {data.actual:.1f} MW | Programa {p:.1f} MW | "
                 f"Desvío {(data.actual-p)/p:+.2%}")
            live=enabled() and not state["simulated"]
            recipients=set(s.strip() for s in os.getenv("WA_RECIPIENTS","").split(",") if s.strip()) if live else {"demo"}
            db.executemany("INSERT INTO notices(day,hour,recipient,message,status) VALUES(?,?,?,?,?)",
                [(day.isoformat(),hour,s,msg,"pendiente" if live else "simulado") for s in recipients])
        db.execute("UPDATE days SET state=? WHERE day=?",(json.dumps(state),day.isoformat()))
    return {"received":True,"alert":trigger,"cut":hour+1}


@app.put("/api/days/{day}/next-program",summary="Registrar una versión del programa de mañana y emitir su corrección",dependencies=[Depends(operador)])
def next_program(day:date,data:NextPlan):
    if min(data.program)<=0:
        raise HTTPException(422,"Se requieren 24 valores positivos en MW.")
    with connect() as db:
        db.execute("BEGIN IMMEDIATE")
        row=db.execute("SELECT state FROM days WHERE day=?",(str(day),)).fetchone()
        if not row:raise HTTPException(404,"Jornada desconocida")
        state=json.loads(row[0])
        if "next_issues" not in state:init_next(db,state,day)
        previous=next((p for p in state["next_plans"] if p["version"]==data.version),None)
        if previous:
            if previous["program"]!=data.program or (data.received_at and (data.received_at.tzinfo is None or data.received_at!=datetime.fromisoformat(previous["received_at"]))):
                raise HTTPException(409,"Versión ya registrada con otros datos.")
            return {"duplicate":True,"received_at":previous["received_at"]}
        cut=len(state["readings"])
        if cut>=24:raise HTTPException(409,"Jornada cerrada.")
        if data.received_at and (not state["simulated"] or data.received_at.tzinfo is None):
            raise HTTPException(422,"Solo la simulación admite una recepción indicada con zona horaria.")
        when=(data.received_at.astimezone(GT) if data.received_at else datetime.fromisoformat(issue_time(day,cut,state["simulated"])))
        if when.date()!=day or (state["simulated"] and when.hour!=cut):
            raise HTTPException(422,"La recepción debe pertenecer a la jornada y al corte simulado activo.")
        ts=when.isoformat(timespec="seconds")
        if state["next_issues"] and ts<state["next_issues"][-1]["issued"]:
            raise HTTPException(409,"La recepción debe seguir a la última emisión.")
        plan=dict(version=data.version,received_at=ts,program=data.program)
        state["next_plans"].append(plan)
        emit(db,state,cut,plan,ts)
        db.execute("UPDATE days SET state=? WHERE day=?",(json.dumps(state),str(day)))
        return {"version":data.version,"received_at":ts,"cut":cut}


def jornadas_evaluables(db):
    """({día: estado}, días en vivo) con lo que ridge_v2.evaluar necesita de cada jornada: emisiones,
    curva oficial por corte y real. Las jornadas ingresadas por la API vienen de la tabla days. Las
    jornadas en vivo del AMM se arman con las emisiones de live_issue y el DEM SNI congelado por el
    cierre horario (tabla cierre), igual que el monitor de deriva; si una fecha está en ambas, vale
    la del AMM. Cada jornada en vivo lleva en «siguiente_amm» el DEM SNI congelado del día siguiente
    (el real de mañana: ver ``siguiente_de``); ese día solo se agrega como jornada propia si no hay
    otra de esa fecha, así que no reemplaza una jornada ingresada por la API."""
    from operacion_api import cierres_de
    states={r[0]:json.loads(r[1]) for r in db.execute("SELECT day,state FROM days ORDER BY day")}
    vivos={}
    for dia,cut,event,curve in db.execute("SELECT day,cut,event,forecast FROM live_issue ORDER BY day,cut,issued,rowid"):
        s=vivos.setdefault(dia,dict(date=dia,source="amm",readings=[],forecasts=[[] for _ in range(25)],next_issues=[]))
        s["next_issues"].append(json.loads(event))
        if 0<=cut<24:
            s["forecasts"][cut]=json.loads(curve)
    def reales(dia):
        cierres=cierres_de(db,date.fromisoformat(dia),plan={})
        valor={int(h):c.get("real") for h,c in cierres.items()}
        return [dict(actual=v if isinstance(v,(int,float)) and not isinstance(v,bool) else None)
                for v in (valor.get(h) for h in range(24))]
    for dia,s in list(vivos.items()):
        s["readings"]=reales(dia)
        manana=str(date.fromisoformat(dia)+timedelta(days=1))
        s["siguiente_amm"]=dict(date=manana,source="amm",readings=reales(manana),forecasts=[],next_issues=[])
        if manana not in vivos and manana not in states:  # solo aporta el real de mañana; sin emisiones no suma jornada propia
            vivos[manana]=s["siguiente_amm"]
    return {**states,**vivos},sorted(d for d,s in vivos.items() if s["next_issues"])


def siguiente_de(states,dia):
    """Estado con el real de mañana de la jornada ``dia``: en una jornada en vivo, el DEM SNI congelado del
    AMM aunque la API tenga una jornada (quizá simulada) de esa fecha; si no, la jornada del día siguiente."""
    return states[dia].get("siguiente_amm") or states.get(str(date.fromisoformat(dia)+timedelta(days=1)))


@app.get("/api/sombra",summary="Comparar Ridge v2 (en sombra) o ElasticNet (comparador) con la curva oficial")
def shadow_report(day:date|None=None,modelo:str=ridge_v2.NOMBRE):
    if modelo not in EVALUABLES:
        raise HTTPException(422,"Modelo desconocido. Disponibles: "+", ".join(EVALUABLES))
    with connect() as db:
        states,vivos=jornadas_evaluables(db)
    days=[str(day)] if day else sorted(d for d,s in states.items() if s.get("next_issues"))
    if day and str(day) not in states:
        raise HTTPException(404,"Jornada desconocida")
    total={}
    por_dia={}
    crudas={}
    for key in days:
        sumas=crudas[key]=ridge_v2.evaluar(states[key],siguiente_de(states,key),modelo)
        por_dia[key]=ridge_v2.resumen(sumas)
        for scope,s in sumas.items():
            t=total.setdefault(scope,dict(n=0,oficial=0.0,sombra=0.0))
            for k in t:
                t[k]+=s[k]
    en_sombra=modelo==ridge_v2.NOMBRE
    pesos=shadow_model()[0] if en_sombra else elastic_net.pesos_de(model_root(current_release()))
    return {"modelo":modelo,"rol":"retador en sombra (no se muestra ni alerta)" if en_sombra else "comparador a la vista (no es la curva oficial ni alerta)",
            "modelos":list(EVALUABLES),"jornadas_en_vivo":[d for d in vivos if d in days],
            # Criterio para proponer la promoción a curva oficial (F2b §4, F2c §5): solo jornadas en vivo.
            "criterio_promocion":ridge_v2.criterio({d:s for d,s in crudas.items() if d in vivos}),
            "entrenado_hasta":pesos and pesos.get("entrenado_hasta"),
            "metricas_prueba":pesos and pesos.get("metricas_prueba"),  # None en pesos reentrenados
            "acumulado":ridge_v2.resumen(total) if total else {},"por_dia":por_dia}


@app.get("/api/days/{day}",summary="Consultar programa, observaciones y proyecciones archivadas")
def view(day:date):
    with connect() as db:
        row=db.execute("SELECT state FROM days WHERE day=?",(day.isoformat(),)).fetchone()
        if not row:
            raise HTTPException(404,"Jornada desconocida")
        state=json.loads(row[0])
        state.pop("next_model",None)
        state["notices"]=[dict(r) for r in db.execute(
            "SELECT hour,status,count(*) AS total FROM notices WHERE day=? GROUP BY hour,status ORDER BY hour",
            (day.isoformat(),))]
        return state


from operacion_api import router as operation_router
app.include_router(operation_router)
from pronostico_vivo import router as live_router
app.include_router(live_router)
from amm_recuperacion import router as amm_router
app.include_router(amm_router)
from cierre_horario import router as cierre_router
app.include_router(cierre_router)
from consulta_api import router as consulta_router
app.include_router(consulta_router)
from asistente import router as asistente_router
app.include_router(asistente_router)
from deriva import router as deriva_router
app.include_router(deriva_router)
from panel_api import router as panel_router
app.include_router(panel_router)
class Tablero(StaticFiles):
    """dist/ con «Cache-Control: no-cache»: el navegador revalida (ETag → 304) y no muestra un tablero viejo tras un despliegue."""
    async def get_response(self,path,scope):
        res=await super().get_response(path,scope)
        res.headers["Cache-Control"]="no-cache"
        return res


app.mount("/",Tablero(directory=ROOT/"dist",html=True),name="dashboard")

