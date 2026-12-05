"""Pruebas del corredor único pruebas.py (F7), sin red ni Node.

Copia pruebas.py a una carpeta temporal con dos módulos de prueba mínimos y lo ejecuta en un proceso
aparte: con la salida en una codificación que no es UTF-8 (tubería en Windows, CI, Git Bash) el corredor
debe terminar con 0 si todo pasó, y cada tearDownClass debe correr una sola vez aunque cada módulo
se ejecute como corrida aparte."""
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent

MODULO = '''import os
import unittest


def anotar(texto):
    with open(os.environ["REGISTRO"], "a", encoding="utf-8") as f:
        f.write(texto + "\\n")


class Clase{n}(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        anotar("setUpClass {n}")

    @classmethod
    def tearDownClass(cls):
        anotar("tearDownClass {n}")

    def test_uno(self):
        self.assertTrue(True)
'''


class Corredor(unittest.TestCase):
    def correr(self, *args, codificacion="ascii"):
        tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        shutil.copy(ROOT / "pruebas.py", tmp / "pruebas.py")
        for n in ("A", "B"):
            (tmp / f"test_{n.lower()}.py").write_text(MODULO.format(n=n), encoding="utf-8")
        registro = tmp / "registro.txt"
        entorno = {k: v for k, v in os.environ.items() if k not in ("PYTHONIOENCODING", "PYTHONUTF8")}
        entorno.update(PYTHONIOENCODING=codificacion, REGISTRO=str(registro))
        r = subprocess.run([sys.executable, str(tmp / "pruebas.py"), "--sin-node", *args], cwd=tmp, env=entorno,
                           capture_output=True, timeout=120)
        salida = r.stdout.decode(codificacion, "replace") + r.stderr.decode(codificacion, "replace")
        lineas = registro.read_text(encoding="utf-8").splitlines() if registro.exists() else []
        return r.returncode, salida, lineas

    def test_salida_no_utf8_no_rompe_el_corredor(self):
        """«→» y «·» de la línea final no se pueden codificar en ASCII/cp1252: se reemplazan."""
        for codificacion in ("ascii", "cp1252"):
            with self.subTest(codificacion=codificacion):
                codigo, salida, _ = self.correr(codificacion=codificacion)
                self.assertNotIn("UnicodeEncodeError", salida)
                self.assertIn("Total: 2 pruebas en 2 m", salida)
                self.assertEqual(codigo, 0, salida)

    def test_cada_tear_down_class_corre_una_vez(self):
        codigo, salida, lineas = self.correr(codificacion="utf-8")
        self.assertEqual(codigo, 0, salida)
        self.assertEqual(lineas, ["setUpClass A", "tearDownClass A", "setUpClass B", "tearDownClass B"])


if __name__ == "__main__":
    unittest.main()
