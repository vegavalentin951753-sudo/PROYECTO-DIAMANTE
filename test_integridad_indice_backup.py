"""Pruebas (2026-11-28): verificacion fuerte del indice unico de `hechos` y garantias reales del backup.

Solo unittest. Bases temporales; ninguna toca la base de verdad.
"""
import contextlib
import hashlib
import io
import os
import sqlite3
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

import db_setup
import diagnostico_db as dg
import extractor_json as ex
from identidad_texto import hash_identidad

FECHA = "2026-11-28T12:00:00Z"
NOMBRE = db_setup.NOMBRE_INDICE_HECHOS
COLS = ("version_id, tipo, estado, COALESCE(sujeto, ''), COALESCE(accion, ''), "
        "COALESCE(objeto, ''), cita_literal")
TEXTO = "El Banco Central de Bolivia informó que el tipo de cambio oficial se mantiene en Bs 6,96 por dólar."
INSERT_HECHO = ("INSERT INTO hechos (version_id, sujeto, accion, objeto, cita_literal, tipo, estado, "
                "motivo_rechazo, fecha_creacion) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)")

# Indices con el MISMO NOMBRE pero definicion incorrecta (cada uno debe detectarse).
INDICES_INCORRECTOS = {
    "solo_dos_columnas": f"CREATE UNIQUE INDEX {NOMBRE} ON hechos (version_id, cita_literal)",
    "sin_coalesce": f"CREATE UNIQUE INDEX {NOMBRE} ON hechos (version_id, tipo, estado, sujeto, accion, objeto, cita_literal)",
    "coalesce_con_otro_literal": (f"CREATE UNIQUE INDEX {NOMBRE} ON hechos (version_id, tipo, estado, "
                                  "COALESCE(sujeto, 'x'), COALESCE(accion, ''), COALESCE(objeto, ''), cita_literal)"),
    "coalesce_con_espacio_literal": (f"CREATE UNIQUE INDEX {NOMBRE} ON hechos (version_id, tipo, estado, "
                                     "COALESCE(sujeto, ' '), COALESCE(accion, ''), COALESCE(objeto, ''), cita_literal)"),
    "falta_estado": (f"CREATE UNIQUE INDEX {NOMBRE} ON hechos (version_id, tipo, COALESCE(sujeto, ''), "
                     "COALESCE(accion, ''), COALESCE(objeto, ''), cita_literal)"),
    "orden_distinto": (f"CREATE UNIQUE INDEX {NOMBRE} ON hechos (tipo, version_id, estado, COALESCE(sujeto, ''), "
                       "COALESCE(accion, ''), COALESCE(objeto, ''), cita_literal)"),
    "parcial": f"CREATE UNIQUE INDEX {NOMBRE} ON hechos ({COLS}) WHERE estado = 'validado'",
    "collation_distinta": (f"CREATE UNIQUE INDEX {NOMBRE} ON hechos (version_id, tipo, estado, COALESCE(sujeto, ''), "
                           "COALESCE(accion, ''), COALESCE(objeto, ''), cita_literal COLLATE NOCASE)"),
    "descendente": (f"CREATE UNIQUE INDEX {NOMBRE} ON hechos (version_id DESC, tipo, estado, COALESCE(sujeto, ''), "
                    "COALESCE(accion, ''), COALESCE(objeto, ''), cita_literal)"),
}
INDICE_NO_UNICO = f"CREATE INDEX {NOMBRE} ON hechos ({COLS})"


class Base(unittest.TestCase):
    def setUp(self):
        self._dir = tempfile.TemporaryDirectory()
        self.addCleanup(self._dir.cleanup)
        self.ruta = os.path.join(self._dir.name, "t.db")

    def abrir(self):
        c = sqlite3.connect(self.ruta)
        self.addCleanup(c.close)
        return c

    def base_v4(self, con_filas=True):
        c = self.abrir()
        db_setup.aplicar_esquema(c)
        if con_filas:
            c.execute("INSERT INTO documentos (id, url_canonica, url_original, fuente, primera_captura) "
                      "VALUES (1, 'u', 'u', 'p', ?)", (FECHA,))
            c.execute("INSERT INTO versiones (id, documento_id, hash_texto, texto_limpio, fecha_captura) "
                      "VALUES (1, 1, ?, ?, ?)", (hash_identidad(TEXTO), TEXTO, FECHA))
            c.execute(INSERT_HECHO, (1, "Banco Central de Bolivia", "informar", None, TEXTO, "hecho",
                                     "validado", None, FECHA))
            c.execute(INSERT_HECHO, (1, "x", "y", "", "otra cita distinta", "hecho", "rechazado", "m", FECHA))
            c.commit()
        return c

    def reemplazar_indice(self, c, ddl):
        c.execute(f"DROP INDEX {NOMBRE}")
        c.execute(ddl)
        c.commit()

    def sql_indice(self, c):
        return c.execute("SELECT sql FROM sqlite_master WHERE name = ?", (NOMBRE,)).fetchone()

    def foto_filas(self, c):
        return c.execute("SELECT * FROM hechos ORDER BY id").fetchall()


class TestEstadoIndice(Base):
    def test_indice_correcto(self):
        c = self.base_v4()
        self.assertEqual(db_setup.estado_indice_hechos(c)[0], "ok")
        self.assertTrue(db_setup.indice_hechos_existe(c))

    def test_indice_ausente(self):
        c = self.base_v4()
        c.execute(f"DROP INDEX {NOMBRE}")
        c.commit()
        self.assertEqual(db_setup.estado_indice_hechos(c)[0], "ausente")
        self.assertFalse(db_setup.indice_hechos_existe(c))

    def test_indice_no_unico(self):
        c = self.base_v4()
        self.reemplazar_indice(c, INDICE_NO_UNICO)
        self.assertEqual(db_setup.estado_indice_hechos(c)[0], "no_unico")
        self.assertFalse(db_setup.indice_hechos_existe(c))

    def test_mismo_nombre_con_definicion_incorrecta_se_detecta(self):
        for nombre, ddl in INDICES_INCORRECTOS.items():
            with self.subTest(nombre):
                c = self.base_v4(con_filas=False)
                self.reemplazar_indice(c, ddl)
                estado, detalle = db_setup.estado_indice_hechos(c)
                self.assertEqual(estado, "definicion_incorrecta", detalle)
                self.assertFalse(db_setup.indice_hechos_existe(c))
                c.close()
                os.remove(self.ruta)

    def test_el_formato_del_sql_es_irrelevante(self):
        for ddl in (f"create unique index {NOMBRE} on hechos(version_id,tipo,estado,coalesce(sujeto,''),"
                    "coalesce(accion,''),coalesce(objeto,''),cita_literal)",
                    f"CREATE UNIQUE INDEX {NOMBRE}\n  ON hechos (\n  version_id ,tipo,\n estado,\n"
                    "  COALESCE( sujeto , '' ), COALESCE(accion,''), COALESCE(objeto, ''),\n cita_literal )"):
            with self.subTest(ddl[:30]):
                c = self.base_v4(con_filas=False)
                self.reemplazar_indice(c, ddl)
                self.assertEqual(db_setup.estado_indice_hechos(c)[0], "ok")
                c.close()
                os.remove(self.ruta)

    def test_un_indice_equivalente_pero_correcto_sigue_haciendo_idempotente_la_insercion(self):
        c = self.base_v4()
        n = len(self.foto_filas(c))
        cur = c.execute(INSERT_HECHO + " ON CONFLICT DO NOTHING",
                        (1, "Banco Central de Bolivia", "informar", "", TEXTO, "hecho", "validado", None, FECHA))
        self.assertEqual((cur.rowcount, len(self.foto_filas(c))), (0, n))   # NULL y '' son lo mismo


class TestInicializacion(Base):
    def test_inicializar_dos_veces_es_idempotente_y_no_toca_filas(self):
        c = self.base_v4()
        antes_filas, antes_sql = self.foto_filas(c), self.sql_indice(c)
        for _ in range(2):
            info = db_setup.aplicar_esquema(c)
            self.assertEqual(info["version_previa"], 4)
        self.assertEqual((self.foto_filas(c), self.sql_indice(c)), (antes_filas, antes_sql))
        self.assertEqual(c.execute("PRAGMA user_version").fetchone()[0], 4)

    def test_base_nueva_se_crea_con_el_indice_correcto(self):
        c = self.base_v4(con_filas=False)
        self.assertEqual(db_setup.estado_indice_hechos(c)[0], "ok")

    def test_indice_incorrecto_en_base_v4_no_se_repara_solo_ni_se_borra(self):
        for nombre in ("solo_dos_columnas", "coalesce_con_otro_literal", "parcial"):
            with self.subTest(nombre):
                c = self.base_v4()
                self.reemplazar_indice(c, INDICES_INCORRECTOS[nombre])
                filas, sql = self.foto_filas(c), self.sql_indice(c)
                with self.assertRaises(db_setup.IndiceHechosIncorrecto) as cm:
                    db_setup.aplicar_esquema(c)
                self.assertEqual(cm.exception.estado, "definicion_incorrecta")
                self.assertEqual((self.foto_filas(c), self.sql_indice(c)), (filas, sql))   # nada tocado
                self.assertFalse(c.in_transaction)
                c.close()
                os.remove(self.ruta)

    def test_indice_no_unico_en_base_v4_se_rechaza(self):
        c = self.base_v4()
        self.reemplazar_indice(c, INDICE_NO_UNICO)
        with self.assertRaises(db_setup.IndiceHechosIncorrecto) as cm:
            db_setup.aplicar_esquema(c)
        self.assertEqual(cm.exception.estado, "no_unico")

    def test_migracion_v3_con_indice_homonimo_incorrecto_revierte_y_deja_user_version_3(self):
        c = self.base_v4()
        self.reemplazar_indice(c, INDICES_INCORRECTOS["solo_dos_columnas"])
        c.execute("PRAGMA user_version=3")
        c.commit()
        filas, sql = self.foto_filas(c), self.sql_indice(c)
        with self.assertRaises(db_setup.IndiceHechosIncorrecto):
            db_setup.aplicar_esquema(c)
        self.assertEqual(c.execute("PRAGMA user_version").fetchone()[0], 3)
        self.assertEqual((self.foto_filas(c), self.sql_indice(c)), (filas, sql))
        self.assertFalse(c.in_transaction)

    def test_migracion_v3_normal_sigue_funcionando(self):
        c = self.base_v4()
        c.execute(f"DROP INDEX {NOMBRE}")
        c.execute("PRAGMA user_version=3")
        c.commit()
        filas = self.foto_filas(c)
        db_setup.aplicar_esquema(c)
        self.assertEqual((c.execute("PRAGMA user_version").fetchone()[0], self.foto_filas(c)), (4, filas))
        self.assertEqual(db_setup.estado_indice_hechos(c)[0], "ok")

    def test_main_explica_el_procedimiento_y_no_cambia_nada(self):
        c = self.base_v4()
        self.reemplazar_indice(c, INDICES_INCORRECTOS["sin_coalesce"])
        sql = self.sql_indice(c)
        out = io.StringIO()
        with mock.patch.object(db_setup, "conectar", lambda: sqlite3.connect(self.ruta)), \
                mock.patch.object(db_setup, "DB_PATH", self.ruta), contextlib.redirect_stdout(out):
            codigo = db_setup.main()
        self.assertEqual(codigo, 1)
        for esperado in ("definición incorrecta", "DROP INDEX " + NOMBRE, "python db_setup.py", "backup"):
            self.assertIn(esperado, out.getvalue())
        self.assertEqual(self.sql_indice(self.abrir()), sql)


class TestExtractorExigeIndiceCorrecto(Base):
    def correr(self, texto):
        llamadas = []

        def runner(prompt, **kw):
            llamadas.append(prompt)
            return {"ok": True, "salida": '{"hechos": []}', "timeout": False, "err": "", "perf": {}}
        falsa = types.SimpleNamespace(
            conectar=lambda: sqlite3.connect(self.ruta), ahora_utc=lambda: FECHA)
        err = io.StringIO()
        with mock.patch.dict(sys.modules, {"db": falsa}), contextlib.redirect_stdout(io.StringIO()), \
                contextlib.redirect_stderr(err), self.assertLogs("extractor_json", level="ERROR") as logs:
            codigo = ex.main(["--input", texto, "--guardar", "--version-id", "1"], runner=runner)
        return codigo, llamadas, "\n".join(logs.output)

    def test_indice_ausente_o_incorrecto_da_codigo_4_sin_llamar_al_modelo(self):
        casos = {"ausente": None, "no_unico": INDICE_NO_UNICO, **{k: INDICES_INCORRECTOS[k] for k in
                 ("solo_dos_columnas", "coalesce_con_otro_literal", "parcial")}}
        for nombre, ddl in casos.items():
            with self.subTest(nombre):
                c = self.base_v4()
                c.execute(f"DROP INDEX {NOMBRE}")
                if ddl:
                    c.execute(ddl)
                c.commit()
                c.close()
                codigo, llamadas, logs = self.correr(TEXTO)
                self.assertEqual((codigo, llamadas), (4, []))
                self.assertIn("python db_setup.py", logs)
                os.remove(self.ruta)

    def test_extractor_y_db_setup_usan_la_misma_verificacion(self):
        c = self.base_v4()
        self.reemplazar_indice(c, INDICES_INCORRECTOS["parcial"])
        self.assertEqual(ex.estado_esquema_para_guardar(c), db_setup.estado_indice_hechos(c))
        self.assertFalse(ex.esquema_listo_para_guardar(c))


class TestDiagnosticoBaseUsaLaVerificacionCentral(Base):
    def base_out(self, ruta=None):
        salida = []
        codigo = dg.main(["--db", ruta or self.ruta, "base"], out=salida.append)
        return codigo, "\n".join(salida)

    def linea_indice(self, out):
        return [l for l in out.splitlines() if "indice unico" in l][0]

    def sha(self):
        return hashlib.sha256(Path(self.ruta).read_bytes()).hexdigest()

    def test_indice_correcto_dice_presente(self):
        self.base_v4()
        codigo, out = self.base_out()
        self.assertEqual(codigo, 0, out)
        self.assertIn("PRESENTE", self.linea_indice(out))

    def test_indice_ausente_dice_falta(self):
        c = self.base_v4()
        c.execute(f"DROP INDEX {NOMBRE}")
        c.commit()
        self.assertIn("FALTA", self.linea_indice(self.base_out()[1]))

    def test_homonimo_incorrecto_o_no_unico_nunca_dice_presente(self):
        casos = {**INDICES_INCORRECTOS, "no_unico": INDICE_NO_UNICO}
        for nombre, ddl in casos.items():
            with self.subTest(nombre):
                c = self.base_v4(con_filas=False)
                self.reemplazar_indice(c, ddl)
                c.close()
                codigo, out = self.base_out()
                linea = self.linea_indice(out)
                self.assertEqual(codigo, 0, out)
                self.assertNotIn("PRESENTE", linea)
                self.assertIn("INCORRECTO", linea)
                self.assertIn(nombre if nombre == "no_unico" else "definicion_incorrecta", linea)
                os.remove(self.ruta)

    def test_misma_respuesta_que_db_setup_y_sin_logica_duplicada(self):
        c = self.base_v4()
        conn, _ = dg.abrir_solo_lectura(self.ruta)
        try:
            self.assertEqual(dg._estado_indice(conn), db_setup.estado_indice_hechos(conn))
            self.assertTrue(dg._indice_ok(conn))
        finally:
            conn.close()
        with open(dg.__file__, encoding="utf-8") as f:
            self.assertNotIn("index_list", f.read())     # la comprobacion vive solo en db_setup

    def test_sigue_siendo_solo_lectura_y_respeta_db(self):
        c = self.base_v4()
        self.reemplazar_indice(c, INDICES_INCORRECTOS["parcial"])
        c.close()
        antes = self.sha()
        self.base_out()
        self.assertEqual(self.sha(), antes)               # ni el indice incorrecto se toca
        otra = os.path.join(self._dir.name, "otra.db")
        sqlite3.connect(otra).close()
        codigo, out = self.base_out(otra)                  # --db apunta a otra base (sin tablas)
        self.assertEqual(codigo, 0, out)


class TestGarantiasDelBackup(Base):
    def correr(self, destino):
        salida = []
        codigo = dg.main(["--db", self.ruta, "backup", destino], out=salida.append)
        return codigo, "\n".join(salida)

    def test_no_afirma_identidad_de_contenido_y_dice_que_no_se_compara_fila_por_fila(self):
        self.base_v4()
        codigo, out = self.correr(os.path.join(self._dir.name, "b.db"))
        self.assertEqual(codigo, 0, out)
        self.assertIn("VERIFICACION: OK", out)
        self.assertIn("no se comparo el contenido fila por fila", out)
        self.assertNotIn("identica", out)

    def test_falla_si_difieren_las_filas_por_tabla(self):
        self.base_v4()
        real = dg._contar
        n = {"i": 0}

        def contar(conn):
            n["i"] += 1
            d = real(conn)
            if n["i"] == 2:           # 1.a llamada = origen, 2.a = copia
                d["hechos"] += 1
            return d
        with mock.patch.object(dg, "_contar", contar):
            codigo, out = self.correr(os.path.join(self._dir.name, "b.db"))
        self.assertEqual(codigo, 1)
        self.assertIn("FALLO", out)
        self.assertNotIn("VERIFICACION: OK", out)

    def test_falla_si_la_copia_no_pasa_integrity_check(self):
        self.base_v4()
        real = dg.abrir_solo_lectura

        class Envoltorio:
            def __init__(self, c): self.c = c
            def execute(self, sql, *a):
                if sql == "PRAGMA integrity_check":
                    return types.SimpleNamespace(fetchone=lambda: ("fila corrupta",))
                return self.c.execute(sql, *a)
            def close(self): self.c.close()

        def abrir(ruta, query_only=True):
            c, r = real(ruta, query_only)
            return (Envoltorio(c) if query_only else c), r
        with mock.patch.object(dg, "abrir_solo_lectura", abrir):
            codigo, out = self.correr(os.path.join(self._dir.name, "b.db"))
        self.assertEqual(codigo, 1)
        self.assertIn("FALLO", out)

    def test_conserva_proteccion_contra_sobrescritura_y_permisos(self):
        self.base_v4()
        destino = os.path.join(self._dir.name, "b.db")
        self.assertEqual(self.correr(destino)[0], 0)
        self.assertEqual(oct(os.stat(destino).st_mode & 0o777), "0o600")
        antes = hashlib.sha256(Path(destino).read_bytes()).hexdigest()
        codigo, out = self.correr(destino)
        self.assertEqual(codigo, 1)
        self.assertIn("no se sobrescribe", out)
        self.assertEqual(hashlib.sha256(Path(destino).read_bytes()).hexdigest(), antes)


if __name__ == "__main__":
    unittest.main(verbosity=2)
