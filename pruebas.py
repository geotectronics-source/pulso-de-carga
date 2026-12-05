"""Corredor único de las pruebas de Pulso de Carga (solo biblioteca estándar).

Descubre con unittest los módulos test_*.py de la raíz del repositorio, los corre módulo por módulo
y muestra, por módulo, cuántas pruebas pasaron, fallaron, dieron error o se omitieron, con el tiempo
de cada uno (incluye setUpClass/tearDownClass) y el total. Sale con código distinto de 0 si algo
falla.

Uso, desde la raíz del repositorio (con el entorno virtual del proyecto):

    python pruebas.py                         todas las pruebas
    python pruebas.py test_pulso test_registro   solo esos módulos (con o sin «.py»)
    python pruebas.py -q                      solo fallos y la línea final
    python pruebas.py --sin-node              sin Node: las pruebas que lo usan se omiten y se listan

Node: varias pruebas ejecutan con Node los archivos reales de dist/ (tablero, Excel, Operación). Si
``node`` no está en el PATH el corredor se detiene con un mensaje, salvo con --sin-node; con esa
opción además se oculta Node aunque esté instalado, para que el resultado sea el mismo en cualquier
máquina.

El corredor no escribe nada en el repositorio: desactiva los .pyc (__pycache__) y las pruebas
trabajan en carpetas temporales. La evidencia versionada de la jornada simulada solo se reescribe
con PULSO_EVIDENCIA=1 (ver test_e2e_cierre.py).

Códigos de salida: 0 todo bien · 1 hubo fallos o errores · 2 uso incorrecto, falta Node o no se
encontró ninguna prueba."""
import argparse
import os
import re
import shutil
import sys
import time
import unittest

sys.dont_write_bytecode = True
os.environ["PYTHONDONTWRITEBYTECODE"] = "1"

RAIZ = os.path.dirname(os.path.abspath(__file__))
PATRON = "test_*.py"
NODE_RE = re.compile(r"\bnode\b", re.IGNORECASE)


def _argumentos(argv):
    ap = argparse.ArgumentParser(
        prog="pruebas.py",
        description="Corre las pruebas test_*.py de la raíz del repositorio y resume por módulo.")
    ap.add_argument("modulos", nargs="*", metavar="modulo",
                    help="módulos a correr (p. ej. test_pulso o test_pulso.py); por defecto, todos")
    ap.add_argument("-q", "--silencioso", action="store_true",
                    help="mostrar solo los fallos y la línea final")
    ap.add_argument("--sin-node", action="store_true",
                    help="correr sin Node: las pruebas que lo necesitan se omiten y se reportan")
    return ap.parse_args(argv)


def _ocultar_node():
    """Hace que shutil.which('node') devuelva None en este proceso (las pruebas lo consultan al importarse)."""
    original = shutil.which

    def which(cmd, *a, **kw):
        nombre = os.path.basename(str(cmd)).lower()
        if nombre in ("node", "node.exe"):
            return None
        return original(cmd, *a, **kw)

    shutil.which = which


def _modulo_de(prueba):
    """Nombre del módulo de una prueba, también para los marcadores de error de carga."""
    if isinstance(prueba, unittest.TestCase) and type(prueba).__module__ not in ("unittest.loader", "unittest.suite"):
        return type(prueba).__module__
    texto = str(prueba.id() if hasattr(prueba, "id") else prueba)
    m = re.search(r"\(([\w.]+)\)", texto)            # «setUpClass (test_x.Clase)»
    if m:
        return m.group(1).split(".")[0]
    m = re.search(r"(test_\w+)", texto)               # «unittest.loader._FailedTest.test_x»
    return m.group(1) if m else texto


def _pruebas(suite):
    for t in suite:
        if isinstance(t, unittest.TestSuite):
            yield from _pruebas(t)
        else:
            yield t


class Resultado(unittest.TestResult):
    """TestResult que cuenta por módulo y guarda la salida de cada prueba (se muestra solo si falla)."""

    def __init__(self):
        super().__init__()
        self.buffer = True
        self.ok = []

    def addSuccess(self, test):
        super().addSuccess(test)
        self.ok.append(test)


LISTAS = ("ok", "failures", "errors", "skipped", "expectedFailures", "unexpectedSuccesses")


def _tamanos(resultado):
    return {k: len(getattr(resultado, k)) for k in LISTAS}


def _cuenta(resultado, antes):
    """Lo que agregó un módulo al resultado (diferencia contra el tamaño de las listas antes de correrlo)."""
    d = {k: len(getattr(resultado, k)) - antes[k] for k in LISTAS}
    return dict(ok=d["ok"], fallos=d["failures"], errores=d["errors"], omitidas=d["skipped"],
                esperadas=d["expectedFailures"], inesperadas=d["unexpectedSuccesses"])


def _suites(loader, modulos):
    """Lista (nombre, suite) por módulo, en orden alfabético o en el orden pedido."""
    if modulos:
        salida = []
        for m in modulos:
            nombre = os.path.basename(m)
            nombre = nombre[:-3] if nombre.endswith(".py") else nombre     # también test_x.Clase.test_y
            if not os.path.isfile(os.path.join(RAIZ, nombre.split(".")[0] + ".py")):
                raise LookupError(f"no existe el módulo {nombre.split('.')[0]}.py en la raíz del repositorio")
            salida.append((nombre, loader.loadTestsFromName(nombre)))
        return salida
    salida = []
    for suite in loader.discover(start_dir=RAIZ, pattern=PATRON, top_level_dir=RAIZ):
        lista = list(_pruebas(suite))
        if lista:
            salida.append((_modulo_de(lista[0]), suite))
    return sorted(salida, key=lambda par: par[0])


def _salida_tolerante():
    """Si la salida no es UTF-8 (tubería, archivo, CI o Git Bash en Windows usan cp1252), los caracteres
    que no se pueden codificar («→», «·», tildes en trazas) se reemplazan en vez de romper el corredor
    con UnicodeEncodeError después de que las pruebas ya pasaron."""
    for flujo in (sys.stdout, sys.stderr):
        if hasattr(flujo, "reconfigure"):
            flujo.reconfigure(errors="replace")


def main(argv=None):
    _salida_tolerante()
    args = _argumentos(sys.argv[1:] if argv is None else argv)
    sin_node = args.sin_node
    if not sin_node and not shutil.which("node"):
        print("ERROR: no se encontró «node» en el PATH. Varias pruebas ejecutan con Node los archivos de "
              "dist/ (tablero, Excel y pestaña Operación).\n"
              "Instale Node.js (https://nodejs.org) y vuelva a intentar, o corra «python pruebas.py --sin-node» "
              "para omitir esas pruebas (quedarán listadas como omitidas).", file=sys.stderr)
        return 2
    if sin_node:
        _ocultar_node()

    os.chdir(RAIZ)
    if RAIZ not in sys.path:
        sys.path.insert(0, RAIZ)
    loader = unittest.TestLoader()
    try:
        suites = _suites(loader, args.modulos)
    except LookupError as e:
        print(f"pruebas.py: {e}", file=sys.stderr)
        return 2
    if not suites:
        print("pruebas.py: no se encontró ninguna prueba", file=sys.stderr)
        return 2

    resultado = Resultado()
    filas = []
    inicio = time.perf_counter()
    unittest.installHandler()                 # Ctrl+C detiene con resumen parcial
    unittest.registerResult(resultado)
    for nombre, suite in suites:
        t0, antes, corridas = time.perf_counter(), _tamanos(resultado), resultado.testsRun
        if not args.silencioso and sys.stdout.isatty():
            print(f"… {nombre}", end="\r", flush=True)
        suite.run(resultado)                   # cada módulo como corrida aparte: incluye su setUpClass/tearDownClass
        # suite.run ya cerró la última clase y el módulo; sin esto, el siguiente módulo repetiría ese
        # tearDownClass/tearDownModule y le cargaría el tiempo (o el error) al módulo equivocado.
        resultado._previousTestClass = None
        filas.append((nombre, time.perf_counter() - t0))
        if not args.silencioso:
            c = _cuenta(resultado, antes)
            total = resultado.testsRun - corridas
            marca = "FALLA" if c["fallos"] or c["errores"] or c["inesperadas"] else "ok"
            print(f"{nombre:<32}{total:>5} pruebas{c['ok']:>5} ok{c['fallos']:>4} fallos{c['errores']:>4} errores"
                  f"{c['omitidas']:>4} omitidas{filas[-1][1]:>8.1f} s  {marca}", flush=True)
        if resultado.shouldStop:
            break
    total_s = time.perf_counter() - inicio

    omitidas_node = [(t, r) for t, r in resultado.skipped if NODE_RE.search(r or "")]
    if resultado.skipped and not args.silencioso:
        print("\nOmitidas:")
        for t, razon in resultado.skipped:
            print(f"  - {t.id() if hasattr(t, 'id') else t}: {razon}")
    if sin_node:
        print(f"\n--sin-node: {len(omitidas_node)} prueba(s) dependientes de Node omitidas"
              + ("" if omitidas_node else " (ninguna prueba se marcó como dependiente de Node)"))

    for tipo, lista in (("FALLO", resultado.failures), ("ERROR", resultado.errors)):
        for t, traza in lista:
            print("\n" + "=" * 78 + f"\n{tipo}: {t.id() if hasattr(t, 'id') else t}\n" + "-" * 78 + f"\n{traza}")
    for t in resultado.unexpectedSuccesses:
        print(f"\nÉXITO INESPERADO: {t.id()}")

    exito = resultado.wasSuccessful()
    print("\n" + "-" * 78)
    print(f"Total: {resultado.testsRun} pruebas en {len(filas)} módulo(s) · {len(resultado.ok)} ok · "
          f"{len(resultado.failures)} fallos · {len(resultado.errors)} errores · {len(resultado.skipped)} omitidas"
          + (f" ({len(omitidas_node)} por Node)" if omitidas_node else "")
          + f" · {total_s:.1f} s → {'OK' if exito else 'FALLÓ'}")
    if resultado.shouldStop and len(filas) < len(suites):
        print("Corrida interrumpida: faltaron módulos.")
        return 1
    return 0 if exito else 1


if __name__ == "__main__":
    sys.exit(main())
