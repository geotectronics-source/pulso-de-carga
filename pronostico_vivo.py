"""Pronóstico del día civil de Guatemala con el mismo cierre DEM SNI de Operación."""
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta
from functools import lru_cache
import hashlib
import json
import math
from threading import Lock
from urllib.parse import urlencode
from fastapi import APIRouter, Request, Response, HTTPException
from engine import ROOT, load_weights, predict
from horizon import GT, preliminary, issue_next, load_next
from model_release import current_release, model_root
from multi_model import alternatives, EPOCH, WEATHER
from operacion import get
from operacion_api import operation_data, cached, cierres_de
import elastic_net

router = APIRouter()
lock = Lock()
day_delta = timedelta(days=1)

def setup_live(db):
    db.executescript("""
        CREATE TABLE IF NOT EXISTS live_run(day TEXT PRIMARY KEY, release TEXT, payload TEXT);
        CREATE TABLE IF NOT EXISTS live_weather(day TEXT PRIMARY KEY, fetched TEXT, payload TEXT);
        CREATE TABLE IF NOT EXISTS live_issue(day TEXT, cut INTEGER, signature TEXT, issued TEXT,
            event TEXT, forecast TEXT, PRIMARY KEY(day,cut,signature));
    """)

def weather(day, now):
    from service import connect
    with connect() as db:
        row = db.execute("SELECT fetched,payload FROM live_weather WHERE day=?", (str(day),)).fetchone()
    if row and datetime.fromisoformat(row[0]).replace(minute=0,second=0,microsecond=0) == now.replace(minute=0,second=0,microsecond=0):
        return json.loads(row[1])
    points = json.loads((ROOT/"models"/"clima_puntos.json").read_text())
    keys = ["temperature_2m","cloud_cover","shortwave_radiation","wind_speed_10m"]
    query = dict(latitude=",".join(str(p[0]) for p in points), longitude=",".join(str(p[1]) for p in points),
                 start_date=str(day-day_delta),end_date=str(day),hourly=",".join(keys),
                 timezone="America/Guatemala",wind_speed_unit="ms")
    try:
        grids = json.loads(get("https://api.open-meteo.com/v1/forecast?"+urlencode(query)))
        if len(grids)!=len(points):
            raise ValueError("Cobertura meteorológica incompleta")
        times = grids[0]["hourly"]["time"]
        for i,grid in enumerate(grids):
            if grid.get("location_id",0)!=i or grid["hourly"]["time"]!=times or grid["utc_offset_seconds"]!=-21600:
                raise ValueError("Grilla meteorológica desalineada")
        totals = [[sum(p[2]*grid["hourly"][k][t] for p,grid in zip(points,grids)) for k in keys] for t in range(len(times)) if times[t]<=now.strftime("%Y-%m-%dT%H:00")]
        values = {}
        for i,(a,b) in enumerate(zip(totals,totals[1:])):
            values[times[i]] = dict(zip(WEATHER,[b[0],(a[1]+b[1])/2,b[2],(a[3]+b[3])/2]))
        with connect() as db:
            db.execute("INSERT OR REPLACE INTO live_weather VALUES(?,?,?)",(str(day),now.isoformat(),json.dumps(values,allow_nan=False)))
        return values
    except (ValueError,TypeError,KeyError,OSError):
        return json.loads(row[1]) if row else {}

def _num(v):
    return isinstance(v,(int,float)) and not isinstance(v,bool) and math.isfinite(v)

def referencias(state, cierres, cierres_previo=None):
    """Programa de referencia por hora (decisión del equipo): una hora congelada por el cierre horario
    usa el programa al cierre y el desvío archivado en el reporte (mismo redondeo: cierre_horario._pct
    y _pct_texto); las demás, el programa vigente. program_vigente conserva el vigente completo (es la
    entrada del modelo). Solo lee lo que recibe: sirve igual para la vista en vivo y el archivo."""
    from cierre_horario import _pct, _pct_texto
    from engine import breach
    vig=list(state.get("program_vigente") or state.get("program") or [None]*24)
    state["program_vigente"]=vig
    state["program"]=[cierres[str(h)]["programa"]["local"] if str(h) in cierres else v for h,v in enumerate(vig)]
    def marcar(r, c, vigente, archivo):
        if c:
            r.update(actual=c["real"] if c["real"] is not None else r.get("actual"),program=c["programa"]["local"],
                     program_ref="cierre",program_file=c["archivo"],deviation_pct=c["desvio_pct"],
                     deviation_text=c["desvio_texto"],alert=c["alerta"])
            return
        a=r.get("actual");ok=_num(a) and _num(vigente) and vigente>0
        r.update(program=vigente,program_ref="vigente",program_file=archivo,deviation_pct=_pct(a,vigente) if ok else None,
                 deviation_text=_pct_texto(a,vigente) if ok else None,alert=breach(a,vigente) if ok else None)
    for r in state.get("readings") or []:
        marcar(r,cierres.get(str(r["hour"])),vig[r["hour"]],state.get("today_version"))
    prev=state.get("previous")
    if prev:
        vig_prev=prev.get("program_vigente",prev.get("program"))
        prev["program_vigente"]=vig_prev
        marcar(prev,(cierres_previo or {}).get("23"),vig_prev,prev.get("program_file_vigente",prev.get("program_file")))
    state["cierres"]=cierres
    state["frozen_hours"]=sorted(int(h) for h in cierres)
    return state

def make_live(day, now):
    from service import connect, archive, program_archive
    from amm_recuperacion import real_amm, programa_amm
    before, after = day-day_delta, day+day_delta
    with ThreadPoolExecutor(max_workers=4) as pool:
        jobs = [pool.submit(operation_data, d) for d in (day,before,after)]
        met = pool.submit(weather,day,now)
        op, prior, tomorrow = [j.result() for j in jobs]
        climate = met.result()
    cut=now.hour
    def programs(src):
        return [r.get("local") for r in (src.get("plan") or {}).get("hours",[])] or [None]*24
    def readings(src, when, count):
        scada=src.get("scada") or [{} for _ in range(24)]
        return [dict(hour=h,actual=scada[h].get("real"),program=v,
                     **climate.get(f"{when}T{h:02d}:00",{})) for h,v in enumerate(programs(src)[:count])]
    # Entrada del modelo y firma de la emisión: el programa vigente, como siempre (vig_*). Lo que se
    # muestra (state) lleva el programa al cierre en las horas congeladas (referencias).
    vig_program,vig_readings,vig_prev=programs(op),readings(op,day,cut),readings(prior,before,24)[23]
    prev_file=(prior.get("plan") or {}).get("file")
    state=dict(date=str(day),source="amm",program=vig_program,readings=[dict(r) for r in vig_readings],
               previous=dict(vig_prev,program_file_vigente=prev_file),next_date=str(after),next_plans=[],next_issues=[],
               forecasts=[[] for _ in range(cut+1)], warnings=list(op.get("warnings",[])),
               queried=now.isoformat(timespec="seconds"),scada_at=op.get("scada_at"),plan_at=op.get("plan_at"),
               today_version=(op.get("plan") or {}).get("file"),climate_note="Open-Meteo · estimación nacional ponderada de 55 puntos.",
               archived=False)
    referencias(state,op.get("cierres") or {},prior.get("cierres") or {})
    last=vig_readings[-1] if cut else vig_prev
    mstate={**state,"program":vig_program,"readings":vig_readings,"previous":vig_prev}   # comparte next_issues
    with connect() as db:
        release_row=db.execute("SELECT release FROM live_run WHERE day=?",(str(day),)).fetchone()
        release=json.loads(release_row[0]) if release_row else current_release()
        root=model_root(release)
        @lru_cache(maxsize=48)
        def history(d):
            saved=cached(db,d) or {}
            sc=saved.get("scada") or [{} for _ in range(24)]
            ps=programs(saved)
            # Respaldo F3: posdespacho y programa recuperados del AMM si el histórico local no tiene la fecha.
            ar=archive().get(str(d)) or real_amm(d,db) or [None]*24; pr=program_archive().get(str(d)) or programa_amm(d,db) or [None]*24
            return [(r.get("real",ar[h]),ps[h] if ps[h] is not None else pr[h]) for h,r in enumerate(sc)]
        def weekly(d):
            arr=[r[0] for r in history(d)]
            return arr if all(v is not None for v in arr) else None
        state["preliminary"]=preliminary(day,weekly)
        tplan=tomorrow.get("plan")
        next_plan=dict(version=tplan["file"],program=programs(tomorrow),received_at=tomorrow.get("plan_at") or tomorrow["queried"]) if tplan else None
        prior_payload=db.execute("SELECT payload FROM live_run WHERE day=?",(str(day),)).fetchone()
        # Las versiones anteriores del programa de mañana siguen consultables junto a sus emisiones.
        state["next_plans"]=list(json.loads(prior_payload[0]).get("next_plans",[])) if prior_payload else []
        if next_plan:
            same=next((i for i,p in enumerate(state["next_plans"]) if p["version"]==next_plan["version"]),None)
            if same is None:state["next_plans"].append(next_plan)
            elif state["next_plans"][same]["program"]==next_plan["program"]:next_plan=state["next_plans"][same]
            else:state["next_plans"][same]=next_plan
        if last["actual"] is None:state["warnings"].append("DEM SNI pendiente para el último intervalo cerrado.")
        if not all(isinstance(v,(int,float)) and v>0 for v in [last["program"],*vig_program]):state["warnings"].append("Programa local pendiente.")
        if not all(math.isfinite(last.get(k,float("nan"))) for k in WEATHER):state["warnings"].append("Clima del cierre pendiente.")
        ready=last["actual"] is not None and all(v and v>0 for v in [last["program"],*vig_program]) and all(k in last for k in WEATHER)
        if ready:
            signature=hashlib.sha256(json.dumps([last,vig_program,state["today_version"],tplan and tplan["file"],programs(tomorrow)],sort_keys=True).encode()).hexdigest()
            exists=db.execute("SELECT 1 FROM live_issue WHERE day=? AND cut=? AND signature=?",(str(day),cut,signature)).fetchone()
            if not exists:
                curve=predict(load_weights(root),last,vig_program,cut)
                issue_next(mstate,cut,load_next(root),next_plan,state["queried"])
                event=state["next_issues"].pop()
                def past(i):
                    d=EPOCH+timedelta(days=i//24)
                    return tuple(float('nan') if v is None else v for v in history(d)[i%24])
                # Missing older hourly samples remain gaps in model comparisons.
                model_state={**mstate,"previous":{k:(float('nan') if v is None else v) for k,v in vig_prev.items()},
                      "readings":[dict(r,actual=r["actual"] if r["actual"] is not None else float('nan')) for r in vig_readings]}
                event["models"]=alternatives(model_state,cut,next_plan,past,root)
                if event["models"]:  # comparador a la vista, con la misma vigencia que SARIMAX y LightGBM
                    event["models"].update(elastic_net.comparador(model_state,cut,next_plan,past,root))
                from service import shadow
                event["sombra"]=shadow(model_state,cut,next_plan,past)  # Ridge v2: se archiva, no se muestra
                db.execute("INSERT INTO live_issue VALUES(?,?,?,?,?,?)",(str(day),cut,signature,event["issued"],json.dumps(event,allow_nan=False),json.dumps(curve)))
        # Todas las emisiones de cada corte (original, revisiones); la curva de hoy es la última del corte.
        for h,event,curve in db.execute("SELECT cut,event,forecast FROM live_issue WHERE day=? AND cut<=? ORDER BY cut,issued,rowid",(str(day),cut)):
            if h!=cut or ready:
                state["next_issues"].append(json.loads(event));state["forecasts"][h]=json.loads(curve)
        if not state["forecasts"][cut] and not ready:
            state["warnings"].append("Proyección pendiente de los insumos del corte.")
        db.execute("INSERT OR REPLACE INTO live_run VALUES(?,?,?)",(str(day),json.dumps(release),json.dumps(state,allow_nan=False)))
    return state

def archivado(day):
    """Pronóstico de un día pasado: el último live_run guardado, solo lectura (sin recalcular ni
    consultar el AMM), con el programa al cierre de las horas congeladas leído de la base."""
    from service import connect
    with connect() as db:
        row=db.execute("SELECT payload FROM live_run WHERE day=?",(str(day),)).fetchone()
        if not row:return None
        state=json.loads(row[0])
        cierres,previo=cierres_de(db,day),cierres_de(db,day-day_delta)
    return dict(referencias(state,cierres,previo),archived=True)

def _cabeceras(request, response):
    if request.headers.get("origin")=="null":response.headers["Access-Control-Allow-Origin"]="null"
    response.headers["Cache-Control"]="no-store"
    response.headers["Vary"]="Origin"

@router.get("/api/pronostico/dias",summary="Jornadas con pronóstico en vivo guardado (live_run)")
def live_days(request:Request, response:Response):
    from service import connect
    _cabeceras(request,response)
    with connect() as db:
        filas=db.execute("""SELECT day,json_extract(payload,'$.queried'),json_array_length(payload,'$.readings')
                            FROM live_run ORDER BY day DESC""").fetchall()
    hoy=datetime.now(GT).date()
    return [dict(date=d,queried=q,readings=n,archived=d<str(hoy)) for d,q,n in filas]

@router.get("/api/pronostico/{day}")
def live_forecast(day:date, request:Request, response:Response):
    from service import connect
    _cabeceras(request,response)
    today=datetime.now(GT).date()
    if day>today:raise HTTPException(422,"La fecha aún no comienza en Guatemala: no hay pronóstico en vivo.")
    if day<today:
        state=archivado(day)
        if state is None:raise HTTPException(404,"Sin pronóstico guardado para esa fecha.")
        return state
    with lock:
        now=datetime.now(GT)
        if day!=now.date():raise HTTPException(422,"La vista en vivo corresponde a la fecha de hoy en Guatemala.")
        with connect() as db:
            row=db.execute("SELECT payload FROM live_run WHERE day=?",(str(day),)).fetchone()
        if row:
            state=json.loads(row[0])
            elapsed=(now-datetime.fromisoformat(state["queried"])).total_seconds()
            if len(state["readings"])==now.hour and 0<=elapsed<60:return state
        return make_live(day,now)
