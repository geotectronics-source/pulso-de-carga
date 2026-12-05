"""Metadatos y resguardos de los scripts que escriben evidencia en entrenamiento/auditoria/ (F7), sin red.

* La evidencia no guarda credenciales de un proxy (HTTPS_PROXY=http://usuario:clave@servidor:puerto).
* Una corrida de rutina no reemplaza la evidencia de otra fase: sin --salida nueva ni --sobrescribir,
  el script sale antes de consultar ninguna fuente.
* «sin_commit» dice qué archivos tenían cambios sin commit al generar la evidencia ([] = árbol limpio),
  porque «commit» por sí solo no identifica el código que la produjo."""
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / "entrenamiento" / "auditoria"))
import aceptacion_recuperacion_vivo as arv  # noqa: E402
import cierre_vivo  # noqa: E402
import metadatos_git as mg  # noqa: E402

PROXY_CON_CLAVE = "http://usuario:ClaveSecreta123@proxy.empresa.local:8080"


class Proxy(unittest.TestCase):
    def entorno(self, **proxies):
        limpio = {k: v for k, v in os.environ.items() if k.upper() not in ("HTTPS_PROXY", "HTTP_PROXY")}
        return patch.dict(os.environ, {**limpio, **proxies}, clear=True)

    def test_proxy_sin_usuario_ni_clave_en_la_evidencia(self):
        with self.entorno(HTTPS_PROXY=PROXY_CON_CLAVE, HTTP_PROXY="http://127.0.0.1:9"):
            proxy, comando = arv.proxies(), arv.comando(["2026-12-04"])
        self.assertEqual(proxy, {"HTTPS_PROXY": "http://proxy.empresa.local:8080", "HTTP_PROXY": "http://127.0.0.1:9"})
        for texto in (str(proxy), comando):
            self.assertNotIn("ClaveSecreta123", texto)
            self.assertNotIn("usuario", texto)
        self.assertTrue(comando.startswith("HTTPS_PROXY=http://proxy.empresa.local:8080 HTTP_PROXY=http://127.0.0.1:9 "))

    def test_formas_del_proxy(self):
        self.assertEqual(arv.sin_credenciales("proxy.local:3128"), "http://proxy.local:3128")
        self.assertEqual(arv.sin_credenciales("https://u:p@[::1]:8443/ruta"), "https://[::1]:8443")
        self.assertEqual(arv.sin_credenciales("http://solo-servidor"), "http://solo-servidor")
        with self.entorno():
            self.assertEqual(arv.proxies(), {})


class NoReemplaza(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.previa = self.tmp / "evidencia_previa.json"
        self.previa.write_text('{"fase": "F3"}', encoding="utf-8")

    def test_recuperacion_vivo_sale_sin_consultar_al_amm(self):
        with patch.object(arv.af, "http_get", side_effect=AssertionError("no debe consultar al AMM")), \
             patch.object(arv.service, "setup", side_effect=AssertionError("no debe preparar la base")), \
             patch("sys.stderr"):
            self.assertEqual(arv.main(["2026-12-04", "--salida", str(self.previa)]), 2)
        self.assertEqual(self.previa.read_text(encoding="utf-8"), '{"fase": "F3"}')

    def test_recuperacion_vivo_por_omision_no_toca_la_evidencia_de_f3(self):
        self.assertTrue(arv.SALIDA.exists())          # evidencia_recuperacion_vivo.json (F3, versionada)
        antes = arv.SALIDA.read_bytes()
        with patch.object(arv.af, "http_get", side_effect=AssertionError("no debe consultar al AMM")), \
             patch("sys.stderr"):
            self.assertEqual(arv.main([]), 2)
        self.assertEqual(arv.SALIDA.read_bytes(), antes)

    def test_cierre_vivo_sale_sin_consultar_fuentes(self):
        with patch.object(sys, "argv", ["cierre_vivo.py", "--salida", str(self.previa)]), \
             patch.object(cierre_vivo, "puerto_libre", side_effect=AssertionError("no debe levantar el servicio")):
            with self.assertRaises(SystemExit) as e:
                cierre_vivo.main()
        self.assertIn("--sobrescribir", str(e.exception.code))
        self.assertEqual(self.previa.read_text(encoding="utf-8"), '{"fase": "F3"}')


class Metadatos(unittest.TestCase):
    def test_sin_commit_coincide_con_git_status(self):
        esperado = subprocess.run(["git", "status", "--porcelain", "--untracked-files=all", "--", ".", mg.EXCLUIR],
                                  cwd=ROOT, capture_output=True, text=True, encoding="utf-8").stdout
        cambios = mg.sin_commit(ROOT)
        self.assertIsInstance(cambios, list)
        self.assertEqual(len(cambios), len([x for x in esperado.splitlines() if x.strip()]))
        self.assertFalse(any(c.startswith("entrenamiento/auditoria/") and c.endswith(".json") for c in cambios))

    def test_sin_git_devuelve_none(self):
        with tempfile.TemporaryDirectory() as t, patch.dict(os.environ, {"GIT_CEILING_DIRECTORIES": t}):
            self.assertIsNone(mg.sin_commit(t))

    def test_comando_sin_rutas_personales(self):
        with tempfile.TemporaryDirectory() as t:
            comando = mg.comando_relativo(ROOT, "entrenamiento/auditoria/x.py",
                                          ["--salida", str(ROOT / "entrenamiento" / "auditoria" / "e.json"),
                                           "--dir", str(Path(t) / "base")])
        self.assertEqual(comando, ".venv/Scripts/python.exe entrenamiento/auditoria/x.py --salida "
                                  "entrenamiento/auditoria/e.json --dir '<temporal>/base'")


if __name__ == "__main__":
    unittest.main()
