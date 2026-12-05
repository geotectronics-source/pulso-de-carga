"""Evidencia reproducible del reentrenamiento mensual (F7d), sin red ni MLflow.

Corre el servicio entrenador (entrenador.Entrenador) tal como lo haría el DAG el día del reentrenamiento
mensual, con estos cambios para que el resultado sea reproducible y no toque nada vivo:

- operativo = los archivos del repositorio (weights.json, next_weights.json, models/config.json,
  models/trees.model), es decir, los modelos en producción;
- registro = ninguno: el informe se guarda, pero no se crea ninguna versión en MLflow;
- fuentes = ninguna: el corte debe estar cubierto por historico.csv (si hiciera falta ampliar, falla);
- «hoy» = el día del reentrenamiento mensual (día 11 del mes del corte).

Además comprueba que el núcleo reproduce exactamente los artefactos de producción con su propio corte
(2026-11-01): pesos Ridge, config.json y trees.model.

Uso:
  .venv/Scripts/python.exe entrenamiento/auditoria/evidencia_reentrenamiento.py [--corte 2026-12-01] [--guardar]

--guardar escribe entrenamiento/auditoria/evidencia_reentrenamiento_<AAAAMMDD>.json.
"""
import argparse
import hashlib
import json
import sys
import tempfile
import time
from datetime import date, datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from metadatos_git import comando_relativo, commit_corto, sin_commit  # noqa: E402

import entrenador as E  # noqa: E402
import reentrenamiento as R  # noqa: E402

ARTEFACTOS = ("weights.json", "next_weights.json", "models/config.json", "models/trees.model")
MODO = "real (histórico AMM, sin red)"


def sha(ruta):
    return hashlib.sha256(Path(ruta).read_bytes()).hexdigest()


def operativo_repo(destino):
    destino = Path(destino)
    (destino / "models").mkdir(parents=True, exist_ok=True)
    for rel in ARTEFACTOS:
        (destino / rel).write_bytes((ROOT / rel).read_bytes())
    return destino, dict(fuente="archivos del repositorio", sha256={rel: sha(ROOT / rel) for rel in ARTEFACTOS})


def sin_fuentes(*_):
    raise RuntimeError("El corte no está cubierto por historico.csv: esta evidencia no consulta la red.")


class SinFuentes:
    posdespacho = programa = clima = staticmethod(sin_fuentes)


def reproduccion_produccion():
    """Artefactos del núcleo con el corte de producción (2026-11-01) frente a los del repositorio."""
    corte = date(2026, 11, 1)
    filas = R.recortar(R.leer_filas(ROOT / "historico.csv"), corte)
    S = R.serie(filas)
    feriados = json.loads((ROOT / "models" / "feriados.json").read_text(encoding="utf-8"))["dias"]
    art = R.artefactos(S, R.indice(corte), feriados)
    with tempfile.TemporaryDirectory() as temp:
        R.escribir_artefactos(art, Path(temp))
        out = {}
        for rel in ARTEFACTOS:
            if rel.endswith(".json"):
                a = json.loads((Path(temp) / rel).read_text(encoding="utf-8"))
                b = json.loads((ROOT / rel).read_text(encoding="utf-8"))
                extra = {}
                if rel == "models/config.json":
                    # El núcleo agrega los feriados posteriores al corte desde models/feriados.json (24/12,
                    # 25/12, 31/12, 01/01...); el config.json de producción se armó sin ellos. En los días
                    # entrenados deben coincidir exactamente.
                    entrenados = b["valid_from_hour"] // 24
                    ha, hb = a.pop("holiday_hours"), b.pop("holiday_hours")
                    extra = dict(
                        feriados_entrenados_iguales={k: v for k, v in ha.items() if int(k) < entrenados} ==
                                                    {k: v for k, v in hb.items() if int(k) < entrenados},
                        feriados_posteriores_agregados=sorted(
                            (R.EPOCH + timedelta(days=int(k))).isoformat() for k in ha if int(k) >= entrenados
                            and k not in hb))
                dif = _max_dif(a, b)
                # Las diferencias de 1e-15 a 1e-13 son de redondeo de punto flotante (orden de las sumas).
                out[rel] = dict(igual_bit_a_bit=a == b, max_dif=dif, equivalente=dif < 1e-9, **extra)
            else:
                igual = sha(Path(temp) / rel) == sha(ROOT / rel)
                out[rel] = dict(igual_bit_a_bit=igual, equivalente=igual)
    return dict(corte=corte.isoformat(), archivos=out)


def _max_dif(a, b):
    """Máxima diferencia absoluta entre dos estructuras JSON de la misma forma (0 si son iguales)."""
    if isinstance(a, dict) and isinstance(b, dict) and a.keys() == b.keys():
        return max([_max_dif(a[k], b[k]) for k in a] or [0.0])
    if isinstance(a, list) and isinstance(b, list) and len(a) == len(b):
        return max([_max_dif(x, y) for x, y in zip(a, b)] or [0.0])
    if isinstance(a, (int, float)) and isinstance(b, (int, float)) and not isinstance(a, bool):
        return abs(float(a) - float(b))
    return 0.0 if a == b else float("inf")


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--corte", type=date.fromisoformat, default=date(2026, 12, 1))
    ap.add_argument("--guardar", action="store_true")
    args = ap.parse_args(argv)
    hoy = args.corte.replace(day=R.DIA_MENSUAL)
    with tempfile.TemporaryDirectory() as datos:
        ent = E.Entrenador(datos, fuentes=SinFuentes(), operativo=operativo_repo,
                           registrar=lambda carpeta, informe: dict(run_id=None, versiones={}),
                           hoy=lambda: hoy, token="")
        t0 = time.perf_counter()
        codigo, respuesta = ent.reentrenar("mensual")
        duracion = round(time.perf_counter() - t0, 1)
        corrida = ent.corridas()[-1]
        carpeta = Path(datos) / "corridas" / corrida["id"]
        informe = json.loads((carpeta / "informe.json").read_text(encoding="utf-8"))
        candidato = {rel: sha(carpeta / "artefactos" / rel) for rel in ARTEFACTOS}
    evidencia = dict(
        modo=MODO, generado=datetime.now().astimezone(E.GT).isoformat(timespec="seconds"),
        commit=commit_corto(ROOT), sin_commit=sin_commit(ROOT),
        comando=comando_relativo(ROOT, "entrenamiento/auditoria/evidencia_reentrenamiento.py", argv),
        descripcion="Primer reentrenamiento mensual simulado (F7d): candidato frente al operativo en las dos "
                    "semanas previas al corte; sin registro en MLflow.",
        hoy_simulado=hoy.isoformat(), corte=args.corte.isoformat(),
        ventana_evaluacion=dict(desde=(args.corte - timedelta(days=R.VENTANA_EVALUACION)).isoformat(),
                                hasta_excl=args.corte.isoformat(), dias=R.VENTANA_EVALUACION),
        regla=dict(principales=R.PRINCIPALES, evaluados=R.EVALUADOS, alfa_dm=R.ALFA_DM),
        respuesta_http=dict(codigo=codigo, cuerpo={k: v for k, v in respuesta.items() if k != "corrida"}),
        duracion_s=duracion, candidato_sha256=candidato, informe=informe,
        reproduccion_produccion=reproduccion_produccion(),
    )
    texto = json.dumps(evidencia, ensure_ascii=False, indent=1, default=str)
    print(texto)
    if args.guardar:
        salida = Path(__file__).with_name(f"evidencia_reentrenamiento_{args.corte:%Y%m%d}.json")
        salida.write_text(texto + "\n", encoding="utf-8", newline="\n")
        print(f"Guardado en {salida.relative_to(ROOT).as_posix()}", file=sys.stderr)
    return 0 if codigo == 200 else 1


if __name__ == "__main__":
    raise SystemExit(main())
