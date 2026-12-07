"""Pruebas sin red de las lecturas de detalle (F6b) sobre el tablero dibujado: app.js y next.js reales con el
DOM mínimo de test_tablero_front, sin dist/panel.js.

Umbral de la vista: con window.PULSO_UMBRAL en 3 o 10 (lo que fija panel.js), las alertas oficiales, sus grupos
y las clases warn/warnOpen del registro quedan iguales que sin panel.js; solo se agregan el grupo «Vista con
umbral» y la marca viewMark. Leyenda de «Comparación de modelos»: pulsar una curva o repintar el tablero no
cambia los botones, así el foco del teclado sigue en el que se pulsó."""
import shutil
import tempfile
import unittest
from pathlib import Path

import test_tablero_api as T
import test_tablero_front as TF
from test_tablero_front import NODE, pintar


def oficial(v):
    """Lo que no depende del umbral de la vista: alertas, avisos, sus grupos y las clases del registro."""
    alertas = [a for a in v["alerts"] if "view" not in a["cls"].split() and not a["text"].startswith("Vista con umbral")]
    filas = [[[t, "" if c == "viewMark" else c] for t, c in fila] for fila in v["rows"]]
    return {"alertas": alertas, "filas": filas, "dev": (v["dev"], v["devClass"], v["devSub"])}


@unittest.skipUnless(NODE, "Node no disponible")
class UmbralDeLaVista(T.Escenario):
    escenario = TF.TableroNavegador.escenario      # cierres 09–13 con V0 (alerta en la 12, +5.00 % exacto en la 11)

    def test_la_alerta_oficial_no_cambia_con_el_umbral_de_la_vista(self):
        _, dia, _ = self.escenario()
        sin_panel, tres, diez = (pintar(self.tmp, dia, umbral=u) for u in ("", 3, 10))
        # Sin panel.js (sin PULSO_UMBRAL) el tablero queda como siempre: sin grupo de la vista ni marcas.
        self.assertFalse([a for a in sin_panel["alerts"] if "view" in a["cls"] or a["text"].startswith("Vista con umbral")])
        self.assertFalse([c for f in sin_panel["rows"] for _, c in f if c == "viewMark"])
        self.assertIn("warn", [c for f in sin_panel["rows"] for _, c in f])       # hay una alerta oficial que comparar
        for v in (tres, diez):
            self.assertEqual(oficial(v), oficial(sin_panel))
        # La vista en 3 % sí cambia lo suyo: el +5.00 % exacto se marca, pero no pasa a alerta.
        self.assertTrue(any(a["cls"] == "notice view" for a in tres["alerts"]))
        self.assertEqual(tres["rows"][T.EXACTA][6], ["+5.00 %", "viewMark"])
        self.assertEqual(tres["rows"][T.ALERTA][6][1], "warn")                     # la alerta oficial gana a la marca


# Pulsa «SARIMAX» con el foco en él, luego repinta (refresco o reproducción) y cambia el corte.
LEYENDA = r"""
const leyenda=document.getElementById("modelLegend"), boton=()=>leyenda.children[1], antes=boton();
antes.focus();antes.onclick();
const o={textos:leyenda.children.map(b=>b.textContent),mismo:boton()===antes,foco:document.activeElement===boton(),
  pulsado:antes.attrs["aria-pressed"],titulo:antes.title};
render();o.trasRepintar=boton()===antes&&document.activeElement===antes;
selectCut(12);o.trasCorte=boton()===antes;
antes.onclick();o.otraVez=[boton()===antes,antes.attrs["aria-pressed"],antes.title];
PULSO_EXTRA=o;
"""


@unittest.skipUnless(NODE, "Node no disponible")
class LeyendaDeModelos(unittest.TestCase):
    def test_pulsar_una_curva_no_pierde_el_foco(self):
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp, True)
        dia = tmp / "vacio.json"
        dia.write_text("{}", encoding="utf-8")
        o = pintar(tmp, dia, 10, "demo", pasos=LEYENDA)["extra"]
        self.assertEqual(o["textos"], ["Ridge (naranja)", "SARIMAX (verde)", "LightGBM (violeta)"])
        self.assertTrue(o["mismo"] and o["foco"], o)                                 # el botón pulsado sigue ahí, con el foco
        self.assertEqual((o["pulsado"], o["titulo"]), ("false", "Mostrar SARIMAX en la gráfica"))
        self.assertTrue(o["trasRepintar"] and o["trasCorte"], o)
        self.assertEqual(o["otraVez"], [True, "true", "Ocultar SARIMAX en la gráfica"])


if __name__ == "__main__":
    unittest.main()
