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

def parse_plan(raw,day,filename):
    book=load_workbook(BytesIO(raw),read_only=True,data_only=True)
    try:
        rows=iter(book["PROGRAMA"].values)
        headers=[next(rows) for _ in range(17)]
        if headers[2][3].date()!=day:
            raise ValueError("La fecha del programa no coincide.")
        labels=[norm(x) for x in headers[10]]
        indexes=[labels.index(k) for k in ("SER-I","MEX-I","LOCAL")]
        if norm(headers[9][indexes[-1]])!="DEM":
            raise ValueError("No se identificó DEM Local.")
        hours=[dict(ser=0.,mex=0.,local=0.) for _ in range(24)]
        prev=0
        for row in rows:
            lo,hi=minute(row[0])-1,minute(row[1]) or 1440
            if lo!=prev or not lo<hi<=1440:
                raise ValueError("El programa contiene un intervalo discontinuo.")
            for h in range(lo//60,(hi-1)//60+1):
                share=(min(hi,(h+1)*60)-max(lo,h*60))/60
                for k,i in zip(("ser","mex","local"),indexes):
                    hours[h][k]+=number(row[i])*share
            prev=hi
            if hi==1440:break
        if prev!=1440:
            raise ValueError("El programa no cubre el día completo.")
        add_poe(book, hours)
        groups=[]
        current=None
        for row in book["LDM"].values:
            a,b,p,c=row[:4]
            m=re.fullmatch(r"(DEMANDA[^_]+)_(\d\d):00_(\d\d):59",norm(a))
            if m:
                current=dict(label=str(a).split("_")[0].strip().capitalize(),start=int(m[2]),end=int(m[3]),units=[])
                groups.append(current)
            elif current and current["units"] and not a:
                current=None
            elif current and isinstance(a,str) and isinstance(b,str) and isinstance(p,(int,float)) and isinstance(c,(int,float)):
                current["units"].append([str(a).strip(),str(b).strip(),number(p),number(c)])
        if [h for g in groups for h in range(g["start"],g["end"]+1)]!=list(range(24)) or any(not g["units"] for g in groups):
            raise ValueError("Las listas de mérito no cubren las 24 horas.")
        return dict(file=filename,groups=groups,hours=hours)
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

def collect(day):
    now=datetime.now(GT)
    def plan():
        url=program_url(day)
        return {**parse_plan(get(url),day,url.rsplit("/",1)[-1]),"url":url}
    def measurements():
        return parse_scada(get(SCADA+day.strftime("%d/%m/%Y")),day,now)
    out=dict(date=day.isoformat(),queried=now.isoformat(timespec="seconds"),warnings=[])
    with ThreadPoolExecutor(max_workers=2) as executor:
        jobs={key:executor.submit(fn) for key,fn in (("plan",plan),("scada",measurements))}
        for key,job in jobs.items():
            try:
                out[key]=job.result()
            except Exception as exc:
                out[key]=None
                out["warnings"].append(("Programa" if key=="plan" else "Generación real")+": "+str(exc)[:180])
    return out
