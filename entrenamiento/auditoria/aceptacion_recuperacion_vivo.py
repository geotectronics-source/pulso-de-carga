"""Prueba de aceptación 1 de la recuperación EN VIVO (usa la red; no es prueba unitaria).

Arranca la recuperación con almacenamiento vacío (base SQLite temporal y sin histórico local), deja
que ``encolar_faltantes`` llene la cola y procesa con ``amm_recuperacion.procesar`` solo el programa y
el posdespacho de UNA fecha ya publicada (por defecto, anteayer en GT). Exporta la evidencia a
``evidencia_recuperacion_vivo.json`` junto a este script: URL, huellas SHA-256, Last-Modified/ETag,
primera recepción, bitácora de intentos, las 24 horas leídas y la diferencia contra historico.csv.

Uso: .venv/Scripts/python.exe entrenamiento/auditoria/aceptacion_recuperacion_vivo.py [AAAA-MM-DD]
       [--salida ARCHIVO] [--modo ETIQUETA] [--repeticiones N]
Hace unas 6 consultas al AMM (pd.php, 1-3 libros del programa, índice de resultados y el ZIP).
--salida escribe la evidencia en otro archivo (con fecha, para no sobrescribir la de otra fase);
--modo cambia la etiqueta «modo» (p. ej. «en vivo (red bloqueada a propósito)» con HTTPS_PROXY
apuntando a un proxy muerto); --repeticiones N procesa cada tipo N veces seguidas para registrar
cómo crece la espera entre intentos fallidos. La evidencia lleva modo, generado, commit, sin_commit,
comando y, por elemento de la cola, la espera hasta el siguiente intento. Del proxy solo se registra
esquema://servidor:puerto (nunca usuario ni contraseña). No reemplaza un archivo de evidencia que ya
existe (p. ej. el de F3) salvo con --sobrescribir.
"""
import argparse
import csv
import json
import os
import shlex
import subprocess
import sys
import tempfile
from datetime import date, datetime, timedelta
from pathlib import Path
from unittest.mock import patch
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
import amm_fuentes as af  # noqa: E402
import amm_recuperacion as ar  # noqa: E402
import service  # noqa: E402
from horizon import GT  # noqa: E402
from metadatos_git import sin_commit  # noqa: E402  (misma carpeta que este script)

SALIDA = Path(__file__).with_name("evidencia_recuperacion_vivo.json")
MODO = "en vivo (red real, no simulado)"
PROXIES = ("HTTPS_PROXY", "HTTP_PROXY")


def historico(dia):
    with open(ROOT / "historico.csv", encoding="utf-8-sig", newline="") as f:
        filas = sorted((r for r in csv.DictReader(f) if r["date"] == str(dia)), key=lambda r: int(r["hour"]))
    return ([float(r["program"]) for r in filas], [float(r["actual"]) for r in filas]) if len(filas) == 24 else (None, None)


def diferencia(valores, ref):
    return None if not valores or not ref else round(max(abs(a - b) for a, b in zip(valores, ref)), 6)


def sin_credenciales(url):
    """esquema://servidor:puerto del proxy, sin usuario ni contraseña (la evidencia se versiona)."""
    try:
        u = urlsplit(url if "://" in url else "http://" + url)
        servidor = u.hostname or "?"
        if ":" in servidor:                     # IPv6
            servidor = f"[{servidor}]"
        return f"{u.scheme}://{servidor}" + (f":{u.port}" if u.port else "")
    except ValueError:
        return "<proxy no legible>"


def proxies():
    """Proxies del entorno (urllib los respeta); en minúsculas también, como en Linux. Sin credenciales."""
    return {k: sin_credenciales(v) for k in PROXIES if (v := os.environ.get(k) or os.environ.get(k.lower()))}


def commit():
    try:
        return subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=ROOT, capture_output=True, text=True,
                              timeout=15).stdout.strip() or None
    except (OSError, subprocess.SubprocessError):
        return None


def comando(argv):
    """El comando sin rutas personales (rutas absolutas: relativas al repositorio o solo el nombre)."""
    partes = []
    for a in argv:
        p = Path(a)
        if p.is_absolute():
            try:
                a = p.resolve().relative_to(ROOT).as_posix()
            except ValueError:
                a = f"<temporal>/{p.name}"
        partes.append(shlex.quote(a))
    proxy = [f"{k}={v}" for k, v in proxies().items()]
    return " ".join(proxy + [".venv/Scripts/python.exe", "entrenamiento/auditoria/aceptacion_recuperacion_vivo.py", *partes])


def cola_con_espera(cola, ahora):
    """La cola con la espera hasta el siguiente intento (s) calculada contra el momento de la consulta."""
    return [dict(c, espera_hasta_proximo_s=round(datetime.fromisoformat(c["proximo"]).timestamp() - ahora.timestamp())
                 if c.get("proximo") else None) for c in cola]


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("dia", nargs="?", type=date.fromisoformat, help="AAAA-MM-DD (por omisión, anteayer en GT)")
    ap.add_argument("--salida", help=f"archivo de evidencia (por omisión, {SALIDA.name} junto a este script)")
    ap.add_argument("--modo", default=MODO, help=f"etiqueta «modo» de la evidencia (por omisión, «{MODO}»)")
    ap.add_argument("--repeticiones", type=int, default=1,
                    help="pasadas de procesar por tipo (con >1 se ve crecer la espera entre intentos fallidos)")
    ap.add_argument("--sobrescribir", action="store_true",
                    help="reemplazar el archivo de evidencia si ya existe (por omisión no se toca)")
    args = ap.parse_args(argv)
    salida = Path(args.salida).resolve() if args.salida else SALIDA
    if salida.exists() and not args.sobrescribir:
        print(f"{salida.name} ya existe y puede ser la evidencia de otra fase: use --salida con un archivo nuevo "
              "(con fecha) o --sobrescribir. No se consultó al AMM.", file=sys.stderr)
        return 2
    ahora = datetime.now(GT)
    dia = args.dia or ahora.date() - timedelta(days=2)
    prog_ref, real_ref = historico(dia)
    llamadas = []
    http_real = af.http_get

    def contar(url, timeout=af.TIMEOUT):
        llamadas.append(url)
        return http_real(url, timeout=timeout)
    with tempfile.TemporaryDirectory() as tmp, patch.object(service, "DB", Path(tmp) / "vacio.db"), \
            patch.object(service, "archive", lambda: {}), patch.object(service, "program_archive", lambda: {}), \
            patch.object(af, "http_get", contar):
        service.setup()
        encolados = ar.encolar_faltantes(ahora.date(), origen="arranque")
        resultados, pasadas = [], []
        for n in range(max(1, args.repeticiones)):
            ronda = [ar.procesar(t, dia, origen="arranque", solo_vencido=False) for t in ar.TIPOS]
            resultados = ronda
            t_ronda = datetime.now(GT)
            pasadas.append(dict(pasada=n + 1, momento=t_ronda.isoformat(timespec="seconds"),
                                resultados=[{k: r[k] for k in ("tipo", "estado", "resultado", "mensaje")} for r in ronda],
                                cola=cola_con_espera(ar.archivos(dia)["cola"], t_ronda)))
        info = ar.archivos(dia)
        archivos = []
        for a in info["archivos"]:
            lec = a["lectura"]
            horas = lec.get("programa") if a["tipo"] == "programa" else lec.get("horas")
            ref = prog_ref if a["tipo"] == "programa" else real_ref
            archivos.append({k: a[k] for k in ("tipo", "nombre", "clase", "version", "url", "sha256", "sha256_archivo",
                                               "bytes", "last_modified", "etag", "primera_recepcion", "consultado",
                                               "ruta", "vigente")}
                            | dict(titulo=lec.get("titulo"), fecha_libro=lec.get("fecha_libro"), horas=horas,
                                   max_abs_dif_historico_mw=diferencia(horas, ref)))
        fin = datetime.now(GT)
        evidencia = dict(
            modo=args.modo, generado=ahora.isoformat(timespec="seconds"), commit=commit(), sin_commit=sin_commit(ROOT),
            comando=comando(sys.argv[1:] if argv is None else argv),
            proxy=proxies() or None,
            agente=af.AGENTE, fecha_operacion=str(dia), almacenamiento="vacío: base temporal y sin histórico local",
            encolados_al_arrancar=len(encolados), consultas_al_amm=llamadas,
            resultados=[{k: r[k] for k in ("tipo", "estado", "resultado", "mensaje", "url", "falta")} for r in resultados],
            programa_vigente=info["programa_vigente"], posdespacho_vigente=info["posdespacho_vigente"],
            archivos=archivos, intentos=info["intentos"], cola=cola_con_espera(info["cola"], fin),
            pasadas=pasadas if len(pasadas) > 1 else None)
    salida.parent.mkdir(parents=True, exist_ok=True)
    salida.write_text(json.dumps(evidencia, ensure_ascii=False, indent=1), encoding="utf-8")
    for r in resultados:
        print(f"{r['tipo']:<12} {r['estado']:<10} {r['resultado']:<16} {r['mensaje']}")
    for a in archivos:
        print(f"  {a['nombre']:<28} {a['clase']:<11} v{a['version']} sha256={a['sha256'][:16]}… "
              f"vigente={a['vigente']} máx|dif| histórico={a['max_abs_dif_historico_mw']}")
    for c in evidencia["cola"]:
        print(f"  cola {c['tipo']:<12} {c['estado']:<10} intentos={c['intentos']} próximo={c['proximo']} "
              f"(en {c['espera_hasta_proximo_s']} s)")
    try:
        mostrar = salida.relative_to(ROOT).as_posix()
    except ValueError:
        mostrar = str(salida)
    print(f"{len(llamadas)} consultas al AMM; evidencia en {mostrar}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
