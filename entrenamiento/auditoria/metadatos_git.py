"""Metadatos comunes de la evidencia de entrenamiento/auditoria/ (F7): commit, cambios sin commit y comando.

«commit» es ``git rev-parse --short HEAD``; por sí solo no dice si el código que generó la evidencia es el
de ese commit. Por eso la evidencia lleva además «sin_commit»: la lista de archivos del árbol de trabajo
con cambios sin commit en el momento de generarla ([] = el árbol coincide con el commit). No cuenta los
JSON de evidencia de esta carpeta, que cada corrida escribe y que no cambian el código que se ejecutó.
"""
import shlex
import subprocess
import sys
from pathlib import Path

EXCLUIR = ":(exclude)entrenamiento/auditoria/*.json"


def commit_corto(raiz) -> str | None:
    try:
        return subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=raiz, capture_output=True, text=True,
                              timeout=15).stdout.strip() or None
    except (OSError, subprocess.SubprocessError):
        return None


def sin_commit(raiz) -> list[str] | None:
    """Rutas (relativas al repositorio) con cambios sin commit, incluidas las nuevas sin versionar; None si
    git no está disponible."""
    try:
        r = subprocess.run(["git", "status", "--porcelain", "--untracked-files=all", "--", ".", EXCLUIR], cwd=raiz,
                           capture_output=True, text=True, encoding="utf-8", timeout=15)
    except (OSError, subprocess.SubprocessError):
        return None
    if r.returncode:
        return None
    return sorted(linea[3:].strip().strip('"') for linea in r.stdout.splitlines() if linea.strip())


def comando_relativo(raiz, script: str, argv=None) -> str:
    """El comando sin rutas personales: rutas absolutas relativas al repositorio o «<temporal>/nombre»."""
    raiz = Path(raiz).resolve()
    partes = []
    for a in (sys.argv[1:] if argv is None else list(argv)):
        p = Path(a)
        if p.is_absolute():
            try:
                a = p.resolve().relative_to(raiz).as_posix()
            except ValueError:
                a = f"<temporal>/{p.name}"
        partes.append(shlex.quote(a))
    return " ".join([".venv/Scripts/python.exe", script, *partes])
