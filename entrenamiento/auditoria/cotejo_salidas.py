"""Cotejo permanente de las salidas de Pulso para las mismas horas (solo GET; no escribe en el servicio).

Para un día (por omisión, hoy en Guatemala) y sus horas (por omisión, todas las congeladas por el
cierre de las HH:05) compara, hora por hora, lo que muestra o guarda cada salida:

  pron      /api/pronostico/{día}        datos de la pestaña Pronóstico (readings[h], cierres[h])
  pron_prev /api/pronostico/{día+1}      «23:00 del día anterior» (previous) tras el cambio de día
  oper      /api/operacion/{día}         pestaña Operación (cuadros: progOf(h), scada[h], UMD)
  excel     dist/export.js en node       hoja «Jornada» del Excel generado sobre el payload de pron
  cierre    /api/cierre/{día}T{HH}       valores congelados en la tabla cierre (la referencia)
  reporte   /api/reportes/{día}          valores guardados del reporte y su texto (WhatsApp)
  consulta  /api/consulta/hora           datos del asistente (MCP y pestaña Asistente)

Campos: intervalo (si el reporte o el Excel traen la «Hora N» del AMM, debe ser inicio + 1), DEM SNI, demanda programada (al cierre si la hora está congelada), referencia
(«Programa al cierre» / «Programa vigente»), archivo y versión del programa, desvío % (guardado y
texto), alerta, generación nacional, interconexión, SER-I, MEX-I, UMD (la del cierre y la mostrada),
POE y central. Los valores guardados se comparan exactos (==); los textos se comparan con el
formato de cada salida reproducido aquí (Intl es-GT y toFixed de JS en el tablero, f"{v:,.1f}" y
_pct_texto de cierre_horario en el reporte y la consulta), sin unidades. Un campo ausente en una
salida es «no aplica» (no lo trae); un null es un valor (el tablero muestra «—»).

Uso:
  .venv/Scripts/python.exe entrenamiento/auditoria/cotejo_salidas.py [--base URL] [--dia AAAA-MM-DD]
      [--hora H ...] [--js servidor|local] [--dist CARPETA] [--sin-excel] [--solo-diferencias] [--guardar]
      [--salida ARCHIVO]

--dia del día anterior (con su hora 23) cubre el cambio de día: suma la fuente pron_prev (previous
del payload de hoy). --js servidor (omisión) baja app.js, next.js, export.js y JSZip del mismo
--base (el código que ve el usuario); --js local usa --dist (dist/ del repositorio). --guardar
escribe entrenamiento/auditoria/evidencia_cotejo_salidas.json, u otro archivo con --salida (con
fecha, para no sobrescribir la evidencia anterior); lleva modo, generado, commit, sin_commit y comando. Un
archivo de evidencia que ya existe (p. ej. el de F6) no se reemplaza salvo con --sobrescribir. Salida: 0 sin diferencias,
1 con alguna diferencia (o una fuente obligatoria faltante para una hora cerrada), 2 error de uso
o de infraestructura (servicio o node inaccesibles).
"""
import argparse
import json
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
import zipfile
from collections import Counter
from datetime import date, datetime, timedelta, timezone
from decimal import ROUND_HALF_EVEN, ROUND_HALF_UP, ROUND_UP, Decimal
from pathlib import Path

from metadatos_git import sin_commit   # misma carpeta que este script

GT = timezone(timedelta(hours=-6))          # Guatemala, sin horario de verano
AQUI = Path(__file__).resolve().parent
RAIZ = AQUI.parents[1]
EVIDENCIA = AQUI / "evidencia_cotejo_salidas.json"
AYUDANTE = AQUI / "excel_desde_export.js"
UMBRAL = 5
TECNOLOGIAS = ("vapor", "geo", "viento", "solar", "hidro", "gas", "motores")   # orden de operacion.js y cierre
FUENTES = ("pron", "pron_prev", "oper", "excel", "cierre", "reporte", "consulta")
PREFERENCIA = ("cierre", "reporte", "consulta", "oper", "pron", "pron_prev", "excel")
CAMPOS = (
    "intervalo",
    "dem_sni", "dem_sni·texto",
    "programa", "programa·texto", "referencia", "archivo", "version",
    "desvio_pct", "desvio·texto", "alerta",
    "generacion", "generacion·texto",
    "interconexion", "interconexion·texto",
    "ser_i", "ser_i·texto",
    "mex_i", "mex_i·texto",
    "umd_cierre", "umd_mostrada",
    "poe", "poe_central", "poe·texto",
)
AL_CIERRE, VIGENTE = "Programa al cierre", "Programa vigente"
VACIO = "—"


# --------------------------------------------------------------------------- formatos
def es_num(v) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and v == v and abs(v) != float("inf")


def js_intl(v, minimo: int, maximo: int):
    """Intl.NumberFormat("es-GT") de JS: redondea la representación decimal más corta del double
    (la de repr) con medio hacia afuera, separador de miles «,» y decimal «.»."""
    if not es_num(v):
        return VACIO
    q = Decimal(repr(float(v))).quantize(Decimal(1).scaleb(-maximo), ROUND_HALF_UP)
    s = format(q, f",.{maximo}f")
    if maximo > minimo:
        entero, _, frac = s.partition(".")
        frac = frac.rstrip("0")
        frac = frac + "0" * (minimo - len(frac)) if len(frac) < minimo else frac
        s = entero + ("." + frac if frac else "")
    return s


def js_fixed(v, n: int) -> str:
    """Number.prototype.toFixed: el valor binario exacto, empate hacia el n mayor (en magnitud)."""
    x = float(v)
    if x == 0:
        x = 0.0          # (-0).toFixed(2) es «0.00»
    if abs(x) >= 1e21:
        return repr(x)
    return format(Decimal(x).quantize(Decimal(1).scaleb(-n), ROUND_HALF_UP), f".{n}f")


def py_mw(v) -> str:
    """cierre_horario._mw (reporte y consulta)."""
    return f"{v:,.1f} MW" if es_num(v) else "pendiente"


def breach(a, p) -> bool:
    """engine.breach: más de 5 % estricto con semántica decimal."""
    a, p = Decimal(str(a)), Decimal(str(p))
    return abs(a - p) * 100 > p * 5


def _desvio(a, p) -> Decimal:
    return (Decimal(str(a)) - Decimal(str(p))) * 100 / Decimal(str(p))


def pct(a, p) -> float:
    """cierre_horario._pct (desvio_pct guardado)."""
    return float(round(_desvio(a, p), 2))


def pct_texto(a, p) -> str:
    """cierre_horario._pct_texto: con alerta nunca se lee «±5.00»."""
    exacto, alerta = _desvio(a, p), breach(a, p)
    for n in range(2, 7):
        q = exacto.quantize(Decimal(1).scaleb(-n), ROUND_HALF_EVEN)
        if not alerta or abs(q) > UMBRAL:
            return f"{q:+.{n}f}"
    return f"{exacto.quantize(Decimal('0.000001'), ROUND_UP):+.6f}"


def js_signed(a, p) -> str:
    """Texto del desvío del tablero anterior: signed(pct(real,plan)) de app.js, sin « %»."""
    n = (a - p) / p * 100
    return ("+" if n > 0 else "") + js_fixed(n, 2)


def js_exceeded(a, p) -> bool:
    return abs(a - p) * 100 - p * 5 > 1e-7


def norm_texto(t):
    """Texto de un cuadro sin unidad; «pendiente», «—» o «sin dato» → «—»; entero → «.0»
    (app.js usa a lo sumo un decimal; operacion.js y el reporte, siempre uno)."""
    if t is None:
        return None
    t = str(t).strip()
    for u in (" US$/MWh", " MW"):
        if t.endswith(u):
            t = t[: -len(u)]
    if t in ("", VACIO, "pendiente") or t.lower().startswith("sin dato"):
        return VACIO
    if "." not in t and t[-1:].isdigit():
        t += ".0"
    return t


def norm_poe(t):
    """«167.11 US$/MWh · LAS PALMAS 5» → «167.11 · LAS PALMAS 5»; sin dato → «—»."""
    if t is None:
        return None
    t = str(t).strip()
    if t in ("", VACIO) or t.lower().startswith("sin dato"):
        return VACIO
    return t.replace(" US$/MWh", "")


def central(poe, nombre):
    """Central del POE tal como se lee: la del programa o «Hoja POE» si hay precio sin central."""
    return (nombre or "Hoja POE") if es_num(poe) else None


def intervalo(dia, h: int) -> str:
    return f"{dia} {h:02d}:00–{h + 1:02d}:00"


def intervalo_de_texto(dia, texto):
    """«20:00–21:00 GT» (cierre_horario.intervalo) → forma canónica con el día."""
    m = re.match(r"\s*(\d\d):00[–-](\d\d):00", str(texto or ""))
    return f"{dia} {m.group(1)}:00–{m.group(2)}:00" if m else texto


def intervalo_excel(inicio, fin):
    """Objetivo «AAAA-MM-DD HH:00» y Fin objetivo (00:00 del día siguiente = 24:00)."""
    if not inicio:
        return None
    d, hi = inicio[:10], inicio[11:16]
    if not fin:
        return f"{d} {hi}–?"
    hf = fin[11:16]
    if fin[:10] != d and hf == "00:00":
        hf = "24:00"
    return f"{d} {hi}–{hf}"


def _combinar(guardado, texto):
    """Valor guardado del reporte frente a lo que dice su texto: si no coinciden, un marcador que
    no puede igualar a ninguna otra salida."""
    if texto is None or clave(guardado) == clave(texto):
        return guardado
    return f"{guardado!r} ≠ texto {texto!r}"


# --------------------------------------------------------------------------- lectura de cada salida
def extraer_pronostico(payload: dict, h: int, previo: bool = False) -> dict:
    """Lo que la pestaña Pronóstico muestra para la hora h (app.js: known(), deviation(), fmt)."""
    if previo:
        r = dict(payload.get("previous") or {})
        dia = (date.fromisoformat(payload["date"]) - timedelta(days=1)).isoformat()
        c = None
    else:
        dia = payload["date"]
        rs = payload.get("readings") or []
        r = dict(rs[h]) if h < len(rs) and rs[h] else None
        c = (payload.get("cierres") or {}).get(str(h))
        if r is None and c and payload.get("archived"):
            # app.js known(): en una jornada archivada se agregan las horas congeladas tras el último guardado.
            r = dict(hour=h, actual=c.get("real"), program=(c.get("programa") or {}).get("local"),
                     program_ref="cierre", program_file=c.get("archivo"), deviation_text=c.get("desvio_texto"),
                     alert=c.get("alerta"), deviation_pct=c.get("desvio_pct"))
    out = {"intervalo": intervalo(dia, h)}
    if r is None:   # hora aún no leída: solo el programa de la curva
        prog = (payload.get("program") or [None] * 24)[h]
        out.update({"dem_sni": None, "dem_sni·texto": VACIO, "programa": prog,
                    "programa·texto": norm_texto(js_intl(prog, 0, 1))})
        return out
    a, p = r.get("actual"), r.get("program")
    valido = es_num(a) and es_num(p) and p > 0
    out["dem_sni"], out["programa"] = a, p
    out["dem_sni·texto"] = norm_texto(js_intl(a, 0, 1))
    out["programa·texto"] = norm_texto(js_intl(p, 0, 1))
    if "program_ref" in r:
        out["referencia"] = {"cierre": AL_CIERRE, "vigente": VIGENTE}.get(r["program_ref"], r["program_ref"])
    elif payload.get("source") == "amm":
        out["referencia"] = VIGENTE     # app.js anterior: «Programa vigente» en toda la jornada en vivo
    if "program_file" in r:
        out["archivo"] = r["program_file"]
    if c is not None:
        out["archivo"] = c.get("archivo")
        out["version"] = c.get("version")
        out["umd_cierre"] = (c.get("umd") or {}).get("nemo")
    if "deviation_pct" in r:
        out["desvio_pct"] = r["deviation_pct"]
    texto = r.get("deviation_text")
    out["desvio·texto"] = texto if texto is not None else (
        (pct_texto(a, p) if "program_ref" in r else js_signed(a, p)) if valido else None)
    alerta = r.get("alert")
    out["alerta"] = alerta if alerta is not None else (js_exceeded(a, p) if valido else None)
    return out


def _marca(payload, h):
    """operacion.js currentMark(): marca del operador para la hora con el archivo vigente, si
    coincide con la lista de mérito de esa hora."""
    plan = payload.get("plan") or {}
    m = next((x for x in payload.get("marks") or [] if x.get("hour") == h and x.get("file") == plan.get("file")), None)
    if not m:
        return None
    g = next((g for g in plan.get("groups") or [] if g["start"] <= h <= g["end"]), None)
    units = (g or {}).get("units") or []
    pos = m.get("position") or 0
    return m["nemo"] if 1 <= pos <= len(units) and units[pos - 1][0] == m["nemo"] else None


def extraer_operacion(payload: dict, h: int) -> dict:
    """Los cuadros de la pestaña Operación para la hora h (operacion.js render(), progOf, sum)."""
    scada = ((payload.get("scada") or [{}] * 24)[h]) or {}
    cierres = payload.get("cierres")
    c = (cierres or {}).get(str(h))
    plan = payload.get("plan") or {}
    prog_c = (c or {}).get("programa") or {}
    prog = prog_c if any(v is not None for v in prog_c.values()) else (((plan.get("hours") or [{}] * 24)[h]) or {})
    medidos = [scada.get(k) for k in TECNOLOGIAS]
    gen = None
    if all(es_num(v) for v in medidos):
        gen = 0
        for v in medidos:
            gen += v
    out = {"intervalo": intervalo(payload["date"], h)}
    for campo, v, minimo in (("dem_sni", scada.get("real"), 1), ("generacion", gen, 1),
                             ("interconexion", scada.get("inter"), 1), ("programa", prog.get("local"), 1),
                             ("ser_i", prog.get("ser"), 1), ("mex_i", prog.get("mex"), 1)):
        out[campo] = v
        out[campo + "·texto"] = norm_texto(js_intl(v, minimo, 1))
    poe = prog.get("poe")
    out["poe"] = poe
    out["poe_central"] = central(poe, prog.get("poe_plant"))
    out["poe·texto"] = f"{js_fixed(poe, 2)} · {prog.get('poe_plant') or 'Hoja POE'}" if es_num(poe) else VACIO
    out["archivo"] = c.get("archivo") if c else plan.get("file")
    sent = (c or {}).get("umd")
    out["umd_mostrada"] = _marca(payload, h) or (sent or {}).get("nemo")
    if cierres is not None:   # tablero nuevo: etiqueta, versión y estado del cierre
        out["referencia"] = AL_CIERRE if c else VIGENTE
        out["version"] = c.get("version") if c else plan.get("version")
        if c:
            out["desvio_pct"] = c.get("desvio_pct")
            out["desvio·texto"] = c.get("desvio_texto")
            out["alerta"] = c.get("alerta")
            out["umd_cierre"] = (sent or {}).get("nemo")
    return out


ALERTA_SI = {"Sí", "Alerta observada", "Supera 5 % · sin cierre"}
ALERTA_NO = {"No", "Sin aviso", "Sin alerta", "Sin cierre"}


def extraer_excel(filas: list, dia: str, h: int) -> dict:
    """Fila de la hora en la hoja «Jornada» (por nombre de columna, no por letra)."""
    if not filas:
        return {}
    cab = set(filas[0].values())
    objetivo = f"{dia} {h:02d}:00"
    fila = next((f for f in filas[1:] if f.get("Objetivo (GT)") == objetivo), None)
    if fila is None:
        return {"intervalo": None}
    col = lambda nombre: fila.get(nombre)
    out = {"intervalo": intervalo_excel(col("Objetivo (GT)"), col("Fin objetivo (GT)")) if "Fin objetivo (GT)" in cab
           else intervalo(dia, h)}
    if "Hora AMM" in cab and col("Hora AMM") is not None and clave(col("Hora AMM")) != clave(h + 1):
        out["intervalo"] = _hora_amm_distinta(out["intervalo"], col("Hora AMM"))
    if "Programa (MW)" in cab:
        out["programa"] = col("Programa (MW)")
    if "Real conocido (MW)" in cab:
        out["dem_sni"] = col("Real conocido (MW)")
    if "Archivo del programa" in cab:
        out["archivo"] = col("Archivo del programa")
    if "Versión del archivo" in cab:
        v = col("Versión del archivo")
        out["version"] = int(v[1:]) if isinstance(v, str) and re.fullmatch(r"v\d+", v) else v
    if "Desvío (%)" in cab:
        v = col("Desvío (%)")
        out["desvio·texto"] = v if v is None or isinstance(v, str) else repr(v)
    if "Referencia del programa" in cab:
        out["referencia"] = col("Referencia del programa")
    elif any(str(x).endswith("frente al programa vigente") for x in cab):
        out["referencia"] = VIGENTE
    nombre = next((x for x in filas[0].values() if str(x).startswith(("Alerta", "Desvío >5 %", "Aviso observado"))), None)
    if nombre:
        v = col(nombre)
        out["alerta"] = True if v in ALERTA_SI else False if v in ALERTA_NO else v
    return out


def extraer_cierre(payload: dict) -> dict:
    """Valores congelados de la tabla cierre (/api/cierre/{hora})."""
    cierre = (payload or {}).get("cierre")
    if not cierre:
        return {}
    v, f = cierre.get("valores") or {}, cierre.get("fuentes") or {}
    pf = f.get("demanda_programada") or {}
    a, p = v.get("demanda_local_observada"), v.get("demanda_programada")
    valido = es_num(a) and es_num(p) and p > 0
    poe = v.get("poe_programado")
    return {"intervalo": intervalo_de_texto(cierre.get("dia") or payload.get("dia"), payload.get("intervalo")),
            "dem_sni": a, "programa": p, "referencia": AL_CIERRE, "archivo": pf.get("archivo"),
            "version": pf.get("version"), "desvio_pct": v.get("desvio_pct"),
            "desvio·texto": pct_texto(a, p) if valido else None, "alerta": breach(a, p) if valido else None,
            "generacion": v.get("generacion_nacional"), "interconexion": v.get("interconexion_observada"),
            "ser_i": v.get("ser_i_programado"), "mex_i": v.get("mex_i_programado"),
            "umd_cierre": (v.get("ultima_maquina_despachada") or {}).get("nemo"),
            "poe": poe, "poe_central": central(poe, v.get("poe_central"))}


LINEA = re.compile(r"^(\d)\) [^:]+: (.*)$")


def _hora_amm_distinta(canonico: str, hora_amm) -> str:
    """Intervalo canónico con un marcador que no iguala a ninguna salida si el número de hora del
    AMM no corresponde al intervalo (hora N = intervalo (N-1):00–N:00)."""
    return f"{canonico} ≠ Hora {hora_amm}"


def parse_reporte_texto(texto: str) -> dict:
    """Lee el texto fijo del reporte (cierre_horario.plantilla): textos de los ocho cuadros, archivo,
    UMD, POE, desvío, alerta e intervalo. Acepta las dos cabeceras: «Jornada 04/12/2026 · intervalo
    13:00–14:00 GT» (reportes archivados antes del rótulo con la hora del AMM) y «Jornada 04/12/2026 ·
    Hora 14 · 13:00–14:00 GT». Con número de hora, hora_amm lo guarda y, si no es inicio + 1, el
    intervalo lleva un marcador para que la comparación lo señale."""
    out = {}
    for linea in str(texto or "").splitlines():
        m = re.match(r"^Jornada (\d\d)/(\d\d)/(\d{4}) · (?:intervalo|Hora (\d{1,2}) ·) (\d\d:\d\d)–(\d\d:\d\d) GT", linea)
        if m:
            out["intervalo"] = f"{m.group(3)}-{m.group(2)}-{m.group(1)} {m.group(5)}–{m.group(6)}"
            if m.group(4) is not None:
                out["hora_amm"] = int(m.group(4))
                if out["hora_amm"] != int(m.group(5)[:2]) + 1:
                    out["intervalo"] = _hora_amm_distinta(out["intervalo"], out["hora_amm"])
            out["tardio"] = "cierre tardío" in linea
            continue
        m = re.match(r"^Desvío real vs programa: (\S+) % · (.*)$", linea)
        if m:
            out["desvio·texto"], out["alerta"] = m.group(1), m.group(2).startswith("ALERTA")
            continue
        m = LINEA.match(linea)
        if not m:
            continue
        n, partes = int(m.group(1)), m.group(2).split(" · ")
        if n in (1, 2, 3, 4, 5, 6):
            campo = ("dem_sni", "programa", "generacion", "interconexion", "ser_i", "mex_i")[n - 1]
            out[campo + "·texto"] = norm_texto(partes[0])
            if n == 2:
                out["archivo"] = None if partes[-1] == "programa pendiente" else partes[-1]
        elif n == 7:
            out["umd_cierre"] = None if partes[0] == "pendiente de selección" else partes[0]
        elif n == 8:
            out["poe·texto"] = norm_poe(m.group(2))
            out["poe_central"] = partes[1] if len(partes) > 1 else None
    return out


def extraer_reporte(rep: dict) -> dict:
    """Valores guardados del reporte (/api/reportes/{día}) cotejados con su propio texto."""
    if not rep:
        return {}
    v = rep.get("valores")
    v = json.loads(v) if isinstance(v, str) else (v or {})
    campos, fuentes = v.get("campos") or {}, v.get("fuentes") or {}
    pf = fuentes.get("demanda_programada") or {}
    t = parse_reporte_texto(rep.get("texto"))
    poe = campos.get("poe_programado")
    out = {"intervalo": _combinar(intervalo(rep.get("dia"), rep.get("hora")), t.get("intervalo")),
           "dem_sni": campos.get("demanda_local_observada"), "programa": campos.get("demanda_programada"),
           "referencia": AL_CIERRE, "archivo": _combinar(pf.get("archivo"), t.get("archivo")),
           "version": pf.get("version"), "desvio_pct": v.get("desvio_pct"),
           "alerta": _combinar(v.get("alerta") is not None, t.get("alerta")),
           "generacion": campos.get("generacion_nacional"), "interconexion": campos.get("interconexion_observada"),
           "ser_i": campos.get("ser_i_programado"), "mex_i": campos.get("mex_i_programado"),
           "umd_cierre": _combinar((campos.get("ultima_maquina_despachada") or {}).get("nemo"), t.get("umd_cierre")),
           "poe": poe, "poe_central": _combinar(central(poe, campos.get("poe_central")), t.get("poe_central"))}
    for k in ("dem_sni·texto", "programa·texto", "generacion·texto", "interconexion·texto", "ser_i·texto",
              "mex_i·texto", "poe·texto", "desvio·texto"):
        if k in t:
            out[k] = t[k]
    return out


def extraer_consulta(q: dict) -> dict:
    """Datos que recibe el asistente (/api/consulta/hora): cuadros, desvío y su referencia."""
    if not q or "cuadros" not in q:
        return {}
    cu = q["cuadros"]
    val = lambda k: (cu.get(k) or {}).get("valor")
    txt = lambda k: norm_texto((cu.get(k) or {}).get("texto"))
    poe = cu.get("poe_programado") or {}
    d = q.get("desvio")
    out = {"intervalo": intervalo_de_texto(q.get("dia"), q.get("intervalo")),
           "dem_sni": val("demanda_local_observada"), "dem_sni·texto": txt("demanda_local_observada"),
           "programa": val("demanda_programada"), "programa·texto": txt("demanda_programada"),
           "generacion": val("generacion_nacional"), "generacion·texto": txt("generacion_nacional"),
           "interconexion": val("interconexion_observada"), "interconexion·texto": txt("interconexion_observada"),
           "ser_i": val("ser_i_programado"), "ser_i·texto": txt("ser_i_programado"),
           "mex_i": val("mex_i_programado"), "mex_i·texto": txt("mex_i_programado"),
           "umd_mostrada": (cu.get("ultima_maquina_despachada") or {}).get("nemo"),
           "poe": poe.get("valor"), "poe_central": central(poe.get("valor"), poe.get("central")),
           "poe·texto": norm_poe(poe.get("texto"))}
    if d:
        ref = d.get("referencia") or {}
        out.update({"desvio_pct": d.get("pct"), "desvio·texto": d.get("pct_texto"), "alerta": d.get("alerta"),
                    "archivo": ref.get("archivo"), "version": ref.get("version"),
                    "referencia": AL_CIERRE if "al cierre" in str(ref.get("descripcion")) else VIGENTE})
    else:
        prog = (q.get("procedencia") or {}).get("programa") or {}
        out.update({"desvio_pct": None, "desvio·texto": None, "alerta": None,
                    "archivo": prog.get("archivo"), "version": prog.get("version")})
    return out


def parse_xlsx(contenido: bytes) -> dict:
    """{hoja: [fila1 {columna: cabecera}, filas {cabecera: valor}…]} leyendo el XML de las hojas."""
    ns = {"m": "http://schemas.openxmlformats.org/spreadsheetml/2006/main",
          "r": "http://schemas.openxmlformats.org/officeDocument/2006/relationships",
          "p": "http://schemas.openxmlformats.org/package/2006/relationships"}
    import io
    with zipfile.ZipFile(io.BytesIO(contenido)) as z:
        rels = {r.get("Id"): r.get("Target") for r in ET.fromstring(z.read("xl/_rels/workbook.xml.rels")).findall("p:Relationship", ns)}
        hojas = {}
        for s in ET.fromstring(z.read("xl/workbook.xml")).find("m:sheets", ns).findall("m:sheet", ns):
            destino = rels[s.get(f"{{{ns['r']}}}id")]
            raiz = ET.fromstring(z.read("xl/" + destino.lstrip("/").removeprefix("xl/")))
            filas = []
            for row in raiz.iter(f"{{{ns['m']}}}row"):
                celdas = {}
                for c in row.findall("m:c", ns):
                    columna = re.match(r"[A-Z]+", c.get("r")).group(0)
                    if c.get("t") == "inlineStr":
                        celdas[columna] = "".join(t.text or "" for t in c.iter(f"{{{ns['m']}}}t"))
                    else:
                        v = c.find("m:v", ns)
                        if v is not None and v.text is not None:
                            celdas[columna] = float(v.text) if re.search(r"[.eE]", v.text) else int(v.text)
                filas.append(celdas)
            if filas:
                cab = filas[0]
                filas = [dict(cab)] + [{cab.get(k, k): x for k, x in f.items()} for f in filas[1:]]
            hojas[s.get("name")] = filas
    return hojas


def programa_vigente(oper, h):
    """(demanda programada vigente ahora, archivo) para la hora: cierres[h].vigente en el código
    nuevo; plan.hours[h] si la hora no está congelada o la respuesta es del código anterior."""
    if not oper:
        return None, None
    c = (oper.get("cierres") or {}).get(str(h))
    if c:
        v = c.get("vigente") or {}
        return v.get("local"), v.get("archivo")
    plan = oper.get("plan") or {}
    return (((plan.get("hours") or [{}] * 24)[h]) or {}).get("local"), plan.get("file")


# --------------------------------------------------------------------------- comparación
def clave(v):
    if v is None:
        return ("nulo",)
    if isinstance(v, bool):
        return ("bool", v)
    if isinstance(v, (int, float)):
        return ("num", float(v))
    return ("txt", str(v))


def comparar(por_fuente: dict, antiguas=()) -> list:
    """Una fila por campo con los valores de las salidas que lo traen. Referencia: el valor del
    cierre si está; si no, el más frecuente (desempate por PREFERENCIA). difieren: las salidas con
    otro valor; clase: causa probable."""
    filas = []
    for campo in CAMPOS:
        vals = {f: por_fuente[f][campo] for f in FUENTES if f in por_fuente and campo in por_fuente[f]}
        claves = {f: clave(v) for f, v in vals.items()}
        fila = dict(campo=campo, valores=vals, ok=len(set(claves.values())) <= 1, difieren=[], clase=None)
        if not fila["ok"]:
            if "cierre" in claves:
                ref = claves["cierre"]
            else:
                cuenta = Counter(claves.values())
                orden = [f for f in PREFERENCIA if f in claves]
                ref = max(orden, key=lambda f: (cuenta[claves[f]], -orden.index(f)))
                ref = claves[ref]
            fila["difieren"] = [f for f in vals if claves[f] != ref]
        filas.append(fila)
    ok = {f["campo"]: f["ok"] for f in filas}
    for f in filas:
        if f["ok"]:
            continue
        base = f["campo"].split("·")[0]
        if f["campo"].endswith("·texto") and ok.get(base, True):
            f["clase"] = "texto"
        elif f["difieren"] and all(x in antiguas for x in f["difieren"]):
            f["clase"] = "código anterior"
        elif f["campo"] == "referencia":
            f["clase"] = "etiqueta"
        else:
            f["clase"] = "revisar"
    return filas


CLASES = {"texto": "el mismo valor guardado se lee distinto (redondeo del formato JS frente a Python)",
          "código anterior": "salida servida por el código anterior: no usa o no trae el programa/estado del cierre",
          "etiqueta": "la salida etiqueta mal el programa de referencia",
          "revisar": "valores distintos: revisar",
          "falta": "falta una salida obligatoria para una hora cerrada"}


# --------------------------------------------------------------------------- red y node
class Cliente:
    def __init__(self, base, timeout=120):
        self.base, self.timeout, self.estado = base.rstrip("/"), timeout, {}

    def bytes(self, ruta):
        req = urllib.request.Request(self.base + ruta, method="GET", headers={"User-Agent": "pulso-cotejo"})
        with urllib.request.urlopen(req, timeout=self.timeout) as r:
            return r.read()

    def json(self, nombre, ruta):
        """GET de una salida; registra el resultado y devuelve None si falla."""
        try:
            dato = json.loads(self.bytes(ruta).decode("utf-8"))
            self.estado[nombre] = dict(url=ruta, ok=True)
            return dato
        except urllib.error.HTTPError as e:
            cuerpo = e.read().decode("utf-8", "replace")[:200]
            self.estado[nombre] = dict(url=ruta, ok=False, error=f"HTTP {e.code}: {cuerpo}")
        except (urllib.error.URLError, OSError, ValueError) as e:
            self.estado[nombre] = dict(url=ruta, ok=False, error=str(e)[:200])
        return None


def preparar_js(args, cliente, tmp: Path) -> Path:
    if args.js == "local":
        return Path(args.dist)
    for f in ("app.js", "next.js", "export.js", "vendor/jszip.min.js"):
        destino = tmp / "js" / f
        destino.parent.mkdir(parents=True, exist_ok=True)
        destino.write_bytes(cliente.bytes("/" + f))
    return tmp / "js"


def excel(payload: dict, carpeta_js: Path, tmp: Path, node: str, nombre: str):
    """Ejecuta dist/export.js en node sobre el payload y devuelve (hojas, meta)."""
    entrada, salida = tmp / f"{nombre}.json", tmp / f"{nombre}.xlsx"
    entrada.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    r = subprocess.run([node, str(AYUDANTE), str(carpeta_js), str(entrada), str(salida)],
                       capture_output=True, text=True, encoding="utf-8", timeout=120)
    if r.returncode != 0:
        raise RuntimeError(f"node export.js falló: {r.stderr.strip()[:400]}")
    return parse_xlsx(salida.read_bytes()), json.loads(r.stdout)


# --------------------------------------------------------------------------- salida
def mostrar(v, ancho=14):
    if v is None:
        s = VACIO
    elif isinstance(v, bool):
        s = "sí" if v else "no"
    elif isinstance(v, float):
        s = repr(v)
    else:
        s = str(v).removeprefix("Programa ")
    return s if len(s) <= ancho else s[: ancho - 1] + "…"


def tabla(h, info, filas, fuentes, solo_dif):
    # h es el índice de Pulso (inicio del intervalo); la hora del AMM, como en reportes y tablero, es h+1
    print(f"\nHora {h + 1} · {info['intervalo']} · {info['estado']}"
          + (f" · programa vigente ahora {mostrar(info.get('vigente'))} ({info.get('vigente_archivo')})"
             if info.get("vigente") is not None else ""))
    cols = [f for f in FUENTES if f in fuentes]
    print(f"  {'campo':<20}" + "".join(f"{c:<15}" for c in cols) + "estado")
    for f in filas:
        if solo_dif and f["ok"]:
            continue
        celdas = "".join(f"{(mostrar(f['valores'][c]) if c in f['valores'] else ''):<15}" for c in cols)
        estado = "OK" if f["ok"] else f"≠ {','.join(f['difieren'])} [{f['clase']}]"
        print(f"  {f['campo']:<20}{celdas}{estado}")
    for falta in info.get("faltan", []):
        print(f"  FALTA {falta} [falta]")


def modo_evidencia(base: str) -> str:
    """Etiqueta «modo» de la evidencia: GET sobre la pila principal (127.0.0.1:8000) u otro servicio."""
    b = base.rstrip("/")
    return ("en vivo (GET sobre la pila principal)" if b in ("http://127.0.0.1:8000", "http://localhost:8000")
            else f"en vivo (GET sobre {b})")


def commit_corto() -> str | None:
    try:
        return subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=RAIZ, capture_output=True, text=True,
                              timeout=15).stdout.strip() or None
    except (OSError, subprocess.SubprocessError):
        return None


def comando_relativo(argv=None) -> str:
    """El comando ejecutado sin rutas personales: rutas absolutas relativas al repositorio o solo el nombre."""
    partes = []
    for a in (sys.argv[1:] if argv is None else list(argv)):
        p = Path(a)
        if p.is_absolute():
            try:
                a = p.resolve().relative_to(RAIZ).as_posix()
            except ValueError:
                a = f"<temporal>/{p.name}"
        partes.append(shlex.quote(a))
    return " ".join([".venv/Scripts/python.exe", "entrenamiento/auditoria/cotejo_salidas.py", *partes])


def principal(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--base", default="http://127.0.0.1:8000", help="URL del servicio (solo GET)")
    ap.add_argument("--dia", type=date.fromisoformat, default=None, help="AAAA-MM-DD (omisión: hoy en GT)")
    ap.add_argument("--hora", type=int, action="append", help="hora 0-23; repetible (omisión: horas congeladas)")
    ap.add_argument("--js", choices=("servidor", "local"), default="servidor",
                    help="origen de app.js/next.js/export.js/JSZip para el Excel")
    ap.add_argument("--dist", default=str(RAIZ / "dist"), help="carpeta dist para --js local")
    ap.add_argument("--node", default=shutil.which("node") or "node")
    ap.add_argument("--sin-excel", action="store_true", help="no generar el Excel")
    ap.add_argument("--solo-diferencias", action="store_true", help="imprimir solo las filas con diferencias")
    ap.add_argument("--guardar", action="store_true", help=f"escribir {EVIDENCIA.name} (o --salida)")
    ap.add_argument("--salida", default=None, help=f"archivo de evidencia de --guardar (omisión: {EVIDENCIA.name})")
    ap.add_argument("--sobrescribir", action="store_true",
                    help="con --guardar, reemplazar el archivo de evidencia si ya existe (por omisión no se toca)")
    ap.add_argument("--timeout", type=float, default=120)
    args = ap.parse_args(argv)
    destino = Path(args.salida).resolve() if args.salida else EVIDENCIA
    if args.guardar and destino.exists() and not args.sobrescribir:
        print(f"{destino.name} ya existe y puede ser la evidencia de otra fase: use --salida con un archivo nuevo "
              "(con fecha) o --sobrescribir.", file=sys.stderr)
        return 2
    ahora = datetime.now(GT)
    hoy = ahora.date()
    dia = args.dia or hoy
    if dia > hoy:
        print("El día aún no comienza en Guatemala.", file=sys.stderr)
        return 2
    if any(not 0 <= h <= 23 for h in args.hora or []):
        print("--hora debe estar entre 0 y 23.", file=sys.stderr)
        return 2
    cli = Cliente(args.base, args.timeout)
    d = dia.isoformat()
    oper = cli.json("oper", f"/api/operacion/{d}")
    if oper is None and not cli.json("salud", "/api/consulta/ahora"):
        print(f"No responde el servicio en {args.base}: {cli.estado['oper'].get('error')}", file=sys.stderr)
        return 2
    reportes = cli.json("reporte", f"/api/reportes/{d}") or []
    por_hora_rep = {r.get("hora"): r for r in reportes}
    congeladas = {int(k): v for k, v in ((oper or {}).get("congeladas") or {}).items()}
    horas = sorted(set(args.hora)) if args.hora else sorted(congeladas or por_hora_rep)
    pron = cli.json("pron", f"/api/pronostico/{d}")
    pron_hoy = None
    if dia + timedelta(days=1) == hoy and 23 in horas:
        pron_hoy = cli.json("pron_prev", f"/api/pronostico/{hoy.isoformat()}")
    avisos, excel_meta, jornada = [], None, None
    with tempfile.TemporaryDirectory(prefix="cotejo_") as t:
        tmp = Path(t)
        if pron and not args.sin_excel:
            try:
                carpeta = preparar_js(args, cli, tmp)
                hojas, excel_meta = excel(pron, carpeta, tmp, args.node, "pron")
                jornada = hojas.get("Jornada")
                excel_meta["js"] = args.js if args.js == "servidor" else str(carpeta)
                cli.estado["excel"] = dict(url=f"export.js ({args.js}) sobre /api/pronostico/{d}", ok=True)
            except (OSError, RuntimeError, subprocess.SubprocessError, KeyError, ValueError, urllib.error.URLError) as e:
                print(f"No se pudo generar el Excel con node: {e}", file=sys.stderr)
                return 2
        elif not pron:
            avisos.append(f"Sin payload de Pronóstico para {d}: no hay columnas pron ni excel.")
    antiguas = set()
    if pron is not None and "cierres" not in pron:
        antiguas.add("pron")
    if pron_hoy is not None and "cierres" not in pron_hoy:
        antiguas.add("pron_prev")
    if oper is not None and "cierres" not in oper:
        antiguas.add("oper")
    if jornada and ("Referencia del programa" not in set(jornada[0].values()) or "pron" in antiguas):
        antiguas.add("excel")   # export.js anterior, o el nuevo sobre un payload sin cierres
    resultado, total, clases = {}, 0, Counter()
    print(f"Cotejo de salidas · {args.base} · {ahora.isoformat(timespec='seconds')} · día {d} · horas "
          f"{','.join(f'{h:02d}' for h in horas) or '—'} · JS del Excel: "
          f"{'—' if not excel_meta else excel_meta['js']}"
          + (f" (corte {excel_meta['cut']}, emisión {excel_meta['edicion']})" if excel_meta else ""))
    if antiguas:
        print("Salidas con forma anterior (sin programa al cierre): " + ", ".join(sorted(antiguas)))
    if not horas:
        print(f"Sin horas congeladas para {d}; indique --hora o --dia.")
    for h in horas:
        clave_h = f"{d}T{h:02d}"
        cierre = cli.json(f"cierre {clave_h}", f"/api/cierre/{clave_h}")
        consulta = cli.json(f"consulta {clave_h}", f"/api/consulta/hora?hora={clave_h}")
        fuentes = {}
        if pron:
            fuentes["pron"] = extraer_pronostico(pron, h)
        if pron_hoy and h == 23:
            fuentes["pron_prev"] = extraer_pronostico(pron_hoy, 23, previo=True)
        if oper:
            fuentes["oper"] = extraer_operacion(oper, h)
        if jornada:
            fuentes["excel"] = extraer_excel(jornada, d, h)
        fuentes["cierre"] = extraer_cierre(cierre)
        fuentes["reporte"] = extraer_reporte(por_hora_rep.get(h))
        if consulta:
            fuentes["consulta"] = extraer_consulta(consulta)
        fuentes = {k: v for k, v in fuentes.items() if v}
        cerrada = h in congeladas or bool(fuentes.get("cierre"))
        faltan = [f for f in ("cierre", "reporte", "consulta", "oper") if cerrada and f not in fuentes]
        filas = comparar(fuentes, antiguas)
        vigente, vigente_archivo = programa_vigente(oper, h)
        info = dict(intervalo=intervalo(d, h),
                    estado=(f"congelada {congeladas[h][11:19]}" if h in congeladas else "cerrada" if cerrada
                            else "sin cierre" if datetime.combine(dia, datetime.min.time(), GT) + timedelta(hours=h + 1) <= ahora
                            else "abierta"),
                    vigente=vigente, vigente_archivo=vigente_archivo, faltan=faltan)
        tabla(h, info, filas, fuentes, args.solo_diferencias)
        dif = [f for f in filas if not f["ok"]]
        total += len(dif) + len(faltan)
        clases.update(f["clase"] for f in dif)
        clases.update("falta" for _ in faltan)
        resultado[f"{h:02d}"] = dict(info, valores={c["campo"]: c["valores"] for c in filas},
                                     diferencias=[dict(campo=f["campo"], valores=f["valores"], difieren=f["difieren"],
                                                       clase=f["clase"], causa=CLASES[f["clase"]]) for f in dif])
    print(f"\n{len(horas)} horas · {total} diferencias" + (": " + ", ".join(f"{k} {n}" for k, n in clases.items()) if total else ""))
    for k in clases:
        print(f"  [{k}] {CLASES[k]}")
    for a in avisos:
        print("Aviso: " + a)
    fallidas = {k: v["error"] for k, v in cli.estado.items() if not v["ok"]}
    for k, e in fallidas.items():
        print(f"Aviso: {k}: {e}")
    codigo = 1 if total else 0
    if args.guardar:
        evidencia = dict(modo=modo_evidencia(args.base), generado=ahora.isoformat(timespec="seconds"),
                         commit=commit_corto(), sin_commit=sin_commit(RAIZ), comando=comando_relativo(argv),
                         base=args.base, dia=d, horas=horas,
                         excel=excel_meta, salidas_forma_anterior=sorted(antiguas), fuentes=cli.estado,
                         por_hora=resultado, total_diferencias=total, por_clase=dict(clases),
                         clases=CLASES, avisos=avisos, codigo_salida=codigo)
        destino.parent.mkdir(parents=True, exist_ok=True)
        with open(destino, "w", encoding="utf-8", newline="\n") as fh:
            json.dump(evidencia, fh, ensure_ascii=False, indent=1)
            fh.write("\n")
        print(f"Evidencia: {destino}")
    return codigo


if __name__ == "__main__":
    sys.exit(principal())
