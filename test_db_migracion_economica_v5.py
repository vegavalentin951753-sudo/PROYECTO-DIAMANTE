"""Pruebas de la migracion economica v4 -> v5 (Fase B). Solo unittest, solo libreria estandar.

Cada prueba trabaja sobre una COPIA aislada (TemporaryDirectory) de una plantilla creada una vez
por modulo: jamas toca diamante.db real. Ejecutar:  python -m unittest test_db_migracion_economica_v5 -v
"""
import ast
import contextlib
import datetime
import io
import os
import re
import shutil
import sqlite3
import tempfile
import unittest
from unittest import mock

import db_migracion_economica as mig
import db_setup

UTC = "2026-12-02T10:00:00Z"
_AUTO = object()          # "calcula la huella por mí" en vo_raw; None/'' se insertan tal cual
_TMP = None
PLANTILLA_V4 = None
PLANTILLA_V5 = None
AQUI = os.path.dirname(os.path.abspath(__file__))


def _a_modo_delete(ruta):
    c = sqlite3.connect(ruta)
    try:
        c.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        c.execute("PRAGMA journal_mode=DELETE")
    finally:
        c.close()


def setUpModule():
    global _TMP, PLANTILLA_V4, PLANTILLA_V5
    _TMP = tempfile.TemporaryDirectory()
    PLANTILLA_V4 = os.path.join(_TMP.name, "plantilla_v4.db")
    PLANTILLA_V5 = os.path.join(_TMP.name, "plantilla_v5.db")
    c = sqlite3.connect(PLANTILLA_V4)
    db_setup.aplicar_esquema(c)
    c.execute("INSERT INTO documentos (url_canonica, url_original, fuente, primera_captura) "
              "VALUES ('u1', 'u1', 'LaRazon', ?)", (UTC,))
    c.execute("INSERT INTO versiones (documento_id, hash_texto, texto_limpio, fecha_captura) "
              "VALUES (1, 'h1', 'texto de prueba', ?)", (UTC,))
    c.execute("INSERT INTO hechos (version_id, sujeto, accion, objeto, cita_literal, fecha_creacion) "
              "VALUES (1, 's', 'a', 'o', 'c', ?)", (UTC,))
    c.commit()
    c.close()
    _a_modo_delete(PLANTILLA_V4)
    shutil.copyfile(PLANTILLA_V4, PLANTILLA_V5)
    mig.migrar_v4_a_v5(PLANTILLA_V5)
    _a_modo_delete(PLANTILLA_V5)


def tearDownModule():
    _TMP.cleanup()


# ------------------------------------------------------------------ utilidades
def copiar_plantilla(origen, destino):
    """Copia la plantilla sobre `destino` borrando antes sus -wal/-shm: si no, un -wal de una
    iteracion anterior se aplicaria sobre el archivo nuevo."""
    for sufijo in ("", "-wal", "-shm"):
        try:
            os.remove(destino + sufijo)
        except FileNotFoundError:
            pass
    shutil.copyfile(origen, destino)


class EspiaConexion:
    """Proxy minimo de una conexion: registra (sql, parametros) de cada execute() que hace el codigo.
    Sirve para probar el ORDEN en que el modulo envia sus sentencias, sin depender del trace de SQLite
    (que repite sentencias de los triggers)."""

    def __init__(self, conn):
        self._conn = conn
        self.enviado = []

    def execute(self, sql, params=()):
        self.enviado.append((sql, tuple(params)))
        return self._conn.execute(sql, params)

    @property
    def in_transaction(self):
        return self._conn.in_transaction


def volcado_documental(c):
    return {t: [tuple(f) for f in c.execute(f"SELECT * FROM {t} ORDER BY 1")] for t in mig.TABLAS_V4}


def foto_esquema(c):
    return sorted(tuple(f) for f in c.execute("SELECT type, name, sql FROM sqlite_master"))


def uv(c):
    return c.execute("PRAGMA user_version").fetchone()[0]


def tablas(c):
    return {f[0] for f in c.execute("SELECT name FROM sqlite_master WHERE type='table'")}


def abrir_plano(ruta):
    c = sqlite3.connect(ruta)
    c.execute("PRAGMA foreign_keys=OFF")
    return c


class BaseV4(unittest.TestCase):
    def setUp(self):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.ruta = os.path.join(td.name, "diamante.db")
        copiar_plantilla(PLANTILLA_V4, self.ruta)

    def plano(self):
        c = abrir_plano(self.ruta)
        self.addCleanup(c.close)
        return c


class BaseV5(unittest.TestCase):
    def setUp(self):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.ruta = os.path.join(td.name, "diamante.db")
        copiar_plantilla(PLANTILLA_V5, self.ruta)
        self.c = mig.conectar_economico(self.ruta)
        self.addCleanup(self.c.close)
        self._n = 0
        self.serie = self.insertar_serie()
        self.ingesta = self.insertar_ingesta()

    def plano(self):
        c = abrir_plano(self.ruta)
        self.addCleanup(c.close)
        return c

    # ---- fixtures
    def insertar_serie(self, codigo="tipo_de_cambio"):
        return self.c.execute(
            "INSERT INTO series_economicas (fuente, recurso, codigo_fuente, nombre_fuente, unidad_fuente, "
            "semantica_temporal, estado_cadencia, creada_en_utc, actualizada_en_utc) "
            "VALUES ('BCB', 'grafico_evolutivo', ?, 'Tipo de cambio', 'En bolivianos por dólar estadounidense', "
            "'fecha_referencia_declarada', 'pendiente_verificacion', ?, ?)", (codigo, UTC, UTC)).lastrowid

    def insertar_ingesta(self, **over):
        self._n += 1
        campos = dict(serie_id=self.serie, uuid_captura=f"uuid-{self._n}", url_solicitada="https://x/?serie=tipo_de_cambio",
                      metodo_http="GET", capturada_en_utc=UTC, http_status=200, formato="json",
                      nombre_archivo="a.json", sha256="a" * 64, tamano_bytes=10, ruta_original="o",
                      ruta_manifiesto="m", version_adaptador="v1")
        campos.update(over)
        cols = ", ".join(campos)
        return self.c.execute(f"INSERT INTO ingestas_economicas ({cols}) VALUES ({', '.join('?' for _ in campos)})",
                              tuple(campos.values())).lastrowid

    def identidad(self, fecha=None):
        self._n += 1
        if fecha is None:
            fecha = (datetime.date(2020, 1, 1) + datetime.timedelta(days=self._n)).isoformat()
        return self.c.execute("INSERT INTO identidades_observacion (serie_id, fecha_referencia, creada_en_utc) "
                              "VALUES (?, ?, ?)", (self.serie, fecha, UTC)).lastrowid

    def nacer(self, ident, valor, accion, estado_valor="positivo", **extra):
        kw = dict(identidad_observacion_id=ident, valor_decimal_texto=valor, estado_valor=estado_valor,
                  metodologia_estado="no_documentada", accion=accion, ingesta_id=self.ingesta,
                  actor="auto:prueba", motivo="captura de prueba")
        kw.update(extra)
        return mig.ejecutar_en_transaccion(self.c, lambda c, ctx: mig.nacer_version(c, ctx, **kw))

    def transicion(self, vid, accion, actor="manual:yo", motivo="prueba", ingesta_id=None):
        return mig.ejecutar_en_transaccion(
            self.c, lambda c, ctx: mig.transicionar(c, ctx, vid, accion, actor=actor, motivo=motivo,
                                                    ingesta_id=ingesta_id))

    def estado(self, vid):
        return self.c.execute("SELECT estado_seleccion FROM versiones_observacion "
                              "WHERE version_observacion_id = ?", (vid,)).fetchone()[0]

    def eventos(self, vid):
        return [dict(f) for f in self.c.execute(
            "SELECT * FROM ingesta_observaciones WHERE tipo_registro = 'evento_seleccion' "
            "AND version_observacion_id = ? ORDER BY registro_id", (vid,))]

    def foto(self):
        return (self.c.execute("SELECT version_observacion_id, estado_seleccion FROM versiones_observacion "
                               "ORDER BY 1").fetchall(),
                self.c.execute("SELECT COUNT(*), COALESCE(MAX(registro_id), 0) FROM ingesta_observaciones"
                               ).fetchone()[:])

    def cuatro_estados(self):
        """Una identidad con una version en cada estado: sust=A, actual=B, desc=C, pend=D."""
        ident = self.identidad()
        a = self.nacer(ident, "6.86", "alta_actual")
        b = self.nacer(ident, "6.96", "conflicto_pendiente")
        c = self.nacer(ident, "7.06", "conflicto_pendiente")
        d = self.nacer(ident, "7.16", "conflicto_pendiente")
        self.transicion(b, "promocion_manual")          # A -> sustituida, B -> actual
        self.transicion(c, "descarte_manual")           # C -> descartada
        return {"sust": a, "actual": b, "desc": c, "pend": d, "ident": ident}

    # ---- SQL crudo (para probar CHECK/triggers sin pasar por los helpers)
    def io(self, **campos):
        cols = ", ".join(campos)
        return self.c.execute(f"INSERT INTO ingesta_observaciones ({cols}) VALUES ({', '.join('?' for _ in campos)})",
                              tuple(campos.values()))

    def proc(self, vid, **over):
        base = dict(tipo_registro="procedencia_captura", version_observacion_id=vid, registrado_en_utc=UTC,
                    ingesta_id=self.ingesta, localizador="json_index=0", valor_lexico="6.86",
                    escala_fuente=2, resultado_validacion="valida")
        base.update(over)
        return self.io(**base)

    def ev(self, vid, **over):
        base = dict(tipo_registro="evento_seleccion", version_observacion_id=vid, registrado_en_utc=UTC,
                    accion_seleccion="descarte_manual", estado_anterior="pendiente_revision",
                    estado_nuevo="descartada", actor="manual:yo", motivo="m")
        base.update(over)
        return self.io(**base)

    def vo_raw(self, ident, secuencia=1, valor="6.86", estado_valor="positivo", estado="actual",
               huella=_AUTO, **over):
        if huella is _AUTO:
            huella = mig.calcular_huella_contenido(valor, estado_valor, "no_documentada")
        campos = dict(identidad_observacion_id=ident, secuencia=secuencia, valor_decimal_texto=valor,
                      estado_valor=estado_valor, metodologia_estado="no_documentada",
                      huella_contenido=huella,
                      registrada_en_utc=UTC, estado_seleccion=estado)
        campos.update(over)
        cols = ", ".join(campos)
        return self.c.execute(f"INSERT INTO versiones_observacion ({cols}) VALUES ({', '.join('?' for _ in campos)})",
                              tuple(campos.values())).lastrowid


# ------------------------------------------------------------------ huella (A-S5-01, P-S5-05)
class TestHuella(unittest.TestCase):
    VECTORES = {
        "V1": (("6.86", "positivo", "documentada", "COD-001", "REF-001", "HASH-001"),
               "d984473fb1d00bbf96d3a028c7ba9a06c9dc4f61c5e55d2f85692bc14911b180"),
        "V2": (("7", "positivo", "no_documentada", None, None, None),
               "8400f2e19c713e75ed52464215131d1e4bf9a55d9b258689aee7f96d8fecf587"),
        "V3": (("100", "positivo", "pendiente_verificacion", None, None, None),
               "3e1f717f9f0089129d58c18743927cdb4a5b33d112bddebeadb29de6807838dc"),
        "V4": (("6.9", "positivo", "documentada", "CÓDIGO-004", "REFERENCIA-004", "HASH-004"),
               "df937cd08fac7fbacb3ec9dad2301f6bb4ac2f9b3675163d34c7d8285aa3f465"),
        "V6": (("0", "cero", "documentada", "COD-006", "REF-006", "HASH-006"),
               "e0a815c0f8a4e13377db427dd8a70c50012b3545b6c544a6a1bda34b954e7ac4"),
    }

    def test_vectores_exactos_de_la_especificacion(self):
        for nombre, (args, esperado) in self.VECTORES.items():
            with self.subTest(vector=nombre):
                self.assertEqual(mig.calcular_huella_contenido(*args), esperado)

    def test_v6_alt_la_etiqueta_esta_fuera_de_la_huella(self):
        args, esperado = self.VECTORES["V6"]
        # La funcion ni siquiera recibe la etiqueta: "Etiqueta A" y "Etiqueta B" dan la misma huella.
        self.assertEqual(mig.calcular_huella_contenido(*args), esperado)
        self.assertNotIn("etiqueta", mig.calcular_huella_contenido.__code__.co_varnames)

    def test_v5_rechazado_por_caracter_de_control(self):
        with self.assertRaisesRegex(ValueError, "control"):
            mig.calcular_huella_contenido("0.000000000000000001", "positivo", "documentada",
                                          "COD-\x00005", "REF-005", "HASH-005")

    def test_subrogado_suelto_rechazado(self):
        with self.assertRaisesRegex(ValueError, "subrogado"):
            mig.calcular_huella_contenido("6.86", "positivo", "documentada", "COD-\ud800", "REF", None)

    def test_strip_y_nfc_en_campos_opcionales(self):
        base = mig.calcular_huella_contenido("6.86", "positivo", "documentada", "CÓD", "REF", "H")
        self.assertEqual(mig.calcular_huella_contenido("6.86", "positivo", "documentada",
                                                       "  C\u00d3D ", "REF\n", " H"), base)
        descompuesto = "CO\u0301D"                                          # O + acento combinante (NFD)
        self.assertEqual(mig.calcular_huella_contenido("6.86", "positivo", "documentada",
                                                       descompuesto, "REF", "H"), base)

    def test_entradas_invalidas(self):
        casos = [("6.86", "raro", "no_documentada", None, None, None),
                 ("6.86", "positivo", "otra", None, None, None),
                 ("6.86", "positivo", "documentada", "C", None, None),          # documentada sin referencia
                 ("6.86", "positivo", "no_documentada", "C", None, None),       # codigo sin estar documentada
                 ("6.86", "positivo", "documentada", "C", "   ", None),         # vacio: usar None
                 (None, "positivo", "no_documentada", None, None, None),
                 (6.86, "positivo", "no_documentada", None, None, None)]
        for args in casos:
            with self.subTest(args=args):
                with self.assertRaises(ValueError):
                    mig.calcular_huella_contenido(*args)


# ------------------------------------------------------------------ P-MIG-01
class TestMigracionLimpia(BaseV4):
    def test_migracion_limpia_en_copia(self):
        self.assertEqual(mig.detectar_estado_migracion(self.ruta), "v4")
        self.assertFalse(mig.verificar_esquema_v5(self.ruta).ok)
        c = sqlite3.connect(self.ruta)
        antes = volcado_documental(c)
        c.close()
        res = mig.migrar_v4_a_v5(self.ruta)
        self.assertEqual((res["estado"], res["user_version"]), ("migrada", 5))
        c = sqlite3.connect(self.ruta)
        self.addCleanup(c.close)
        self.assertEqual(uv(c), 5)
        self.assertTrue(set(mig.TABLAS_V5) <= tablas(c))
        self.assertEqual(c.execute("PRAGMA integrity_check").fetchone()[0], "ok")
        self.assertEqual(list(c.execute("PRAGMA foreign_key_check")), [])
        self.assertEqual(volcado_documental(c), antes)                  # pipeline documental intacto
        self.assertNotIn("sqlite_sequence", tablas(c))                  # sin AUTOINCREMENT
        res_v = mig.verificar_esquema_v5(self.ruta)
        self.assertTrue(res_v.ok, res_v.problemas)
        self.assertEqual(mig.detectar_estado_migracion(self.ruta), "v5_completa")

    def test_objetos_clave_existen(self):
        mig.migrar_v4_a_v5(self.ruta)
        c = sqlite3.connect(self.ruta)
        self.addCleanup(c.close)
        nombres = {f[0] for f in c.execute("SELECT name FROM sqlite_master")}
        for esperado in ("ux_vo_actual_por_identidad", "ux_io_procedencia", "trg_vo_no_delete",
                         "trg_vo_inmutable", "trg_vo_t3_reaparicion", "trg_vo_t4_promocion",
                         "trg_vo_t5_reversion", "trg_vo_t6_descarte_pendiente", "trg_vo_t7_descarte_sustituida",
                         "trg_vo_t8_descarte_actual", "trg_vo_t10_reapertura", "trg_vo_desplazamiento_t4_t5",
                         "trg_vo_transicion_prohibida", "trg_io_no_update", "trg_io_no_delete",
                         "trg_io_registro_secuencial"):
            self.assertIn(esperado, nombres)
        parciales = [f[0] for f in c.execute("SELECT name FROM sqlite_master WHERE type='index' "
                                             "AND name LIKE 'ux_%' AND sql LIKE '%WHERE%'")]
        self.assertEqual(sorted(parciales), ["ux_io_procedencia", "ux_vo_actual_por_identidad"])

    def test_pragmas_efectivos_tras_commit(self):                       # P-MIG-06
        res = mig.migrar_v4_a_v5(self.ruta)
        self.assertEqual(res["pragmas"], {"foreign_keys": 1, "journal_mode": "wal",
                                          "synchronous": 2, "busy_timeout": 30000})
        c = mig.conectar_economico(self.ruta)
        self.addCleanup(c.close)
        self.assertEqual(c.execute("PRAGMA foreign_keys").fetchone()[0], 1)
        self.assertEqual(c.execute("PRAGMA journal_mode").fetchone()[0], "wal")
        self.assertEqual(c.execute("PRAGMA synchronous").fetchone()[0], 2)
        self.assertEqual(c.execute("PRAGMA busy_timeout").fetchone()[0], 30000)

    def test_detectar_no_crea_archivos_inexistentes(self):
        inexistente = self.ruta + ".nada"
        self.assertEqual(mig.detectar_estado_migracion(inexistente), "desconocido")
        self.assertFalse(os.path.exists(inexistente))


# ------------------------------------------------------------------ P-MIG-02
class TestIdempotencia(BaseV4):
    def test_segunda_y_tercera_llamada_no_cambian_nada(self):
        mig.migrar_v4_a_v5(self.ruta)
        c = sqlite3.connect(self.ruta)
        antes = (uv(c), foto_esquema(c))
        c.close()
        for _ in range(2):
            self.assertEqual(mig.migrar_v4_a_v5(self.ruta)["estado"], "ya_v5")
        c = sqlite3.connect(self.ruta)
        self.addCleanup(c.close)
        self.assertEqual((uv(c), foto_esquema(c)), antes)


# ------------------------------------------------------------------ P-MIG-03
class TestV5Incompleta(BaseV4):
    def preparar_v5(self):
        copiar_plantilla(PLANTILLA_V5, self.ruta)

    def afirmar_fallo_seguro(self, nombre=None):
        res = mig.verificar_esquema_v5(self.ruta)
        self.assertFalse(res.ok)
        if nombre:
            self.assertTrue(any(nombre in p for p in res.problemas), res.problemas)
        self.assertEqual(mig.detectar_estado_migracion(self.ruta), "v5_incompleta")
        with self.assertRaises(mig.EsquemaV5Incompleto):
            mig.migrar_v4_a_v5(self.ruta)
        c = sqlite3.connect(self.ruta)
        self.addCleanup(c.close)
        antes = foto_esquema(c)
        with self.assertRaises(db_setup.EsquemaV5Invalido):
            db_setup.aplicar_esquema(c)
        self.assertEqual((uv(c), foto_esquema(c)), (5, antes))           # nada se repara ni cambia

    def test_cada_objeto_faltante_se_detecta(self):
        objetos = mig.objetos_v5()
        self.assertGreaterEqual(len(objetos), 30)
        for tipo, nombre in objetos:
            with self.subTest(objeto=f"{tipo} {nombre}"):
                self.preparar_v5()
                p = abrir_plano(self.ruta)
                p.execute(f"DROP {tipo.upper()} {nombre}")
                p.commit()
                p.close()
                self.afirmar_fallo_seguro(nombre)

    def test_trigger_alterado_se_detecta(self):
        self.preparar_v5()
        p = abrir_plano(self.ruta)
        p.execute("DROP TRIGGER trg_vo_t4_promocion")
        p.execute("CREATE TRIGGER trg_vo_t4_promocion BEFORE UPDATE OF estado_seleccion ON versiones_observacion "
                  "BEGIN SELECT 1; END")
        p.commit()
        p.close()
        self.afirmar_fallo_seguro("trg_vo_t4_promocion")

    def test_user_version_5_sobre_una_base_v4(self):
        p = abrir_plano(self.ruta)
        p.execute("PRAGMA user_version=5")
        p.commit()
        p.close()
        self.afirmar_fallo_seguro("falta table series_economicas")

    def test_foreign_key_rota(self):
        self.preparar_v5()
        p = abrir_plano(self.ruta)
        p.execute("INSERT INTO identidades_observacion (serie_id, fecha_referencia, creada_en_utc) "
                  "VALUES (999, '2026-01-01', ?)", (UTC,))
        p.commit()
        p.close()
        self.afirmar_fallo_seguro("foreign_key_check")

    def test_verificar_acepta_una_conexion(self):
        self.preparar_v5()
        c = sqlite3.connect(self.ruta)
        self.addCleanup(c.close)
        self.assertTrue(mig.verificar_esquema_v5(c).ok)


# ------------------------------------------------------------------ P-MIG-04
class TestVersionSuperior(BaseV4):
    def fijar(self, version):
        p = self.plano()
        p.execute(f"PRAGMA user_version={version}")
        p.commit()

    def test_user_version_mayor_que_5_se_rechaza_sin_tocar_nada(self):
        for version in (6, 7, 99):
            with self.subTest(version=version):
                copiar_plantilla(PLANTILLA_V4, self.ruta)
                self.fijar(version)
                self.assertEqual(mig.detectar_estado_migracion(self.ruta), "desconocido")
                with self.assertRaises(mig.EstadoNoMigrable):
                    mig.migrar_v4_a_v5(self.ruta)
                c = sqlite3.connect(self.ruta)
                antes = foto_esquema(c)
                with self.assertRaises(db_setup.EsquemaDesconocido):
                    db_setup.aplicar_esquema(c)
                self.assertEqual((uv(c), foto_esquema(c)), (version, antes))
                self.assertFalse(set(mig.TABLAS_V5) & tablas(c))
                c.close()

    def test_user_version_menor_que_4_no_se_migra(self):
        self.fijar(3)
        self.assertEqual(mig.detectar_estado_migracion(self.ruta), "desconocido")
        with self.assertRaises(mig.EstadoNoMigrable):
            mig.migrar_v4_a_v5(self.ruta)


# ------------------------------------------------------------------ P-MIG-05
class TestRollback(BaseV4):
    def afirmar_sigue_en_v4(self):
        c = sqlite3.connect(self.ruta)
        self.addCleanup(c.close)
        self.assertEqual(uv(c), 4)
        self.assertFalse(set(mig.TABLAS_V5) & tablas(c))
        self.assertEqual(c.execute("PRAGMA integrity_check").fetchone()[0], "ok")
        self.assertEqual(list(c.execute("PRAGMA foreign_key_check")), [])
        self.assertEqual(mig.detectar_estado_migracion(self.ruta), "v4")

    def test_excepcion_a_mitad_del_ddl_conserva_v4(self):
        n = len(mig.DDL_V5)
        for k in (0, 2, 5, 9, n // 2, n - 1):
            with self.subTest(sentencia_rota=k):
                copiar_plantilla(PLANTILLA_V4, self.ruta)
                roto = list(mig.DDL_V5)
                roto.insert(k, "CREATE TABLE sentencia_rota (")
                with mock.patch.object(mig, "DDL_V5", roto):
                    with self.assertRaises(sqlite3.OperationalError):
                        mig.migrar_v4_a_v5(self.ruta)
                self.afirmar_sigue_en_v4()

    def test_fallo_de_la_validacion_de_estructura_revierte_todo(self):
        with mock.patch.object(mig, "_problemas_estructura", return_value=["falla inducida"]):
            with self.assertRaises(mig.EsquemaV5Incompleto):
                mig.migrar_v4_a_v5(self.ruta)
        self.afirmar_sigue_en_v4()

    def test_fallo_de_foreign_key_check_revierte_todo(self):
        with mock.patch.object(mig, "_problemas_fk", return_value=["falla inducida"]):
            with self.assertRaises(mig.EsquemaV5Incompleto):
                mig.migrar_v4_a_v5(self.ruta)
        self.afirmar_sigue_en_v4()

    def test_tras_un_rollback_la_migracion_real_funciona(self):
        roto = list(mig.DDL_V5) + ["CREATE TABLE sentencia_rota ("]
        with mock.patch.object(mig, "DDL_V5", roto):
            with self.assertRaises(sqlite3.OperationalError):
                mig.migrar_v4_a_v5(self.ruta)
        self.assertEqual(mig.migrar_v4_a_v5(self.ruta)["estado"], "migrada")

    def test_base_con_tablas_economicas_y_user_version_4_se_rechaza(self):
        p = self.plano()
        p.execute("CREATE TABLE series_economicas (x)")
        p.commit()
        with self.assertRaises(mig.ErrorMigracion):
            mig.migrar_v4_a_v5(self.ruta)
        self.assertEqual(mig.detectar_estado_migracion(self.ruta), "desconocido")

    def test_falta_una_tabla_documental(self):
        p = self.plano()
        p.execute("DROP TABLE ejecuciones")
        p.commit()
        with self.assertRaisesRegex(mig.ErrorMigracion, "ejecuciones"):
            mig.migrar_v4_a_v5(self.ruta)
        self.assertEqual(mig.detectar_estado_migracion(self.ruta), "desconocido")


# ------------------------------------------------------------------ D2: db_setup
class TestCompatibilidadDbSetup(BaseV4):
    def test_v4_sigue_igual_y_no_se_rebaja_ni_sube(self):
        c = sqlite3.connect(self.ruta)
        self.addCleanup(c.close)
        info = db_setup.aplicar_esquema(c)
        self.assertEqual(info["version_previa"], 4)
        self.assertEqual(uv(c), 4)
        self.assertFalse(set(mig.TABLAS_V5) & tablas(c))

    def test_v5_valida_arranca_normal_sin_migrar(self):
        copiar_plantilla(PLANTILLA_V5, self.ruta)
        c = sqlite3.connect(self.ruta)
        self.addCleanup(c.close)
        antes = foto_esquema(c)
        info = db_setup.aplicar_esquema(c)
        self.assertEqual(info, {"version_previa": 5, "migrado_v2": False})
        self.assertEqual((uv(c), foto_esquema(c)), (5, antes))           # no se rebaja a 4

    def test_v5_valida_con_indice_de_hechos_ausente_no_se_rebaja(self):
        copiar_plantilla(PLANTILLA_V5, self.ruta)
        c = sqlite3.connect(self.ruta)
        self.addCleanup(c.close)
        c.execute("DROP INDEX ux_hechos_identidad")
        c.commit()
        db_setup.aplicar_esquema(c)
        self.assertEqual(uv(c), 5)

    def test_v5_incompleta_falla_seguro(self):
        copiar_plantilla(PLANTILLA_V5, self.ruta)
        p = self.plano()
        p.execute("DROP TRIGGER trg_vo_no_delete")
        p.commit()
        c = sqlite3.connect(self.ruta)
        self.addCleanup(c.close)
        with self.assertRaises(db_setup.EsquemaV5Invalido) as cm:
            db_setup.aplicar_esquema(c)
        self.assertTrue(any("trg_vo_no_delete" in x for x in cm.exception.problemas))
        self.assertEqual(uv(c), 5)

    def test_user_version_mayor_que_5(self):
        p = self.plano()
        p.execute("PRAGMA user_version=6")
        p.commit()
        c = sqlite3.connect(self.ruta)
        self.addCleanup(c.close)
        with self.assertRaises(db_setup.EsquemaDesconocido):
            db_setup.aplicar_esquema(c)

    def test_base_nueva_queda_en_v4_no_en_v5(self):
        vacia = self.ruta + ".nueva"
        c = sqlite3.connect(vacia)
        self.addCleanup(c.close)
        db_setup.aplicar_esquema(c)
        self.assertEqual(uv(c), 4)
        self.assertFalse(set(mig.TABLAS_V5) & tablas(c))

    def test_constantes_y_migrar_v3_a_v4_fijan_4(self):
        self.assertEqual(db_setup.VERSION_ESQUEMA, 4)
        p = self.plano()
        p.execute("PRAGMA user_version=3")
        p.commit()
        c = sqlite3.connect(self.ruta)
        self.addCleanup(c.close)
        db_setup.migrar_v3_a_v4(c)
        self.assertEqual(uv(c), 4)

    def correr_main(self):
        salida = io.StringIO()
        with mock.patch.object(db_setup, "conectar", lambda: sqlite3.connect(self.ruta)), \
                mock.patch.object(db_setup, "DB_PATH", self.ruta), contextlib.redirect_stdout(salida):
            codigo = db_setup.main()
        return codigo, salida.getvalue()

    def test_main_con_v5_valida(self):
        copiar_plantilla(PLANTILLA_V5, self.ruta)
        codigo, texto = self.correr_main()
        self.assertEqual(codigo, 0)
        self.assertIn("Esquema v5", texto)

    def test_main_con_v4_sigue_diciendo_v4(self):
        codigo, texto = self.correr_main()
        self.assertEqual(codigo, 0)
        self.assertIn("Esquema v4", texto)

    def test_main_con_v5_incompleta(self):
        copiar_plantilla(PLANTILLA_V5, self.ruta)
        p = self.plano()
        p.execute("DROP TRIGGER trg_vo_no_delete")
        p.commit()
        codigo, texto = self.correr_main()
        self.assertEqual(codigo, 1)
        self.assertIn("incompleto", texto)
        self.assertIn("trg_vo_no_delete", texto)


# ------------------------------------------------------------------ restricciones estaticas
class TestRestriccionesEstaticas(unittest.TestCase):
    def fuente(self, nombre):
        with open(os.path.join(AQUI, nombre), encoding="utf-8") as f:
            return f.read()

    def test_sin_ejecutor_de_scripts_en_la_ruta_de_migracion(self):
        arbol = ast.parse(self.fuente("db_migracion_economica.py"))
        usos = [n for n in ast.walk(arbol) if isinstance(n, ast.Attribute) and n.attr == "executescript"]
        self.assertEqual(usos, [])

    def test_ddl_sin_raise_fail_ni_autoincrement(self):
        ddl = "\n".join(mig.DDL_V5).upper()
        self.assertNotIn("RAISE(FAIL", ddl.replace(" ", ""))
        self.assertNotIn("AUTOINCREMENT", ddl)
        self.assertIn("RAISE(ABORT", ddl.replace(" ", ""))

    def test_no_hay_trigger_before_insert_anti_duplicado(self):
        ddl = "\n".join(mig.DDL_V5)
        nombres = set(re.findall(r"CREATE TRIGGER (\w+) BEFORE INSERT", ddl))
        self.assertEqual(nombres, {"trg_vo_nacimiento_estado", "trg_io_desplazada_misma_identidad"})

    def test_ningun_insert_del_modulo_asigna_registro_id(self):
        fuente = self.fuente("db_migracion_economica.py")
        inserts = re.findall(r"INSERT INTO ingesta_observaciones\s*\(([^)]*)\)", fuente)
        self.assertGreaterEqual(len(inserts), 1)
        for columnas in inserts:
            self.assertNotIn("registro_id", columnas)

    def test_db_setup_no_contiene_nada_economico(self):
        fuente = self.fuente("db_setup.py")
        for tabla in mig.TABLAS_V5:
            self.assertNotIn(tabla, fuente)
            self.assertNotIn(tabla, db_setup.ESQUEMA)
        arbol = ast.parse(fuente)
        importados = set()
        for n in arbol.body:                                             # solo imports de nivel modulo
            if isinstance(n, ast.Import):
                importados |= {a.name for a in n.names}
            elif isinstance(n, ast.ImportFrom):
                importados.add(n.module)
        self.assertNotIn("db_migracion_economica", importados)           # import perezoso

    def test_el_modulo_no_importa_db_ni_db_setup(self):
        arbol = ast.parse(self.fuente("db_migracion_economica.py"))
        top_level = set()
        for n in arbol.body:
            if isinstance(n, ast.Import):
                top_level |= {a.name for a in n.names}
            elif isinstance(n, ast.ImportFrom):
                top_level.add(n.module)
        self.assertFalse(top_level & {"db", "db_setup", "recolector", "extractor_json"})
        todos = set()
        funciones_db_setup = set()
        for n in ast.walk(arbol):
            if isinstance(n, ast.FunctionDef):
                for sub in ast.walk(n):
                    if isinstance(sub, ast.Import) and any(a.name == "db_setup" for a in sub.names):
                        funciones_db_setup.add(n.name)
                    elif isinstance(sub, ast.ImportFrom) and sub.module == "db_setup":
                        funciones_db_setup.add(n.name)
            if isinstance(n, ast.Import):
                todos |= {a.name for a in n.names}
            elif isinstance(n, ast.ImportFrom):
                todos.add(n.module)
        self.assertFalse(todos & {"db", "recolector", "extractor_json"})
        self.assertLessEqual(funciones_db_setup, {"_esperado_documental", "_problemas_base_documental"})


# ------------------------------------------------------------------ conector economico
class TestConexionEconomica(BaseV5):
    def test_propiedades_de_la_conexion(self):
        self.assertIsNone(self.c.isolation_level)
        self.assertIs(self.c.row_factory, sqlite3.Row)
        self.assertEqual(self.c.execute("PRAGMA foreign_keys").fetchone()[0], 1)
        self.assertEqual(self.c.execute("PRAGMA journal_mode").fetchone()[0], "wal")
        self.assertEqual(self.c.execute("PRAGMA synchronous").fetchone()[0], 2)
        self.assertEqual(self.c.execute("PRAGMA busy_timeout").fetchone()[0], 30000)

    def test_db_conectar_no_cambia(self):
        import db
        with open(os.path.join(AQUI, "db.py"), encoding="utf-8") as f:
            origen = f.read()
        self.assertIn('sqlite3.connect(DB_PATH, timeout=30)', origen)
        self.assertNotIn("isolation_level", origen)
        self.assertTrue(callable(db.conectar))


# ------------------------------------------------------------------ restricciones de las tablas
class TestRestriccionesTablas(BaseV5):
    # ---- series / ingestas / identidades
    def test_serie_unica_por_fuente_recurso_codigo(self):
        with self.assertRaisesRegex(sqlite3.IntegrityError, "UNIQUE"):
            self.insertar_serie("tipo_de_cambio")

    def test_cadencia_documentada_exige_referencia(self):
        with self.assertRaises(sqlite3.IntegrityError):
            self.c.execute("UPDATE series_economicas SET estado_cadencia='documentada' WHERE serie_id=?",
                           (self.serie,))
        self.c.execute("UPDATE series_economicas SET estado_cadencia='documentada', cadencia_declarada='diaria', "
                       "referencia_cadencia='doc-1' WHERE serie_id=?", (self.serie,))

    def test_sha256_no_es_unique_y_uuid_si(self):
        self.insertar_ingesta()
        self.insertar_ingesta()
        n = self.c.execute("SELECT COUNT(*) FROM ingestas_economicas WHERE sha256 = ?", ("a" * 64,)).fetchone()[0]
        self.assertEqual(n, 3)
        with self.assertRaisesRegex(sqlite3.IntegrityError, "UNIQUE"):
            self.insertar_ingesta(uuid_captura="uuid-fijo")
            self.insertar_ingesta(uuid_captura="uuid-fijo")

    def test_ingesta_checks(self):
        malos = [dict(sha256="A" * 64), dict(sha256="a" * 63), dict(http_status=99), dict(formato="xlsx"),
                 dict(tamano_bytes=-1), dict(capturada_en_utc="2026-12-02 10:00:00"),
                 dict(capturada_en_utc="2026-02-30T10:00:00Z"), dict(estado="otra"), dict(metodo_http="get"),
                 dict(cobertura="total"), dict(fecha_minima="2026-01-01"),
                 dict(fecha_minima="2026-02-01", fecha_maxima="2026-01-01"),
                 dict(fecha_minima="2026-02-30", fecha_maxima="2026-03-01"),
                 dict(filas_recibidas=3, filas_nuevas=1, filas_con_cambio_o_conflicto=1, filas_sin_cambios=0),
                 dict(filas_recibidas=3), dict(estado="persistida"), dict(estado="fallida")]
        for over in malos:
            with self.subTest(over=over):
                with self.assertRaises(sqlite3.IntegrityError):
                    self.insertar_ingesta(**over)
        self.insertar_ingesta(filas_recibidas=3, filas_nuevas=1, filas_con_cambio_o_conflicto=1,
                              filas_sin_cambios=1, estado="persistida", fecha_minima="2026-01-01",
                              fecha_maxima="2026-01-03")
        self.insertar_ingesta(estado="fallida", diagnostico="HTTP 500")

    def test_identidad_fecha_y_unicidad(self):
        self.identidad("2026-01-01")
        for fecha in ("2026-02-30", "20260101", "2026-1-1", "2026-01-01 ", "٢٠٢٦-٠١-٠١", "2026-W01-1"):
            with self.subTest(fecha=fecha):
                with self.assertRaises(sqlite3.IntegrityError):
                    self.identidad(fecha)
        with self.assertRaisesRegex(sqlite3.IntegrityError, "UNIQUE"):
            self.identidad("2026-01-01")

    def test_fk_restrict(self):
        with self.assertRaisesRegex(sqlite3.IntegrityError, "FOREIGN KEY"):
            self.c.execute("INSERT INTO identidades_observacion (serie_id, fecha_referencia, creada_en_utc) "
                           "VALUES (999, '2026-01-01', ?)", (UTC,))
        with self.assertRaisesRegex(sqlite3.IntegrityError, "FOREIGN KEY"):
            self.vo_raw(999)
        ident = self.identidad()
        self.nacer(ident, "6.86", "alta_actual")
        with self.assertRaisesRegex(sqlite3.IntegrityError, "FOREIGN KEY"):
            self.proc(999)

    # ---- versiones_observacion
    def test_valor_decimal_canonico(self):
        invalidos = ["6.80", "-0", "007", "1e2", ".5", "5.", "-", "", "1.2.3", "+1", "6,86", " 6.86",
                     "6.86 ", "-.5", "--1", "1-", "0.0", "1" * 81]
        for valor in invalidos:
            with self.subTest(valor=valor):
                with self.assertRaises(sqlite3.IntegrityError):
                    self.vo_raw(self.identidad(), valor=valor, huella="a" * 64)
        validos = [("6.86", "positivo"), ("100", "positivo"), ("0.000000000000000001", "positivo"),
                   ("-6.5", "negativo"), ("0", "cero"), ("0.5", "positivo")]
        for valor, ev in validos:
            with self.subTest(valor=valor):
                self.vo_raw(self.identidad(), valor=valor, estado_valor=ev, huella="a" * 64)

    def test_estado_valor_debe_ser_coherente_con_el_valor(self):
        for valor, ev in (("6.86", "cero"), ("6.86", "negativo"), ("-6.5", "positivo"), ("0", "positivo"),
                          ("6.86", "otro")):
            with self.subTest(valor=valor, estado_valor=ev):
                with self.assertRaises(sqlite3.IntegrityError):
                    self.vo_raw(self.identidad(), valor=valor, estado_valor=ev, huella="a" * 64)

    def test_metodologia_consistente(self):
        with self.assertRaises(sqlite3.IntegrityError):                       # documentada sin referencia
            self.vo_raw(self.identidad(), metodologia_estado="documentada", metodologia_codigo="C")
        with self.assertRaises(sqlite3.IntegrityError):                       # no documentada con codigo
            self.vo_raw(self.identidad(), metodologia_codigo="C")
        with self.assertRaises(sqlite3.IntegrityError):                       # pendiente con hash
            self.vo_raw(self.identidad(), metodologia_estado="pendiente_verificacion", metodologia_hash="H")
        with self.assertRaises(sqlite3.IntegrityError):                       # cadena vacia
            self.vo_raw(self.identidad(), metodologia_estado="documentada", metodologia_referencia="  ")
        self.vo_raw(self.identidad(), metodologia_estado="documentada", metodologia_referencia="R",
                    metodologia_etiqueta="Etiqueta A")

    def test_huella_obligatoria_y_con_formato(self):
        for h in (None, "", "a" * 63, "A" * 64, "g" * 64):
            with self.subTest(huella=h):
                with self.assertRaises(sqlite3.IntegrityError):
                    self.vo_raw(self.identidad(), huella=h)

    def test_unicidad_de_secuencia_huella_y_una_sola_actual(self):
        ident = self.identidad()
        self.vo_raw(ident, secuencia=1, valor="6.86")
        with self.assertRaisesRegex(sqlite3.IntegrityError, "UNIQUE"):        # misma secuencia
            self.vo_raw(ident, secuencia=1, valor="6.96", estado="pendiente_revision")
        with self.assertRaisesRegex(sqlite3.IntegrityError, "UNIQUE"):        # misma huella
            self.vo_raw(ident, secuencia=2, valor="6.86", estado="pendiente_revision")
        with self.assertRaisesRegex(sqlite3.IntegrityError, "UNIQUE"):        # segunda actual
            self.vo_raw(ident, secuencia=2, valor="6.96", estado="actual")
        self.vo_raw(ident, secuencia=2, valor="6.96", estado="pendiente_revision")

    def test_una_version_solo_nace_actual_o_pendiente(self):
        for estado in ("sustituida", "descartada"):
            with self.subTest(estado=estado):
                with self.assertRaisesRegex(sqlite3.IntegrityError, "no permitida"):
                    self.vo_raw(self.identidad(), estado=estado)

    # ---- append-only
    def test_versiones_son_append_only(self):
        ident = self.identidad()
        v = self.nacer(ident, "6.86", "alta_actual")
        cambios = [("valor_decimal_texto", "6.87"), ("secuencia", 2), ("huella_contenido", "b" * 64),
                   ("registrada_en_utc", "2026-12-03T00:00:00Z"), ("metodologia_etiqueta", "otra"),
                   ("estado_valor", "negativo"), ("metodologia_codigo", "X"),
                   ("identidad_observacion_id", self.identidad())]
        for col, valor in cambios:
            with self.subTest(columna=col):
                with self.assertRaisesRegex(sqlite3.IntegrityError, "append-only"):
                    self.c.execute(f"UPDATE versiones_observacion SET {col} = ? WHERE version_observacion_id = ?",
                                   (valor, v))
        with self.assertRaisesRegex(sqlite3.IntegrityError, "append-only"):
            self.c.execute("DELETE FROM versiones_observacion WHERE version_observacion_id = ?", (v,))

    def test_ingesta_observaciones_es_append_only(self):
        ident = self.identidad()
        v = self.nacer(ident, "6.86", "alta_actual")
        self.proc(v)
        for sql in ("UPDATE ingesta_observaciones SET motivo = 'x'",
                    "UPDATE ingesta_observaciones SET valor_lexico = '7' WHERE tipo_registro = 'procedencia_captura'",
                    "DELETE FROM ingesta_observaciones",
                    "DELETE FROM ingesta_observaciones WHERE tipo_registro = 'evento_seleccion'"):
            with self.subTest(sql=sql):
                with self.assertRaisesRegex(sqlite3.IntegrityError, "append-only"):
                    self.c.execute(sql)

    def test_identidades_series_e_ingestas_protegidas(self):
        ident = self.identidad()
        with self.assertRaisesRegex(sqlite3.IntegrityError, "append-only"):
            self.c.execute("DELETE FROM identidades_observacion WHERE identidad_observacion_id = ?", (ident,))
        with self.assertRaisesRegex(sqlite3.IntegrityError, "append-only"):
            self.c.execute("UPDATE identidades_observacion SET fecha_referencia = '2030-01-01'")
        with self.assertRaisesRegex(sqlite3.IntegrityError, "append-only"):
            self.c.execute("DELETE FROM series_economicas")
        with self.assertRaisesRegex(sqlite3.IntegrityError, "inmutable"):
            self.c.execute("UPDATE series_economicas SET fuente = 'INE'")
        with self.assertRaisesRegex(sqlite3.IntegrityError, "inmutable"):
            self.c.execute("UPDATE series_economicas SET unidad_fuente = 'USD'")
        self.c.execute("UPDATE series_economicas SET activa = 0, actualizada_en_utc = ?", (UTC,))
        with self.assertRaisesRegex(sqlite3.IntegrityError, "append-only"):
            self.c.execute("DELETE FROM ingestas_economicas")
        with self.assertRaisesRegex(sqlite3.IntegrityError, "inmutable"):
            self.c.execute("UPDATE ingestas_economicas SET sha256 = ?", ("b" * 64,))
        self.c.execute("UPDATE ingestas_economicas SET estado = 'validada', diagnostico = 'ok', "
                       "filas_recibidas = 1, filas_nuevas = 1, filas_con_cambio_o_conflicto = 0, "
                       "filas_sin_cambios = 0")

    # ---- ingesta_observaciones: CHECK discriminados
    def test_procedencia_valida_y_unicidad_parcial(self):
        v = self.nacer(self.identidad(), "6.86", "alta_actual")
        self.proc(v)
        self.proc(v, localizador="json_index=12")
        with self.assertRaisesRegex(sqlite3.IntegrityError, "UNIQUE"):
            self.proc(v)                                                  # mismo (ingesta, version, localizador)
        otra = self.insertar_ingesta()
        self.proc(v, ingesta_id=otra)                                     # otra captura: permitido

    def test_eventos_no_entran_en_el_indice_unico_de_procedencia(self):
        v = self.nacer(self.identidad(), "6.86", "alta_actual")
        for _ in range(2):                                                # dos eventos manuales iguales
            self.ev(v, accion_seleccion="reapertura_manual", estado_anterior="descartada",
                    estado_nuevo="pendiente_revision", ingesta_id=None)

    def test_procedencia_invalida(self):
        v = self.nacer(self.identidad(), "6.86", "alta_actual")
        malos = [dict(accion_seleccion="alta_actual"), dict(actor="manual:yo"), dict(motivo="m"),
                 dict(estado_nuevo="actual"), dict(estado_anterior="actual"), dict(version_desplazada_id=v + 1),
                 dict(ingesta_id=None), dict(localizador=None), dict(localizador="json_index=x"),
                 dict(localizador="json_index="), dict(localizador="json_index=01"), dict(localizador="idx=1"),
                 dict(localizador="json_index=1a"), dict(valor_lexico=None), dict(valor_lexico=""),
                 dict(valor_lexico="1" * 65), dict(escala_fuente=None), dict(resultado_validacion=None),
                 dict(resultado_validacion="otro"), dict(registrado_en_utc="ayer")]
        for over in malos:
            with self.subTest(over=over):
                with self.assertRaises(sqlite3.IntegrityError):
                    self.proc(v, **over)

    def test_evento_invalido(self):
        v = self.nacer(self.identidad(), "6.86", "alta_actual")
        reap = dict(accion_seleccion="reapertura_manual", estado_anterior="descartada",
                    estado_nuevo="pendiente_revision", ingesta_id=None)
        malos = [
            dict(localizador="json_index=0"), dict(valor_lexico="6.86"), dict(escala_fuente=2),
            dict(resultado_validacion="valida"),
            dict(motivo=None), dict(motivo="   "), dict(actor=None), dict(actor="manual:"),
            dict(accion_seleccion="inventada"),
            dict(accion_seleccion="alta_actual", estado_anterior=None, estado_nuevo="actual",
                 ingesta_id=None, actor="auto:x"),                         # automatica sin captura
            dict(accion_seleccion="alta_actual", estado_anterior=None, estado_nuevo="actual",
                 ingesta_id=self.ingesta, actor="manual:yo"),              # automatica con actor manual
            dict(accion_seleccion="promocion_manual", estado_anterior="pendiente_revision",
                 estado_nuevo="actual", actor="auto:x"),                   # manual con actor automatico
            dict(accion_seleccion="promocion_manual", estado_anterior="pendiente_revision",
                 estado_nuevo="descartada"),
            dict(accion_seleccion="promocion_manual", estado_anterior="descartada", estado_nuevo="actual"),
            dict(accion_seleccion="reversion_manual", estado_anterior="pendiente_revision", estado_nuevo="actual"),
            dict(reap, ingesta_id=self.ingesta),                           # reapertura siempre sin captura
            dict(accion_seleccion="descarte_manual", estado_anterior=None, estado_nuevo="descartada"),
            dict(accion_seleccion="descarte_manual", estado_anterior="descartada", estado_nuevo="descartada"),
            dict(accion_seleccion="descarte_manual", version_desplazada_id=v + 1),
            dict(accion_seleccion="conflicto_pendiente", estado_anterior=None, estado_nuevo="pendiente_revision",
                 ingesta_id=self.ingesta, actor="auto:x", version_desplazada_id=v + 1),
            dict(accion_seleccion="conflicto_pendiente", estado_anterior="actual", estado_nuevo="pendiente_revision",
                 ingesta_id=self.ingesta, actor="auto:x"),
            dict(accion_seleccion="promocion_manual", estado_anterior="pendiente_revision", estado_nuevo="actual",
                 version_desplazada_id=v),                                  # se desplaza a si misma
        ]
        for over in malos:
            with self.subTest(over=over):
                with self.assertRaises(sqlite3.IntegrityError):
                    self.ev(v, **over)
        self.ev(v, **reap)                                                 # una valida de control

    def test_desplazada_debe_ser_de_la_misma_identidad(self):
        a = self.nacer(self.identidad(), "6.86", "alta_actual")
        b = self.nacer(self.identidad(), "6.86", "alta_actual")
        with self.assertRaisesRegex(sqlite3.IntegrityError, "otra identidad"):
            self.ev(a, accion_seleccion="promocion_manual", estado_anterior="pendiente_revision",
                    estado_nuevo="actual", version_desplazada_id=b)


# ------------------------------------------------------------------ P-S6-01 / 02: matriz T1-T10
class TestTransiciones(BaseV5):
    def afirmar_evento(self, vid, ultimo, **esperado):
        fila = self.eventos(vid)[-1]
        for k, v in esperado.items():
            self.assertEqual(fila[k], v, k)

    def sano(self):
        self.assertEqual(mig.problemas_ciclo_vida(self.c), [])

    def test_T1_nacimiento_actual(self):
        v = self.nacer(self.identidad(), "6.86", "alta_actual")
        self.assertEqual(self.estado(v), "actual")
        self.afirmar_evento(v, True, accion_seleccion="alta_actual", estado_anterior=None, estado_nuevo="actual",
                            version_desplazada_id=None, ingesta_id=self.ingesta, actor="auto:prueba")
        self.sano()

    def test_T2_nacimiento_pendiente_no_desplaza_la_actual(self):
        ident = self.identidad()
        a = self.nacer(ident, "6.86", "alta_actual")
        b = self.nacer(ident, "6.96", "conflicto_pendiente")
        self.assertEqual((self.estado(a), self.estado(b)), ("actual", "pendiente_revision"))
        self.afirmar_evento(b, True, accion_seleccion="conflicto_pendiente", estado_anterior=None,
                            estado_nuevo="pendiente_revision", version_desplazada_id=None)
        self.sano()

    def test_T3_reaparicion_sustituida_a_pendiente(self):
        e = self.cuatro_estados()
        r = self.transicion(e["sust"], "conflicto_pendiente", actor="auto:prueba", ingesta_id=self.ingesta)
        self.assertEqual(r["transicion"], "T3")
        self.assertEqual(self.estado(e["sust"]), "pendiente_revision")
        self.afirmar_evento(e["sust"], True, estado_anterior="sustituida", estado_nuevo="pendiente_revision",
                            ingesta_id=self.ingesta)
        self.assertEqual(self.estado(e["actual"]), "actual")               # no desplaza a la actual
        self.sano()

    def test_T4_promocion_desplaza_a_la_actual(self):
        ident = self.identidad()
        a = self.nacer(ident, "6.86", "alta_actual")
        b = self.nacer(ident, "6.96", "conflicto_pendiente")
        r = self.transicion(b, "promocion_manual", motivo="correccion confirmada")
        self.assertEqual((r["transicion"], r["version_desplazada_id"]), ("T4", a))
        self.assertEqual((self.estado(a), self.estado(b)), ("sustituida", "actual"))
        self.afirmar_evento(b, True, accion_seleccion="promocion_manual", estado_anterior="pendiente_revision",
                            estado_nuevo="actual", version_desplazada_id=a, actor="manual:yo",
                            motivo="correccion confirmada", ingesta_id=None)
        self.sano()

    def test_T4_sin_actual_previa(self):
        ident = self.identidad()
        a = self.nacer(ident, "6.86", "alta_actual")
        b = self.nacer(ident, "6.96", "conflicto_pendiente")
        self.transicion(a, "descarte_manual")                              # 0 actuales
        r = self.transicion(b, "promocion_manual")
        self.assertIsNone(r["version_desplazada_id"])
        self.assertEqual(self.estado(b), "actual")
        self.sano()

    def test_T5_reversion_de_sustituida_a_actual(self):
        e = self.cuatro_estados()
        r = self.transicion(e["sust"], "reversion_manual")
        self.assertEqual((r["transicion"], r["version_desplazada_id"]), ("T5", e["actual"]))
        self.assertEqual((self.estado(e["sust"]), self.estado(e["actual"])), ("actual", "sustituida"))
        self.sano()

    def test_T6_descarte_de_pendiente(self):
        e = self.cuatro_estados()
        self.assertEqual(self.transicion(e["pend"], "descarte_manual")["transicion"], "T6")
        self.assertEqual(self.estado(e["pend"]), "descartada")
        self.sano()

    def test_T7_descarte_de_sustituida(self):
        e = self.cuatro_estados()
        self.assertEqual(self.transicion(e["sust"], "descarte_manual")["transicion"], "T7")
        self.assertEqual(self.estado(e["sust"]), "descartada")
        self.sano()

    def test_T8_descarte_de_la_actual_permite_cero_actuales(self):
        e = self.cuatro_estados()
        self.assertEqual(self.transicion(e["actual"], "descarte_manual")["transicion"], "T8")
        n = self.c.execute("SELECT COUNT(*) FROM versiones_observacion WHERE identidad_observacion_id = ? "
                           "AND estado_seleccion = 'actual'", (e["ident"],)).fetchone()[0]
        self.assertEqual(n, 0)
        self.sano()

    def test_T10_reapertura_manual(self):
        e = self.cuatro_estados()
        self.assertEqual(self.transicion(e["desc"], "reapertura_manual")["transicion"], "T10")
        self.assertEqual(self.estado(e["desc"]), "pendiente_revision")
        self.afirmar_evento(e["desc"], True, accion_seleccion="reapertura_manual", estado_anterior="descartada",
                            estado_nuevo="pendiente_revision", ingesta_id=None, actor="manual:yo")
        self.sano()

    def test_descartada_a_actual_solo_pasa_por_T10_y_T4(self):
        e = self.cuatro_estados()
        with self.assertRaises(mig.TransicionInvalida):
            self.transicion(e["desc"], "promocion_manual")
        self.transicion(e["desc"], "reapertura_manual")                    # T10
        r = self.transicion(e["desc"], "promocion_manual")                 # T4
        self.assertEqual((r["transicion"], self.estado(e["desc"])), ("T4", "actual"))
        self.sano()

    def test_actual_a_pendiente_solo_por_T8_T10(self):
        e = self.cuatro_estados()
        with self.assertRaises(mig.TransicionInvalida):
            self.transicion(e["actual"], "reapertura_manual")
        self.transicion(e["actual"], "descarte_manual")
        self.assertEqual(self.transicion(e["actual"], "reapertura_manual")["transicion"], "T10")
        self.sano()

    def test_acciones_y_estados_invalidos_por_el_helper(self):
        e = self.cuatro_estados()
        for vid, accion in ((e["pend"], "reversion_manual"), (e["sust"], "promocion_manual"),
                            (e["actual"], "promocion_manual"), (e["pend"], "reapertura_manual"),
                            (e["pend"], "alta_actual"), (e["pend"], "inventada"), (99999, "descarte_manual")):
            with self.subTest(version=vid, accion=accion):
                antes = self.foto()
                with self.assertRaises(mig.TransicionInvalida):
                    self.transicion(vid, accion)
                self.assertEqual(self.foto(), antes)

    # ---- por SQL directo (sin helpers): los triggers deciden
    def test_pares_prohibidos_abortan_aunque_haya_evento(self):
        e = self.cuatro_estados()
        prohibidos = [(e["pend"], "sustituida"), (e["desc"], "actual"), (e["desc"], "sustituida"),
                      (e["actual"], "pendiente_revision")]
        for vid, destino in prohibidos:
            with self.subTest(version=vid, destino=destino):
                antes = self.foto()
                with self.assertRaisesRegex(sqlite3.IntegrityError, "no permitida"):
                    self.c.execute("UPDATE versiones_observacion SET estado_seleccion = ? "
                                   "WHERE version_observacion_id = ?", (destino, vid))
                self.assertEqual(self.foto(), antes)

    def test_pares_permitidos_sin_evento_abortan(self):
        e = self.cuatro_estados()
        casos = [(e["sust"], "pendiente_revision", "T3"), (e["sust"], "actual", "T5"),
                 (e["sust"], "descartada", "T7"), (e["pend"], "actual", "T4"),
                 (e["pend"], "descartada", "T6"), (e["actual"], "descartada", "T8"),
                 (e["actual"], "sustituida", "desplazamiento"), (e["desc"], "pendiente_revision", "T10")]
        for vid, destino, etiqueta in casos:
            with self.subTest(transicion=etiqueta):
                antes = self.foto()
                with self.assertRaisesRegex(sqlite3.IntegrityError, f"{etiqueta}.*falta el evento"):
                    self.c.execute("UPDATE versiones_observacion SET estado_seleccion = ? "
                                   "WHERE version_observacion_id = ?", (destino, vid))
                self.assertEqual(self.foto(), antes)

    def test_evento_de_otra_accion_no_autoriza(self):
        e = self.cuatro_estados()
        self.ev(e["pend"])                                                 # descarte_manual: pend -> descartada
        with self.assertRaisesRegex(sqlite3.IntegrityError, "T4"):
            self.c.execute("UPDATE versiones_observacion SET estado_seleccion = 'actual' "
                           "WHERE version_observacion_id = ?", (e["pend"],))
        self.c.execute("UPDATE versiones_observacion SET estado_seleccion = 'descartada' "
                       "WHERE version_observacion_id = ?", (e["pend"],))   # el evento correcto si autoriza

    def test_un_evento_usado_no_se_puede_reutilizar(self):
        e = self.cuatro_estados()
        self.ev(e["pend"])
        self.c.execute("UPDATE versiones_observacion SET estado_seleccion = 'descartada' "
                       "WHERE version_observacion_id = ?", (e["pend"],))
        with self.assertRaisesRegex(sqlite3.IntegrityError, "T10.*falta el evento"):
            self.c.execute("UPDATE versiones_observacion SET estado_seleccion = 'pendiente_revision' "
                           "WHERE version_observacion_id = ?", (e["pend"],))

    def test_evento_de_promocion_no_autoriza_sin_desplazar_primero(self):
        e = self.cuatro_estados()
        self.ev(e["pend"], accion_seleccion="promocion_manual", estado_anterior="pendiente_revision",
                estado_nuevo="actual", version_desplazada_id=e["actual"])
        with self.assertRaisesRegex(sqlite3.IntegrityError, "desplazada debe quedar sustituida"):
            self.c.execute("UPDATE versiones_observacion SET estado_seleccion = 'actual' "
                           "WHERE version_observacion_id = ?", (e["pend"],))
        # orden correcto: primero la desplazada, luego la promovida
        self.c.execute("UPDATE versiones_observacion SET estado_seleccion = 'sustituida' "
                       "WHERE version_observacion_id = ?", (e["actual"],))
        self.c.execute("UPDATE versiones_observacion SET estado_seleccion = 'actual' "
                       "WHERE version_observacion_id = ?", (e["pend"],))
        self.assertEqual(mig.problemas_ciclo_vida(self.c), [])

    def test_helpers_de_nacimiento_validan_su_contrato(self):
        ident = self.identidad()
        a = self.nacer(ident, "6.86", "alta_actual")
        with self.assertRaises(ValueError):                                # segunda alta_actual
            self.nacer(ident, "6.96", "alta_actual")
        with self.assertRaises(ValueError):                                # conflicto sin previa
            self.nacer(self.identidad(), "6.86", "conflicto_pendiente")
        with self.assertRaises(ValueError):                                # misma huella
            self.nacer(ident, "6.86", "conflicto_pendiente")
        with self.assertRaises(ValueError):
            self.nacer(ident, "6.96", "promocion_manual")
        with self.assertRaises(RuntimeError):                              # sin transaccion
            mig.nacer_version(self.c, mig.ContextoTransaccion(), identidad_observacion_id=ident,
                              valor_decimal_texto="7", estado_valor="positivo", metodologia_estado="no_documentada",
                              accion="conflicto_pendiente", ingesta_id=self.ingesta, actor="auto:x", motivo="m")
        self.assertEqual(self.estado(a), "actual")

    def test_misma_huella_con_campos_distintos_es_error_de_integridad(self):
        ident = self.identidad()
        v = self.nacer(ident, "6.86", "alta_actual")
        huella = self.c.execute("SELECT huella_contenido FROM versiones_observacion "
                                "WHERE version_observacion_id = ?", (v,)).fetchone()[0]
        p = self.plano()
        p.execute("DROP TRIGGER trg_vo_inmutable")                         # manipulacion externa del contenido
        p.execute("UPDATE versiones_observacion SET valor_decimal_texto = '6.87' WHERE version_observacion_id = ?", (v,))
        p.commit()
        campos = {"valor_decimal_texto": "6.86", "estado_valor": "positivo", "metodologia_estado": "no_documentada",
                  "metodologia_codigo": None, "metodologia_referencia": None, "metodologia_hash": None}
        with self.assertRaises(mig.IntegridadHuella):
            mig.buscar_version_por_huella(self.c, ident, huella, campos)
        self.assertTrue(any("huella" in x for x in mig.problemas_ciclo_vida(self.c, {v})))


# ------------------------------------------------------------------ D3: evento primero + auditoria pre-COMMIT
class TestEventoPrimeroYAuditoria(BaseV5):
    def test_el_evento_se_inserta_antes_que_cualquier_cambio_de_estado(self):
        ident = self.identidad()
        a = self.nacer(ident, "6.86", "alta_actual")
        b = self.nacer(ident, "6.96", "conflicto_pendiente")
        espia = EspiaConexion(self.c)
        mig.ejecutar_en_transaccion(
            espia, lambda c, ctx: mig.transicionar(c, ctx, b, "promocion_manual", actor="manual:yo", motivo="m"))
        dml = [(s, p) for s, p in espia.enviado if s.lstrip().upper().startswith(
            ("INSERT INTO INGESTA_OBSERVACIONES", "UPDATE VERSIONES_OBSERVACION"))]
        self.assertEqual(len(dml), 3, dml)
        self.assertTrue(dml[0][0].lstrip().upper().startswith("INSERT INTO INGESTA_OBSERVACIONES"))
        self.assertTrue(dml[1][0].lstrip().upper().startswith("UPDATE VERSIONES_OBSERVACION"))
        self.assertTrue(dml[2][0].lstrip().upper().startswith("UPDATE VERSIONES_OBSERVACION"))
        # parametros de _cambiar_estado: (estado_nuevo, version_id, estado_esperado)
        self.assertEqual(tuple(dml[1][1]), ("sustituida", a, "actual"))            # primero la desplazada
        self.assertEqual(tuple(dml[2][1]), ("actual", b, "pendiente_revision"))    # despues la promovida
        self.assertEqual((self.estado(a), self.estado(b)), ("sustituida", "actual"))

    def test_un_cambio_de_estado_sin_evento_previo_aborta_toda_la_transaccion(self):
        ident = self.identidad()
        a = self.nacer(ident, "6.86", "alta_actual")
        antes = self.foto()

        def trabajo(c, ctx):
            c.execute("UPDATE versiones_observacion SET estado_seleccion = 'descartada' "
                      "WHERE version_observacion_id = ?", (a,))

        with self.assertRaisesRegex(sqlite3.IntegrityError, "falta el evento"):
            mig.ejecutar_en_transaccion(self.c, trabajo)
        self.assertFalse(self.c.in_transaction)
        self.assertEqual(self.foto(), antes)

    def test_fallo_despues_de_cambiar_estados_revierte_evento_y_estados(self):
        ident = self.identidad()
        a = self.nacer(ident, "6.86", "alta_actual")
        b = self.nacer(ident, "6.96", "conflicto_pendiente")
        antes = self.foto()

        def trabajo(c, ctx):
            mig.transicionar(c, ctx, b, "promocion_manual", actor="manual:yo", motivo="m")
            self.ev(a, accion_seleccion="inventada")                       # falla: CHECK

        with self.assertRaises(sqlite3.IntegrityError):
            mig.ejecutar_en_transaccion(self.c, trabajo)
        self.assertEqual(self.foto(), antes)
        self.assertEqual((self.estado(a), self.estado(b)), ("actual", "pendiente_revision"))

    def test_excepcion_cualquiera_del_trabajo_hace_rollback(self):
        a = self.nacer(self.identidad(), "6.86", "alta_actual")
        antes = self.foto()

        def trabajo(c, ctx):
            mig.transicionar(c, ctx, a, "descarte_manual", actor="manual:yo", motivo="m")
            raise RuntimeError("falla inducida")

        with self.assertRaisesRegex(RuntimeError, "inducida"):
            mig.ejecutar_en_transaccion(self.c, trabajo)
        self.assertEqual(self.foto(), antes)
        self.assertFalse(self.c.in_transaction)

    def test_T1_T2_nacimiento_sin_evento_lo_atrapa_la_auditoria(self):
        ident = self.identidad()
        self.nacer(ident, "6.86", "alta_actual")
        for estado, valor, seq, ident_uso in (("actual", "6.86", 1, self.identidad()),            # T1 sin evento
                                              ("pendiente_revision", "6.96", 2, ident)):          # T2 sin evento
            with self.subTest(nacimiento=estado):
                antes = self.foto()

                def trabajo(c, ctx, estado=estado, valor=valor, seq=seq, ident_uso=ident_uso):
                    vid = self.vo_raw(ident_uso, secuencia=seq, valor=valor, estado=estado)
                    ctx.versiones.add(vid)

                with self.assertRaisesRegex(mig.AuditoriaFallida, "sin evento de nacimiento"):
                    mig.ejecutar_en_transaccion(self.c, trabajo)
                self.assertEqual(self.foto(), antes)                       # la version no quedo

    def test_nacimiento_con_evento_incoherente_con_el_estado(self):
        ident = self.identidad()
        self.nacer(ident, "6.86", "alta_actual")

        def trabajo(c, ctx):
            vid = self.vo_raw(ident, secuencia=2, valor="6.96", estado="pendiente_revision")
            self.ev(vid, accion_seleccion="alta_actual", estado_anterior=None, estado_nuevo="actual",
                    ingesta_id=self.ingesta, actor="auto:x")
            ctx.versiones.add(vid)

        with self.assertRaises(mig.AuditoriaFallida) as cm:
            mig.ejecutar_en_transaccion(self.c, trabajo)
        texto = " ".join(cm.exception.problemas)
        self.assertIn("llevan a 'actual'", texto)
        self.assertIn("alta_actual solo es valida para la secuencia 1", texto)

    def test_auditoria_detecta_transiciones_sin_evento_si_faltaran_los_triggers(self):
        # A-S6-03: no se confia solo en triggers; la auditoria Python tambien lo ve.
        e = self.cuatro_estados()
        p = self.plano()
        p.execute("DROP TRIGGER trg_vo_t6_descarte_pendiente")
        p.execute("UPDATE versiones_observacion SET estado_seleccion = 'descartada' WHERE version_observacion_id = ?",
                  (e["pend"],))
        p.commit()
        problemas = mig.problemas_ciclo_vida(self.c, {e["pend"]})
        self.assertTrue(any("'descartada'" in x and "'pendiente_revision'" in x for x in problemas), problemas)
        with self.assertRaises(mig.AuditoriaFallida):
            mig.auditar_pre_commit(self.c, {e["pend"]})

    def test_auditoria_detecta_dos_actuales_si_faltara_el_indice(self):
        ident = self.identidad()
        a = self.nacer(ident, "6.86", "alta_actual")
        p = self.plano()
        p.execute("DROP INDEX ux_vo_actual_por_identidad")
        p.commit()
        b = self.vo_raw(ident, secuencia=2, valor="6.96", estado="actual")
        problemas = mig.problemas_ciclo_vida(self.c, {a, b})
        self.assertTrue(any("versiones actuales" in x for x in problemas), problemas)

    def test_con_el_indice_la_segunda_actual_la_rechaza_sqlite(self):
        ident = self.identidad()
        self.nacer(ident, "6.86", "alta_actual")
        with self.assertRaisesRegex(sqlite3.IntegrityError, "UNIQUE"):
            self.vo_raw(ident, secuencia=2, valor="6.96", estado="actual")

    def test_auditoria_sobre_toda_la_base_es_limpia_tras_un_historial_largo(self):
        e = self.cuatro_estados()
        self.transicion(e["sust"], "reversion_manual")
        self.transicion(e["actual"], "conflicto_pendiente", actor="auto:x", ingesta_id=self.ingesta)
        self.transicion(e["desc"], "reapertura_manual")
        self.transicion(e["desc"], "promocion_manual")
        self.assertEqual(mig.problemas_ciclo_vida(self.c), [])
        mig.auditar_pre_commit(self.c)

    def test_ejecutar_en_transaccion_no_acepta_transaccion_abierta(self):
        self.c.execute("BEGIN IMMEDIATE")
        with self.assertRaises(RuntimeError):
            mig.ejecutar_en_transaccion(self.c, lambda c, ctx: None)
        self.c.execute("ROLLBACK")


# ------------------------------------------------------------------ D4: registro_id
class TestRegistroId(BaseV5):
    def ids(self):
        return [f[0] for f in self.c.execute("SELECT registro_id FROM ingesta_observaciones ORDER BY 1")]

    def test_ids_generados_por_sqlite_consecutivos(self):
        v = self.nacer(self.identidad(), "6.86", "alta_actual")           # evento de nacimiento: id 1
        self.proc(v)
        self.proc(v, localizador="json_index=1")
        self.assertEqual(self.ids(), [1, 2, 3])

    def test_asignacion_manual_se_rechaza(self):
        v = self.nacer(self.identidad(), "6.86", "alta_actual")
        for manual in (999, 5, 100):
            with self.subTest(registro_id=manual):
                with self.assertRaisesRegex(sqlite3.IntegrityError, "registro_id"):
                    self.proc(v, registro_id=manual)
        self.assertEqual(self.ids(), [1])                                  # nada quedo

    def test_el_siguiente_id_es_siempre_max_mas_uno_tras_un_rollback(self):
        v = self.nacer(self.identidad(), "6.86", "alta_actual")
        self.c.execute("BEGIN IMMEDIATE")
        self.proc(v, localizador="json_index=7")
        self.c.execute("ROLLBACK")
        self.proc(v, localizador="json_index=8")
        self.assertEqual(self.ids(), [1, 2])                               # sin huecos
        self.assertEqual(mig.problemas_ciclo_vida(self.c), [])

    def test_sin_autoincrement(self):
        self.assertNotIn("sqlite_sequence", tablas(self.c))
        sql = self.c.execute("SELECT sql FROM sqlite_master WHERE name = 'ingesta_observaciones'").fetchone()[0]
        self.assertIn("registro_id             INTEGER PRIMARY KEY,", sql)
        self.assertNotIn("AUTOINCREMENT", sql.upper())

    def test_ultimo_vinculo_es_el_de_mayor_registro_id(self):
        v = self.nacer(self.identidad(), "6.86", "alta_actual")
        self.assertIsNone(mig.ultimo_vinculo_procedencia(self.c, v))
        self.proc(v, localizador="json_index=0", valor_lexico="6.86", escala_fuente=2)
        self.proc(v, localizador="json_index=1", valor_lexico="6.860", escala_fuente=3)
        self.proc(v, localizador="json_index=2", valor_lexico="6.86", escala_fuente=2)   # el lexico vuelve
        ultimo = mig.ultimo_vinculo_procedencia(self.c, v)
        self.assertEqual((ultimo["registro_id"], ultimo["valor_lexico"], ultimo["escala_fuente"]), (4, "6.86", 2))
        maximo = self.c.execute("SELECT MAX(registro_id) FROM ingesta_observaciones "
                                "WHERE tipo_registro = 'procedencia_captura'").fetchone()[0]
        self.assertEqual(ultimo["registro_id"], maximo)

    def test_la_auditoria_global_detecta_huecos_si_faltara_el_trigger(self):
        v = self.nacer(self.identidad(), "6.86", "alta_actual")
        p = self.plano()
        p.execute("DROP TRIGGER trg_io_registro_secuencial")
        p.commit()
        self.proc(v, registro_id=50)
        self.assertTrue(any("registro_id no es 1..N" in x for x in mig.problemas_ciclo_vida(self.c)))


# ------------------------------------------------------------------ D5: promocion metodologica en lote
class TestPromocionMetodologicaEnLote(BaseV5):
    METOD = dict(metodologia_estado="documentada", metodologia_codigo="COD-2", metodologia_referencia="REF-2",
                 metodologia_hash="HASH-2")

    def par(self, valor="6.86", valor_candidata=None):
        """Una identidad con actual (sin metodologia) y una candidata pendiente con metodologia documentada."""
        ident = self.identidad()
        actual = self.nacer(ident, valor, "alta_actual")
        cand = self.nacer(ident, valor_candidata or valor, "conflicto_pendiente", **self.METOD)
        return actual, cand

    def afirmar_intacto(self, antes):
        self.assertEqual(self.foto(), antes)
        self.assertFalse(self.c.in_transaction)

    def test_lote_correcto_promueve_todo(self):
        pares = [self.par("6.86"), self.par("6.96"), self.par("7.06")]
        r = mig.promover_metodologia_en_lote(self.c, [c for _a, c in pares], actor="manual:yo",
                                             motivo="metodologia BCB documentada")
        self.assertEqual(r, [c for _a, c in pares])
        for actual, cand in pares:
            self.assertEqual((self.estado(actual), self.estado(cand)), ("sustituida", "actual"))
            ev = self.eventos(cand)[-1]
            self.assertEqual((ev["accion_seleccion"], ev["version_desplazada_id"], ev["actor"], ev["motivo"]),
                             ("promocion_manual", actual, "manual:yo", "metodologia BCB documentada"))
        self.assertEqual(mig.problemas_ciclo_vida(self.c), [])

    def test_un_cambio_numerico_simultaneo_aborta_todo_el_lote(self):
        buenas = [self.par("6.86"), self.par("6.96"), self.par("7.06")]
        mala = self.par("7.16", valor_candidata="7.17")                    # cambia valor Y metodologia
        for orden in ([mala, *buenas], [buenas[0], mala, *buenas[1:]], [*buenas, mala]):
            with self.subTest(posicion_de_la_mala=orden.index(mala)):
                antes = self.foto()
                with self.assertRaises(mig.PromocionMetodologicaRechazada) as cm:
                    mig.promover_metodologia_en_lote(self.c, [c for _a, c in orden], actor="manual:yo", motivo="m")
                self.assertEqual(cm.exception.version_id, mala[1])
                self.afirmar_intacto(antes)
                for actual, cand in buenas:                                # ninguna se promovio a medias
                    self.assertEqual((self.estado(actual), self.estado(cand)), ("actual", "pendiente_revision"))
        # y sacando la mala, el lote si se aplica
        mig.promover_metodologia_en_lote(self.c, [c for _a, c in buenas], actor="manual:yo", motivo="m")
        self.assertEqual([self.estado(c) for _a, c in buenas], ["actual"] * 3)

    def test_la_auditoria_pre_commit_aborta_el_lote_aunque_falle_la_validacion_previa(self):
        buenas = [self.par("6.86"), self.par("6.96")]
        mala = self.par("7.16", valor_candidata="7.17")
        antes = self.foto()
        with mock.patch.object(mig, "_validar_elegibilidad_metodologica", lambda cand, actual: None):
            with self.assertRaises(mig.AuditoriaFallida) as cm:
                mig.promover_metodologia_en_lote(self.c, [buenas[0][1], mala[1], buenas[1][1]],
                                                 actor="manual:yo", motivo="m")
        self.assertTrue(any("valor_decimal_texto" in x and "unico cambio autorizado" in x
                            for x in cm.exception.problemas), cm.exception.problemas)
        self.afirmar_intacto(antes)                                        # las buenas ya estaban promovidas: revertidas

    def test_candidatas_no_elegibles_abortan_el_lote(self):
        a1, c1 = self.par("6.86")
        casos = {}
        a2, c2 = self.par("6.96")
        self.transicion(c2, "descarte_manual")                              # no pendiente
        casos["no pendiente"] = c2
        ident = self.identidad()
        a3 = self.nacer(ident, "7.06", "alta_actual")
        c3 = self.nacer(ident, "7.16", "conflicto_pendiente", **self.METOD)
        self.transicion(a3, "descarte_manual")                              # sin actual
        casos["sin actual"] = c3
        for nombre, vid in casos.items():
            with self.subTest(caso=nombre):
                antes = self.foto()
                with self.assertRaises(mig.PromocionMetodologicaRechazada):
                    mig.promover_metodologia_en_lote(self.c, [c1, vid], actor="manual:yo", motivo="m")
                self.afirmar_intacto(antes)

    def test_misma_identidad_dos_veces_o_lote_invalido(self):
        ident = self.identidad()
        self.nacer(ident, "6.86", "alta_actual")
        c1 = self.nacer(ident, "6.86", "conflicto_pendiente", **self.METOD)
        c2 = self.nacer(ident, "6.86", "conflicto_pendiente", metodologia_estado="documentada",
                        metodologia_referencia="REF-3")
        antes = self.foto()
        with self.assertRaisesRegex(mig.PromocionMetodologicaRechazada, "misma identidad"):
            mig.promover_metodologia_en_lote(self.c, [c1, c2], actor="manual:yo", motivo="m")
        self.afirmar_intacto(antes)
        for malo in ([], [c1, c1]):
            with self.subTest(lote=malo):
                with self.assertRaises(ValueError):
                    mig.promover_metodologia_en_lote(self.c, malo, actor="manual:yo", motivo="m")
        with self.assertRaises(mig.PromocionMetodologicaRechazada):
            mig.promover_metodologia_en_lote(self.c, [999999], actor="manual:yo", motivo="m")

    def test_actor_no_manual_aborta_el_lote_completo(self):
        pares = [self.par("6.86"), self.par("6.96")]
        antes = self.foto()
        with self.assertRaises(sqlite3.IntegrityError):
            mig.promover_metodologia_en_lote(self.c, [c for _a, c in pares], actor="auto:x", motivo="m")
        self.afirmar_intacto(antes)

    def test_misma_metodologia_no_es_cambio_metodologico(self):
        ident = self.identidad()
        self.nacer(ident, "6.86", "alta_actual")
        # misma huella no puede existir; mismo valor con metodologia distinta si: pero aqui la candidata
        # tiene la misma metodologia que la actual en todos los campos de huella salvo la etiqueta.
        with self.assertRaises(ValueError):
            self.nacer(ident, "6.86", "conflicto_pendiente", metodologia_etiqueta="Etiqueta B")



# ------------------------------------------------------------------ hallazgos H1-H4
class TestHallazgosH1aH4(unittest.TestCase):
    def test_h1_ruta_inexistente_y_no_regular_no_crean_archivos(self):
        with tempfile.TemporaryDirectory() as td:
            inexistente = os.path.join(td, "no_existe.db")
            for fn in (mig.migrar_v4_a_v5, mig.conectar_economico):
                with self.subTest(fn=fn.__name__, caso="inexistente"):
                    with self.assertRaises(mig.RutaInvalida):
                        fn(inexistente)
                    for suf in ("", "-wal", "-shm"):
                        self.assertFalse(os.path.exists(inexistente + suf))
            with self.subTest(caso="directorio"):
                with self.assertRaises(mig.RutaInvalida):
                    mig.migrar_v4_a_v5(td)
                for suf in ("-wal", "-shm"):
                    self.assertFalse(os.path.exists(td + suf))

    def _copiar_v4(self, td):
        ruta = os.path.join(td, "v4.db")
        copiar_plantilla(PLANTILLA_V4, ruta)
        return ruta

    def _assert_aborto_limpio_v4(self, ruta):
        c = abrir_plano(ruta)
        try:
            self.assertEqual(c.execute("PRAGMA user_version").fetchone()[0], 4)
        finally:
            c.close()
        self.assertFalse(os.path.exists(ruta + "-wal"))
        self.assertFalse(os.path.exists(ruta + "-shm"))

    # ---- helpers H2.1/H2.2/H2.3
    def _sql_oficial(self, tipo, nombre):
        """SQL CRUDO (ejecutable) de un objeto oficial v4, desde una base en memoria."""
        m = sqlite3.connect(":memory:")
        try:
            db_setup.aplicar_esquema(m)
            fila = m.execute("SELECT sql FROM sqlite_master WHERE type=? AND name=?",
                             (tipo, nombre)).fetchone()
        finally:
            m.close()
        self.assertIsNotNone(fila, f"{tipo} {nombre} no es un objeto oficial v4")
        return fila[0]

    def _objetos_oficiales_no_tabla(self):
        """(tipo, nombre) oficiales v4 que NO son una de las seis tablas: hoy, los 10 indices."""
        return sorted((t, n) for t, n in mig._esperado_documental()[1] if t != "table")

    def _assert_aborto_h2(self, ruta, problemas, nombre, foto=None):
        """Aborto limpio: uv=4, sin -wal/-shm, sin DDL economico y sin reparaciones."""
        self.assertTrue(any(nombre in p for p in problemas), problemas)
        self._assert_aborto_limpio_v4(ruta)
        self.assertEqual(mig.detectar_estado_migracion(ruta), "desconocido")
        c = abrir_plano(ruta)
        try:
            self.assertFalse(set(mig.TABLAS_V5) & tablas(c))
            if foto is not None:
                self.assertEqual(foto_esquema(c), foto)
        finally:
            c.close()

    def test_h2_ux_hechos_identidad_ausente(self):
        with tempfile.TemporaryDirectory() as td:
            ruta = self._copiar_v4(td)
            c = abrir_plano(ruta)
            c.execute("DROP INDEX ux_hechos_identidad")
            c.commit()
            c.close()
            with self.assertRaises(mig.BaseDocumentalInvalida):
                mig.migrar_v4_a_v5(ruta)
            self._assert_aborto_limpio_v4(ruta)

    def test_h2_ux_hechos_identidad_definicion_incorrecta(self):
        with tempfile.TemporaryDirectory() as td:
            ruta = self._copiar_v4(td)
            c = abrir_plano(ruta)
            c.execute("DROP INDEX ux_hechos_identidad")
            c.execute("CREATE UNIQUE INDEX ux_hechos_identidad ON hechos(version_id)")
            c.commit()
            c.close()
            with self.assertRaises(mig.BaseDocumentalInvalida):
                mig.migrar_v4_a_v5(ruta)
            self._assert_aborto_limpio_v4(ruta)

    def test_h2_ux_hechos_identidad_no_unico(self):
        with tempfile.TemporaryDirectory() as td:
            ruta = self._copiar_v4(td)
            c = abrir_plano(ruta)
            c.execute("DROP INDEX ux_hechos_identidad")
            c.execute("CREATE INDEX ux_hechos_identidad ON hechos(version_id, sujeto, accion, objeto, cita_literal)")
            c.commit()
            c.close()
            with self.assertRaises(mig.BaseDocumentalInvalida):
                mig.migrar_v4_a_v5(ruta)
            self._assert_aborto_limpio_v4(ruta)

    def test_h2_tabla_o_columna_documental_faltante(self):
        with tempfile.TemporaryDirectory() as td:
            r1 = os.path.join(td, "sin_tabla.db")
            copiar_plantilla(PLANTILLA_V4, r1)
            c = abrir_plano(r1)
            c.execute("DROP TABLE tareas")
            c.commit()
            c.close()
            with self.assertRaises(mig.BaseDocumentalInvalida):
                mig.migrar_v4_a_v5(r1)
            self._assert_aborto_limpio_v4(r1)

            r2 = os.path.join(td, "sin_columna.db")
            copiar_plantilla(PLANTILLA_V4, r2)
            c = abrir_plano(r2)
            c.execute("DROP TABLE crudos")
            c.execute("CREATE TABLE crudos (id INTEGER PRIMARY KEY)")
            c.commit()
            c.close()
            with self.assertRaises(mig.BaseDocumentalInvalida):
                mig.migrar_v4_a_v5(r2)
            self._assert_aborto_limpio_v4(r2)

    def test_h2_retrato_oficial_v4_cubre_todos_los_objetos_de_db_setup(self):
        columnas, objetos, sqls = mig._esperado_documental()
        m = sqlite3.connect(":memory:")
        try:
            db_setup.aplicar_esquema(m)
            reales = {(t, n): s for t, n, s in m.execute("SELECT type, name, sql FROM sqlite_master")
                      if not n.startswith("sqlite_")}
        finally:
            m.close()
        self.assertEqual(objetos, frozenset(reales))
        self.assertEqual(sqls, {k: mig._sql_canonico(v) for k, v in reales.items() if v is not None})
        self.assertEqual(set(columnas), set(mig.TABLAS_V4))
        self.assertTrue({("table", t) for t in mig.TABLAS_V4} <= objetos)
        self.assertIn(("index", "ux_hechos_identidad"), objetos)
        self.assertGreaterEqual(len([1 for t, _n in objetos if t == "index"]), 10)

    def test_h2_falta_un_objeto_oficial_v4_que_no_es_una_de_las_seis_tablas(self):
        objetos = self._objetos_oficiales_no_tabla()
        self.assertGreaterEqual(len(objetos), 10)
        self.assertIn(("index", "idx_ejecuciones_modulo"), objetos)
        self.assertIn(("index", "idx_tareas_cola"), objetos)
        for tipo, nombre in objetos:
            with self.subTest(objeto=f"{tipo} {nombre}"), tempfile.TemporaryDirectory() as td:
                ruta = self._copiar_v4(td)
                c = abrir_plano(ruta)
                c.execute(f"DROP {tipo.upper()} {nombre}")
                c.commit()
                foto = foto_esquema(c)
                c.close()
                with self.assertRaises(mig.BaseDocumentalInvalida) as cm:
                    mig.migrar_v4_a_v5(ruta)
                self._assert_aborto_h2(ruta, cm.exception.problemas, nombre, foto)
                c = abrir_plano(ruta)
                try:
                    c.execute(self._sql_oficial(tipo, nombre))
                    c.commit()
                finally:
                    c.close()
                self.assertEqual(mig.migrar_v4_a_v5(ruta)["estado"], "migrada")

    def test_h2_objeto_documental_v4_alterado_conservando_el_nombre(self):
        casos = [
            ("index", "idx_documentos_fecha",
             "CREATE INDEX idx_documentos_fecha ON documentos(primera_captura)"),
            ("index", "idx_documentos_fuente_fecha",
             "CREATE INDEX idx_documentos_fuente_fecha ON documentos(fecha_publicacion, fuente)"),
            ("index", "idx_documentos_estado",
             "CREATE INDEX idx_documentos_estado ON documentos(estado) WHERE estado = 'ok'"),
            ("index", "idx_versiones_hash",
             "CREATE INDEX idx_versiones_hash ON versiones(documento_id)"),
            ("index", "idx_tareas_cola",
             "CREATE INDEX idx_tareas_cola ON tareas(retry_at, estado)"),
            ("index", "idx_ejecuciones_modulo",
             "CREATE INDEX idx_ejecuciones_modulo ON ejecuciones(modulo)"),
            ("index", "ux_hechos_identidad",
             "CREATE UNIQUE INDEX ux_hechos_identidad ON hechos(version_id, cita_literal)"),
            ("index", "idx_documentos_revision",
             "CREATE VIEW idx_documentos_revision AS SELECT 1 AS x"),
        ]
        for tipo, nombre, ddl in casos:
            with self.subTest(objeto=f"{tipo} {nombre}"), tempfile.TemporaryDirectory() as td:
                ruta = self._copiar_v4(td)
                c = abrir_plano(ruta)
                c.execute(f"DROP {tipo.upper()} {nombre}")
                c.execute(ddl)
                c.commit()
                foto = foto_esquema(c)
                c.close()
                with self.assertRaises(mig.BaseDocumentalInvalida) as cm:
                    mig.migrar_v4_a_v5(ruta)
                self._assert_aborto_h2(ruta, cm.exception.problemas, nombre, foto)

    def test_h2_canonicalizacion_ignora_blancos_y_mayusculas_pero_no_los_literales(self):
        with tempfile.TemporaryDirectory() as td:
            ruta = self._copiar_v4(td)
            sql = self._sql_oficial("index", "idx_documentos_fecha")
            otra = sql.replace("CREATE INDEX", "create\n  INDEX").replace("ON documentos", "on  documentos")
            self.assertNotEqual(otra, sql)
            self.assertEqual(mig._sql_canonico(otra), mig._sql_canonico(sql))
            c = abrir_plano(ruta)
            c.execute("DROP INDEX idx_documentos_fecha")
            c.execute(otra)
            c.commit()
            c.close()
            self.assertEqual(mig.detectar_estado_migracion(ruta), "v4")
            self.assertEqual(mig.migrar_v4_a_v5(ruta)["estado"], "migrada")
        with tempfile.TemporaryDirectory() as td:
            ruta = self._copiar_v4(td)
            sql = self._sql_oficial("index", "ux_hechos_identidad")
            self.assertIn("''", sql)
            c = abrir_plano(ruta)
            c.execute("DROP INDEX ux_hechos_identidad")
            c.execute(sql.replace("''", "' '"))
            c.commit()
            foto = foto_esquema(c)
            c.close()
            with self.assertRaises(mig.BaseDocumentalInvalida) as cm:
                mig.migrar_v4_a_v5(ruta)
            self._assert_aborto_h2(ruta, cm.exception.problemas, "ux_hechos_identidad", foto)

    def test_h2_trigger_o_vista_oficial_v4_faltante_o_alterado(self):
        columnas, objetos, sqls = mig._esperado_documental()
        k_trg, k_vie = ("trigger", "trg_doc_oficial"), ("view", "vista_doc_oficial")
        ddl = {k_trg: "CREATE TRIGGER trg_doc_oficial AFTER INSERT ON documentos BEGIN SELECT 1; END",
               k_vie: "CREATE VIEW vista_doc_oficial AS SELECT id, fuente FROM documentos"}
        alter = {k_trg: "CREATE TRIGGER trg_doc_oficial BEFORE INSERT ON documentos BEGIN SELECT 2; END",
                 k_vie: "CREATE VIEW vista_doc_oficial AS SELECT id FROM documentos"}
        esperado = (columnas, frozenset(objetos | set(ddl)),
                    {**sqls, **{k: mig._sql_canonico(v) for k, v in ddl.items()}})
        for clave in (k_trg, k_vie):
            for caso in ("ausente", "alterado"):
                with self.subTest(objeto=clave, caso=caso), tempfile.TemporaryDirectory() as td:
                    ruta = self._copiar_v4(td)
                    c = abrir_plano(ruta)
                    for sentencia in ddl.values():
                        c.execute(sentencia)
                    c.commit()
                    with mock.patch.object(mig, "_esperado_documental", return_value=esperado):
                        self.assertEqual(mig._problemas_base_documental(c), [])
                        c.execute(f"DROP {clave[0].upper()} {clave[1]}")
                        if caso == "alterado":
                            c.execute(alter[clave])
                        c.commit()
                        foto = foto_esquema(c)
                        c.close()
                        with self.assertRaises(mig.BaseDocumentalInvalida) as cm:
                            mig.migrar_v4_a_v5(ruta)
                        self._assert_aborto_h2(ruta, cm.exception.problemas, clave[1], foto)

    def test_h2_objetos_no_autorizados_en_v4_abortan_antes_de_tocar_nada(self):
        extras = [
            ("indice", "CREATE INDEX idx_extra_v4 ON hechos(version_id)"),
            ("trigger", "CREATE TRIGGER trg_extra_v4 AFTER INSERT ON hechos BEGIN SELECT 1; END"),
            ("tabla", "CREATE TABLE tabla_extra_v4 (id INTEGER PRIMARY KEY)"),
            ("vista", "CREATE VIEW vista_extra_v4 AS SELECT 1 AS x"),
        ]
        for nombre, ddl in extras:
            with self.subTest(objeto=nombre), tempfile.TemporaryDirectory() as td:
                ruta = self._copiar_v4(td)
                c = abrir_plano(ruta)
                c.execute(ddl)
                c.commit()
                foto = foto_esquema(c)
                c.close()
                with self.assertRaises(mig.BaseDocumentalInvalida) as cm:
                    mig.migrar_v4_a_v5(ruta)
                self.assertTrue(any("objeto no autorizado" in p for p in cm.exception.problemas),
                                cm.exception.problemas)
                self._assert_aborto_h2(ruta, cm.exception.problemas, "extra_v4", foto)

    def test_h3_objetos_extra_rechazados_y_db_setup_falla_seguro(self):
        extras = [
            ("indice", "CREATE INDEX idx_extra_h3 ON hechos(version_id)"),
            ("trigger", "CREATE TRIGGER trg_extra_h3 AFTER INSERT ON hechos BEGIN SELECT 1; END"),
            ("tabla", "CREATE TABLE tabla_extra_h3 (id INTEGER PRIMARY KEY)"),
            ("vista", "CREATE VIEW vista_extra_h3 AS SELECT 1 AS x"),
        ]
        for nombre, ddl in extras:
            with self.subTest(objeto=nombre), tempfile.TemporaryDirectory() as td:
                ruta = os.path.join(td, "v5.db")
                copiar_plantilla(PLANTILLA_V5, ruta)
                c = mig.conectar_economico(ruta)
                try:
                    c.execute(ddl)
                    self.assertFalse(mig.verificar_esquema_v5(c).ok)
                    with self.assertRaises(db_setup.EsquemaV5Invalido):
                        db_setup.aplicar_esquema(c)
                finally:
                    c.close()


class TestHallazgoH4(BaseV5):
    def test_h4_insert_directo_max_mas_uno_vs_id_arbitrario(self):
        vid = self.nacer(self.identidad(), "6.86", "alta_actual")
        max_id = self.c.execute("SELECT MAX(registro_id) FROM ingesta_observaciones").fetchone()[0]
        with self.assertRaises(sqlite3.IntegrityError):
            self.proc(vid, registro_id=max_id + 100)
        self.proc(vid, registro_id=max_id + 1)
        nuevo_max = self.c.execute("SELECT MAX(registro_id) FROM ingesta_observaciones").fetchone()[0]
        self.assertEqual(nuevo_max, max_id + 1)


if __name__ == "__main__":
    unittest.main(verbosity=2)
