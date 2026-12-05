from datetime import date, datetime
import json
import os
import sqlite3
from threading import Lock
from functools import lru_cache
from urllib.parse import urlsplit
from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field
from operacion import collect
from horizon import GT

router=APIRouter()
@lru_cache(maxsize=64)
def refresh_lock(day):
    return Lock()

def setup_operation(db):
    db.executescript("""
    CREATE TABLE IF NOT EXISTS operation_day(day TEXT PRIMARY KEY, payload TEXT NOT NULL);
    CREATE TABLE IF NOT EXISTS operation_umd(day TEXT, hour INTEGER, file TEXT, position INTEGER,
        nemo TEXT, marked TEXT, PRIMARY KEY(day,hour,file));
    """)

def cached(db,day):
    row=db.execute("SELECT payload FROM operation_day WHERE day=?",(str(day),)).fetchone()
    return json.loads(row[0]) if row else None

@router.get("/api/operacion/{day}")
def operation(day:date,response:Response,request:Request):
    from service import connect
    # Only the public read endpoint is available to a portable HTML opened from disk.
    portable=request.headers.get("origin")=="null"
    if portable:
        response.headers["Access-Control-Allow-Origin"]="null"
    response.headers["Vary"]="Origin"
    response.headers["Cache-Control"]="no-store"
    data=programa_al_cierre(operation_data(day))
    data=dict(data,en_curso=en_curso_vigente(day,data.get("en_curso")),consolidado=data.get("consolidado") or {})
    with connect() as db:
        return dict(data,marks=[] if portable else [dict(r) for r in db.execute("SELECT hour,file,position,nemo,marked FROM operation_umd WHERE day=?",(str(day),))])

def _ahora():
    return datetime.now(GT)

def en_curso_vigente(day,en_curso):
    """La hora en curso (operacion.parse_en_curso) solo se entrega si ``day`` es hoy en GT y sigue
    siendo la hora actual: el caché de 60 s puede guardar la de las 10:59 y servirse a las 11:00."""
    ahora=_ahora()
    if not isinstance(en_curso,dict) or str(day)!=ahora.date().isoformat() or en_curso.get("hora")!=ahora.hour:
        return None
    return en_curso

def operation_data(day,force=False):
    """Lectura de Operación con caché de 60 s. force=True consulta la fuente aunque el caché esté
    vigente (cierre horario); si la consulta falla se conserva la última lectura disponible.
    ``en_curso`` (hora aún abierta, generación parcial del AMM) sale de la misma descarga que
    ``scada`` y nunca se arrastra de una lectura anterior: si la gráfica falla queda en None."""
    from service import connect
    with refresh_lock(day),connect() as db:
        data=cached(db,day)
        if force or data is None or (datetime.now(GT)-datetime.fromisoformat(data["queried"])).total_seconds()>60:
            update=collect(day)
            update["en_curso"]=update.get("en_curso") if update.get("scada") is not None else None
            for k in ("scada","plan"):
                if update[k] is not None:
                    # plan_at: instante real en que Pulso recibió por primera vez la versión vigente.
                    update[k+"_at"]=(k=="plan" and update[k].get("primera_recepcion")) or update["queried"]
                elif data and data.get(k) is not None:
                    update[k],update[k+"_at"]=data[k],data[k+"_at"]
            db.execute("INSERT OR REPLACE INTO operation_day VALUES(?,?)",(str(day),json.dumps(update)))
            data=update
        return congelados(db,day,data)

MEDIDOS=("vapor","geo","viento","solar","hidro","gas","motores")

# Programa congelado en el cierre (cierre_horario.campos) → claves de plan["hours"][h].
PROGRAMA=(("local","demanda_programada"),("ser","ser_i_programado"),("mex","mex_i_programado"),
          ("poe","poe_programado"),("poe_plant","poe_central"))

def _num(v):
    return isinstance(v,(int,float)) and not isinstance(v,bool) and v==v and abs(v)!=float("inf")

def _consulta(db,sql,args):
    try:
        return db.execute(sql,args).fetchall()
    except sqlite3.OperationalError:
        return []  # base sin el esquema del cierre horario

def resumen_cierres(db,day,filas,plan=None):
    """{"HH": {...}} de las horas congeladas: programa al cierre (archivo, versión y los cinco campos),
    real, desvío con el mismo redondeo del reporte (cierre_horario._pct guardado en el cierre y
    _pct_texto), alerta, UMD congelada, reporte y resumen de mensajes, más el programa vigente ahora
    para la misma hora (``vigente``) y si difiere del congelado (``revisado``)."""
    from cierre_horario import _pct_texto
    from engine import breach
    reportes={r[0]:r for r in _consulta(db,"SELECT hora,valores,creado,tardio FROM reporte WHERE dia=?",(str(day),))}
    mensajes={}
    for hora,estado,n in _consulta(db,"""SELECT hora,estado,count(*) FROM mensajes WHERE dia=? AND tipo!='incidencia'
                                        GROUP BY hora,estado""",(str(day),)):
        mensajes.setdefault(hora,{})[estado]=n
    incidencias={r[0]:r[1] for r in _consulta(db,"SELECT hora,count(*) FROM cierre_incidencia WHERE hora LIKE ? GROUP BY hora",
                                               (f"{day}T%",))}
    horas_vig=(plan or {}).get("hours") or []
    out={}
    for hora,valores,fuentes,congelado in filas:
        v,f=json.loads(valores),json.loads(fuentes)
        pf=f.get("demanda_programada") or {}
        prog={k:v.get(src) for k,src in PROGRAMA}
        real,local=v.get("demanda_local_observada"),prog["local"]
        ok=_num(real) and _num(local) and local>0
        rep=reportes.get(hora)
        alerta=bool(json.loads(rep[1]).get("alerta")) if rep else (breach(real,local) if ok else False)
        vig_h=(horas_vig[hora] if hora<len(horas_vig) else None) or {}
        vigente=dict(archivo=plan.get("file"),**{k:vig_h.get(k) for k,_ in PROGRAMA}) if plan else None
        out[str(hora)]=dict(
            hora=hora,congelado=congelado,archivo=pf.get("archivo"),version=pf.get("version"),clase=pf.get("clase"),
            recepcion=pf.get("recepcion"),programa=prog,real=real,
            desvio_pct=v.get("desvio_pct") if _num(v.get("desvio_pct")) else None,
            desvio_texto=_pct_texto(real,local) if ok else None,alerta=alerta,
            umd=v.get("ultima_maquina_despachada"),reportado=rep is not None,
            tardio=bool(rep[3]) if rep else None,reporte_creado=rep[2] if rep else None,
            mensajes=mensajes.get(hora,{}),incidencias=incidencias.get(f"{day}T{hora:02d}",0),
            vigente=vigente,
            revisado=vigente is not None and (vigente["archivo"]!=pf.get("archivo") or any(vigente[k]!=prog[k] for k,_ in PROGRAMA)))
    return out

def cierres_de(db,day,plan=None):
    """Metadatos de las horas congeladas del día leyendo solo la base (sin consultar el AMM)."""
    filas=_consulta(db,"SELECT hora,valores,fuentes,congelado FROM cierre WHERE dia=? ORDER BY hora",(str(day),))
    if plan is None:
        plan=(cached(db,day) or {}).get("plan")
    return resumen_cierres(db,day,filas,plan) if filas else {}

def congelados(db,day,data):
    """Superpone a la lectura las horas ya congeladas por el cierre horario (tabla cierre): la API,
    el tablero, make_live (live_run, Excel) y WhatsApp muestran el mismo DEM SNI, interconexión y
    tecnologías aunque el AMM revise después la gráfica. La caché guarda la lectura cruda.
    ``cierres`` lleva por hora congelada el programa al cierre y su estado (resumen_cierres); el
    programa de plan["hours"] lo superpone solo /api/operacion (programa_al_cierre): las etapas del
    cierre y la consulta siguen leyendo aquí el programa vigente.
    ``consolidado`` (consolidado_amm) guarda aparte lo que el AMM publica ahora para esas mismas horas;
    no modifica scada, cierres ni reportes."""
    filas=_consulta(db,"SELECT hora,valores,fuentes,congelado FROM cierre WHERE dia=? ORDER BY hora",(str(day),))
    if not filas:
        return dict(data,cierres={},consolidado={})
    consolidado=consolidado_amm(data,filas)
    scada=[dict(x or {}) for x in (data.get("scada") or [{} for _ in range(24)])]
    for hora,valores,fuentes,congelado in filas:
        v,f=json.loads(valores),json.loads(fuentes)
        fijo=dict(f.get("generacion_nacional",{}).get("tecnologias") or {},real=v.get("demanda_local_observada"),
                  inter=v.get("interconexion_observada"))
        scada[hora].update({k:x for k,x in fijo.items() if x is not None and (k in MEDIDOS or k in ("real","inter"))})
    return dict(data,scada=scada,congeladas={str(h):c for h,_,_,c in filas},
                cierres=resumen_cierres(db,day,filas,data.get("plan")),consolidado=consolidado)

def consolidado_amm(data,filas):
    """{"HH": {...}} con la lectura actual del AMM (cruda, sin el congelado encima) de cada hora
    congelada que hoy tiene DEM SNI. El AMM consolida después del cierre (de 5 a 2 decimales) y a
    veces revisa bastante; el cierre y el reporte se quedan congelados a propósito y esto solo se
    muestra aparte. dif_real = DEM SNI actual − DEM SNI congelado (MW, 2 decimales); generacion es la
    suma de las siete tecnologías en el orden de cierre_horario.TECNOLOGIAS si las siete son números."""
    crudo=data.get("scada") or []
    consultado=data.get("scada_at") or data.get("queried")
    out={}
    for hora,valores,_,_ in filas:
        x=(crudo[hora] if 0<=hora<len(crudo) else None) or {}
        if not _num(x.get("real")):
            continue
        tech={k:x.get(k) if _num(x.get(k)) else None for k in MEDIDOS}
        total=None
        if all(_num(v) for v in tech.values()):
            total=0
            for k in MEDIDOS:
                total+=tech[k]
        fijo=json.loads(valores).get("demanda_local_observada")
        out[str(hora)]=dict(real=x["real"],inter=x.get("inter") if _num(x.get("inter")) else None,**tech,
                            generacion=total,consultado=consultado,
                            dif_real=round(x["real"]-fijo,2) if _num(fijo) else None)
    return out

def programa_al_cierre(data):
    """Decisión del equipo: una hora ya cerrada se muestra con el programa congelado en su cierre
    (demanda programada, SER-I, MEX-I, POE y central); las horas abiertas, con el vigente. plan.file
    sigue siendo el archivo vigente; el de cada hora congelada está en cierres[HH].archivo."""
    plan,cierres=data.get("plan"),data.get("cierres") or {}
    if not plan or not plan.get("hours") or not cierres:
        return data
    hours=[dict(x or {}) for x in plan["hours"]]
    for h,c in cierres.items():
        if int(h)<len(hours):
            hours[int(h)].update(c["programa"])
    return dict(data,plan=dict(plan,hours=hours))

def autorizar_operador(request:Request):
    """Acciones de escritura del tablero (marca de la UMD, PUT de jornadas, solicitar fecha al AMM).
    Un navegador (envía Origin o Sec-Fetch-Site) solo puede llamarlas desde el mismo sitio y con un
    Host de PULSO_HOSTS (evita el DNS rebinding contra localhost); los clientes sin navegador (Airflow,
    replay.py, curl) pasan. Con PULSO_OPERADOR_TOKEN definido se exige X-Pulso-Token a todos."""
    from asistente import host_permitido
    from cierre_horario import _igual
    h=request.headers
    origen,sitio,host=h.get("origin"),h.get("sec-fetch-site"),h.get("host")
    if origen is not None or sitio is not None:
        if sitio not in (None,"same-origin","none") or (origen is not None and urlsplit(origen).netloc!=host):
            raise HTTPException(403,"Esta acción solo se hace desde el tablero de Pulso (mismo sitio).")
        if not host_permitido(host):
            raise HTTPException(403,"Host no permitido para esta acción (configure PULSO_HOSTS).")
    token=os.getenv("PULSO_OPERADOR_TOKEN","").strip()
    if token and not _igual(h.get("x-pulso-token"),token):
        raise HTTPException(401,"Falta o no coincide X-Pulso-Token del operador.")

class Mark(BaseModel):
    file:str=Field(min_length=1,max_length=100)
    position:int=Field(ge=1)
    nemo:str=Field(min_length=1,max_length=100)

@router.put("/api/operacion/{day}/umd/{hour}",dependencies=[Depends(autorizar_operador)])
def mark(day:date,hour:int,choice:Mark):
    from service import connect
    if not 0<=hour<24:raise HTTPException(422,"Hora fuera de la jornada")
    with connect() as db:
        db.execute("BEGIN IMMEDIATE")
        data=cached(db,day)
        plan=(data or {}).get("plan")
        if not plan or plan["file"]!=choice.file:raise HTTPException(409,"Actualiza el programa antes de marcar la UMD.")
        group=next((g for g in plan.get("groups") or [] if g["start"]<=hour<=g["end"]),None)
        if group is None:raise HTTPException(409,"El programa vigente no tiene lista de mérito para esa hora.")
        if choice.position>len(group["units"]) or group["units"][choice.position-1][0]!=choice.nemo:
            raise HTTPException(409,"La unidad no coincide con la lista vigente.")
        when=datetime.now(GT).isoformat(timespec="seconds")
        db.execute("INSERT OR REPLACE INTO operation_umd VALUES(?,?,?,?,?,?)",
                   (str(day),hour,choice.file,choice.position,choice.nemo,when))
        return dict(hour=hour,file=choice.file,position=choice.position,nemo=choice.nemo,marked=when)
