"""Latencia de inferencia de los tres predictores con los artefactos del repositorio (sin red ni MLflow).

Mide, con la jornada de demostración (dist/demo.js, 29/11/2026) y el corte de las 14:00:
- Ridge «resto de hoy»: engine.predict (una emisión, 10 horas);
- Ridge «mañana con programa»: horizon.issue_next (24 horas);
- SARIMAX + LightGBM: multi_model.alternatives (34 horas), con el modelo ya cargado;
- la carga única de trees.model (importar LightGBM y leer el archivo), que ocurre una vez por proceso.

Es una medición local del equipo donde se corre, no de producción; sirve para comparar órdenes de magnitud
con la latencia del asistente (segundos por consulta).

Uso:
  .venv/Scripts/python.exe entrenamiento/auditoria/latencia_modelos.py [--repeticiones 50] [--guardar]
--guardar escribe entrenamiento/auditoria/evidencia_latencia_modelos.json.
"""
import argparse
import json
import platform
import statistics
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from metadatos_git import comando_relativo, commit_corto, sin_commit  # noqa: E402

GT = timezone(timedelta(hours=-6), "GT")
CORTE = 14


def medir(funcion, repeticiones):
    funcion()  # calentamiento
    tiempos = []
    for _ in range(repeticiones):
        t = time.perf_counter()
        funcion()
        tiempos.append((time.perf_counter() - t) * 1000)
    tiempos.sort()
    return dict(mediana_ms=round(statistics.median(tiempos), 3),
                p95_ms=round(tiempos[max(0, int(0.95 * len(tiempos)) - 1)], 3),
                repeticiones=repeticiones)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--repeticiones", type=int, default=50)
    ap.add_argument("--guardar", action="store_true")
    args = ap.parse_args(argv)

    t = time.perf_counter()
    import multi_model  # noqa: E402  (importa numpy; LightGBM se importa al cargar el modelo)
    import service      # noqa: E402
    from engine import load_weights, predict
    from horizon import issue_next, load_next
    importacion = round((time.perf_counter() - t) * 1000, 1)

    demo = json.loads((ROOT / "dist" / "demo.js").read_text(encoding="utf-8").split("=", 1)[1].rstrip(";\n"))
    real, programas = service.archive(), service.program_archive()

    def pasado(i):
        dia = str(multi_model.EPOCH + timedelta(days=i // 24))
        return real[dia][i % 24], programas[dia][i % 24]

    cerrado = dict(demo, readings=demo["readings"][:CORTE])
    plan = demo["next_plans"][0]
    pesos, pesos_manana = load_weights(), load_next()
    ultimo = cerrado["readings"][CORTE - 1]

    t = time.perf_counter()
    multi_model.bundle()
    carga = round((time.perf_counter() - t) * 1000, 1)

    salida = multi_model.alternatives(cerrado, CORTE, plan, pasado)
    resto = predict(pesos, ultimo, cerrado["program"], CORTE)
    n = args.repeticiones
    resultados = {
        "Ridge · resto de hoy (engine.predict)": dict(
            horas=len(resto), **medir(lambda: predict(pesos, ultimo, cerrado["program"], CORTE), n)),
        "Ridge · mañana con programa (horizon.issue_next)": dict(
            horas=24, **medir(lambda: issue_next(dict(cerrado, next_issues=[]), CORTE, pesos_manana, plan), n)),
        "SARIMAX + LightGBM (multi_model.alternatives, modelo cargado)": dict(
            horas={k: len(v) for k, v in salida.items()},
            **medir(lambda: multi_model.alternatives(cerrado, CORTE, plan, pasado), n)),
    }
    evidencia = dict(
        modo="medición local (artefactos del repositorio, sin red)",
        generado=datetime.now(GT).isoformat(timespec="seconds"),
        commit=commit_corto(ROOT), sin_commit=sin_commit(ROOT),
        comando=comando_relativo(ROOT, "entrenamiento/auditoria/latencia_modelos.py", argv),
        equipo=dict(procesador=platform.processor() or platform.machine(), sistema=platform.system(),
                    python=platform.python_version()),
        jornada=demo["date"], corte=f"{CORTE:02d}:00",
        importacion_modulos_ms=importacion, carga_unica_trees_model_ms=carga,
        resultados=resultados,
    )
    texto = json.dumps(evidencia, ensure_ascii=False, indent=1)
    print(texto)
    if args.guardar:
        ruta = Path(__file__).with_name("evidencia_latencia_modelos.json")
        ruta.write_text(texto + "\n", encoding="utf-8", newline="\n")
        print(f"Guardado en {ruta.relative_to(ROOT).as_posix()}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
