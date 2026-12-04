"""Pruebas de Fase C económica v5 (C-01..C-09) sobre copias temporales.

Cubre decimal_economico, adaptador_bcb, almacen_economico y persistencia_economica,
más la auditoría estática de los cuatro módulos. Cada prueba que usa SQLite crea su
propia base con el db_setup.py real y la migra con db_migracion_economica.py dentro
de un tempfile.TemporaryDirectory: nunca toca una base del directorio de trabajo.

Ejecutar:
    python -W error -m unittest -v test_fase_c_economica_v5
"""

import ast
import errno
import hashlib
import io
import json
import os
import re
import sqlite3
import tempfile
import tokenize
import unittest
from dataclasses import replace
from datetime import date, datetime, timedelta
from decimal import Decimal
from unittest import mock

import adaptador_bcb as ab
import almacen_economico as ae
import db_migracion_economica as mig
import db_setup
import decimal_economico as de
import persistencia_economica as pe

UTC = "2026-12-02T10:00:00Z"
URL_BCB = ab.URL_ALLOWLIST
FECHA_1 = "2026-11-02"
FECHA_2 = "2026-11-03"


# ---------------------------------------------------------------- utilidades
def json_bcb(pares, variable=ab.VARIABLE_ESPERADA, unidad=ab.UNIDAD_ESPERADA):
    """JSON del BCB conservando los tokens numéricos exactamente como se entregan."""
    datos = []
    for fecha, token in pares:
        if not isinstance(token, str):
            token = json.dumps(token, separators=(",", ":"))
        datos.append('{"Fecha":%s,"Valor":%s}' % (json.dumps(fecha), token))
    return (
        '{"variable":%s,"unidad":%s,"datos":[%s]}'
        % (json.dumps(variable), json.dumps(unidad), ",".join(datos))
    ).encode("utf-8")


def hacer_metadatos(raw, **over):
    base = dict(
        uuid_captura="cap-test",
        url_solicitada=URL_BCB,
        url_final=URL_BCB,
        cadena_redirecciones=(),
        metodo_http="GET",
        http_status=200,
        content_type="application/json; charset=utf-8",
        capturada_en_utc=UTC,
        tamano_bytes=len(raw),
        sha256_bytes=hashlib.sha256(bytes(raw)).hexdigest(),
    )
    base.update(over)
    return ab.MetadatosCaptura(**base)


def decimal_con_tupla(tupla):
    """Decimal cuyo as_tuple() devuelve exactamente `tupla` (prueba de contrato)."""
    class _DecimalForzado(Decimal):
        def as_tuple(self):
            return tupla

    return _DecimalForzado("0")


def error_sqlite(codigo, mensaje="error SQLite simulado"):
    exc = sqlite3.OperationalError(mensaje)
    exc.sqlite_errorcode = codigo
    return exc


def archivos_bajo(raiz):
    """{ruta_relativa: bytes} de todo el árbol; sirve para probar solo lectura."""
    salida = {}
    for dirpath, dirnames, filenames in os.walk(raiz):
        dirnames.sort()
        for nombre in sorted(filenames):
            ruta = os.path.join(dirpath, nombre)
            with open(ruta, "rb") as f:
                salida[os.path.relpath(ruta, raiz)] = f.read()
    return salida


class BaseEconomica(unittest.TestCase):
    """Base v5 real creada con db_setup + db_migracion_economica en un temporal."""

    def setUp(self):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.tmp = td.name
        self.db_path = os.path.join(self.tmp, "diamante.db")
        self.raiz = os.path.join(self.tmp, "almacen")
        os.mkdir(self.raiz, 0o700)

        conn = sqlite3.connect(self.db_path)
        try:
            db_setup.aplicar_esquema(conn)
        finally:
            conn.close()
        resultado = mig.migrar_v4_a_v5(self.db_path)
        self.assertEqual(resultado["estado"], "migrada")

    def conectar(self):
        conn = mig.conectar_economico(self.db_path)
        self.addCleanup(conn.close)
        return conn

    def persistir(self, pares, uuid_captura, **metadatos_extra):
        raw = json_bcb(pares)
        metadatos = hacer_metadatos(raw, uuid_captura=uuid_captura, **metadatos_extra)
        return pe.persistir_captura_bcb(
            self.db_path, self.raiz, raw, metadatos, reloj=lambda: UTC
        )

    def version_por_valor(self, conn, valor):
        return conn.execute(
            "SELECT * FROM versiones_observacion WHERE valor_decimal_texto = ? "
            "ORDER BY version_observacion_id",
            (valor,),
        ).fetchone()


# ============================================================================
# C-01 + C-08: decimal_economico
# ============================================================================
class TestDecimalEconomico(unittest.TestCase):
    def canonico(self, texto):
        return de.decimal_a_texto_canonico(Decimal(texto))

    def test_usa_as_tuple_y_no_el_texto_del_decimal(self):
        class DecimalQueMiente(Decimal):
            def as_tuple(self):
                return (0, (6, 9, 6), -2)

        # El texto dice 999999, pero el contrato debe leer la tupla.
        self.assertEqual(
            de.decimal_a_texto_canonico(DecimalQueMiente("999999")),
            ("6.96", "positivo", 2),
        )

    def test_canonicalizacion_y_escala_fuente(self):
        casos = [
            ("6.96", ("6.96", "positivo", 2)),
            ("6.960", ("6.96", "positivo", 3)),
            ("6.9600", ("6.96", "positivo", 4)),
            ("0.000123", ("0.000123", "positivo", 6)),
            ("12.000", ("12", "positivo", 3)),
            ("100", ("100", "positivo", 0)),
            ("1E+3", ("1000", "positivo", -3)),
            ("-1.50", ("-1.5", "negativo", 2)),
            ("-0", ("0", "cero", 0)),
            ("0.00", ("0", "cero", 2)),
        ]
        for texto, esperado in casos:
            with self.subTest(texto=texto):
                self.assertEqual(self.canonico(texto), esperado)

    def test_ceros_con_exponentes_extremos(self):
        for texto, escala in (
            ("0E-999999999999999999", 999999999999999999),
            ("0E+999999999999999999", -999999999999999999),
        ):
            with self.subTest(texto=texto):
                valor, estado, escala_real = self.canonico(texto)
                self.assertEqual((valor, estado), ("0", "cero"))
                self.assertEqual(escala_real, escala)
                self.assertIs(type(escala_real), int)
        # El cero no pasa por la ventana de exponente ajustado.
        self.assertEqual(
            de.decimal_a_texto_canonico(decimal_con_tupla((0, (0,) * 38, -100))),
            ("0", "cero", 100),
        )
        with self.assertRaises(de.ErrorDecimalFueraDeLimites):
            de.decimal_a_texto_canonico(decimal_con_tupla((0, (0,) * 39, 0)))

    def test_38_digitos_y_exponente_ajustado(self):
        texto_38 = "1." + "1" * 37
        self.assertEqual(len(Decimal(texto_38).as_tuple().digits), 38)
        self.assertEqual(
            self.canonico(texto_38),
            (texto_38, "positivo", 37),
        )
        with self.assertRaises(de.ErrorDecimalFueraDeLimites):
            self.canonico("1." + "1" * 38)  # 39 dígitos

        self.assertEqual(self.canonico("1E+18")[0], "1" + "0" * 18)
        self.assertEqual(self.canonico("9.99E+18")[0], "9990000000000000000")
        self.assertEqual(self.canonico("1E-18")[0], "0." + "0" * 17 + "1")
        self.assertEqual(self.canonico("9.99E-18")[0], "0." + "0" * 17 + "999")
        for texto in ("1E+19", "1E-19", "1" + "0" * 38):
            with self.subTest(texto=texto):
                with self.assertRaises(de.ErrorDecimalFueraDeLimites):
                    self.canonico(texto)

    def test_escala_fuente_limites_int64(self):
        # escala_fuente = -exponente; se fuerza la tupla para cruzar el rango
        # que el constructor de Decimal ya limita.
        maximo = de.SQLITE_INT64_MAX
        minimo = de.SQLITE_INT64_MIN
        for exponente, escala in (
            (maximo, -maximo),
            (minimo + 1, maximo),
            (-maximo, maximo),
            (2**63, minimo),
        ):
            with self.subTest(exponente=exponente):
                valor, estado, escala_real = de.decimal_a_texto_canonico(
                    decimal_con_tupla((0, (0,), exponente))
                )
                self.assertEqual((valor, estado, escala_real), ("0", "cero", escala))
                self.assertIs(type(escala_real), int)

        for exponente in (minimo, -(2**63), 2**63 + 1, -(2**63) - 1):
            with self.subTest(exponente=exponente):
                with self.assertRaises(de.ErrorDecimalFueraDeLimites):
                    de.decimal_a_texto_canonico(
                        decimal_con_tupla((0, (1,), exponente))
                    )

    def test_rechazo_float_nan_infinity_y_tipos(self):
        for valor in (1.0, 0.0, True, 1, "6.96", None, object()):
            with self.subTest(valor=type(valor).__name__):
                with self.assertRaises(de.ErrorTipoDecimalInvalido):
                    de.decimal_a_texto_canonico(valor)
        for texto in ("NaN", "sNaN", "NaN123", "Infinity", "-Infinity", "Inf"):
            with self.subTest(texto=texto):
                with self.assertRaises(de.ErrorDecimalNoFinito):
                    self.canonico(texto)

    def test_validar_fecha_referencia(self):
        self.assertEqual(de.validar_fecha_referencia("2024-02-29"), "2024-02-29")
        for texto in (
            "2023-02-29",
            "2026-02-30",
            "2026-2-03",
            " 2026-02-03",
            "2026-02-03\n",
            "٢٠٢٦-٠٢-٠٣",
            "2026-W05-1",
            "20260203",
            None,
            20260203,
        ):
            with self.subTest(texto=texto):
                with self.assertRaises(de.ErrorFechaInvalida):
                    de.validar_fecha_referencia(texto)


# ============================================================================
# C-04 + C-07: adaptador_bcb
# ============================================================================
class TestAdaptadorBCB(unittest.TestCase):
    def test_frontera_metadatos_no_exige_respuesta_exitosa(self):
        raw = json_bcb([(FECHA_1, "6.96")])
        meta = hacer_metadatos(raw)
        self.assertIsNone(ab.validar_metadatos_captura(raw, meta))

        # Esta capa solo valida coherencia de metadatos: todavía no exige 200,
        # content type JSON ni host autorizado en la URL final.
        meta_no_exitosa = replace(
            meta,
            http_status=404,
            content_type=None,
            url_final="http://otro.example/x",
            cadena_redirecciones=("http://otro.example/y",),
        )
        self.assertIsNone(ab.validar_metadatos_captura(raw, meta_no_exitosa))

    def test_frontera_metadatos_rechazos(self):
        raw = json_bcb([(FECHA_1, "6.96")])
        meta = hacer_metadatos(raw)

        def malo(**cambios):
            with self.assertRaises(ab.ErrorMetadatosCapturaInvalidos):
                ab.validar_metadatos_captura(raw, replace(meta, **cambios))

        malo(uuid_captura="   ")
        malo(uuid_captura=5)
        malo(capturada_en_utc="2026-12-01T10:00:00+00:00")
        malo(capturada_en_utc="2026-13-01T10:00:00Z")
        malo(capturada_en_utc=UTC + "\n")
        malo(metodo_http="POST")
        malo(http_status=True)
        malo(http_status=99)
        malo(http_status=600)
        malo(content_type=5)
        malo(url_solicitada=URL_BCB + "&serie=tipo_de_cambio")
        malo(url_solicitada=URL_BCB + "#fragmento")
        malo(url_solicitada=URL_BCB.replace("https://", "HTTPS://", 1))
        malo(url_solicitada=URL_BCB.replace("www.bcb.gob.bo", "u:p@www.bcb.gob.bo"))
        malo(url_final="ftp://x/y")
        malo(url_final="https:///sin-host")
        malo(cadena_redirecciones=["https://www.bcb.gob.bo/x"])
        malo(cadena_redirecciones=("javascript:1",))
        malo(tamano_bytes=len(raw) + 1)
        malo(tamano_bytes=True)
        malo(sha256_bytes="0" * 64)
        malo(sha256_bytes=meta.sha256_bytes.upper())
        malo(sha256_bytes=meta.sha256_bytes + "\n")

        with self.assertRaises(ab.ErrorMetadatosCapturaInvalidos):
            ab.validar_metadatos_captura("texto", meta)
        with self.assertRaises(ab.ErrorMetadatosCapturaInvalidos):
            ab.validar_metadatos_captura(raw, {"a": 1})
        with self.assertRaises(ab.ErrorMetadatosCapturaInvalidos):
            ab.validar_metadatos_captura(raw + b" ", meta)

    def test_frontera_custodia_previa_offline(self):
        """Los bytes ya custodiados son la única entrada; no hay red en el parseo."""
        raw = json_bcb([(FECHA_1, "6.960"), (FECHA_2, "6.90")])
        with tempfile.TemporaryDirectory() as tmp:
            ruta = os.path.join(tmp, "captura.json")
            with open(ruta, "wb") as f:
                f.write(raw)
            with open(ruta, "rb") as f:
                custodiado = f.read()

        resultado = ab.adaptar_json_bcb(custodiado, hacer_metadatos(custodiado))
        self.assertEqual(resultado.filas_recibidas, 2)
        self.assertEqual(
            [o.valor_lexico for o in resultado.observaciones], ["6.960", "6.90"]
        )

        # Si los bytes custodiados no corresponden a la evidencia declarada,
        # la frontera de metadatos los rechaza antes de parsear.
        with self.assertRaises(ab.ErrorMetadatosCapturaInvalidos):
            ab.adaptar_json_bcb(custodiado + b"\n", hacer_metadatos(custodiado))

    def test_frontera_respuesta_bcb_exitosa(self):
        raw = json_bcb([(FECHA_1, "6.96")])
        meta = hacer_metadatos(raw)
        self.assertIsNone(ab.validar_respuesta_bcb_exitosa(raw, meta))

        for cadena in (
            ("http://www.bcb.gob.bo/x",),
            ("https://evil.example/x",),
            ("https://www.bcb.gob.bo:8443/x",),
        ):
            with self.subTest(cadena=cadena):
                with self.assertRaises(ab.ErrorRedireccionNoAutorizada):
                    ab.validar_respuesta_bcb_exitosa(
                        raw, replace(meta, cadena_redirecciones=cadena)
                    )
        ab.validar_respuesta_bcb_exitosa(
            raw,
            replace(
                meta,
                cadena_redirecciones=("https://www.bcb.gob.bo/otra-ruta",),
            ),
        )

        with self.assertRaises(ab.ErrorRedireccionNoAutorizada):
            ab.validar_respuesta_bcb_exitosa(
                raw, replace(meta, url_final="https://www.bcb.gob.bo/otra")
            )
        for status in (204, 404, 503):
            with self.subTest(status=status):
                with self.assertRaises(ab.ErrorRespuestaHTTPNoAceptada):
                    ab.validar_respuesta_bcb_exitosa(
                        raw, replace(meta, http_status=status)
                    )
        for content_type in (None, "text/html", "application/jsonx", ""):
            with self.subTest(content_type=content_type):
                with self.assertRaises(ab.ErrorRespuestaHTTPNoAceptada):
                    ab.validar_respuesta_bcb_exitosa(
                        raw, replace(meta, content_type=content_type)
                    )
        ab.validar_respuesta_bcb_exitosa(
            raw, replace(meta, content_type=" Application/JSON ;x=1")
        )
        with self.assertRaises(ab.ErrorRespuestaHTTPNoAceptada):
            ab.validar_respuesta_bcb_exitosa(b"", meta)
        with self.assertRaises(ab.ErrorRespuestaHTTPNoAceptada):
            ab.validar_respuesta_bcb_exitosa(
                b" " * (ab.MAX_BYTES_ARTEFACTO + 1), meta
            )

    def test_max_bytes_artefacto(self):
        self.assertEqual(ab.MAX_BYTES_ARTEFACTO, 5 * 1024 * 1024)
        raw_max = b"x" * ab.MAX_BYTES_ARTEFACTO
        meta_max = hacer_metadatos(raw_max)
        self.assertIsNone(ab.validar_metadatos_captura(raw_max, meta_max))

        raw_grande = b"x" * (ab.MAX_BYTES_ARTEFACTO + 1)
        meta_grande = hacer_metadatos(raw_grande)
        self.assertEqual(meta_grande.tamano_bytes, ab.MAX_BYTES_ARTEFACTO + 1)
        with self.assertRaises(ab.ErrorMetadatosCapturaInvalidos):
            ab.validar_metadatos_captura(raw_grande, meta_grande)

    def test_adaptacion_json_completa_y_constantes(self):
        raw = json_bcb(
            [
                (FECHA_1, "6.96"),
                (FECHA_2, "6.960"),
                ("2026-11-06", "9.5"),
            ]
        )
        r = ab.adaptar_json_bcb(raw, hacer_metadatos(raw))
        self.assertEqual(
            (r.fuente, r.recurso, r.codigo_fuente),
            ("BCB", "grafico_evolutivo", "tipo_de_cambio"),
        )
        self.assertEqual(r.nombre_fuente, ab.VARIABLE_ESPERADA)
        self.assertEqual(r.unidad_fuente, ab.UNIDAD_ESPERADA)
        self.assertEqual(r.version_adaptador, ab.VERSION_ADAPTADOR)
        self.assertEqual(r.actor_automatico, ab.ACTOR_AUTOMATICO)
        self.assertTrue(r.actor_automatico.startswith("adaptador:bcb_grafico_evolutivo/"))
        self.assertEqual(r.cobertura, "cobertura_no_demostrada")
        self.assertEqual(r.metodologia_estado, "pendiente_verificacion")
        self.assertEqual(
            (r.fecha_minima, r.fecha_maxima, r.filas_recibidas),
            (FECHA_1, "2026-11-06", 3),
        )
        self.assertEqual(
            [o.valor_decimal_texto for o in r.observaciones], ["6.96", "6.96", "9.5"]
        )
        self.assertEqual(
            [o.valor_lexico for o in r.observaciones], ["6.96", "6.960", "9.5"]
        )
        self.assertEqual([o.escala_fuente for o in r.observaciones], [2, 3, 1])
        self.assertEqual(r.observaciones[0].localizador, "json_index=0")
        self.assertIsInstance(r.observaciones[0].valor_decimal, Decimal)
        self.assertEqual(
            [a.codigo for a in r.advertencias],
            ["valor_repetido", "hueco_temporal", "variacion_lexica"],
        )
        self.assertEqual(r.advertencias[0].detalle["cantidad"], 1)
        self.assertEqual(
            r.advertencias[1].detalle["ejemplos"][0],
            {"desde": FECHA_2, "hasta": "2026-11-06", "dias_faltantes": 2},
        )

    def test_json_rechaza_fechas_duplicadas(self):
        raw = json_bcb([(FECHA_1, "6.96"), (FECHA_1, "6.97")])
        with self.assertRaises(ab.ErrorDominioEconomico):
            ab.adaptar_json_bcb(raw, hacer_metadatos(raw))

    def test_json_rechaza_valor_no_positivo(self):
        for token in ("0", "0.0", "-0", "-0.00", "-6.96"):
            with self.subTest(token=token):
                raw = json_bcb([(FECHA_1, token)])
                with self.assertRaises(ab.ErrorDominioEconomico):
                    ab.adaptar_json_bcb(raw, hacer_metadatos(raw))

    def test_json_rechaza_tokens_invalidos_y_constantes(self):
        for token in ("NaN", "Infinity", "-Infinity"):
            with self.subTest(token=token):
                raw = json_bcb([(FECHA_1, token)])
                with self.assertRaises(ab.ErrorParseoJSONEconomico):
                    ab.adaptar_json_bcb(raw, hacer_metadatos(raw))

        token_largo = "6." + "9" * (ab.MAX_LONGITUD_TOKEN_NUMERICO + 1)
        raw = json_bcb([(FECHA_1, token_largo)])
        with self.assertRaises(ab.ErrorParseoJSONEconomico):
            ab.adaptar_json_bcb(raw, hacer_metadatos(raw))

        raw = json_bcb([(FECHA_1, "1e30")])
        with self.assertRaises(ab.ErrorValorAdaptador):
            ab.adaptar_json_bcb(raw, hacer_metadatos(raw))

        for valor in (True, False, None, "6.96", [6.96], {"v": 6.96}):
            with self.subTest(valor=valor):
                raw = json.dumps(
                    {
                        "variable": ab.VARIABLE_ESPERADA,
                        "unidad": ab.UNIDAD_ESPERADA,
                        "datos": [{"Fecha": FECHA_1, "Valor": valor}],
                    }
                ).encode("utf-8")
                with self.assertRaises(ab.ErrorContratoJSONEconomico):
                    ab.adaptar_json_bcb(raw, hacer_metadatos(raw))

    def test_json_rechaza_contrato_y_json_malformado(self):
        malos = [
            b"\xff\xfe",
            b"{",
            b"[1]",
            b'{"variable":"a","variable":"b","unidad":"c","datos":[]}',
            b'{"variable":"Tipo de cambio","unidad":"x","datos":[]}',
            json.dumps(
                {
                    "variable": ab.VARIABLE_ESPERADA,
                    "unidad": ab.UNIDAD_ESPERADA,
                    "datos": [{"Fecha": FECHA_1}],
                }
            ).encode(),
            json.dumps(
                {
                    "variable": ab.VARIABLE_ESPERADA,
                    "unidad": ab.UNIDAD_ESPERADA,
                    "datos": [{"Fecha": FECHA_1, "Valor": 1, "extra": 1}],
                }
            ).encode(),
        ]
        for raw in malos:
            with self.subTest(raw=raw[:40]):
                with self.assertRaises(
                    (ab.ErrorParseoJSONEconomico, ab.ErrorContratoJSONEconomico)
                ):
                    ab.adaptar_json_bcb(raw, hacer_metadatos(raw))

    def test_max_filas_datos_json(self):
        self.assertEqual(ab.MAX_FILAS_DATOS, 50_000)
        fechas = [
            ((date(2000, 1, 1) + timedelta(days=i)).isoformat(), "6.96")
            for i in range(ab.MAX_FILAS_DATOS)
        ]
        raw = json_bcb(fechas)
        self.assertLessEqual(len(raw), ab.MAX_BYTES_ARTEFACTO)
        r = ab.adaptar_json_bcb(raw, hacer_metadatos(raw))
        self.assertEqual(r.filas_recibidas, ab.MAX_FILAS_DATOS)

        raw_extra = json_bcb(fechas + [("2136-12-01", "6.96")])
        with self.assertRaises(ab.ErrorContratoJSONEconomico):
            ab.adaptar_json_bcb(raw_extra, hacer_metadatos(raw_extra))

    def test_csv_offline_y_comparacion(self):
        raw_json = json_bcb(
            [(FECHA_1, "6.96"), (FECHA_2, "6.960"), ("2026-11-06", "9.5")]
        )
        resultado = ab.adaptar_json_bcb(raw_json, hacer_metadatos(raw_json))
        csv_bytes = (
            "\ufeffFecha;Valor\r\n"
            "2026-11-02;6.96\r\n"
            "2026-11-03;6.96\r\n"
            "2026-11-06;9.50\r\n"
        ).encode("utf-8")
        obs_csv = ab.parsear_csv_bcb_auxiliar(csv_bytes)
        self.assertEqual([o.valor_decimal_texto for o in obs_csv], ["6.96", "6.96", "9.5"])
        self.assertEqual(obs_csv[0].localizador, "csv_row=0")
        self.assertEqual(obs_csv[2].escala_fuente, 2)

        comparacion = ab.comparar_json_vs_csv_offline(resultado, obs_csv)
        self.assertTrue(comparacion["coincide_contenido"])
        self.assertEqual(comparacion["solo_en_json"], ())
        self.assertEqual(comparacion["solo_en_csv"], ())
        self.assertEqual(comparacion["diferencias_valor"], ())
        self.assertEqual(
            [d["fecha"] for d in comparacion["diferencias_lexicas"]],
            [FECHA_2, "2026-11-06"],
        )
        # El comparador no muta el resultado.
        self.assertEqual(resultado.filas_recibidas, 3)

        csv_distinto = ab.parsear_csv_bcb_auxiliar(
            b"Fecha;Valor\n2026-11-02;6.97\n2026-11-09;1\n"
        )
        comparacion = ab.comparar_json_vs_csv_offline(resultado, csv_distinto)
        self.assertFalse(comparacion["coincide_contenido"])
        self.assertEqual(comparacion["solo_en_json"], (FECHA_2, "2026-11-06"))
        self.assertEqual(comparacion["solo_en_csv"], ("2026-11-09",))
        self.assertEqual(
            comparacion["diferencias_valor"],
            ({"fecha": FECHA_1, "json": "6.96", "csv": "6.97"},),
        )

    def test_csv_rechazos(self):
        malos = [
            b"",
            b"\xff",
            b"Fecha,Valor\n2026-11-02,6.96\n",
            b"Valor;Fecha\n",
            b"Fecha;Valor\n",
            b"Fecha;Valor\n2026-11-02;6.96;x\n",
            b"Fecha;Valor\n2026-11-02\n",
            b"Fecha;Valor\n2026-11-02;6,96\n",
            b"Fecha;Valor\n2026-11-02; 6.96\n",
            b"Fecha;Valor\n2026-11-02;6.96 \n",
            b"Fecha;Valor\n2026-11-02;6e0\n",
            b"Fecha;Valor\n2026-11-02;1_0\n",
            b"Fecha;Valor\n2026-11-02;06.96\n",
            b"Fecha;Valor\n2026-11-02;0\n",
            b"Fecha;Valor\n2026-11-02;-1\n",
            b"Fecha;Valor\n2026-11-02;-0\n",
            b"Fecha;Valor\n2026-02-30;1\n",
            b"Fecha;Valor\n2026-11-02;1\n2026-11-02;2\n",
            b"Fecha;Valor\n2026-11-02;1\n\n",
            ("Fecha;Valor\n2026-11-02;" + "1" * 39 + "\n").encode(),
            ("Fecha;Valor\n2026-11-02;1." + "1" * 70 + "\n").encode(),
        ]
        for raw in malos:
            with self.subTest(raw=raw[:50]):
                with self.assertRaises(ab.ErrorParseoCSVEconomico):
                    ab.parsear_csv_bcb_auxiliar(raw)
        with self.assertRaises(ab.ErrorParseoCSVEconomico):
            ab.parsear_csv_bcb_auxiliar("Fecha;Valor\n")

    def test_csv_max_filas_datos(self):
        filas = [
            "%s;6.96" % (date(2000, 1, 1) + timedelta(days=i)).isoformat()
            for i in range(ab.MAX_FILAS_DATOS + 1)
        ]
        raw = ("Fecha;Valor\n" + "\n".join(filas) + "\n").encode("utf-8")
        self.assertLessEqual(len(raw), ab.MAX_BYTES_ARTEFACTO)
        with self.assertRaises(ab.ErrorParseoCSVEconomico):
            ab.parsear_csv_bcb_auxiliar(raw)


# ============================================================================
# C-03 + C-09: almacen_economico
# ============================================================================
class TestAlmacenEconomico(unittest.TestCase):
    def setUp(self):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.tmp = td.name
        self.raiz = os.path.join(self.tmp, "almacen")
        os.mkdir(self.raiz, 0o700)
        self.raw = b'{"variable":"Tipo de cambio","datos":[]}'
        self.sha = hashlib.sha256(self.raw).hexdigest()

    def test_escritura_atomica_seis_pasos_y_temporal_mismo_directorio(self):
        destino = os.path.join(self.raiz, "original.json")
        eventos = []
        real_fsync = ae.os.fsync
        real_replace = ae.os.replace

        def fsync_espia(fd):
            eventos.append(("fsync", fd))
            return real_fsync(fd)

        def replace_espia(src, dst):
            eventos.append(("replace", os.fspath(src), os.fspath(dst)))
            return real_replace(src, dst)

        with mock.patch.object(ae.os, "fsync", fsync_espia), mock.patch.object(
            ae.os, "replace", replace_espia
        ):
            res = ae.guardar_artefacto_atomico(destino, self.raw, self.sha)

        self.assertFalse(res.ya_existia)
        self.assertTrue(res.directorio_sincronizado)
        self.assertEqual(res.ruta, destino)
        self.assertEqual(res.sha256, self.sha)
        self.assertEqual(res.tamano_bytes, len(self.raw))

        # Verificar orden: fsync(archivo) -> replace -> fsync(directorio)
        pasos = [e[0] for e in eventos]
        self.assertEqual(pasos.count("fsync"), 2)
        self.assertEqual(pasos.count("replace"), 1)
        idx_fsync1 = pasos.index("fsync")
        idx_replace = pasos.index("replace")
        idx_fsync2 = pasos.index("fsync", idx_replace + 1)
        self.assertLess(idx_fsync1, idx_replace)
        self.assertLess(idx_replace, idx_fsync2)

        # El temporal vivía en el MISMO directorio (comprobar patrón)
        replace_args = [e for e in eventos if e[0] == "replace"][0]
        src, dst = replace_args[1], replace_args[2]
        self.assertEqual(os.path.dirname(src), os.path.dirname(dst))
        self.assertTrue(os.path.basename(src).startswith(".tmp_"))
        self.assertTrue(os.path.basename(src).endswith(".part"))

    def test_limpieza_temporal_si_falla_antes_de_replace(self):
        destino = os.path.join(self.raiz, "fallo.json")
        real_fsync = ae.os.fsync

        def fsync_falla(fd):
            raise OSError("simulado")

        with mock.patch.object(ae.os, "fsync", fsync_falla):
            with self.assertRaises(ae.ErrorDurabilidadAlmacen):
                ae.guardar_artefacto_atomico(destino, self.raw, self.sha)

        # No debe quedar ningún .tmp_*.part
        for nombre in os.listdir(self.raiz):
            self.assertFalse(
                ae._RE_TEMPORAL.fullmatch(nombre),
                f"temporal residual: {nombre}",
            )

    def test_fsync_archivo_nunca_tolera_oserror(self):
        destino = os.path.join(self.raiz, "archivo.json")
        real_fsync = ae.os.fsync

        def fsync_falla(fd):
            raise OSError(errno.EIO, "disco roto")

        with mock.patch.object(ae.os, "fsync", fsync_falla):
            with self.assertRaises(ae.ErrorDurabilidadAlmacen):
                ae.guardar_artefacto_atomico(destino, self.raw, self.sha)

    def test_fsync_directorio_tolera_enotsup_eopnotsupp(self):
        destino = os.path.join(self.raiz, "dir.json")
        real_fsync = ae.os.fsync
        real_open = ae.os.open

        def open_falla(*args, **kwargs):
            if kwargs.get(ae._O_DIRECTORY, 0) or args[1] & getattr(ae.os, "O_DIRECTORY", 0):
                # Simular open del directorio
                return real_open(*args, **kwargs)
            return real_open(*args, **kwargs)

        def fsync_fd(fd):
            # Verificar si es un directorio comprobando el fd
            try:
                st = ae.os.fstat(fd)
            except OSError:
                return real_fsync(fd)
            if not ae.stat.S_ISDIR(st.st_mode):
                return real_fsync(fd)
            raise OSError(errno.ENOTSUP, "no soportado")

        with mock.patch.object(ae.os, "fsync", fsync_fd):
            res = ae.guardar_artefacto_atomico(destino, self.raw, self.sha)
        self.assertFalse(res.directorio_sincronizado)

        # EOPNOTSUPP también tolerado
        def fsync_fd2(fd):
            try:
                st = ae.os.fstat(fd)
            except OSError:
                return real_fsync(fd)
            if not ae.stat.S_ISDIR(st.st_mode):
                return real_fsync(fd)
            raise OSError(errno.EOPNOTSUPP, "no soportado")

        with mock.patch.object(ae.os, "fsync", fsync_fd2):
            res = ae.guardar_artefacto_atomico(destino + "2", self.raw, self.sha)
        self.assertFalse(res.directorio_sincronizado)

    def test_fsync_directorio_aborta_en_otros_errno(self):
        destino = os.path.join(self.raiz, "dir_err.json")
        real_fsync = ae.os.fsync

        for code in (errno.EINVAL, errno.EBADF, errno.EACCES, errno.EIO):
            with self.subTest(errno=code):

                def fsync_fd(fd):
                    try:
                        st = ae.os.fstat(fd)
                    except OSError:
                        return real_fsync(fd)
                    if not ae.stat.S_ISDIR(st.st_mode):
                        return real_fsync(fd)
                    raise OSError(code, "fallo")

                with mock.patch.object(ae.os, "fsync", fsync_fd):
                    with self.assertRaises(ae.ErrorDurabilidadAlmacen):
                        ae.guardar_artefacto_atomico(destino + str(code), self.raw, self.sha)

    def test_idempotencia_si_destino_ya_existe_con_mismo_contenido(self):
        destino = os.path.join(self.raiz, "idem.json")
        res1 = ae.guardar_artefacto_atomico(destino, self.raw, self.sha)
        self.assertFalse(res1.ya_existia)
        res2 = ae.guardar_artefacto_atomico(destino, self.raw, self.sha)
        self.assertTrue(res2.ya_existia)
        self.assertTrue(res2.directorio_sincronizado)

    def test_error_si_destino_existe_con_contenido_distinto(self):
        destino = os.path.join(self.raiz, "distinto.json")
        ae.guardar_artefacto_atomico(destino, self.raw, self.sha)
        sha_otro = hashlib.sha256(b"otro").hexdigest()
        with self.assertRaises(ae.ErrorArtefactoExistente):
            ae.guardar_artefacto_atomico(destino, b"otro", sha_otro)

    def test_guardar_captura_economica_original_y_manifiesto(self):
        uuid_captura = "cap-123"
        nombre_archivo = "datos.json"
        contexto = {"url_solicitada": URL_BCB}
        art = ae.guardar_captura_economica(
            self.raiz,
            uuid_captura=uuid_captura,
            nombre_archivo=nombre_archivo,
            raw_bytes=self.raw,
            sha256_esperado=self.sha,
            contexto=contexto,
        )
        self.assertEqual(art.uuid_captura, uuid_captura)
        self.assertEqual(art.nombre_archivo, nombre_archivo)
        self.assertEqual(art.ruta_original, f"{uuid_captura}/{nombre_archivo}")
        self.assertEqual(art.ruta_manifiesto, f"{uuid_captura}/manifiesto.json")
        self.assertEqual(art.sha256, self.sha)
        self.assertEqual(art.tamano_bytes, len(self.raw))
        self.assertIsInstance(art.sha256_manifiesto, str)
        self.assertEqual(len(art.sha256_manifiesto), 64)

        # Verificar que ambos existen en disco
        orig = os.path.join(self.raiz, art.ruta_original)
        man = os.path.join(self.raiz, art.ruta_manifiesto)
        self.assertTrue(os.path.isfile(orig))
        self.assertTrue(os.path.isfile(man))
        with open(man, "rb") as f:
            mf = json.loads(f.read().decode("utf-8"))
        self.assertEqual(mf["uuid_captura"], uuid_captura)
        self.assertEqual(mf["nombre_archivo"], nombre_archivo)
        self.assertEqual(mf["sha256"], self.sha)
        self.assertEqual(mf["tamano_bytes"], len(self.raw))
        self.assertEqual(mf["url_solicitada"], URL_BCB)

    def test_manifiesto_reservado_no_puede_usarse_como_nombre_archivo(self):
        with self.assertRaises(ae.ErrorRutaAlmacen):
            ae.guardar_captura_economica(
                self.raiz,
                uuid_captura="x",
                nombre_archivo=ae.NOMBRE_MANIFIESTO,
                raw_bytes=self.raw,
                sha256_esperado=self.sha,
            )

    def test_verificar_captura_custodiada_exito_y_fallos(self):
        uuid_captura = "cap-verify"
        art = ae.guardar_captura_economica(
            self.raiz,
            uuid_captura=uuid_captura,
            nombre_archivo="a.json",
            raw_bytes=self.raw,
            sha256_esperado=self.sha,
        )
        # Éxito
        bytes_leidos = ae.leer_captura_custodiada(
            self.raiz,
            art.ruta_original,
            art.ruta_manifiesto,
            art.sha256,
            art.tamano_bytes,
        )
        self.assertEqual(bytes_leidos, self.raw)
        # Sin excepción
        ae.verificar_captura_custodiada(
            self.raiz, art.ruta_original, art.ruta_manifiesto, art.sha256, art.tamano_bytes
        )

        # Fallo: SHA distinto
        with self.assertRaises(ae.ErrorEvidenciaNoVerificable):
            ae.leer_captura_custodiada(
                self.raiz, art.ruta_original, art.ruta_manifiesto, "b" * 64, art.tamano_bytes
            )
        # Fallo: tamaño distinto
        with self.assertRaises(ae.ErrorEvidenciaNoVerificable):
            ae.leer_captura_custodiada(
                self.raiz, art.ruta_original, art.ruta_manifiesto, art.sha256, 999
            )
        # Fallo: manifiesto inconsistente
        man_path = os.path.join(self.raiz, art.ruta_manifiesto)
        with open(man_path, "wb") as f:
            f.write(b"{\"uuid_captura\":\"otro\"}")
        with self.assertRaises(ae.ErrorEvidenciaNoVerificable):
            ae.leer_captura_custodiada(
                self.raiz, art.ruta_original, art.ruta_manifiesto, art.sha256, art.tamano_bytes
            )

    def test_reconciliar_almacen_solo_lectura(self):
        uuid_captura = "cap-rec"
        art = ae.guardar_captura_economica(
            self.raiz,
            uuid_captura=uuid_captura,
            nombre_archivo="a.json",
            raw_bytes=self.raw,
            sha256_esperado=self.sha,
        )
        esperados = [ae.EntradaEsperada(art.ruta_original, art.ruta_manifiesto, art.sha256, art.tamano_bytes)]
        informe = ae.reconciliar_almacen(self.raiz, esperados)
        self.assertTrue(informe.ok)

        # Crear huérfano
        with open(os.path.join(self.raiz, uuid_captura, "huerfano.txt"), "wb") as f:
            f.write(b"x")
        informe = ae.reconciliar_almacen(self.raiz, esperados)
        self.assertEqual(informe.huerfanos, (f"{uuid_captura}/huerfano.txt",))

        # Temporal residual (patrón .tmp_<32hex>.part)
        tmp_name = f".tmp_{'a' * 32}.part"
        with open(os.path.join(self.raiz, uuid_captura, tmp_name), "wb") as f:
            f.write(b"t")
        informe = ae.reconciliar_almacen(self.raiz, esperados)
        self.assertEqual(informe.temporales_residuales, (f"{uuid_captura}/{tmp_name}",))

        # Falta archivo
        os.unlink(os.path.join(self.raiz, art.ruta_original))
        informe = ae.reconciliar_almacen(self.raiz, esperados)
        self.assertIn((art.ruta_original, "original"), informe.faltantes)

        # Hash distinto (mismo tamano, contenido diferente)
        tamano_original = art.tamano_bytes
        contenido_distinto = b"x" * tamano_original
        with open(os.path.join(self.raiz, art.ruta_original), "wb") as f:
            f.write(contenido_distinto)
        self.assertEqual(len(contenido_distinto), tamano_original)
        informe = ae.reconciliar_almacen(self.raiz, esperados)
        self.assertEqual(len(informe.hash_distinto), 1)
        self.assertEqual(informe.hash_distinto[0][1], art.sha256)

        # Reconciliación NUNCA borra nada
        self.assertTrue(os.path.isfile(os.path.join(self.raiz, art.ruta_manifiesto)))
        self.assertTrue(os.path.isfile(os.path.join(self.raiz, art.ruta_original)))

    # ------------------------------------------------------------ H-C-01: 0 bytes
    def test_custodia_cero_bytes_original_y_manifiesto(self):
        """H-C-01: Permitir custodia de 0 bytes (cuerpo vacío HTTP 400/500)."""
        raw_vacio = b""
        sha_vacio = hashlib.sha256(raw_vacio).hexdigest()
        uuid_captura = "cap-vacio"
        nombre_archivo = "vacio.json"

        # guardar_artefacto_atomico
        destino = os.path.join(self.raiz, nombre_archivo)
        res = ae.guardar_artefacto_atomico(destino, raw_vacio, sha_vacio)
        self.assertEqual(res.tamano_bytes, 0)
        self.assertEqual(res.sha256, sha_vacio)
        self.assertFalse(res.ya_existia)
        self.assertTrue(os.path.isfile(destino))
        with open(destino, "rb") as f:
            self.assertEqual(f.read(), b"")

        # guardar_captura_economica
        art = ae.guardar_captura_economica(
            self.raiz,
            uuid_captura=uuid_captura,
            nombre_archivo=nombre_archivo,
            raw_bytes=raw_vacio,
            sha256_esperado=sha_vacio,
        )
        self.assertEqual(art.tamano_bytes, 0)
        self.assertEqual(art.sha256, sha_vacio)
        orig = os.path.join(self.raiz, art.ruta_original)
        man = os.path.join(self.raiz, art.ruta_manifiesto)
        self.assertTrue(os.path.isfile(orig))
        self.assertTrue(os.path.isfile(man))
        with open(orig, "rb") as f:
            self.assertEqual(f.read(), b"")

        # verificar_captura_custodiada / leer_captura_custodiada
        ae.verificar_captura_custodiada(
            self.raiz, art.ruta_original, art.ruta_manifiesto, art.sha256, art.tamano_bytes
        )
        bytes_leidos = ae.leer_captura_custodiada(
            self.raiz, art.ruta_original, art.ruta_manifiesto, art.sha256, art.tamano_bytes
        )
        self.assertEqual(bytes_leidos, b"")

        # reconciliar_almacen - verificar que la entrada específica está OK
        # (no faltantes, hash_distinto, tamano_distinto para ESTA entrada)
        esperados = [ae.EntradaEsperada(art.ruta_original, art.ruta_manifiesto, art.sha256, art.tamano_bytes)]
        informe = ae.reconciliar_almacen(self.raiz, esperados)
        self.assertEqual(informe.faltantes, ())
        self.assertEqual(informe.hash_distinto, ())
        self.assertEqual(informe.tamano_distinto, ())
        self.assertEqual(informe.manifiestos_inconsistentes, ())
        self.assertEqual(informe.rutas_invalidas, ())
        self.assertEqual(informe.no_regulares, ())
        self.assertEqual(informe.ilegibles, ())

    # ------------------------------------------------------------ H-C-03: ErrorDurabilidadAlmacen
    def test_error_durabilidad_almacen_fsync_archivo(self):
        """H-C-03: ErrorDurabilidadAlmacen en fsync de archivo (EINVAL, EBADF, EACCES, EIO)."""
        for code in (errno.EINVAL, errno.EBADF, errno.EACCES, errno.EIO):
            with self.subTest(errno=code):
                destino = os.path.join(self.raiz, f"archivo_{code}.json")

                def fsync_falla(fd):
                    raise OSError(code, "fallo fsync")

                with mock.patch.object(ae.os, "fsync", fsync_falla):
                    with self.assertRaises(ae.ErrorDurabilidadAlmacen) as cm:
                        ae.guardar_artefacto_atomico(destino, self.raw, self.sha)
                    self.assertIn("archivo", str(cm.exception))

    def test_error_durabilidad_almacen_close_archivo(self):
        """H-C-03: ErrorDurabilidadAlmacen en close de archivo."""
        destino = os.path.join(self.raiz, "close_err.json")
        real_fdopen = ae.os.fdopen

        class _FakeFile:
            def __init__(self, real_f):
                self._f = real_f
            def write(self, b):
                return self._f.write(b)
            def flush(self):
                return self._f.flush()
            def fileno(self):
                return self._f.fileno()
            def close(self):
                self._f.close()
                raise OSError(errno.EIO, "error simulado en close")

        def fake_fdopen(fd, mode):
            rf = real_fdopen(fd, mode)
            return _FakeFile(rf)

        with mock.patch("almacen_economico.os.fdopen", side_effect=fake_fdopen):
            with self.assertRaises(ae.ErrorDurabilidadAlmacen) as cm:
                ae.guardar_artefacto_atomico(destino, self.raw, self.sha)
            self.assertIn("close", str(cm.exception))

    def test_error_durabilidad_almacen_fsync_directorio_errno(self):
        """H-C-03: ErrorDurabilidadAlmacen en fsync de directorio (EINVAL, EBADF, EACCES, EIO)."""
        for code in (errno.EINVAL, errno.EBADF, errno.EACCES, errno.EIO):
            with self.subTest(errno=code):
                destino = os.path.join(self.raiz, f"dir_{code}.json")
                real_fsync = ae.os.fsync

                def fsync_fd(fd):
                    try:
                        st = ae.os.fstat(fd)
                    except OSError:
                        return real_fsync(fd)
                    if not ae.stat.S_ISDIR(st.st_mode):
                        return real_fsync(fd)
                    raise OSError(code, "fallo dir")

                with mock.patch.object(ae.os, "fsync", fsync_fd):
                    with self.assertRaises(ae.ErrorDurabilidadAlmacen) as cm:
                        ae.guardar_artefacto_atomico(destino, self.raw, self.sha)
                    self.assertIn("directorio", str(cm.exception))
                    self.assertIn(f"errno={code}", str(cm.exception))

    def test_error_durabilidad_almacen_close_directorio(self):
        """H-C-03: ErrorDurabilidadAlmacen en close de directorio."""
        destino = os.path.join(self.raiz, "dir_close.json")
        real_close = ae.os.close
        real_open = ae.os.open

        def open_dir(*args, **kwargs):
            if kwargs.get(ae._O_DIRECTORY, 0) or args[1] & getattr(ae.os, "O_DIRECTORY", 0):
                fd = real_open(*args, **kwargs)
                return fd
            return real_open(*args, **kwargs)

        def close_falla(fd):
            try:
                st = ae.os.fstat(fd)
            except OSError:
                return real_close(fd)
            if not ae.stat.S_ISDIR(st.st_mode):
                return real_close(fd)
            raise OSError(errno.EIO, "fallo close dir")

        with mock.patch.object(ae.os, "open", open_dir), \
             mock.patch.object(ae.os, "close", close_falla):
            with self.assertRaises(ae.ErrorDurabilidadAlmacen) as cm:
                ae.guardar_artefacto_atomico(destino, self.raw, self.sha)
            self.assertIn("directorio", str(cm.exception))
            self.assertIn("close", str(cm.exception))

    def test_fsync_directorio_tolera_enotsup_eopnotsupp_solo_en_directorio(self):
        """H-C-03: Tolerancia de ENOTSUP/EOPNOTSUPP SOLO en fsync de directorio, no en archivo."""
        # ENOTSUP en directorio -> tolerado (sincronizado=False)
        destino = os.path.join(self.raiz, "dir_enotsup.json")
        real_fsync = ae.os.fsync

        def fsync_dir_enotsup(fd):
            try:
                st = ae.os.fstat(fd)
            except OSError:
                return real_fsync(fd)
            if not ae.stat.S_ISDIR(st.st_mode):
                return real_fsync(fd)
            raise OSError(errno.ENOTSUP, "no soportado")

        with mock.patch.object(ae.os, "fsync", fsync_dir_enotsup):
            res = ae.guardar_artefacto_atomico(destino, self.raw, self.sha)
        self.assertFalse(res.directorio_sincronizado)

        # ENOTSUP en archivo -> NO tolerado, lanza ErrorDurabilidadAlmacen
        destino2 = os.path.join(self.raiz, "archivo_enotsup.json")

        def fsync_file_enotsup(fd):
            try:
                st = ae.os.fstat(fd)
            except OSError:
                return real_fsync(fd)
            if ae.stat.S_ISDIR(st.st_mode):
                return real_fsync(fd)
            raise OSError(errno.ENOTSUP, "no soportado en archivo")

        with mock.patch.object(ae.os, "fsync", fsync_file_enotsup):
            with self.assertRaises(ae.ErrorDurabilidadAlmacen):
                ae.guardar_artefacto_atomico(destino2, self.raw, self.sha)


# ============================================================================
# C-02 + C-05 + C-06 + C-09: persistencia_economica
# ============================================================================
class TestPersistenciaEconomica(BaseEconomica):
    def test_asegurar_serie_bcb_v1_idempotente_y_estricta(self):
        conn = self.conectar()
        s1 = pe.asegurar_serie_bcb_v1(conn, reloj=lambda: UTC)
        s2 = pe.asegurar_serie_bcb_v1(conn, reloj=lambda: UTC)
        self.assertEqual(s1, s2)
        self.assertEqual(s1, 1)

        # Divergencia: cambiamos un campo de la serie y debe fallar
        # La conexión usa isolation_level=None (autocommit), así que el UPDATE es inmediato
        conn.execute("UPDATE series_economicas SET nombre_fuente = 'otro' WHERE serie_id = 1")
        conn2 = self.conectar()
        with self.assertRaises(pe.ErrorSerieDivergente) as cm:
            pe.asegurar_serie_bcb_v1(conn2, reloj=lambda: UTC)
        self.assertIn("nombre_fuente", str(cm.exception))

    def test_flujo_completo_custodia_parseo_persistencia_sqlite_v5(self):
        """Una captura JSON pasa por adaptador -> custodia en almacen -> transacción v5."""
        r = self.persistir(
            [(FECHA_1, "6.96"), (FECHA_2, "6.90")], "cap-1"
        )
        self.assertEqual(r.estado, "persistida")
        self.assertEqual(r.filas_recibidas, 2)
        self.assertEqual(r.filas_nuevas, 2)
        self.assertEqual(r.filas_con_cambio_o_conflicto, 0)
        self.assertEqual(r.filas_sin_cambios, 0)
        self.assertEqual(r.procedencias_registradas, 2)
        self.assertEqual(r.intentos, 1)

        # Verificar en disco
        orig = os.path.join(self.raiz, r.ruta_original)
        man = os.path.join(self.raiz, r.ruta_manifiesto)
        self.assertTrue(os.path.isfile(orig))
        self.assertTrue(os.path.isfile(man))

        # Verificar en BD
        conn = self.conectar()
        ing = conn.execute(
            "SELECT * FROM ingestas_economicas WHERE ingesta_id = ?", (r.ingesta_id,)
        ).fetchone()
        self.assertEqual(ing["estado"], "persistida")
        self.assertEqual(ing["filas_recibidas"], 2)
        self.assertEqual(ing["filas_nuevas"], 2)
        self.assertEqual(ing["filas_con_cambio_o_conflicto"], 0)
        self.assertEqual(ing["filas_sin_cambios"], 0)

        ids = conn.execute(
            "SELECT version_observacion_id, valor_decimal_texto, estado_seleccion, secuencia "
            "FROM versiones_observacion ORDER BY version_observacion_id"
        ).fetchall()
        self.assertEqual(len(ids), 2)
        self.assertEqual(ids[0]["valor_decimal_texto"], "6.96")
        self.assertEqual(ids[0]["estado_seleccion"], "actual")
        self.assertEqual(ids[0]["secuencia"], 1)
        self.assertEqual(ids[1]["valor_decimal_texto"], "6.9")
        self.assertEqual(ids[1]["estado_seleccion"], "actual")
        self.assertEqual(ids[1]["secuencia"], 1)

        proc = conn.execute(
            "SELECT localizador, valor_lexico, escala_fuente FROM ingesta_observaciones "
            "WHERE tipo_registro = 'procedencia_captura' ORDER BY registro_id"
        ).fetchall()
        self.assertEqual(len(proc), 2)
        self.assertEqual(proc[0]["localizador"], "json_index=0")
        self.assertEqual(proc[0]["valor_lexico"], "6.96")
        self.assertEqual(proc[0]["escala_fuente"], 2)

    def test_T1_alta_actual(self):
        """Fecha sin versiones -> nace 'actual' (alta_actual); filas_nuevas."""
        r = self.persistir([(FECHA_1, "6.96")], "cap-t1")
        self.assertEqual(r.filas_nuevas, 1)
        self.assertEqual(r.filas_con_cambio_o_conflicto, 0)
        self.assertEqual(r.filas_sin_cambios, 0)

        conn = self.conectar()
        vo = conn.execute(
            "SELECT estado_seleccion FROM versiones_observacion WHERE version_observacion_id = 1"
        ).fetchone()
        self.assertEqual(vo["estado_seleccion"], "actual")
        evt = conn.execute(
            "SELECT accion_seleccion, estado_anterior, estado_nuevo FROM ingesta_observaciones "
            "WHERE tipo_registro = 'evento_seleccion' AND version_observacion_id = 1"
        ).fetchone()
        self.assertEqual(evt["accion_seleccion"], "alta_actual")
        self.assertIsNone(evt["estado_anterior"])
        self.assertEqual(evt["estado_nuevo"], "actual")

    def test_T2_conflicto_pendiente(self):
        """Valor distinto del 'actual' y huella nueva -> nace 'pendiente_revision'
        (conflicto_pendiente); filas_con_cambio_o_conflicto."""
        self.persistir([(FECHA_1, "6.96")], "cap-t2-1")
        r = self.persistir([(FECHA_1, "6.97")], "cap-t2-2")
        self.assertEqual(r.filas_nuevas, 0)
        self.assertEqual(r.filas_con_cambio_o_conflicto, 1)
        self.assertEqual(r.filas_sin_cambios, 0)

        conn = self.conectar()
        vs = conn.execute(
            "SELECT version_observacion_id, valor_decimal_texto, estado_seleccion "
            "FROM versiones_observacion WHERE identidad_observacion_id = 1 ORDER BY version_observacion_id"
        ).fetchall()
        self.assertEqual(len(vs), 2)
        self.assertEqual(vs[0]["valor_decimal_texto"], "6.96")
        self.assertEqual(vs[0]["estado_seleccion"], "actual")
        self.assertEqual(vs[1]["valor_decimal_texto"], "6.97")
        self.assertEqual(vs[1]["estado_seleccion"], "pendiente_revision")

        evt = conn.execute(
            "SELECT accion_seleccion, estado_anterior, estado_nuevo FROM ingesta_observaciones "
            "WHERE tipo_registro = 'evento_seleccion' AND version_observacion_id = 2"
        ).fetchone()
        self.assertEqual(evt["accion_seleccion"], "conflicto_pendiente")
        self.assertIsNone(evt["estado_anterior"])
        self.assertEqual(evt["estado_nuevo"], "pendiente_revision")

    def test_T3_reaparicion_sustituida(self):
        """Reaparece una versión 'sustituida' -> pasa a 'pendiente_revision'
        (conflicto_pendiente); filas_con_cambio_o_conflicto."""
        # 1. alta 6.96
        self.persistir([(FECHA_1, "6.96")], "cap-t3-1")
        # 2. conflicto 6.97 -> pendiente_revision
        self.persistir([(FECHA_1, "6.97")], "cap-t3-2")
        # 3. promocionar 6.97 -> 6.96 queda sustituida
        conn = self.conectar()
        vid_697 = conn.execute(
            "SELECT version_observacion_id FROM versiones_observacion WHERE valor_decimal_texto = '6.97'"
        ).fetchone()["version_observacion_id"]
        mig.ejecutar_en_transaccion(
            conn,
            lambda c, ctx: mig.transicionar(
                c, ctx, vid_697, "promocion_manual", actor="manual:t", motivo="prueba"
            ),
        )
        conn.close()

        # 4. Reaparece 6.96 -> debe pasar a pendiente_revision (T3)
        r = self.persistir([(FECHA_1, "6.96")], "cap-t3-3")
        self.assertEqual(r.filas_con_cambio_o_conflicto, 1)
        self.assertEqual(r.filas_sin_cambios, 0)

        conn = self.conectar()
        v696 = conn.execute(
            "SELECT version_observacion_id, estado_seleccion FROM versiones_observacion "
            "WHERE valor_decimal_texto = '6.96'"
        ).fetchone()
        self.assertEqual(v696["estado_seleccion"], "pendiente_revision")

        evt = conn.execute(
            "SELECT accion_seleccion, estado_anterior, estado_nuevo FROM ingesta_observaciones "
            "WHERE tipo_registro = 'evento_seleccion' AND version_observacion_id = ?",
            (v696["version_observacion_id"],),
        ).fetchall()
        self.assertEqual(len(evt), 2)
        self.assertEqual(evt[1]["accion_seleccion"], "conflicto_pendiente")
        self.assertEqual(evt[1]["estado_anterior"], "sustituida")
        self.assertEqual(evt[1]["estado_nuevo"], "pendiente_revision")

    def test_descartada_nunca_se_reabre_automaticamente(self):
        """Reaparece una 'descartada' -> filas_sin_cambios (no se reabre)."""
        self.persistir([(FECHA_1, "6.96")], "cap-d1")
        self.persistir([(FECHA_1, "6.97")], "cap-d2")
        conn = self.conectar()
        vid_697 = conn.execute(
            "SELECT version_observacion_id FROM versiones_observacion WHERE valor_decimal_texto = '6.97'"
        ).fetchone()["version_observacion_id"]
        mig.ejecutar_en_transaccion(
            conn,
            lambda c, ctx: mig.transicionar(
                c, ctx, vid_697, "promocion_manual", actor="manual:t", motivo="prueba"
            ),
        )
        vid_696 = conn.execute(
            "SELECT version_observacion_id FROM versiones_observacion WHERE valor_decimal_texto = '6.96'"
        ).fetchone()["version_observacion_id"]
        mig.ejecutar_en_transaccion(
            conn,
            lambda c, ctx: mig.transicionar(
                c, ctx, vid_696, "descarte_manual", actor="manual:t", motivo="prueba"
            ),
        )
        conn.close()

        # Reaparece 6.96
        r = self.persistir([(FECHA_1, "6.96")], "cap-d3")
        self.assertEqual(r.filas_sin_cambios, 1)
        self.assertEqual(r.filas_con_cambio_o_conflicto, 0)
        self.assertEqual(r.filas_nuevas, 0)

        conn = self.conectar()
        v696 = conn.execute(
            "SELECT estado_seleccion FROM versiones_observacion WHERE version_observacion_id = ?",
            (vid_696,),
        ).fetchone()
        self.assertEqual(v696["estado_seleccion"], "descartada")

    def test_procedencia_captura_por_delta_valor_lexico_escala(self):
        """procedencia_captura solo se registra si cambia (valor_lexico, escala_fuente)."""
        r1 = self.persistir([(FECHA_1, "6.96")], "cap-p1")
        self.assertEqual(r1.procedencias_registradas, 1)

        # Mismo valor léxico y misma escala -> no inserta procedencia
        r2 = self.persistir([(FECHA_1, "6.96")], "cap-p2")
        self.assertEqual(r2.procedencias_registradas, 0)

        # Diferente valor léxico (6.960) -> inserta
        r3 = self.persistir([(FECHA_1, "6.960")], "cap-p3")
        self.assertEqual(r3.procedencias_registradas, 1)

        # Diferente escala (6.9600 escala 4) -> inserta
        r4 = self.persistir([(FECHA_1, "6.9600")], "cap-p4")
        self.assertEqual(r4.procedencias_registradas, 1)

        conn = self.conectar()
        proc = conn.execute(
            "SELECT valor_lexico, escala_fuente FROM ingesta_observaciones "
            "WHERE tipo_registro = 'procedencia_captura' ORDER BY registro_id"
        ).fetchall()
        self.assertEqual(len(proc), 3)
        self.assertEqual(proc[0]["valor_lexico"], "6.96")
        self.assertEqual(proc[0]["escala_fuente"], 2)
        self.assertEqual(proc[1]["valor_lexico"], "6.960")
        self.assertEqual(proc[1]["escala_fuente"], 3)
        self.assertEqual(proc[2]["valor_lexico"], "6.9600")
        self.assertEqual(proc[2]["escala_fuente"], 4)

    def test_captura_fallida_solo_con_evidencia_custodiada(self):
        """'fallida' solo permitida con evidencia custodiada en disco."""
        raw = json_bcb([(FECHA_1, "6.96")])
        meta = hacer_metadatos(raw, uuid_captura="cap-fallida")

        # Evidencia con SHA inválido (formato) -> ErrorEvidenciaNoVerificable
        # (el formato se valida antes de intentar leer el disco)
        with self.assertRaises(ae.ErrorEvidenciaNoVerificable):
            pe.persistir_captura_fallida(
                self.db_path,
                self.raiz,
                meta,
                "error de red",
                ae.ArtefactoGuardado(
                    uuid_captura="cap-fallida",
                    nombre_archivo="a.json",
                    ruta_original="cap-fallida/a.json",
                    ruta_manifiesto="cap-fallida/manifiesto.json",
                    sha256="x" * 64,
                    tamano_bytes=10,
                    sha256_manifiesto="y" * 64,
                    tamano_manifiesto=10,
                    original_ya_existia=False,
                    manifiesto_ya_existia=False,
                ),
            )

        # Sin evidencia (no ArtefactoGuardado) -> ErrorCapturaFallidaSinEvidencia
        with self.assertRaises(pe.ErrorCapturaFallidaSinEvidencia):
            pe.persistir_captura_fallida(
                self.db_path,
                self.raiz,
                meta,
                "error de red",
                None,  # type: ignore[arg-type]
            )

        # Con evidencia real en disco -> OK
        art = ae.guardar_captura_economica(
            self.raiz,
            uuid_captura="cap-fallida",
            nombre_archivo="a.json",
            raw_bytes=raw,
            sha256_esperado=meta.sha256_bytes,
        )
        r = pe.persistir_captura_fallida(
            self.db_path, self.raiz, meta, "timeout", art
        )
        self.assertEqual(r.estado, "fallida")
        self.assertIsNone(r.filas_recibidas)

        # Evidencia de otra captura -> rechazo
        art2 = ae.guardar_captura_economica(
            self.raiz,
            uuid_captura="otra-captura",
            nombre_archivo="a.json",
            raw_bytes=raw,
            sha256_esperado=meta.sha256_bytes,
        )
        meta_otra = replace(meta, uuid_captura="cap-fallida")
        with self.assertRaises(pe.ErrorCapturaFallidaSinEvidencia):
            pe.persistir_captura_fallida(
                self.db_path, self.raiz, meta_otra, "error", art2
            )

    def test_clasificacion_sqlite_errorcode_sin_reintento(self):
        """SQLITE_BUSY_SNAPSHOT, FULL, IOERR, CORRUPT -> abortar sin reintento."""
        conn = self.conectar()

        # Simular cada error y verificar que no reintenta
        for codigo, nombre in (
            (sqlite3.SQLITE_BUSY_SNAPSHOT, "BUSY_SNAPSHOT"),
            (sqlite3.SQLITE_FULL, "FULL"),
            (sqlite3.SQLITE_IOERR, "IOERR"),
            (sqlite3.SQLITE_CORRUPT, "CORRUPT"),
        ):
            with self.subTest(codigo=nombre):
                llamada = {"n": 0}

                def trabajo_falla(c, ctx):
                    llamada["n"] += 1
                    raise error_sqlite(codigo)

                with self.assertRaises(sqlite3.OperationalError):
                    pe._ejecutar_con_reintentos(conn, trabajo_falla)
                self.assertEqual(llamada["n"], 1, f"{nombre} no debe reintentar")

    def test_clasificacion_sqlite_errorcode_con_reintento(self):
        """SQLITE_BUSY y SQLITE_LOCKED -> reintento transaccional completo (máx 4)."""
        conn = self.conectar()

        for codigo, nombre in (
            (sqlite3.SQLITE_BUSY, "BUSY"),
            (sqlite3.SQLITE_LOCKED, "LOCKED"),
        ):
            with self.subTest(codigo=nombre):
                llamada = {"n": 0}

                def trabajo_falla_3_veces(c, ctx):
                    llamada["n"] += 1
                    if llamada["n"] <= 3:
                        raise error_sqlite(codigo)
                    return "ok"

                res, intentos = pe._ejecutar_con_reintentos(conn, trabajo_falla_3_veces)
                self.assertEqual(res, "ok")
                self.assertEqual(intentos, 4)
                self.assertEqual(llamada["n"], 4)

                # Verificar que valida conn.in_transaction en cada intento
                # (el código hace ROLLBACK si conn.in_transaction antes de reintentar)

                # 4 fallos -> propaga la excepción
                llamada["n"] = 0

                def trabajo_falla_siempre(c, ctx):
                    llamada["n"] += 1
                    raise error_sqlite(codigo)

                with self.assertRaises(sqlite3.OperationalError):
                    pe._ejecutar_con_reintentos(conn, trabajo_falla_siempre)
                self.assertEqual(llamada["n"], pe.MAX_INTENTOS_TRANSACCION)

    def test_otros_codigos_sqlite_no_reintenta(self):
        """Códigos no listados (p.ej. SQLITE_READONLY) no reintentan."""
        conn = self.conectar()
        llamada = {"n": 0}

        def trabajo(c, ctx):
            llamada["n"] += 1
            raise error_sqlite(sqlite3.SQLITE_READONLY)

        with self.assertRaises(sqlite3.OperationalError):
            pe._ejecutar_con_reintentos(conn, trabajo)
        self.assertEqual(llamada["n"], 1)

    # ------------------------------------------------------------ H-C-04: ErrorEstadoTransaccionalSQLite
    def test_error_estado_transaccional_sqlite_entrada(self):
        """H-C-04: ErrorEstadoTransaccionalSQLite si la conexión entra con transacción abierta."""
        conn = self.conectar()
        # Abrir una transacción manualmente
        conn.execute("BEGIN")
        try:
            def trabajo(c, ctx):
                return "ok"
            with self.assertRaises(pe.ErrorEstadoTransaccionalSQLite) as cm:
                pe._ejecutar_con_reintentos(conn, trabajo)
            self.assertIn("transaccion ya abierta", str(cm.exception))
        finally:
            conn.rollback()

    def test_error_estado_transaccional_sqlite_antes_reintento(self):
        """H-C-04: ErrorEstadoTransaccionalSQLite si queda transacción abierta antes de reintento."""
        class _FakeConn:
            def __init__(self):
                self.in_transaction = False
            def execute(self, sql):
                self.in_transaction = True

        fake_conn = _FakeConn()
        def trabajo(c, ctx):
            fake_conn.in_transaction = True
            err = sqlite3.OperationalError("database is locked")
            err.sqlite_errorcode = sqlite3.SQLITE_LOCKED
            raise err

        with self.assertRaises(pe.ErrorEstadoTransaccionalSQLite) as cm:
            pe._ejecutar_con_reintentos(fake_conn, trabajo)
        self.assertIn("in_transaction=True", str(cm.exception))

    # ------------------------------------------------------------ H-C-02 + H-C-05: Flujo integrado C-07
    def test_procesar_captura_bcb_integral_exito(self):
        """H-C-02: Flujo integrado C-07 exitoso (persistida)."""
        raw = json_bcb([(FECHA_1, "6.96")])
        meta = hacer_metadatos(raw, uuid_captura="cap-integral-1")
        r = pe.procesar_captura_bcb_integral(self.db_path, self.raiz, raw, meta, reloj=lambda: UTC)
        self.assertEqual(r.estado, "persistida")
        self.assertIsNotNone(r.filas_recibidas)
        self.assertEqual(r.filas_recibidas, 1)
        self.assertEqual(r.filas_nuevas, 1)
        self.assertEqual(r.intentos, 1)

    def test_procesar_captura_bcb_integral_http_rechazado(self):
        """H-C-02 / C-FINAL-04: HTTP rechazado registra 'fallida' con evidencia verificada en SQLite."""
        # HTTP 404 - cuerpo vacío (0 bytes permitido por H-C-01)
        raw = b''
        meta = hacer_metadatos(raw, uuid_captura="cap-integral-404", http_status=404)
        r = pe.procesar_captura_bcb_integral(self.db_path, self.raiz, raw, meta, reloj=lambda: UTC)
        self.assertEqual(r.estado, "fallida")
        self.assertIsNone(r.filas_recibidas)
        self.assertIsNone(r.filas_nuevas)
        self.assertIsNone(r.filas_con_cambio_o_conflicto)
        self.assertIsNone(r.filas_sin_cambios)
        self.assertEqual(r.procedencias_registradas, 0)
        # Verificar que la evidencia está custodiada
        self.assertTrue(os.path.isfile(os.path.join(self.raiz, r.ruta_original)))
        self.assertTrue(os.path.isfile(os.path.join(self.raiz, r.ruta_manifiesto)))
        with open(os.path.join(self.raiz, r.ruta_original), "rb") as f:
            self.assertEqual(f.read(), b"")

        # C-FINAL-04: Verificar directamente en SQLite estado fallido, contadores NULL y 0 observaciones
        conn = self.conectar()
        fila = conn.execute(
            "SELECT estado, filas_recibidas, filas_nuevas, filas_con_cambio_o_conflicto, "
            "filas_sin_cambios, diagnostico FROM ingestas_economicas WHERE uuid_captura = ?",
            ("cap-integral-404",)
        ).fetchone()
        self.assertIsNotNone(fila)
        self.assertEqual(fila["estado"], "fallida")
        self.assertIsNone(fila["filas_recibidas"])
        self.assertIsNone(fila["filas_nuevas"])
        self.assertIsNone(fila["filas_con_cambio_o_conflicto"])
        self.assertIsNone(fila["filas_sin_cambios"])
        self.assertTrue(bool(fila["diagnostico"]))

        # Verificar que NO se crearon observaciones ni procedencias
        c_ident = conn.execute("SELECT COUNT(*) FROM identidades_observacion").fetchone()[0]
        c_vers = conn.execute("SELECT COUNT(*) FROM versiones_observacion").fetchone()[0]
        c_proc = conn.execute("SELECT COUNT(*) FROM ingesta_observaciones").fetchone()[0]
        self.assertEqual(c_ident, 0)
        self.assertEqual(c_vers, 0)
        self.assertEqual(c_proc, 0)

    def test_procesar_captura_bcb_integral_adaptador_falla(self):
        """H-C-02: Flujo integrado C-07 - Error de adaptación registra 'fallida' CON evidencia."""
        # JSON válido HTTP 200 pero con estructura inválida para el adaptador
        raw = b'{"bmx": {"series": [{"idSerie": "SF43718", "datos": [{"fecha": "2024-01-31", "dato": "no-numero"}]}]}}'
        meta = hacer_metadatos(raw, uuid_captura="cap-integral-adapt")
        r = pe.procesar_captura_bcb_integral(self.db_path, self.raiz, raw, meta, reloj=lambda: UTC)
        self.assertEqual(r.estado, "fallida")
        self.assertIsNone(r.filas_recibidas)
        # Verificar que la evidencia está custodiada
        self.assertTrue(os.path.isfile(os.path.join(self.raiz, r.ruta_original)))
        self.assertTrue(os.path.isfile(os.path.join(self.raiz, r.ruta_manifiesto)))

    def test_procesar_captura_bcb_integral_metodologia_estado_sin_cambios(self):
        """H-C-05: metodologia_estado en comparación _SQL_ACTUAL evita duplicados."""
        # Primera captura
        raw1 = json_bcb([(FECHA_1, "6.96")])
        meta1 = hacer_metadatos(raw1, uuid_captura="cap-metodo-1")
        r1 = pe.procesar_captura_bcb_integral(self.db_path, self.raiz, raw1, meta1, reloj=lambda: UTC)
        self.assertEqual(r1.estado, "persistida")
        self.assertEqual(r1.filas_nuevas, 1)

        # Segunda captura con MISMO valor, MISMA metodologia_estado -> sin cambios
        raw2 = json_bcb([(FECHA_1, "6.96")])
        meta2 = hacer_metadatos(raw2, uuid_captura="cap-metodo-2")
        r2 = pe.procesar_captura_bcb_integral(self.db_path, self.raiz, raw2, meta2, reloj=lambda: UTC)
        self.assertEqual(r2.estado, "persistida")
        self.assertEqual(r2.filas_sin_cambios, 1)
        self.assertEqual(r2.filas_nuevas, 0)

        # Verificar en BD que metodologia_estado se guardó (es ESTADO_CADENCIA_BCB_V1)
        conn = self.conectar()
        v = conn.execute(
            "SELECT metodologia_estado FROM versiones_observacion WHERE estado_seleccion = 'actual'"
        ).fetchone()
        self.assertIsNotNone(v)
        self.assertEqual(v["metodologia_estado"], pe.ESTADO_CADENCIA_BCB_V1)

    def test_procesar_captura_bcb_integral_metodologia_distinta_conflicto(self):
        """C-FINAL-02: Mismo valor numérico pero distinta metodología NO es sin_cambios."""
        # 1. Primera captura con metodología 'oficial' (simulada)
        raw1 = json_bcb([(FECHA_1, "6.96")])
        meta1 = hacer_metadatos(raw1, uuid_captura="cap-met-conf-1")
        real_adaptar = ab.adaptar_json_bcb

        def fake_adaptar(*args, **kwargs):
            import dataclasses
            res = real_adaptar(*args, **kwargs)
            return dataclasses.replace(res, metodologia_estado="no_documentada")

        with mock.patch("adaptador_bcb.adaptar_json_bcb", side_effect=fake_adaptar):
            r1 = pe.procesar_captura_bcb_integral(self.db_path, self.raiz, raw1, meta1, reloj=lambda: UTC)
        self.assertEqual(r1.estado, "persistida")
        self.assertEqual(r1.filas_nuevas, 1)

        conn = self.conectar()
        v1 = conn.execute(
            "SELECT metodologia_estado FROM versiones_observacion WHERE estado_seleccion = 'actual'"
        ).fetchone()
        self.assertEqual(v1["metodologia_estado"], "no_documentada")

        # 2. Segunda captura: MISMO valor ("6.96") pero metodología estándar ('pendiente_verificacion')
        raw2 = json_bcb([(FECHA_1, "6.96")])
        meta2 = hacer_metadatos(raw2, uuid_captura="cap-met-conf-2")
        r2 = pe.procesar_captura_bcb_integral(self.db_path, self.raiz, raw2, meta2, reloj=lambda: UTC)
        self.assertEqual(r2.estado, "persistida")

        # C-FINAL-02: NO se clasifica como sin_cambios; genera conflicto
        self.assertEqual(r2.filas_sin_cambios, 0)
        self.assertEqual(r2.filas_con_cambio_o_conflicto, 1)

        # Verificar que la versión actual en BD sigue siendo la 'oficial' (no fue degradada ni sobreescrita)
        v_actual = conn.execute(
            "SELECT metodologia_estado FROM versiones_observacion WHERE estado_seleccion = 'actual'"
        ).fetchone()
        self.assertEqual(v_actual["metodologia_estado"], "no_documentada")

    def test_procesar_captura_bcb_integral_evidencia_manipulada_impide_registro(self):
        """C-FINAL-01: Evidencia manipulada o ausente en disco impide registrar ingesta fallida."""
        raw = b''
        meta = hacer_metadatos(raw, uuid_captura="cap-corrupta-1", http_status=500)

        # Simular que la custodia física se corrompe en disco antes de la lectura de verificación
        real_leer = ae.leer_captura_custodiada
        def fake_leer(*args, **kwargs):
            raise ae.ErrorEvidenciaNoVerificable("evidencia física manipulada en disco")

        with mock.patch("almacen_economico.leer_captura_custodiada", side_effect=fake_leer):
            with self.assertRaises(ae.ErrorEvidenciaNoVerificable):
                pe.procesar_captura_bcb_integral(self.db_path, self.raiz, raw, meta, reloj=lambda: UTC)

        # Verificar que NO se insertó la ingesta en la BD
        conn = self.conectar()
        fila = conn.execute(
            "SELECT COUNT(*) FROM ingestas_economicas WHERE uuid_captura = ?",
            ("cap-corrupta-1",)
        ).fetchone()
        self.assertEqual(fila[0], 0)

    def test_persistir_captura_bcb_delega_en_integral(self):
        """C-FINAL-03: persistir_captura_bcb delega en el flujo canónico integral."""
        raw = json_bcb([(FECHA_1, "6.96")])
        meta = hacer_metadatos(raw, uuid_captura="cap-delegada-1")
        r = pe.persistir_captura_bcb(self.db_path, self.raiz, raw, meta, reloj=lambda: UTC)
        self.assertEqual(r.estado, "persistida")
        self.assertEqual(r.filas_recibidas, 1)

    def test_persistir_captura_fallida_con_manifiesto_manipulado_uuid(self):
        """C-FINAL-01: Manifiesto con uuid_captura alterado en disco es rechazado por persistir_captura_fallida."""
        raw = b'{"error": "bad request"}'
        meta = hacer_metadatos(raw, uuid_captura="cap-man-uuid-1", http_status=400)
        
        art = ae.guardar_captura_economica(self.raiz, uuid_captura="cap-man-uuid-1", nombre_archivo="tipo_de_cambio.json", raw_bytes=raw, sha256_esperado=hashlib.sha256(raw).hexdigest())
        
        manifiesto_path = os.path.join(self.raiz, art.ruta_manifiesto)
        with open(manifiesto_path, "r", encoding="utf-8") as f:
            doc = json.load(f)
        doc["uuid_captura"] = "uuid-falso-999"
        with open(manifiesto_path, "w", encoding="utf-8") as f:
            json.dump(doc, f)

        with self.assertRaises(ae.ErrorEvidenciaNoVerificable):
            pe.persistir_captura_fallida(self.db_path, self.raiz, meta, "Error HTTP 400", art, formato="json", reloj=lambda: UTC)

        conn = self.conectar()
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM ingestas_economicas WHERE uuid_captura = 'cap-man-uuid-1'").fetchone()[0], 0)

    def test_ruta_original_un_componente_rechazada(self):
        """H-C-FINAL-05: Ruta original de un solo componente en manifiesto es rechazada con ErrorEvidenciaNoVerificable."""
        raw = b'{"a": 1}'
        art = ae.guardar_captura_economica(self.raiz, uuid_captura="cap-single", nombre_archivo="a.json", raw_bytes=raw, sha256_esperado=hashlib.sha256(raw).hexdigest())
        
        suelto_path = os.path.join(self.raiz, "archivo_suelto.json")
        with open(suelto_path, "wb") as f:
            f.write(raw)

        with self.assertRaises(ae.ErrorEvidenciaNoVerificable):
            ae.leer_captura_custodiada(self.raiz, "archivo_suelto.json", art.ruta_manifiesto, art.sha256, art.tamano_bytes)

    def test_persistir_captura_fallida_con_manifiesto_manipulado_nombre(self):
        """C-FINAL-01: Manifiesto con nombre_archivo alterado en disco es rechazado por persistir_captura_fallida."""
        raw = b'{"error": "bad request"}'
        meta = hacer_metadatos(raw, uuid_captura="cap-man-name-1", http_status=400)
        
        art = ae.guardar_captura_economica(self.raiz, uuid_captura="cap-man-name-1", nombre_archivo="tipo_de_cambio.json", raw_bytes=raw, sha256_esperado=hashlib.sha256(raw).hexdigest())
        
        manifiesto_path = os.path.join(self.raiz, art.ruta_manifiesto)
        with open(manifiesto_path, "r", encoding="utf-8") as f:
            doc = json.load(f)
        doc["nombre_archivo"] = "falsificado.json"
        with open(manifiesto_path, "w", encoding="utf-8") as f:
            json.dump(doc, f)

        with self.assertRaises(ae.ErrorEvidenciaNoVerificable):
            pe.persistir_captura_fallida(self.db_path, self.raiz, meta, "Error HTTP 400", art, formato="json", reloj=lambda: UTC)

        conn = self.conectar()
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM ingestas_economicas WHERE uuid_captura = 'cap-man-name-1'").fetchone()[0], 0)
