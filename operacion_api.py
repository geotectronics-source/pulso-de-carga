from datetime import date, datetime
import json
import sqlite3
from threading import Lock
from functools import lru_cache
from fastapi import APIRouter, HTTPException, Request, Response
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
    data=operation_data(day)
    with connect() as db:
        return dict(data,marks=[] if portable else [dict(r) for r in db.execute("SELECT hour,file,position,nemo,marked FROM operation_umd WHERE day=?",(str(day),))])

def operation_data(day,force=False):
    """Lectura de Operación con caché de 60 s. force=True consulta la fuente aunque el caché esté
    vigente (cierre horario); si la consulta falla se conserva la última lectura disponible."""
    from service import connect
    with refresh_lock(day),connect() as db:
        data=cached(db,day)
        if force or data is None or (datetime.now(GT)-datetime.fromisoformat(data["queried"])).total_seconds()>60:
            update=collect(day)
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

def congelados(db,day,data):
    """Superpone a la lectura las horas ya congeladas por el cierre horario (tabla cierre): la API,
    el tablero, make_live (live_run, Excel) y WhatsApp muestran el mismo DEM SNI, interconexión y
    tecnologías aunque el AMM revise después la gráfica. La caché guarda la lectura cruda."""
    try:
        filas=db.execute("SELECT hora,valores,fuentes,congelado FROM cierre WHERE dia=?",(str(day),)).fetchall()
    except sqlite3.OperationalError:
        return data  # base sin el esquema del cierre horario
    if not filas:
        return data
    scada=[dict(x or {}) for x in (data.get("scada") or [{} for _ in range(24)])]
    for hora,valores,fuentes,congelado in filas:
        v,f=json.loads(valores),json.loads(fuentes)
        fijo=dict(f.get("generacion_nacional",{}).get("tecnologias") or {},real=v.get("demanda_local_observada"),
                  inter=v.get("interconexion_observada"))
        scada[hora].update({k:x for k,x in fijo.items() if x is not None and (k in MEDIDOS or k in ("real","inter"))})
    return dict(data,scada=scada,congeladas={str(h):c for h,_,_,c in filas})

class Mark(BaseModel):
    file:str=Field(min_length=1,max_length=100)
    position:int=Field(ge=1)
    nemo:str=Field(min_length=1,max_length=100)

@router.put("/api/operacion/{day}/umd/{hour}")
def mark(day:date,hour:int,choice:Mark):
    from service import connect
    if not 0<=hour<24:raise HTTPException(422,"Hora fuera de la jornada")
    with connect() as db:
        db.execute("BEGIN IMMEDIATE")
        data=cached(db,day)
        plan=(data or {}).get("plan")
        if not plan or plan["file"]!=choice.file:raise HTTPException(409,"Actualiza el programa antes de marcar la UMD.")
        group=next(g for g in plan["groups"] if g["start"]<=hour<=g["end"])
        if choice.position>len(group["units"]) or group["units"][choice.position-1][0]!=choice.nemo:
            raise HTTPException(409,"La unidad no coincide con la lista vigente.")
        when=datetime.now(GT).isoformat(timespec="seconds")
        db.execute("INSERT OR REPLACE INTO operation_umd VALUES(?,?,?,?,?,?)",
                   (str(day),hour,choice.file,choice.position,choice.nemo,when))
        return dict(hour=hour,file=choice.file,position=choice.position,nemo=choice.nemo,marked=when)
