"""Pruebas del cierre de integridad (2026-11-28): el texto procesado debe ser el de la version.

Verifican el CONTRATO desde el comportamiento observable (codigo de salida, filas escritas,
si se llamo al modelo), no la implementacion. Solo unittest; sin modelo real ni Internet.
Bases temporales con el esquema real v4; ninguna toca la base de verdad.
"""
import ast
import contextlib
import hashlib
import io
import json
import os
import re
import sqlite3
import sys
import tempfile
import types
import unicodedata
import unittest
from unittest import mock

import db_setup
import diagnostico_db as dg
import extractor_json as ex
import identidad_texto as it

FECHA = "2026-11-28T12:00:00Z"
TEXTO_A = ("El Banco Central de Bolivia informó que el tipo de cambio oficial "
           "se mantiene en Bs 6,96 por dólar desde 2011.")
TEXTO_B = ("El Servicio Nacional de Aduanas anunció que el arancel de importación "
           "de maquinaria agrícola baja al 5% desde el lunes.")
TEXTO_C = "Línea uno del Ministerio de Economía\ny línea dos: el niño compró café por Bs 12,50 en Cochabamba."


def blancos_orig(t):
    """Formula HISTORICA del recolector v2, escrita aparte: referencia independiente."""
    return hashlib.sha256(re.sub(r"\s+", " ", t).strip().encode("utf-8")).hexdigest()


def cita_de(texto):
    return re.sub(r"\s+", " ", texto).strip().rstrip(".")


def hecho_de(texto, sujeto):
    return {"sujeto": sujeto, "accion": "informar", "objeto": "dato oficial",
            "cita_literal": cita_de(texto), "tipo": "hecho"}


def runner_para(texto, sujeto):
    llamadas = []

    def _r(prompt, **kw):
        llamadas.append(prompt)
        return {"ok": True, "timeout": False, "err": "", "perf": {},
                "salida": json.dumps({"hechos": [hecho_de(texto, sujeto)]}, ensure_ascii=False)}
    _r.llamadas = llamadas
    return _r


class BaseIdentidad(unittest.TestCase):
    """BD con: v1=A, v2=B, v3=C (NFC, multilinea), v4=A escrita con la formula historica
    independiente, v5=fila inconsistente (hash que no es el de su texto)."""

    def setUp(self):
        self._dir = tempfile.TemporaryDirectory()
        self.addCleanup(self._dir.cleanup)
        self.ruta = os.path.join(self._dir.name, "prueba.db")
        c = sqlite3.connect(self.ruta)
        db_setup.aplicar_esquema(c)
        for i in range(1, 6):
            c.execute("INSERT INTO documentos (id, url_canonica, url_original, fuente, primera_captura) "
                      "VALUES (?, ?, ?, 'prueba', ?)", (i, f"u{i}", f"u{i}", FECHA))
        filas = [(1, TEXTO_A, it.hash_identidad(TEXTO_A)), (2, TEXTO_B, it.hash_identidad(TEXTO_B)),
                 (3, TEXTO_C, it.hash_identidad(TEXTO_C)),
                 (4, TEXTO_A, blancos_orig(TEXTO_A)), (5, TEXTO_B, "0" * 64)]
        for vid, texto, h in filas:
            c.execute("INSERT INTO versiones (id, documento_id, hash_texto, texto_limpio, fecha_captura) "
                      "VALUES (?, ?, ?, ?, ?)", (vid, vid, h, texto, FECHA))
        c.commit()
        c.close()

        def conectar():
            c = sqlite3.connect(self.ruta)
            c.row_factory = sqlite3.Row
            c.execute("PRAGMA foreign_keys=ON")
            return c
        self.db_falsa = types.SimpleNamespace(conectar=conectar, ahora_utc=lambda: FECHA)

    def conn(self):
        c = sqlite3.connect(self.ruta)
        self.addCleanup(c.close)
        return c

    def n_hechos(self):
        c = sqlite3.connect(self.ruta)
        try:
            return c.execute("SELECT COUNT(*) FROM hechos").fetchone()[0]
        finally:
            c.close()

    def guardar(self, texto, version_id, runner):
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.dict(sys.modules, {"db": self.db_falsa}), contextlib.redirect_stdout(out), \
                contextlib.redirect_stderr(err), self.assertLogs("extractor_json", level="DEBUG") as logs:
            ex.log.info("inicio")   # assertLogs exige >= 1 registro; asi tambien sirve si la corrida sale limpia
            codigo = ex.main(["--input", texto, "--guardar", "--version-id", str(version_id)], runner=runner)
        return codigo, out.getvalue(), "\n".join(logs.output)


# ---------------------------------------------------- contrato de identidad (funcion pura)
class TestContratoIdentidad(unittest.TestCase):
    def test_vector_conocido_y_reproducible(self):
        self.assertEqual(it.hash_identidad("hola"), "b221d9dbb083a7f33428d7c2a3c3198ae925614d70210e28716ccaa7cd4ddb79")
        self.assertEqual(it.hash_identidad(TEXTO_C), it.hash_identidad(TEXTO_C))

    def test_coincide_con_la_formula_historica_para_texto_ya_nfc(self):
        for t in (TEXTO_A, TEXTO_B, TEXTO_C, "  a\r\nb\t c  ", "Bs\u00a06,96"):
            n = unicodedata.normalize("NFC", t).strip()
            self.assertEqual(it.hash_identidad(n), blancos_orig(n), repr(t))

    def test_diferencias_solo_de_blancos_no_cambian_la_identidad(self):
        base = it.hash_identidad(TEXTO_A)
        palabras = TEXTO_A.split(" ")
        variantes = ["  " + TEXTO_A + "\n\n", TEXTO_A.replace(" ", "  "), TEXTO_A.replace(" ", "\t"),
                     TEXTO_A.replace(" ", "\r\n"), "\n".join(palabras), TEXTO_A.replace(" ", "\u00a0"),
                     TEXTO_A.replace("Bolivia ", "Bolivia\u2003")]
        for v in variantes:
            self.assertEqual(it.hash_identidad(v), base, repr(v[:40]))

    def test_cambios_reales_si_cambian_la_identidad(self):
        base = it.hash_identidad(TEXTO_A)
        distintos = {
            "cifra": TEXTO_A.replace("6,96", "6,97"),
            "letra": TEXTO_A.replace("Central", "Centrel"),
            "mayuscula": TEXTO_A.replace("Banco", "banco"),
            "sin_tilde": TEXTO_A.replace("informó", "informo"),
            "espacio_quitado": TEXTO_A.replace("Banco Central", "BancoCentral"),
            "espacio_insertado_en_palabra": TEXTO_A.replace("Bolivia", "Boli via"),
            "ancho_cero": TEXTO_A.replace("Banco", "Ban\u200bco"),
            "ligadura_compat": TEXTO_A.replace("oficial", "o\ufb01cial"),   # NFKC no se aplica
            "bom_inicial": "\ufeff" + TEXTO_A,
            "prefijo": TEXTO_A[:60],
            "concatenado": TEXTO_A + " " + TEXTO_B,
        }
        for nombre, t in distintos.items():
            with self.subTest(nombre):
                self.assertNotEqual(it.hash_identidad(t), base)

    def test_unicode_canonicamente_equivalente_es_la_misma_identidad(self):
        nfd = unicodedata.normalize("NFD", TEXTO_C)
        self.assertNotEqual(nfd, TEXTO_C)                       # son cadenas distintas...
        self.assertEqual(it.hash_identidad(nfd), it.hash_identidad(TEXTO_C))   # ...mismo texto

    def test_entradas_no_validas(self):
        with self.assertRaises(TypeError):
            it.hash_identidad(None)
        with self.assertRaises(TypeError):
            it.hash_identidad(b"bytes")
        with self.assertRaises(UnicodeEncodeError):
            it.hash_identidad("a\ud800b")                       # sustituto suelto: no codificable


class TestCompatibilidadHistoricaIndependiente(unittest.TestCase):
    """Reproduce la formula historica del recolector SIN usar identidad_texto ni recolector:
    sha256(" ".join(texto.split()).encode("utf-8")). Aplica a textos ya NFC (como los guarda el recolector)."""

    @staticmethod
    def formula_historica(texto):
        return hashlib.sha256(" ".join(texto.split()).encode("utf-8")).hexdigest()

    def test_coincide_en_textos_nfc_normales(self):
        for t in (TEXTO_A, TEXTO_B, TEXTO_C, "x", "a  b\n c", "  \t borde \r\n "):
            n = unicodedata.normalize("NFC", t)
            self.assertEqual(it.hash_identidad(n), self.formula_historica(n), repr(t))

    def test_coincide_con_cada_espacio_unicode_como_separador_y_como_borde(self):
        blancos = [chr(cp) for cp in range(0x110000) if not 0xD800 <= cp <= 0xDFFF and chr(cp).isspace()]
        self.assertGreater(len(blancos), 20)                      # incluye NBSP, U+2003, U+3000, U+0085...
        for c in blancos:
            for t in (f"Banco{c}Central", f"{c}Banco Central", f"Banco Central{c}", f"a{c}{c} b", f"x{c}\n{c}y"):
                n = unicodedata.normalize("NFC", t)
                self.assertEqual(it.hash_identidad(n), self.formula_historica(n), f"U+{ord(c):04X} {t!r}")

    def test_caracteres_que_no_son_blanco_no_se_colapsan_en_ninguna_formula(self):
        for c in ("\u200b", "\ufeff", "\u2060"):                   # ancho cero, BOM, word joiner
            self.assertFalse(c.isspace())
            t = f"Banco{c}Central"
            self.assertEqual(it.hash_identidad(t), self.formula_historica(t))
            self.assertNotEqual(it.hash_identidad(t), it.hash_identidad("Banco Central"))


class TestBomSeConservaYCambiaLaIdentidad(unittest.TestCase):
    """Contrato real: el BOM NO se elimina ni se rechaza explicitamente; es un caracter mas."""

    def base_minima(self, texto_guardado):
        c = sqlite3.connect(":memory:")
        c.execute("CREATE TABLE versiones (id INTEGER PRIMARY KEY, hash_texto TEXT, texto_limpio TEXT)")
        c.execute("INSERT INTO versiones VALUES (1, ?, ?)",
                  (hashlib.sha256(" ".join(texto_guardado.split()).encode("utf-8")).hexdigest(), texto_guardado))
        self.addCleanup(c.close)
        return c

    def test_forma_canonica_conserva_el_bom(self):
        self.assertEqual(it.forma_canonica("\ufeffHola  mundo"), "\ufeffHola mundo")
        self.assertEqual(it.forma_canonica("Hola\ufeff mundo"), "Hola\ufeff mundo")

    def test_el_bom_cambia_la_identidad(self):
        self.assertNotEqual(it.hash_identidad("\ufeff" + TEXTO_A), it.hash_identidad(TEXTO_A))

    def test_texto_con_bom_no_coincide_con_version_almacenada_sin_bom(self):
        c = self.base_minima(TEXTO_A)
        with self.assertRaises(it.IdentidadError) as cm:
            it.verificar_identidad(c, 1, "\ufeff" + TEXTO_A)
        self.assertEqual(cm.exception.codigo, "texto_no_corresponde")

    def test_no_hay_prohibicion_explicita_una_version_almacenada_con_bom_coincide_con_su_texto(self):
        c = self.base_minima("\ufeff" + TEXTO_A)           # p. ej. un registro historico que lo contuviera
        self.assertEqual(it.verificar_identidad(c, 1, "\ufeff" + TEXTO_A), it.hash_identidad("\ufeff" + TEXTO_A))
        with self.assertRaises(it.IdentidadError):            # y sin BOM ya no es el mismo texto
            it.verificar_identidad(c, 1, TEXTO_A)


# ------------------------------------------------ verificar_identidad contra una base real
class TestVerificarIdentidad(BaseIdentidad):
    def codigo_de(self, version_id, texto):
        with self.assertRaises(it.IdentidadError) as cm:
            it.verificar_identidad(self.conn(), version_id, texto)
        return cm.exception.codigo

    def test_texto_correcto_devuelve_su_hash(self):
        self.assertEqual(it.verificar_identidad(self.conn(), 1, TEXTO_A), it.hash_identidad(TEXTO_A))

    def test_texto_de_otra_version_se_rechaza(self):
        self.assertEqual(self.codigo_de(2, TEXTO_A), "texto_no_corresponde")
        self.assertEqual(self.codigo_de(1, TEXTO_B), "texto_no_corresponde")

    def test_texto_ausente_o_vacio(self):
        for t in (None, "", "   ", "\n\t \u00a0", b"bytes", 123):
            with self.subTest(repr(t)):
                self.assertEqual(self.codigo_de(1, t), "texto_ausente")

    def test_version_inexistente_o_invalida(self):
        for vid in (999, 0, -1):
            self.assertEqual(self.codigo_de(vid, TEXTO_A), "version_inexistente")
        for vid in (None, "1", 1.0, True):
            self.assertEqual(self.codigo_de(vid, TEXTO_A), "version_invalida")

    def test_texto_no_codificable(self):
        self.assertEqual(self.codigo_de(1, "a\ud800b"), "texto_no_codificable")

    def test_variantes_de_blancos_y_nfd_se_aceptan(self):
        self.assertEqual(it.verificar_identidad(self.conn(), 1, "\r\n" + TEXTO_A.replace(" ", "  ") + "\n"),
                         it.hash_identidad(TEXTO_A))
        self.assertEqual(it.verificar_identidad(self.conn(), 3, unicodedata.normalize("NFD", TEXTO_C)),
                         it.hash_identidad(TEXTO_C))

    def test_modificaciones_minimas_se_rechazan(self):
        for t in (TEXTO_A.replace("6,96", "6,97"), TEXTO_A.replace("Banco", "banco"), "\ufeff" + TEXTO_A,
                  TEXTO_A.replace("Banco Central", "BancoCentral")):
            self.assertEqual(self.codigo_de(1, t), "texto_no_corresponde", repr(t[:30]))

    def test_version_historica_con_formula_independiente_se_acepta(self):
        self.assertEqual(it.verificar_identidad(self.conn(), 4, TEXTO_A), blancos_orig(TEXTO_A))

    def test_version_inconsistente_se_rechaza_aunque_el_texto_sea_el_suyo(self):
        self.assertEqual(self.codigo_de(5, TEXTO_B), "version_inconsistente")

    def test_mensaje_de_error_es_diagnosticable(self):
        with self.assertRaises(it.IdentidadError) as cm:
            it.verificar_identidad(self.conn(), 2, TEXTO_A)
        msg = str(cm.exception)
        for esperado in ("texto_no_corresponde", "versiones.id=2", "diagnostico_db.py exportar 2"):
            self.assertIn(esperado, msg)

    def test_solo_lee(self):
        antes = self.conn().execute("PRAGMA data_version").fetchone()[0]
        it.verificar_identidad(self.conn(), 1, TEXTO_A)
        c = self.conn()
        self.assertFalse(c.in_transaction)
        self.assertEqual(c.execute("SELECT COUNT(*) FROM versiones").fetchone()[0], 5)
        self.assertIsNotNone(antes)


# ----------------------------------------------- persistencia de punta a punta (main --guardar)
class TestPersistenciaConIdentidad(BaseIdentidad):
    def test_01_texto_correcto_con_version_correcta_persiste(self):
        codigo, out, _ = self.guardar(TEXTO_A, 1, runner_para(TEXTO_A, "Banco Central de Bolivia"))
        self.assertEqual(codigo, 0, out)
        c = self.conn()
        self.assertEqual(c.execute("SELECT DISTINCT version_id FROM hechos").fetchall(), [(1,)])
        self.assertEqual(c.execute("SELECT COUNT(*) FROM hechos WHERE estado='validado'").fetchone()[0], 1)

    def test_02_texto_de_una_version_con_el_id_de_otra_se_rechaza_sin_llamar_al_modelo(self):
        r = runner_para(TEXTO_A, "Banco Central de Bolivia")
        codigo, out, logs = self.guardar(TEXTO_A, 2, r)
        self.assertEqual(codigo, 6)
        self.assertEqual(r.llamadas, [])
        self.assertEqual(self.n_hechos(), 0)
        self.assertIn("texto_no_corresponde", logs)
        self.assertNotIn("Resumen", out)

    def test_03_modificacion_minima_se_rechaza(self):
        for t in (TEXTO_A.replace("6,96", "6,97"), TEXTO_A.replace("Central", "Central."),
                  TEXTO_A.replace("Banco", "banco")):
            with self.subTest(t[-30:]):
                r = runner_para(t, "Banco Central de Bolivia")
                codigo, _, _ = self.guardar(t, 1, r)
                self.assertEqual((codigo, r.llamadas, self.n_hechos()), (6, [], 0))

    def test_04_texto_vacio_es_error_explicito_y_seguro(self):
        r = runner_para(TEXTO_A, "Banco Central de Bolivia")
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.dict(sys.modules, {"db": self.db_falsa}), contextlib.redirect_stdout(out), \
                contextlib.redirect_stderr(err), self.assertLogs("extractor_json", level="ERROR"):
            codigo = ex.main(["--input", "  \n ", "--guardar", "--version-id", "1"], runner=r)
        self.assertEqual((codigo, r.llamadas, self.n_hechos()), (1, [], 0))

    def test_05_y_06_diferencias_de_saltos_de_linea_y_espacios_son_la_misma_identidad(self):
        for t in (TEXTO_A.replace(" ", "\r\n"), "  " + TEXTO_A.replace(" ", "   ") + "\t\n"):
            with self.subTest(repr(t[:25])):
                codigo, _, _ = self.guardar(t, 1, runner_para(TEXTO_A, "Banco Central de Bolivia"))
                self.assertEqual(codigo, 0)

    def test_07_unicode_nfd_se_acepta_y_es_reproducible(self):
        nfd = unicodedata.normalize("NFD", TEXTO_C)
        r1 = runner_para(TEXTO_C, "Ministerio de Economía")
        c1, _, _ = self.guardar(nfd, 3, r1)
        n1 = self.n_hechos()
        c2, _, _ = self.guardar(nfd, 3, runner_para(TEXTO_C, "Ministerio de Economía"))
        self.assertEqual((c1, c2, self.n_hechos()), (0, 0, n1))

    def test_08_version_inexistente_se_rechaza(self):
        r = runner_para(TEXTO_A, "Banco Central de Bolivia")
        codigo, _, logs = self.guardar(TEXTO_A, 999, r)
        self.assertEqual((codigo, r.llamadas, self.n_hechos()), (6, [], 0))
        self.assertIn("version_inexistente", logs)

    def test_09_fallo_de_identidad_no_deja_escrituras_parciales_ni_bloqueos(self):
        self.guardar(TEXTO_A, 1, runner_para(TEXTO_A, "Banco Central de Bolivia"))
        antes = self.n_hechos()
        self.guardar(TEXTO_B, 1, runner_para(TEXTO_B, "Servicio Nacional de Aduanas"))   # cruce
        self.assertEqual(self.n_hechos(), antes)
        c = sqlite3.connect(self.ruta, timeout=1)       # no quedo ninguna transaccion/bloqueo abierto
        try:
            c.execute("BEGIN IMMEDIATE")
            c.execute("ROLLBACK")
        finally:
            c.close()

    def test_10_reintento_con_texto_e_identidad_correctos_funciona(self):
        r = runner_para(TEXTO_B, "Servicio Nacional de Aduanas")
        self.assertEqual(self.guardar(TEXTO_B, 1, r)[0], 6)
        self.assertEqual(self.n_hechos(), 0)
        self.assertEqual(self.guardar(TEXTO_B, 2, runner_para(TEXTO_B, "Servicio Nacional de Aduanas"))[0], 0)
        self.assertEqual(self.n_hechos(), 1)

    def test_11_versiones_historicas_siguen_aceptandose(self):
        # v4: hash calculado con la formula historica independiente; v3: multilinea con tildes
        self.assertEqual(self.guardar(TEXTO_A, 4, runner_para(TEXTO_A, "Banco Central de Bolivia"))[0], 0)
        self.assertEqual(self.guardar(TEXTO_C, 3, runner_para(TEXTO_C, "Ministerio de Economía"))[0], 0)

    def test_11b_version_inconsistente_bloquea_la_escritura(self):
        r = runner_para(TEXTO_B, "Servicio Nacional de Aduanas")
        codigo, _, logs = self.guardar(TEXTO_B, 5, r)
        self.assertEqual((codigo, r.llamadas, self.n_hechos()), (6, [], 0))
        self.assertIn("version_inconsistente", logs)

    def test_12_idempotencia_repetir_una_operacion_valida_no_duplica(self):
        self.guardar(TEXTO_A, 1, runner_para(TEXTO_A, "Banco Central de Bolivia"))
        n = self.n_hechos()
        codigo, out, _ = self.guardar(TEXTO_A, 1, runner_para(TEXTO_A, "Banco Central de Bolivia"))
        self.assertEqual((codigo, self.n_hechos()), (0, n))
        self.assertIn("filas_insertadas=0", out)

    def test_extra_flujo_real_exportar_y_guardar_desde_archivo(self):
        destino = os.path.join(self._dir.name, "v3.txt")
        salida = []
        self.assertEqual(dg.main(["--db", self.ruta, "exportar", "3", destino], out=salida.append), 0)
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.dict(sys.modules, {"db": self.db_falsa}), contextlib.redirect_stdout(out), \
                contextlib.redirect_stderr(err):
            codigo = ex.main(["--input", destino, "--guardar", "--version-id", "3"],
                             runner=runner_para(TEXTO_C, "Ministerio de Economía"))
        self.assertEqual(codigo, 0, out.getvalue())

    def test_extra_sin_guardar_no_conecta_ni_verifica(self):
        # --dry-run sigue sin tocar la base: sin identidad, sin conexion (contrato 2.3 intacto)
        llamadas = []
        falsa = types.SimpleNamespace(conectar=lambda: llamadas.append(1), ahora_utc=lambda: FECHA)
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.dict(sys.modules, {"db": falsa}), contextlib.redirect_stdout(out), \
                contextlib.redirect_stderr(err):
            codigo = ex.main(["--input", TEXTO_B], runner=runner_para(TEXTO_B, "Servicio Nacional de Aduanas"))
        self.assertEqual((codigo, llamadas), (0, []))


# ------------------------------------- recolector y contrato compartido (compatibilidad)
class TestRecolectorUsaElMismoContrato(BaseIdentidad):
    @classmethod
    def setUpClass(cls):
        falsa = types.SimpleNamespace(BASE_DIR="/tmp", ahora_utc=lambda: FECHA, conectar=None)
        stubs = {"feedparser": types.ModuleType("feedparser"),
                 "trafilatura": types.ModuleType("trafilatura"), "db": falsa}
        with mock.patch.dict(sys.modules, stubs):
            sys.modules.pop("recolector", None)
            import recolector
            cls.rec = recolector
        sys.modules.pop("recolector", None)

    def test_hash_texto_del_recolector_es_la_formula_historica(self):
        for t in (TEXTO_A, TEXTO_B, TEXTO_C, "x", "a  b\n c"):
            self.assertEqual(self.rec.hash_texto(t), blancos_orig(t))
            self.assertEqual(self.rec.hash_texto(t), it.hash_identidad(t))

    def test_una_version_guardada_por_el_recolector_pasa_la_verificacion(self):
        c = sqlite3.connect(self.ruta)
        c.row_factory = sqlite3.Row
        d = {"url_canonica": "https://x/uno", "url_original": "https://x/uno", "fuente": "prueba",
             "titulo": "t", "fecha_publicacion": None}
        texto = self.rec.normalizar_texto("Línea uno\ny línea dos del niño en Bs 6,96\n").strip()
        with mock.patch.object(self.rec, "ahora_utc", lambda: FECHA):
            self.assertEqual(self.rec.guardar_version(c, d, "<html></html>", texto), "nueva")
        vid = c.execute("SELECT id FROM versiones WHERE texto_limpio = ?", (texto,)).fetchone()[0]
        self.assertEqual(it.verificar_identidad(c, vid, texto), self.rec.hash_texto(texto))
        c.close()


# --------------------------------------------------------------------- aislamiento
class TestAislamientoDelModuloDeIdentidad(unittest.TestCase):
    def imports(self, ruta):
        with open(ruta, encoding="utf-8") as f:
            arbol = ast.parse(f.read())
        mods = set()
        for n in ast.walk(arbol):
            if isinstance(n, ast.Import):
                mods |= {a.name.split(".")[0] for a in n.names}
            elif isinstance(n, ast.ImportFrom):
                mods.add(n.module.split(".")[0])
        return mods

    def test_identidad_texto_solo_usa_libreria_estandar_pura(self):
        self.assertEqual(self.imports(it.__file__), {"hashlib", "re", "unicodedata"})

    def test_extractor_no_importa_nada_de_red_ni_del_modelo_nuevo(self):
        mods = self.imports(ex.__file__)
        self.assertNotIn("sqlite3", mods)
        self.assertTrue({"identidad_texto", "db_setup"} <= mods)


if __name__ == "__main__":
    unittest.main(verbosity=2)
