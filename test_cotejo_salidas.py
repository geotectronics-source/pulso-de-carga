"""Pruebas sin red del cotejo de salidas (entrenamiento/auditoria/cotejo_salidas.py): formatos,
lectura de cada salida con payloads sintéticos (forma nueva y anterior), comparación y Excel."""
import io
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

RAIZ = Path(__file__).resolve().parent
sys.path.insert(0, str(RAIZ / "entrenamiento" / "auditoria"))
import cotejo_salidas as cs  # noqa: E402

DIA, H = "2026-12-04", 13
REAL, PROG, VIG = 2041.68, 1938.2, 1990.0
TEC = dict(vapor=700.1, geo=28.4, viento=33.32, solar=0.0, hidro=900.0, gas=0.0, motores=297.66)
GEN = 0
for _v in TEC.values():
    GEN += _v
UMD = dict(nemo="ARIZONA", planta="ARIZONA", potencia_mw=160.0, costo_usd_mwh=150.25, posicion=3,
           lista="Demanda media 06:00–17:59", marcada="2026-12-04T13:20:00-06:00")
PROGRAMA = dict(local=PROG, ser=69.496, mex=-166.0, poe=166.958565348, poe_plant="LAS PALMAS 5")
FUENTE_PROG = dict(archivo="WEB04122026.xlsx", version=0, clase="original")


CABECERA_ANTERIOR = "Jornada 04/12/2026 · intervalo 13:00–14:00 GT"   # reportes archivados antes del rótulo «Hora N»
CABECERA_NUEVA = "Jornada 04/12/2026 · Hora 14 · 13:00–14:00 GT"


def texto_reporte(desvio="+5.34", alerta=True, archivo="WEB04122026.xlsx", umd="ARIZONA · ARIZONA · 160.0 MW · 150.25 US$/MWh · LDM Demanda media 06:00–17:59",
                  cabecera=CABECERA_ANTERIOR):
    return "\n".join([
        "Pulso · Reporte horario del SNI",
        cabecera,
        f"1) Demanda local observada: {cs.py_mw(REAL)} · DEM SNI · AMM",
        f"2) Demanda programada: {cs.py_mw(PROG)} · PROGRAMA DEM/Local · {archivo}",
        f"3) Generación nacional: {cs.py_mw(GEN)} · suma de 7 tecnologías · AMM",
        "4) Interconexión observada: 82.2 MW · INTERCONEXIÓN · AMM",
        "5) SER-I programado: 69.5 MW · programa diario",
        "6) MEX-I programado: -166.0 MW · programa diario",
        f"7) Última máquina despachada: {umd}",
        "8) POE programado: 166.96 US$/MWh · LAS PALMAS 5",
        f"Desvío real vs programa: {desvio} % · " + ("ALERTA: supera ±5 %" if alerta else "dentro del margen de ±5 %"),
        "Consulta AMM: 2026-12-04 14:10 GT"])


def valores_cierre():
    return dict(demanda_local_observada=REAL, demanda_programada=PROG, generacion_nacional=GEN,
                interconexion_observada=82.2, ser_i_programado=69.496, mex_i_programado=-166.0,
                ultima_maquina_despachada=UMD, poe_programado=166.958565348, poe_central="LAS PALMAS 5")


def cierre_api():
    return dict(hora=f"{DIA}T13", dia=DIA, intervalo="13:00–14:00 GT",
                cierre=dict(dia=DIA, hora=H, valores=dict(valores_cierre(), desvio_pct=cs.pct(REAL, PROG)),
                            fuentes=dict(demanda_programada=FUENTE_PROG), congelado="2026-12-04T14:10:12-06:00"))


def reporte_api(**kw):
    return dict(dia=DIA, hora=H, texto=texto_reporte(**kw), creado="2026-12-04T14:10:12-06:00", tardio=0,
                valores=json.dumps(dict(campos=valores_cierre(), fuentes=dict(demanda_programada=FUENTE_PROG),
                                        desvio_pct=cs.pct(REAL, PROG), alerta=dict(real=REAL, programa=PROG))))


def consulta_api():
    cu = lambda v, t=None, **x: dict(valor=v, texto=t or cs.py_mw(v), **x)
    return dict(hora=f"{DIA}T13", dia=DIA, intervalo="13:00–14:00 GT", cuadros=dict(
        demanda_local_observada=cu(REAL), demanda_programada=cu(PROG), generacion_nacional=cu(GEN),
        interconexion_observada=cu(82.2), ser_i_programado=cu(69.496), mex_i_programado=cu(-166.0),
        ultima_maquina_despachada=dict(estado="marcada", nemo="ARIZONA"),
        poe_programado=cu(166.958565348, "166.96 US$/MWh · LAS PALMAS 5", central="LAS PALMAS 5")),
        desvio=dict(pct=cs.pct(REAL, PROG), pct_texto=cs.pct_texto(REAL, PROG), alerta=True,
                    referencia=dict(archivo="WEB04122026.xlsx", version=0, descripcion="programa del AMM vigente al cierre")))


def cierre_resumen():
    return dict(hora=H, archivo="WEB04122026.xlsx", version=0, programa=dict(PROGRAMA), real=REAL,
                desvio_pct=cs.pct(REAL, PROG), desvio_texto=cs.pct_texto(REAL, PROG), alerta=True, umd=UMD,
                vigente=dict(archivo="WEB04122026V1.xlsx", local=VIG))


def operacion_api(nueva=True):
    hours = [dict(local=1500.0, ser=10.0, mex=-100.0, poe=150.0, poe_plant="X") for _ in range(24)]
    hours[H] = dict(PROGRAMA) if nueva else dict(PROGRAMA, local=VIG)
    groups = [dict(label="Demanda media", start=6, end=17, units=[["A", "a", 1, 1], ["B", "b", 1, 2], ["ARIZONA", "ARIZONA", 160.0, 150.25]])]
    scada = [{} for _ in range(24)]
    scada[H] = dict(TEC, real=REAL, inter=82.2)
    out = dict(date=DIA, plan=dict(file="WEB04122026V1.xlsx" if nueva else "WEB04122026.xlsx", version=1, hours=hours, groups=groups),
               scada=scada, congeladas={str(H): "2026-12-04T14:10:12-06:00"},
               marks=[dict(hour=H, file="WEB04122026V1.xlsx" if nueva else "WEB04122026.xlsx", position=3, nemo="ARIZONA")])
    if nueva:
        out["cierres"] = {str(H): cierre_resumen()}
    return out


def pronostico_api(nueva=True):
    readings = [dict(hour=h, actual=1600.0, program=1500.0) for h in range(H + 2)]
    readings[H] = dict(hour=H, actual=REAL, program=PROG if nueva else VIG)
    if nueva:
        readings[H].update(program_ref="cierre", program_file="WEB04122026.xlsx", deviation_pct=cs.pct(REAL, PROG),
                           deviation_text=cs.pct_texto(REAL, PROG), alert=True)
    out = dict(date=DIA, source="amm", program=[1500.0] * 24, readings=readings, previous=dict(hour=23, actual=1626.13, program=1575.89001),
               next_date="2026-12-05", next_plans=[], next_issues=[], forecasts=[[] for _ in range(H + 3)],
               today_version="WEB04122026.xlsx")
    if nueva:
        out["program"][H] = PROG
        out["cierres"] = {str(H): cierre_resumen()}
    return out


def xlsx(filas):
    """Libro mínimo con la estructura de export.js (inlineStr y números)."""
    ns = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
    rel = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
    def celda(j, i, v):
        ref = chr(65 + j) + str(i + 1)
        return f'<c r="{ref}"><v>{v}</v></c>' if isinstance(v, (int, float)) else f'<c r="{ref}" t="inlineStr"><is><t>{v}</t></is></c>'
    rows = "".join(f'<row r="{i + 1}">' + "".join(celda(j, i, v) for j, v in enumerate(f) if v is not None) + "</row>" for i, f in enumerate(filas))
    b = io.BytesIO()
    with zipfile.ZipFile(b, "w") as z:
        z.writestr("xl/workbook.xml", f'<workbook xmlns="{ns}" xmlns:r="{rel}"><sheets><sheet name="Jornada" sheetId="1" r:id="rId1"/></sheets></workbook>')
        z.writestr("xl/_rels/workbook.xml.rels", f'<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="{rel}/worksheet" Target="worksheets/sheet1.xml"/></Relationships>')
        z.writestr("xl/worksheets/sheet1.xml", f'<worksheet xmlns="{ns}"><sheetData>{rows}</sheetData></worksheet>')
    return b.getvalue()


CAB_NUEVA = ["Corte consultado (GT)", "Objetivo (GT)", "Fin objetivo (GT)", "Programa (MW)", "Referencia del programa",
             "Archivo del programa", "Versión del archivo", "Real conocido (MW)", "Desvío (%)", "Alerta >5 % (cierre)"]


class Formatos(unittest.TestCase):
    def test_intl_de_js_y_formato_python_difieren_en_empates(self):
        self.assertEqual(cs.js_intl(1234.25, 1, 1), "1,234.3")          # empate exacto: medio hacia afuera
        self.assertEqual(cs.py_mw(1234.25), "1,234.2 MW")               # Python: medio al par
        self.assertEqual(cs.js_intl(2229.45, 1, 1), "2,229.5")          # Intl redondea el decimal más corto
        self.assertEqual(cs.py_mw(2229.45), "2,229.4 MW")               # Python, el binario exacto
        self.assertEqual(cs.js_intl(2230.0, 0, 1), "2,230")
        self.assertEqual(cs.js_intl(-127.0, 1, 1), "-127.0")
        self.assertEqual(cs.js_intl(None, 1, 1), "—")

    def test_tofixed_y_normalizacion(self):
        self.assertEqual(cs.js_fixed(1.005, 2), "1.00")
        self.assertEqual(cs.js_fixed(-0.0, 2), "0.00")
        self.assertEqual(cs.js_fixed(167.10889753852823, 2), "167.11")
        self.assertEqual(cs.norm_texto("2,230"), "2,230.0")
        self.assertEqual(cs.norm_texto("2,229.5 MW"), "2,229.5")
        self.assertEqual(cs.norm_texto("pendiente"), "—")
        self.assertEqual(cs.norm_poe("166.96 US$/MWh · LAS PALMAS 5"), "166.96 · LAS PALMAS 5")

    def test_desvio_como_el_cierre_horario(self):
        self.assertEqual(cs.pct_texto(1050.047, 1000), "+5.005")       # con alerta nunca «+5.00»
        self.assertTrue(cs.breach(1050.047, 1000))
        self.assertFalse(cs.breach(1050, 1000))                         # 5 % exacto no es alerta
        self.assertEqual(cs.pct(1050.047, 1000), 5.0)
        self.assertEqual(cs.js_signed(REAL, PROG), "+5.34")

    def test_intervalos(self):
        self.assertEqual(cs.intervalo(DIA, 23), "2026-12-04 23:00–24:00")
        self.assertEqual(cs.intervalo_de_texto(DIA, "23:00–24:00 GT"), "2026-12-04 23:00–24:00")
        self.assertEqual(cs.intervalo_excel("2026-12-04 23:00", "2026-12-05 00:00"), "2026-12-04 23:00–24:00")

    def test_cabecera_de_consola_con_hora_del_amm(self):
        from contextlib import redirect_stdout
        for h, esperado in ((1, "Hora 2 · 2026-12-04 01:00–02:00 · congelada"),
                            (23, "Hora 24 · 2026-12-04 23:00–24:00 · congelada")):
            with self.subTest(h=h):
                salida = io.StringIO()
                with redirect_stdout(salida):
                    cs.tabla(h, dict(intervalo=cs.intervalo(DIA, h), estado="congelada"), [], [], False)
                self.assertEqual(salida.getvalue().splitlines()[1], esperado)


class Lectura(unittest.TestCase):
    def test_texto_del_reporte(self):
        t = cs.parse_reporte_texto(texto_reporte())
        self.assertEqual(t["intervalo"], "2026-12-04 13:00–14:00")
        self.assertEqual(t["dem_sni·texto"], "2,041.7")
        self.assertEqual(t["archivo"], "WEB04122026.xlsx")
        self.assertEqual(t["umd_cierre"], "ARIZONA")
        self.assertEqual(t["poe_central"], "LAS PALMAS 5")
        self.assertEqual((t["desvio·texto"], t["alerta"]), ("+5.34", True))
        sin = cs.parse_reporte_texto(texto_reporte(umd="pendiente de selección", alerta=False))
        self.assertIsNone(sin["umd_cierre"])
        self.assertFalse(sin["alerta"])

    def test_cabecera_con_hora_del_amm(self):
        t = cs.parse_reporte_texto(texto_reporte(cabecera=CABECERA_NUEVA))
        self.assertEqual((t["intervalo"], t["hora_amm"], t["tardio"]), ("2026-12-04 13:00–14:00", 14, False))
        self.assertNotIn("hora_amm", cs.parse_reporte_texto(texto_reporte()))          # cabecera anterior
        tardio = cs.parse_reporte_texto(texto_reporte(cabecera=CABECERA_NUEVA + " · cierre tardío"))
        self.assertEqual((tardio["intervalo"], tardio["tardio"]), ("2026-12-04 13:00–14:00", True))
        media = "Jornada 03/12/2026 · Hora 24 · 23:00–24:00 GT"
        self.assertEqual(cs.parse_reporte_texto(media)["intervalo"], "2026-12-03 23:00–24:00")
        # Ambas cabeceras cotejan igual con las demás salidas.
        for cab in (CABECERA_ANTERIOR, CABECERA_NUEVA):
            rep = reporte_api()
            rep["texto"] = texto_reporte(cabecera=cab)
            fuentes = dict(cierre=cs.extraer_cierre(cierre_api()), reporte=cs.extraer_reporte(rep),
                           consulta=cs.extraer_consulta(consulta_api()))
            self.assertEqual([f["campo"] for f in cs.comparar(fuentes) if not f["ok"]], [], cab)

    def test_numero_de_hora_equivocado_es_diferencia(self):
        rep = reporte_api()
        rep["texto"] = texto_reporte(cabecera="Jornada 04/12/2026 · Hora 13 · 13:00–14:00 GT")
        self.assertEqual(cs.parse_reporte_texto(rep["texto"])["hora_amm"], 13)
        fuentes = dict(cierre=cs.extraer_cierre(cierre_api()), reporte=cs.extraer_reporte(rep))
        fila = next(f for f in cs.comparar(fuentes) if f["campo"] == "intervalo")
        self.assertFalse(fila["ok"])
        self.assertEqual((fila["difieren"], fila["clase"]), (["reporte"], "revisar"))
        self.assertIn("≠", fila["valores"]["reporte"])

    def test_reporte_con_texto_distinto_a_lo_guardado_no_iguala(self):
        r = cs.extraer_reporte(reporte_api(archivo="OTRO.xlsx"))
        self.assertIn("≠ texto", r["archivo"])

    def test_salidas_coherentes_forma_nueva(self):
        fuentes = dict(pron=cs.extraer_pronostico(pronostico_api(), H), oper=cs.extraer_operacion(operacion_api(), H),
                       cierre=cs.extraer_cierre(cierre_api()), reporte=cs.extraer_reporte(reporte_api()),
                       consulta=cs.extraer_consulta(consulta_api()))
        self.assertEqual(fuentes["oper"]["programa"], PROG)              # programa al cierre, no el vigente
        self.assertEqual(fuentes["oper"]["archivo"], "WEB04122026.xlsx")
        self.assertEqual(fuentes["oper"]["umd_mostrada"], "ARIZONA")
        self.assertEqual(fuentes["oper"]["generacion"], GEN)
        self.assertEqual(fuentes["pron"]["referencia"], "Programa al cierre")
        filas = cs.comparar(fuentes)
        self.assertEqual([f["campo"] for f in filas if not f["ok"]], [])
        self.assertEqual(cs.programa_vigente(operacion_api(), H), (VIG, "WEB04122026V1.xlsx"))

    def test_programa_vigente_en_una_hora_cerrada_es_diferencia(self):
        op = operacion_api()
        del op["cierres"][str(H)]["programa"]                           # sin programa congelado: usa plan.hours
        op["plan"]["hours"][H]["local"] = VIG
        fuentes = dict(oper=cs.extraer_operacion(op, H), cierre=cs.extraer_cierre(cierre_api()))
        prog = next(f for f in cs.comparar(fuentes) if f["campo"] == "programa")
        self.assertFalse(prog["ok"])
        self.assertEqual((prog["difieren"], prog["clase"]), (["oper"], "revisar"))

    def test_forma_anterior_se_clasifica(self):
        fuentes = dict(pron=cs.extraer_pronostico(pronostico_api(nueva=False), H),
                       oper=cs.extraer_operacion(operacion_api(nueva=False), H),
                       cierre=cs.extraer_cierre(cierre_api()), consulta=cs.extraer_consulta(consulta_api()))
        self.assertNotIn("referencia", fuentes["oper"])                 # el tablero anterior no la muestra
        filas = {f["campo"]: f for f in cs.comparar(fuentes, antiguas={"pron", "oper"})}
        self.assertEqual(filas["programa"]["difieren"], ["pron", "oper"])
        self.assertEqual(filas["programa"]["clase"], "código anterior")
        self.assertEqual(filas["referencia"]["valores"]["pron"], "Programa vigente")
        self.assertEqual(filas["desvio·texto"]["valores"]["pron"], cs.js_signed(REAL, VIG))

    def test_solo_texto_distinto(self):
        fuentes = dict(oper={"ser_i": 27.25, "ser_i·texto": cs.norm_texto(cs.js_intl(27.25, 1, 1))},
                       reporte={"ser_i": 27.25, "ser_i·texto": cs.norm_texto(cs.py_mw(27.25))})
        filas = {f["campo"]: f for f in cs.comparar(fuentes)}
        self.assertTrue(filas["ser_i"]["ok"])
        self.assertEqual(filas["ser_i·texto"]["clase"], "texto")        # «27.3» frente a «27.2»

    def test_cambio_de_dia_usa_previous(self):
        p = cs.extraer_pronostico(pronostico_api(), 23, previo=True)
        self.assertEqual((p["intervalo"], p["dem_sni"], p["programa"]), ("2026-12-03 23:00–24:00", 1626.13, 1575.89001))

    def test_jornada_archivada_suma_horas_congeladas(self):
        pr = pronostico_api()
        pr["readings"] = pr["readings"][:H]
        pr["archived"] = True
        p = cs.extraer_pronostico(pr, H)
        self.assertEqual((p["dem_sni"], p["programa"], p["referencia"]), (REAL, PROG, "Programa al cierre"))

    def test_excel_por_cabecera(self):
        fila = ["2026-12-04 15:00", "2026-12-04 13:00", "2026-12-04 14:00", PROG, "Programa al cierre",
                "WEB04122026.xlsx", "v0", REAL, "+5.34", "Alerta observada"]
        hojas = cs.parse_xlsx(xlsx([CAB_NUEVA, fila]))
        e = cs.extraer_excel(hojas["Jornada"], DIA, H)
        self.assertEqual(e, {"intervalo": "2026-12-04 13:00–14:00", "programa": PROG, "dem_sni": REAL,
                             "archivo": "WEB04122026.xlsx", "version": 0, "desvio·texto": "+5.34",
                             "referencia": "Programa al cierre", "alerta": True})
        vieja = ["Corte consultado (GT)", "Objetivo (GT)", "Emisión a 1 h (GT)", "Programa (MW)", "Real conocido (MW)",
                 "Pronóstico a 1 h (MW)", "Desvío >5 % frente al programa vigente", "Datos"]
        e = cs.extraer_excel(cs.parse_xlsx(xlsx([vieja, ["x", "2026-12-04 13:00", None, VIG, REAL, 2000.5, "Sí", "AMM"]]))["Jornada"], DIA, H)
        self.assertEqual((e["programa"], e["referencia"], e["alerta"]), (VIG, "Programa vigente", True))
        self.assertNotIn("archivo", e)

    def test_excel_con_columna_hora_amm(self):
        cab = CAB_NUEVA[:2] + ["Hora AMM"] + CAB_NUEVA[2:]
        fila = ["2026-12-04 15:00", "2026-12-04 13:00", 14, "2026-12-04 14:00", PROG, "Programa al cierre",
                "WEB04122026.xlsx", "v0", REAL, "+5.34", "Alerta observada"]
        e = cs.extraer_excel(cs.parse_xlsx(xlsx([cab, fila]))["Jornada"], DIA, H)
        self.assertEqual((e["intervalo"], e["programa"], e["dem_sni"]), ("2026-12-04 13:00–14:00", PROG, REAL))
        fila[2] = 13
        e = cs.extraer_excel(cs.parse_xlsx(xlsx([cab, fila]))["Jornada"], DIA, H)
        self.assertEqual(e["intervalo"], "2026-12-04 13:00–14:00 ≠ Hora 13")


class ClienteFalso(cs.Cliente):
    """Servicio sintético (sin red): las mismas salidas de las pruebas de Lectura para la hora H."""
    RUTAS = {f"/api/operacion/{DIA}": operacion_api, f"/api/reportes/{DIA}": lambda: [reporte_api()],
             f"/api/pronostico/{DIA}": pronostico_api, f"/api/cierre/{DIA}T{H:02d}": cierre_api,
             f"/api/consulta/hora?hora={DIA}T{H:02d}": consulta_api}

    def bytes(self, ruta):
        if ruta not in self.RUTAS:
            raise OSError(f"ruta no simulada: {ruta}")
        return json.dumps(self.RUTAS[ruta](), ensure_ascii=False).encode("utf-8")


class GuardarEvidencia(unittest.TestCase):
    """--guardar con y sin --salida: destino, metadatos (modo, generado, commit, comando) y sin rutas personales."""

    def correr(self, *extra, base="http://pulso.prueba"):
        from contextlib import redirect_stderr, redirect_stdout
        from unittest.mock import patch
        argv = ["--base", base, "--dia", DIA, "--hora", str(H), "--sin-excel", "--guardar", *extra]
        with patch.object(cs, "Cliente", ClienteFalso), redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            return cs.principal(argv)

    def test_salida_explicita_no_toca_la_evidencia_fija(self):
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as t:
            fija, destino = Path(t) / "evidencia_cotejo_salidas.json", Path(t) / "sub" / "evidencia_20261204.json"
            with patch.object(cs, "EVIDENCIA", fija):
                codigo = self.correr("--salida", str(destino))
            self.assertEqual(codigo, 0)
            self.assertFalse(fija.exists())
            e = json.loads(destino.read_text(encoding="utf-8"))
        self.assertEqual((e["dia"], e["horas"], e["total_diferencias"], e["codigo_salida"]), (DIA, [H], 0, 0))
        self.assertEqual(e["modo"], "en vivo (GET sobre http://pulso.prueba)")
        self.assertRegex(e["generado"], r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}-06:00$")
        self.assertIn("commit", e)
        self.assertTrue(e["comando"].startswith(".venv/Scripts/python.exe entrenamiento/auditoria/cotejo_salidas.py "))
        self.assertIn("--salida '<temporal>/evidencia_20261204.json'", e["comando"])
        self.assertNotIn(t, e["comando"])

    def test_sin_salida_escribe_la_evidencia_fija(self):
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as t:
            fija = Path(t) / "evidencia_cotejo_salidas.json"
            with patch.object(cs, "EVIDENCIA", fija):
                self.assertEqual(self.correr(base="http://127.0.0.1:8000/"), 0)
            e = json.loads(fija.read_text(encoding="utf-8"))
        self.assertEqual(e["modo"], "en vivo (GET sobre la pila principal)")
        self.assertNotIn("--salida", e["comando"])
        self.assertIsInstance(e["sin_commit"], (list, type(None)))   # árbol de trabajo al generar ([] = limpio)

    def test_no_reemplaza_evidencia_existente_sin_sobrescribir(self):
        """Una corrida de rutina no reescribe la evidencia de otra fase (p. ej. la de F6)."""
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as t:
            fija = Path(t) / "evidencia_cotejo_salidas.json"
            fija.write_text('{"fase": "F6"}', encoding="utf-8")
            with patch.object(cs, "EVIDENCIA", fija):
                self.assertEqual(self.correr(), 2)
                self.assertEqual(fija.read_text(encoding="utf-8"), '{"fase": "F6"}')
                self.assertEqual(self.correr("--sobrescribir"), 0)
            self.assertEqual(json.loads(fija.read_text(encoding="utf-8"))["dia"], DIA)

    def test_comando_con_rutas_del_repositorio_relativas(self):
        ruta = str(RAIZ / "entrenamiento" / "auditoria" / "x.json")
        self.assertEqual(cs.comando_relativo(["--salida", ruta]),
                         ".venv/Scripts/python.exe entrenamiento/auditoria/cotejo_salidas.py --salida "
                         "entrenamiento/auditoria/x.json")


@unittest.skipUnless(shutil.which("node"), "node no disponible")
class ExcelConNode(unittest.TestCase):
    def test_export_js_del_repositorio(self):
        with tempfile.TemporaryDirectory() as t:
            entrada, salida = Path(t) / "p.json", Path(t) / "p.xlsx"
            entrada.write_text(json.dumps(pronostico_api()), encoding="utf-8")
            r = subprocess.run(["node", str(cs.AYUDANTE), str(RAIZ / "dist"), str(entrada), str(salida)],
                               capture_output=True, text=True, encoding="utf-8", timeout=120)
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertEqual(json.loads(r.stdout)["cut"], H + 2)
            e = cs.extraer_excel(cs.parse_xlsx(salida.read_bytes())["Jornada"], DIA, H)
        self.assertEqual((e["programa"], e["dem_sni"], e["intervalo"]), (PROG, REAL, "2026-12-04 13:00–14:00"))
        # El Excel de una hora congelada dice lo mismo que la pestaña y el cierre (programa al cierre).
        fuentes = dict(pron=cs.extraer_pronostico(pronostico_api(), H), excel=e, cierre=cs.extraer_cierre(cierre_api()))
        self.assertEqual([(f["campo"], f["valores"]) for f in cs.comparar(fuentes) if not f["ok"]], [])


if __name__ == "__main__":
    unittest.main()
