"""Prueba de aceptación 1 de la recuperación EN VIVO (usa la red; no es prueba unitaria).

Arranca la recuperación con almacenamiento vacío (base SQLite temporal y sin histórico local), deja
que ``encolar_faltantes`` llene la cola y procesa con ``amm_recuperacion.procesar`` solo el programa y
el posdespacho de UNA fecha ya publicada (por defecto, anteayer en GT). Exporta la evidencia a
``evidencia_recuperacion_vivo.json`` junto a este script: URL, huellas SHA-256, Last-Modified/ETag,
primera recepción, bitácora de intentos, las 24 horas leídas y la diferencia contra historico.csv.

Uso: .venv/Scripts/python.exe entrenamiento/auditoria/aceptacion_recuperacion_vivo.py [AAAA-MM-DD]
Hace unas 6 consultas al AMM (pd.php, 1-3 libros del programa, índice de resultados y el ZIP).
"""
import csv
import json
import sys
import tempfile
from datetime import date, datetime, timedelta
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
import amm_fuentes as af  # noqa: E402
import amm_recuperacion as ar  # noqa: E402
import service  # noqa: E402
from horizon import GT  # noqa: E402

SALIDA = Path(__file__).with_name("evidencia_recuperacion_vivo.json")


def historico(dia):
    with open(ROOT / "historico.csv", encoding="utf-8-sig", newline="") as f:
        filas = sorted((r for r in csv.DictReader(f) if r["date"] == str(dia)), key=lambda r: int(r["hour"]))
    return ([float(r["program"]) for r in filas], [float(r["actual"]) for r in filas]) if len(filas) == 24 else (None, None)


def diferencia(valores, ref):
    return None if not valores or not ref else round(max(abs(a - b) for a, b in zip(valores, ref)), 6)


def main():
    ahora = datetime.now(GT)
    dia = date.fromisoformat(sys.argv[1]) if len(sys.argv) > 1 else ahora.date() - timedelta(days=2)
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
        resultados = [ar.procesar(t, dia, origen="arranque", solo_vencido=False) for t in ar.TIPOS]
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
        evidencia = dict(
            modo="en vivo (red real, no simulado)", generado=ahora.isoformat(timespec="seconds"),
            agente=af.AGENTE, fecha_operacion=str(dia), almacenamiento="vacío: base temporal y sin histórico local",
            encolados_al_arrancar=len(encolados), consultas_al_amm=llamadas,
            resultados=[{k: r[k] for k in ("tipo", "estado", "resultado", "mensaje", "url", "falta")} for r in resultados],
            programa_vigente=info["programa_vigente"], posdespacho_vigente=info["posdespacho_vigente"],
            archivos=archivos, intentos=info["intentos"], cola=info["cola"])
    SALIDA.write_text(json.dumps(evidencia, ensure_ascii=False, indent=1), encoding="utf-8")
    for r in resultados:
        print(f"{r['tipo']:<12} {r['estado']:<10} {r['resultado']:<16} {r['mensaje']}")
    for a in archivos:
        print(f"  {a['nombre']:<28} {a['clase']:<11} v{a['version']} sha256={a['sha256'][:16]}… "
              f"vigente={a['vigente']} máx|dif| histórico={a['max_abs_dif_historico_mw']}")
    print(f"{len(llamadas)} consultas al AMM; evidencia en {SALIDA.relative_to(ROOT).as_posix()}")


if __name__ == "__main__":
    main()
