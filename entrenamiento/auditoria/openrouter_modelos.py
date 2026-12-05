"""Verificación de los dos modelos del asistente gerencial (F5) en la lista PÚBLICA de OpenRouter.

Consulta una sola vez GET https://openrouter.ai/api/v1/models, sin clave ni cabeceras con datos
personales (no se llama a ningún modelo de lenguaje y no se gasta saldo). Para LLM_PRINCIPAL y
LLM_ALTERNO (asistente.config(): variables de entorno o los valores por defecto) comprueba:

  * que el identificador existe en la lista pública;
  * que acepta herramientas ("tools" en supported_parameters), requisito del agente de LangChain;
  * su precio por token (prompt, completion) y su fecha de expiración (expiration_date), si la tiene.

Si un modelo no existe, tiene expiration_date o no acepta herramientas, propone un reemplazo de la
misma familia que sí cumpla (sin expiración y con "tools"), pero NO cambia el valor por defecto de
asistente.py: la propuesta queda en el JSON para decidirla y documentarla.

Lo que la lista pública NO demuestra: la disponibilidad efectiva en una cuenta concreta (proveedores
habilitados, saldo, límites). Eso requiere OPENROUTER_API_KEY y una llamada real
(entrenamiento/evaluar_llm.py --modo real).

Uso: .venv/Scripts/python.exe entrenamiento/auditoria/openrouter_modelos.py
Escribe openrouter_modelos.json junto a este script, con la fecha de consulta. El formato es
compatible con la caché de precios de asistente.py (lista "data" con id y pricing), que lo usa para
el costo «estimado» cuando OpenRouter no devuelve usage.cost.
"""
import json
import sys
from datetime import datetime
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
import asistente  # noqa: E402
from horizon import GT  # noqa: E402
from metadatos_git import commit_corto, sin_commit  # noqa: E402  (misma carpeta que este script)

SALIDA = Path(__file__).with_name("openrouter_modelos.json")
CAMPOS = ("id", "canonical_slug", "name", "created", "context_length", "pricing", "supported_parameters",
          "expiration_date", "top_provider", "architecture")


def _familia(modelo_id: str) -> str:
    """«openai/gpt-4.1-mini» → «openai/gpt-4.1»; «anthropic/claude-haiku-4.5» → «anthropic/claude-haiku»."""
    proveedor, _, nombre = modelo_id.partition("/")
    partes = nombre.split("-")
    while len(partes) > 1 and (partes[-1] in ("mini", "nano", "preview", "latest") or partes[-1][:1].isdigit()):
        partes.pop()
    return f"{proveedor}/{'-'.join(partes)}"


def _apto(m: dict) -> bool:
    return "tools" in (m.get("supported_parameters") or []) and not m.get("expiration_date")


def revisar(modelo_id: str, por_id: dict) -> dict:
    m = por_id.get(modelo_id)
    if m is None:
        out = dict(id=modelo_id, existe=False, herramientas=False, expiracion=None, precio=None)
    else:
        out = dict(id=modelo_id, existe=True, herramientas="tools" in (m.get("supported_parameters") or []),
                   expiracion=m.get("expiration_date"), precio=m.get("pricing"),
                   contexto=m.get("context_length"), nombre=m.get("name"))
    problemas = [p for p, mal in (("no existe en la lista pública", not out["existe"]),
                                  ("no acepta herramientas", out["existe"] and not out["herramientas"]),
                                  (f"expira el {out['expiracion']}", bool(out["expiracion"]))) if mal]
    out["apto"] = not problemas
    out["problemas"] = problemas
    if problemas:
        familia = _familia(modelo_id)
        candidatos = sorted((x for x in por_id.values() if x["id"].startswith(familia) and x["id"] != modelo_id
                             and _apto(x)), key=lambda x: -(x.get("created") or 0))
        out["reemplazo_propuesto"] = candidatos[0]["id"] if candidatos else None
    return out


def main() -> int:
    cfg = asistente.config()
    consultado = datetime.now(GT).isoformat(timespec="seconds")
    r = httpx.get(asistente.LISTA_MODELOS, timeout=30, headers={"Accept": "application/json"})
    r.raise_for_status()
    modelos = r.json().get("data") or []
    por_id = {m["id"]: m for m in modelos if isinstance(m, dict) and m.get("id")}
    revision = {rol: revisar(cfg[rol], por_id) for rol in ("principal", "alterno")}
    salida = dict(
        # «modo» separa esta evidencia (consulta real a la lista pública, sin clave) de la simulada (F7).
        modo="en vivo (lista pública de OpenRouter, sin clave)",
        generado=consultado, commit=commit_corto(ROOT), sin_commit=sin_commit(ROOT),
        comando=".venv/Scripts/python.exe entrenamiento/auditoria/openrouter_modelos.py",
        consultado=consultado, fuente=asistente.LISTA_MODELOS, credenciales="ninguna (lista pública)",
        modelos_en_lista=len(por_id), principal=revision["principal"], alterno=revision["alterno"],
        distintos=cfg["principal"] != cfg["alterno"],
        conclusion=("Ambos modelos existen, aceptan herramientas y no tienen fecha de expiración."
                    if all(x["apto"] for x in revision.values()) else
                    "Revisar: " + "; ".join(f"{rol} {x['id']}: {', '.join(x['problemas'])}"
                                            + (f" (reemplazo propuesto: {x['reemplazo_propuesto']})"
                                               if x.get("reemplazo_propuesto") else "")
                                            for rol, x in revision.items() if not x["apto"])),
        limitacion=("La lista pública no prueba la disponibilidad en una cuenta concreta (proveedores, saldo, "
                    "límites); eso requiere OPENROUTER_API_KEY y una llamada real."),
        # Formato de la caché de precios de asistente.py (costo «estimado»).
        data=[{k: por_id[x["id"]].get(k) for k in CAMPOS} for x in revision.values() if x["existe"]])
    SALIDA.write_text(json.dumps(salida, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print(json.dumps({k: salida[k] for k in ("consultado", "modelos_en_lista", "principal", "alterno", "conclusion")},
                     ensure_ascii=False, indent=1))
    return 0 if all(x["apto"] for x in revision.values()) else 1


if __name__ == "__main__":
    sys.exit(main())
