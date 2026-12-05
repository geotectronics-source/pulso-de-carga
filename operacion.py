"""Programa diario y mediciones públicas de operación del AMM, en hora de Guatemala."""
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime
from html.parser import HTMLParser
from io import BytesIO
import json
import math
import re
import unicodedata
from urllib.parse import urljoin, urlsplit
from urllib.request import Request, urlopen
from openpyxl import load_workbook
from horizon import GT

PUBLIC = "https://www.amm.org.gt/"
SCADA = "https://wl12.amm.org.gt/GraficaPW/graficaAreaScada?dt="
TECH = {"TURBINA DE VAPOR":"vapor","TURBINA DE GAS":"gas","MOTOR RECIPROCANTE":"motores",
        "HIDROELECTRICA":"hidro","GEOTERMICA":"geo","FOTOVOLTAICA":"solar","EOLICO":"viento"}
FIELDS = {**TECH,"INTERCONEXION":"inter","DEM SNI":"real","DEMANDA LOCAL PROG":"programada"}

def get(url):
    with urlopen(Request(url,headers={"User-Agent":"Pulso-Demanda/1.0"}),timeout=18) as response:
        return response.read()

class Links(HTMLParser):
    def __init__(self):
        super().__init__()
        self.urls=[]

    def handle_starttag(self,tag,attrs):
        if tag=="a" and dict(attrs).get("href"):
            self.urls.append(urljoin(PUBLIC,dict(attrs)["href"]))

def program_url(day):
    stamp=day.strftime("%d%m%Y")
    page=f"{PUBLIC}pd.php?fecha={stamp}&mes={day.month}&anio={day.year}"
    parser=Links()
    parser.feed(get(page).decode("utf8",errors="replace"))
    choices=[]
    for link in parser.urls:
        parts=urlsplit(link)
        name=parts.path.rsplit("/",1)[-1]
        match=re.fullmatch(rf"WEB{stamp}(?:V(\d+))?(?:_PUBLICADO)?\.xlsx",name,re.I)
        if parts.scheme=="https" and parts.hostname=="www.amm.org.gt" and match:
            choices.append((int(match[1] or 0),link))
    if not choices:
        raise ValueError("El AMM aún no lista un programa diario para esta fecha.")
    return max(choices)[1]

def norm(value):
    return "".join(c for c in unicodedata.normalize("NFD",str(value).upper().strip()) if not unicodedata.combining(c))

def number(x):
    v=float(x)
    if not math.isfinite(v):
        raise ValueError("Valor no finito en el AMM.")
    return v

def minute(t):
    h,m=map(int,str(t).strip().split(":")[:2])
    return h*60+m

def add_poe(book, hours):
    if "POE" not in book.sheetnames:
        return
    rows = iter(book["POE"].values)
    fields = ["DE", "A", "(US$/MWH)", "CENTRALGENERADORA"]
    for row in rows:
        labels = [norm(cell).replace(" ", "").rstrip(":") for cell in row]
        if all(field in labels for field in fields):
            start, end, price, plant = [labels.index(field) for field in fields]
            break
    else:
        return
    for row in rows:
        try:
            lo, hi = minute(row[start]), minute(row[end]) or 1440
            value = number(row[price])
        except (TypeError, ValueError):
            continue
        if 0 <= lo < hi <= 1440 and lo % 60 == 0 and hi % 60 == 0:
            for h in range(lo // 60, hi // 60):
                hours[h].update(poe=value, poe_plant=str(row[plant] or "").strip())

BANDS={"MIN":"MINIMA","MED":"MEDIA","MAX":"MAXIMA"}

def poe_bands(book):
    """Banda de demanda (MINIMA/MEDIA/MAXIMA) de cada hora según la columna BANDA de POE, o None."""
    if "POE" not in book.sheetnames:
        return None
    rows=iter(book["POE"].values)
    for row in rows:
        labels=[norm(cell).replace(" ","").rstrip(":") for cell in row]
        if all(k in labels for k in ("BANDA","DE","A")):
            col,start,end=[labels.index(k) for k in ("BANDA","DE","A")]
            break
    else:
        return None
    bands,current=[None]*24,None
    for row in rows:
        if row[col] not in (None,""):
            current=BANDS.get(norm(row[col])[:3])
        try:
            lo,hi=minute(row[start]),minute(row[end]) or 1440
        except (TypeError,ValueError,IndexError):
            continue
        if current and 0<=lo<hi<=1440 and lo%60==0 and hi%60==0:
            for h in range(lo//60,hi//60):
                bands[h]=current
    return bands if all(bands) else None

def runs(hours):
    """Tramos contiguos de horas: {6,7,8,12} -> [[6,8],[12,12]]."""
    out=[]
    for h in sorted(hours):
        if out and out[-1][1]==h-1:out[-1][1]=h
        else:out.append([h,h])
    return out

def spans(hours):
    """Horas como texto legible: {6,7,8,12} -> '06:00-08:59, 12:00-12:59'."""
    return ", ".join(f"{a:02d}:00-{b:02d}:59" for a,b in runs(hours))

def parse_plan(raw,day,filename):
    """Lee DEM/Local, intercambios, POE y listas de mérito del programa diario.

    Tolera tres variantes publicadas por el AMM y las informa en "avisos": "OD" (oferta
    disponible, sin intercambio programado) en SER-I o MEX-I se toma como 0 MW, igual que
    hace el propio balance Local = Total - SER - MEX del libro; listas de mérito rotuladas
    sin horario (DEMANDA MÍNIMA/MEDIA/MÁXIMA) toman las horas de la columna BANDA de POE;
    rótulos de LDM sin lista debajo (plantilla de ago-sep 2026) se descartan.
    DEM/Local nunca se completa: cualquier valor no numérico rechaza el libro."""
    try:
        book=load_workbook(BytesIO(raw),read_only=True,data_only=True)
    except Exception as exc:
        raise ValueError("El archivo no es un libro de Excel válido.") from exc
    try:
        if not {"PROGRAMA","LDM"}<=set(book.sheetnames):
            raise ValueError("El libro no tiene las hojas PROGRAMA y LDM.")
        rows=iter(book["PROGRAMA"].values)
        headers=[next(rows) for _ in range(17)]
        if not isinstance(headers[2][3],datetime) or headers[2][3].date()!=day:
            raise ValueError("La fecha del programa no coincide.")
        labels=[norm(x) for x in headers[10]]
        indexes=[labels.index(k) for k in ("SER-I","MEX-I","LOCAL")]
        if norm(headers[9][indexes[-1]])!="DEM":
            raise ValueError("No se identificó DEM Local.")
        hours=[dict(ser=0.,mex=0.,local=0.) for _ in range(24)]
        od={}
        prev=0
        for row in rows:
            lo,hi=minute(row[0])-1,minute(row[1]) or 1440
            if lo!=prev or not lo<hi<=1440:
                raise ValueError("El programa contiene un intervalo discontinuo.")
            for h in range(lo//60,(hi-1)//60+1):
                share=(min(hi,(h+1)*60)-max(lo,h*60))/60
                for k,i in zip(("ser","mex","local"),indexes):
                    if k!="local" and norm(row[i])=="OD":
                        od.setdefault(labels[i],set()).add(h)
                        continue
                    hours[h][k]+=number(row[i])*share
            prev=hi
            if hi==1440:break
        if prev!=1440:
            raise ValueError("El programa no cubre el día completo.")
        add_poe(book, hours)
        avisos=[f"{k} marcado OD (oferta disponible, sin intercambio programado) en {spans(v)}; se toma 0 MW."
                for k,v in sorted(od.items())]
        groups=[]
        current=ready=None
        for row in book["LDM"].values:
            a,b,p,c=(tuple(row)+(None,)*4)[:4]
            m=re.fullmatch(r"(DEMANDA[^_]+)_(\d\d):00_(\d\d):59",norm(a))
            band=re.fullmatch(r"DEMANDA (MINIMA|MEDIA|MAXIMA)",norm(a))
            if m or band:
                current=(dict(label=str(a).split("_")[0].strip().capitalize(),start=int(m[2]),end=int(m[3]),units=[]) if m
                         else dict(label=str(a).strip().capitalize(),band=band[1],units=[]))
                groups.append(current)
                ready=False
            elif current and not ready and norm(a)=="NEMO" and norm(b)=="PLANTA GENERADORA":
                ready=True  # solo una tabla Nemo/Planta Generadora es lista de mérito (no FPNE de interconexiones)
            elif current and current["units"] and not a:
                current=None
            elif ready and current and isinstance(a,str) and isinstance(b,str) and isinstance(p,(int,float)) and isinstance(c,(int,float)):
                current["units"].append([str(a).strip(),str(b).strip(),number(p),number(c)])
        empty=sum(not g["units"] for g in groups)
        if empty and empty<len(groups):
            avisos.append(f"LDM: {empty} rótulo(s) sin lista debajo; se ignoran.")
            groups=[g for g in groups if g["units"]]
        bands=poe_bands(book) if groups and all("band" in g for g in groups) else None
        if bands:
            avisos.append("LDM sin horario en los rótulos; horas tomadas de la columna BANDA de POE.")
            groups=sorted((dict(label=g["label"],start=a,end=b,units=[u[:] for u in g["units"]])
                           for g in groups for a,b in runs(h for h in range(24) if bands[h]==g["band"])),
                          key=lambda g:g["start"])
        if any("band" in g or not g["units"] for g in groups) or [h for g in groups for h in range(g["start"],g["end"]+1)]!=list(range(24)):
            raise ValueError("Las listas de mérito no cubren las 24 horas.")
        out=dict(file=filename,groups=groups,hours=hours)
        if avisos:out["avisos"]=avisos
        return out
    except (KeyError,IndexError,TypeError,AttributeError,StopIteration) as exc:
        raise ValueError(f"Estructura del programa no reconocida ({type(exc).__name__}: {exc}).") from exc
    finally:
        book.close()

def parse_scada(raw,day,when):
    hours=[{} for _ in range(24)]
    for row in json.loads(raw):
        key=FIELDS.get(norm(row["tipo"]))
        h=int(row["hora"])-1
        if key and 0<=h<24 and row["potencia"] is not None:
            hours[h][key]=number(row["potencia"])
    for h,row in enumerate(hours):
        if day>when.date() or (day==when.date() and h>=when.hour) or row.get("real") is None:
            hours[h]={}
    return hours

EN_CURSO = (*TECH.values(),"inter","programada")

def parse_en_curso(raw,day,when):
    """Hora en curso (aún no cerrada) de la gráfica del AMM, solo para mostrarla aparte en Operación.
    El AMM dibuja la hora que transcurre con generación parcial: su «hora N» es (N-1):01–N:00, así que
    a las 10:35 publica la hora 11 (índice 10 de Pulso, 10:00–11:00). Se toman las siete tecnologías,
    la interconexión y la demanda programada; el DEM SNI se ignora aunque aparezca, porque la hora no
    ha cerrado. Devuelve None si la fecha no es la de la consulta o si las siete tecnologías no suman
    generación positiva: el AMM no deja en nulo las horas que aún no llena, manda 0.0 en todas las
    tecnologías (así salen las horas futuras del día). Un 0.0 suelto dentro de una hora con
    generación se respeta (las turbinas de gas o la solar de noche valen 0 de verdad).
    Nunca entra en scada: cierres, reportes, desvíos, alertas, Excel y asistente no la leen."""
    if day!=when.date():
        return None
    h=when.hour
    values=dict.fromkeys(EN_CURSO)
    for row in json.loads(raw):
        key=FIELDS.get(norm(row["tipo"]))
        if key in values and int(row["hora"])-1==h and row["potencia"] is not None:
            values[key]=number(row["potencia"])
    if sum(max(0.0,values[k] or 0.0) for k in TECH.values())<=0:
        return None
    return dict(hora=h,hora_amm=h+1,etiqueta=f"Hora {h+1} · {h:02d}:00–{h+1:02d}:00 GT",
                consultado=when.isoformat(timespec="seconds"),parcial=True,**values)

def collect(day):
    now=datetime.now(GT)
    def plan():
        # El programa sale de la recuperación del AMM (F3): cola con espera, versiones guardadas y
        # primera recepción de la versión vigente (original o mayor V).
        from amm_recuperacion import plan_operacion
        return plan_operacion(day,now)
    def motivo(exc):
        # Texto en español para el operador; el detalle técnico en inglés solo si no es un caso conocido.
        if isinstance(exc,TimeoutError) or "timed out" in str(exc):
            return "el AMM no respondió a tiempo (se reintenta en la próxima consulta)."
        if type(exc).__name__ in ("URLError","ConnectionError","ConnectionRefusedError","gaierror"):
            return "sin conexión con el AMM (se reintenta en la próxima consulta)."
        return str(exc)[:180]
    def measurements():
        # Una sola descarga de la gráfica: horas cerradas (scada) y hora en curso (en_curso).
        raw=get(SCADA+day.strftime("%d/%m/%Y"))
        scada=parse_scada(raw,day,now)
        try:
            en_curso=parse_en_curso(raw,day,now)
        except Exception:  # noqa: BLE001 — la hora en curso es informativa; no tumba la lectura
            en_curso=None
        return scada,en_curso
    out=dict(date=day.isoformat(),queried=now.isoformat(timespec="seconds"),warnings=[],en_curso=None)
    with ThreadPoolExecutor(max_workers=2) as executor:
        jobs={key:executor.submit(fn) for key,fn in (("plan",plan),("scada",measurements))}
        for key,job in jobs.items():
            try:
                if key=="scada":
                    out["scada"],out["en_curso"]=job.result()
                else:
                    out[key]=job.result()
            except Exception as exc:
                out[key]=None
                out["warnings"].append(("Programa" if key=="plan" else "Generación real")+": "+motivo(exc))
    if out.get("plan") and out["plan"].get("aviso_recuperacion"):
        out["warnings"].append("Programa: "+out["plan"]["aviso_recuperacion"])
    return out
