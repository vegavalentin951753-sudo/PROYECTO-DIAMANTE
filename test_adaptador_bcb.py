"""Pruebas de decimal_economico y adaptador_bcb (solo unittest, sin red ni disco)."""
import ast
import hashlib
import json
import unittest
from dataclasses import replace
from decimal import Decimal

import adaptador_bcb as ab
import decimal_economico as de

UA = ab.URL_ALLOWLIST


def meta(raw, **kw):
    base = dict(
        uuid_captura="u-1",
        url_solicitada=UA,
        url_final=UA,
        cadena_redirecciones=(),
        metodo_http="GET",
        http_status=200,
        content_type="application/json; charset=utf-8",
        capturada_en_utc="2026-12-01T10:00:00Z",
        tamano_bytes=len(raw),
        sha256_bytes=hashlib.sha256(raw).hexdigest(),
    )
    base.update(kw)
    return ab.MetadatosCaptura(**base)


def payload(filas, variable="Tipo de cambio", unidad=ab.UNIDAD_ESPERADA):
    return json.dumps({"variable": variable, "unidad": unidad, "datos": filas}).encode()


def crudo(texto):
    return texto.encode("utf-8")


def OK(raw=None):
    raw = raw or crudo(
        '{"variable":"Tipo de cambio","unidad":"En bolivianos por dólar estadounidense",'
        '"datos":[{"Fecha":"2026-11-02","Valor":6.96},{"Fecha":"2026-11-03","Valor":6.960},'
        '{"Fecha":"2026-11-06","Valor":9.5}]}'
    )
    return raw, meta(raw)


class TestDecimal(unittest.TestCase):
    def t(self, s):
        return de.decimal_a_texto_canonico(Decimal(s))

    def test_casos(self):
        self.assertEqual(self.t("6.96"), ("6.96", "positivo", 2))
        self.assertEqual(self.t("6.960"), ("6.96", "positivo", 3))
        self.assertEqual(self.t("0.00"), ("0", "cero", 2))
        self.assertEqual(self.t("-0"), ("0", "cero", 0))
        self.assertEqual(self.t("-1.5"), ("-1.5", "negativo", 1))
        self.assertEqual(self.t("1E+3"), ("1000", "positivo", -3))
        self.assertEqual(self.t("0.000123"), ("0.000123", "positivo", 6))
        self.assertEqual(self.t("12.000"), ("12", "positivo", 3))
        self.assertEqual(self.t("100"), ("100", "positivo", 0))

    def test_tipos(self):
        for x in (True, 1, 1.5, "1", None):
            with self.assertRaises(de.ErrorTipoDecimalInvalido):
                de.decimal_a_texto_canonico(x)

    def test_no_finitos(self):
        for s in ("NaN", "sNaN", "Infinity", "-Infinity"):
            with self.assertRaises(de.ErrorDecimalNoFinito):
                self.t(s)

    def test_limites(self):
        with self.assertRaises(de.ErrorDecimalFueraDeLimites):
            self.t("1" * 39)
        with self.assertRaises(de.ErrorDecimalFueraDeLimites):
            self.t("1E+19")
        with self.assertRaises(de.ErrorDecimalFueraDeLimites):
            self.t("1E-19")
        # Decimal ya rechaza exponentes fuera de int64; el tope de escala es defensivo.
        self.assertEqual(self.t("0E-999999999999999999"), ("0", "cero", 999999999999999999))
        self.assertEqual(self.t("1E+18")[0], "1" + "0" * 18)
        self.assertEqual(self.t("1E-18")[0], "0." + "0" * 17 + "1")

    def test_fechas(self):
        self.assertEqual(de.validar_fecha_referencia("2026-02-28"), "2026-02-28")
        for x in ("2026-02-30", "2026-2-3", " 2026-02-03", "2026-02-03\n",
                  "٢٠٢٦-٠٢-٠٣", "2026-W05-1", "20260203", None, 20260203):
            with self.assertRaises(de.ErrorFechaInvalida, msg=repr(x)):
                de.validar_fecha_referencia(x)

    def test_sin_float_ni_assert_ni_prohibidos(self):
        for modulo in (de, ab):
            with open(modulo.__file__, encoding="utf-8") as f:
                arbol = ast.parse(f.read())
            for nodo in ast.walk(arbol):
                self.assertNotIsInstance(nodo, ast.Assert)
                if isinstance(nodo, ast.Name):
                    self.assertNotEqual(nodo.id, "float")
                if isinstance(nodo, (ast.Import, ast.ImportFrom)):
                    nombres = [a.name for a in nodo.names] + [getattr(nodo, "module", "") or ""]
                    for n in nombres:
                        self.assertNotIn(n.split(".")[0], ("sqlite3", "socket", "http", "requests"))
        with open(de.__file__, encoding="utf-8") as f:
            src = f.read()
        for prohibido in (".adjusted(", ".normalize(", ".quantize(", ".is_finite(", "d == 0"):
            self.assertNotIn(prohibido, src)


class TestMetadatos(unittest.TestCase):
    def setUp(self):
        self.raw, self.m = OK()

    def malo(self, **kw):
        with self.assertRaises(ab.ErrorMetadatosCapturaInvalidos):
            ab.validar_metadatos_captura(self.raw, replace(self.m, **kw))

    def test_valida(self):
        ab.validar_metadatos_captura(self.raw, self.m)

    def test_campos(self):
        self.malo(uuid_captura="  ")
        self.malo(uuid_captura=5)
        self.malo(capturada_en_utc="2026-12-01T10:00:00+00:00")
        self.malo(capturada_en_utc="2026-13-01T10:00:00Z")
        self.malo(capturada_en_utc="2026-12-01T10:00:00Z\n")
        self.malo(metodo_http="POST")
        self.malo(http_status=True)
        self.malo(http_status=99)
        self.malo(http_status=600)
        self.malo(content_type=5)
        self.malo(url_solicitada="https://www.bcb.gob.bo/grafico_evolutivo/download.php?serie=otra&format=json")
        self.malo(url_solicitada=UA + "&serie=tipo_de_cambio")
        self.malo(url_solicitada=UA + "#x")
        self.malo(url_solicitada=UA.replace("https", "HTTPS", 1))
        self.malo(url_solicitada=UA.replace("www.bcb.gob.bo", "www.bcb.gob.bo:443"))
        self.malo(url_solicitada=UA.replace("www.bcb.gob.bo", "u:p@www.bcb.gob.bo"))
        self.malo(url_solicitada=UA + "\n")
        self.malo(url_final="ftp://x/y")
        self.malo(url_final="https:///sin-host")
        self.malo(cadena_redirecciones=["https://a.b/"])
        self.malo(cadena_redirecciones=("javascript:1",))
        self.malo(tamano_bytes=len(self.raw) + 1)
        self.malo(tamano_bytes=True)
        self.malo(sha256_bytes="0" * 64)
        self.malo(sha256_bytes=self.m.sha256_bytes.upper())
        self.malo(sha256_bytes=self.m.sha256_bytes + "\n")

    def test_tipos_raiz(self):
        with self.assertRaises(ab.ErrorMetadatosCapturaInvalidos):
            ab.validar_metadatos_captura("texto", self.m)
        with self.assertRaises(ab.ErrorMetadatosCapturaInvalidos):
            ab.validar_metadatos_captura(self.raw, {"a": 1})

    def test_no_exige_200_ni_host_en_esta_capa(self):
        raw = self.raw
        m = replace(self.m, http_status=404, content_type=None,
                    url_final="http://otro.com/x", cadena_redirecciones=("http://otro.com/y",))
        ab.validar_metadatos_captura(raw, m)


class TestRespuesta(unittest.TestCase):
    def setUp(self):
        self.raw, self.m = OK()

    def test_ok(self):
        ab.validar_respuesta_bcb_exitosa(self.raw, self.m)

    def test_redireccion(self):
        for cadena in (("http://www.bcb.gob.bo/x",), ("https://evil.com/x",), ("https://www.bcb.gob.bo:8443/x",)):
            with self.assertRaises(ab.ErrorRedireccionNoAutorizada):
                ab.validar_respuesta_bcb_exitosa(self.raw, replace(self.m, cadena_redirecciones=cadena))
        ab.validar_respuesta_bcb_exitosa(
            self.raw, replace(self.m, cadena_redirecciones=("https://www.bcb.gob.bo/otra",)))

    def test_url_final(self):
        with self.assertRaises(ab.ErrorRedireccionNoAutorizada):
            ab.validar_respuesta_bcb_exitosa(
                self.raw, replace(self.m, url_final="https://www.bcb.gob.bo/otra"))

    def test_status_ct_vacio(self):
        with self.assertRaises(ab.ErrorRespuestaHTTPNoAceptada):
            ab.validar_respuesta_bcb_exitosa(self.raw, replace(self.m, http_status=404))
        for ct in (None, "text/html", "application/jsonx"):
            with self.assertRaises(ab.ErrorRespuestaHTTPNoAceptada):
                ab.validar_respuesta_bcb_exitosa(self.raw, replace(self.m, content_type=ct))
        ab.validar_respuesta_bcb_exitosa(self.raw, replace(self.m, content_type=" Application/JSON ;x=1"))
        with self.assertRaises(ab.ErrorRespuestaHTTPNoAceptada):
            ab.validar_respuesta_bcb_exitosa(b"", self.m)


class TestAdaptarJSON(unittest.TestCase):
    def adaptar(self, raw):
        return ab.adaptar_json_bcb(raw, meta(raw))

    def test_feliz(self):
        raw, m = OK()
        r = ab.adaptar_json_bcb(raw, m)
        self.assertEqual((r.fuente, r.recurso, r.codigo_fuente), ("BCB", "grafico_evolutivo", "tipo_de_cambio"))
        self.assertEqual(r.cobertura, "cobertura_no_demostrada")
        self.assertEqual(r.metodologia_estado, "pendiente_verificacion")
        self.assertEqual((r.fecha_minima, r.fecha_maxima, r.filas_recibidas), ("2026-11-02", "2026-11-06", 3))
        o = r.observaciones
        self.assertEqual([x.valor_decimal_texto for x in o], ["6.96", "6.96", "9.5"])
        self.assertEqual([x.valor_lexico for x in o], ["6.96", "6.960", "9.5"])
        self.assertEqual([x.escala_fuente for x in o], [2, 3, 1])
        self.assertEqual(o[0].localizador, "json_index=0")
        self.assertIsInstance(o[0].valor_decimal, Decimal)
        codigos = [a.codigo for a in r.advertencias]
        self.assertEqual(codigos, ["valor_repetido", "hueco_temporal", "variacion_lexica"])
        self.assertEqual(r.advertencias[0].detalle["cantidad"], 1)
        self.assertEqual(r.advertencias[1].detalle["ejemplos"][0],
                         {"desde": "2026-11-03", "hasta": "2026-11-06", "dias_faltantes": 2})

    def test_sin_advertencias(self):
        r = self.adaptar(payload([{"Fecha": "2026-11-02", "Valor": 6.96}, {"Fecha": "2026-11-03", "Valor": 6.97}]))
        self.assertEqual(r.advertencias, ())

    def test_normaliza_variable_y_unidad_nfc(self):
        import unicodedata
        u = unicodedata.normalize("NFD", ab.UNIDAD_ESPERADA)
        r = self.adaptar(payload([{"Fecha": "2026-11-02", "Valor": 6.96}], variable=" Tipo de cambio ", unidad=u))
        self.assertEqual(r.filas_recibidas, 1)

    def test_variable_unidad_incorrectas(self):
        for kw in ({"variable": "tipo de cambio"}, {"unidad": "otra"}):
            with self.assertRaises(ab.ErrorContratoJSONEconomico):
                self.adaptar(payload([{"Fecha": "2026-11-02", "Valor": 6.96}], **kw))

    def test_json_invalido(self):
        casos = [
            b"\xff\xfe", b"", b"{", b"[1]",
            b'\xef\xbb\xbf{"variable":"a"}',
            b'{"variable":"a","variable":"b","unidad":"c","datos":[]}',
            b'{"variable":"Tipo de cambio","unidad":"x","datos":[{"Fecha":"2026-11-02","Valor":NaN}]}',
            b'{"variable":"Tipo de cambio","unidad":"x","datos":[{"Fecha":"2026-11-02","Valor":Infinity}]}',
            b'{"variable":"Tipo de cambio","unidad":"x","datos":[{"Fecha":"2026-11-02","Valor":-Infinity}]}',
            b'{"variable":"Tipo de cambio","unidad":"x","datos":[{"Fecha":"2026-11-02","Fecha":"2026-11-03","Valor":1}]}',
            b"[" * 100000,
        ]
        for raw in casos:
            if not raw:
                continue  # vacío lo rechaza la capa HTTP, probado aparte
            with self.assertRaises((ab.ErrorParseoJSONEconomico, ab.ErrorContratoJSONEconomico), msg=repr(raw[:30])):
                self.adaptar(raw)

    def test_token_largo(self):
        tok = "6." + "9" * 70
        raw = crudo('{"variable":"Tipo de cambio","unidad":"%s","datos":[{"Fecha":"2026-11-02","Valor":%s}]}'
                    % (ab.UNIDAD_ESPERADA, tok))
        with self.assertRaises(ab.ErrorParseoJSONEconomico):
            self.adaptar(raw)

    def test_exponente_gigante(self):
        raw = crudo('{"variable":"Tipo de cambio","unidad":"%s","datos":[{"Fecha":"2026-11-02","Valor":1e999999999999}]}'
                    % ab.UNIDAD_ESPERADA)
        with self.assertRaises(ab.ErrorAdaptadorBCB):
            self.adaptar(raw)

    def test_contrato_raiz_y_filas(self):
        U = ab.UNIDAD_ESPERADA
        malos = [
            {"variable": "Tipo de cambio", "unidad": U},
            {"variable": "Tipo de cambio", "unidad": U, "datos": [], "x": 1},
            {"variable": 1, "unidad": U, "datos": [{"Fecha": "2026-11-02", "Valor": 1}]},
            {"variable": "Tipo de cambio", "unidad": U, "datos": []},
            {"variable": "Tipo de cambio", "unidad": U, "datos": {}},
            {"variable": "Tipo de cambio", "unidad": U, "datos": [1]},
            {"variable": "Tipo de cambio", "unidad": U, "datos": [{"Fecha": "2026-11-02"}]},
            {"variable": "Tipo de cambio", "unidad": U, "datos": [{"Fecha": "2026-11-02", "Valor": 1, "x": 1}]},
        ]
        for obj in malos:
            with self.assertRaises(ab.ErrorContratoJSONEconomico, msg=str(obj)):
                self.adaptar(json.dumps(obj).encode())

    def test_valor_tipos_invalidos(self):
        for v in (True, False, None, "6.96", [6.96], {"a": 1}):
            with self.assertRaises(ab.ErrorContratoJSONEconomico, msg=repr(v)):
                self.adaptar(payload([{"Fecha": "2026-11-02", "Valor": v}]))

    def test_fecha_invalida_y_duplicada(self):
        with self.assertRaises(ab.ErrorFechaAdaptador) as cm:
            self.adaptar(payload([{"Fecha": "2026-02-30", "Valor": 6.96}]))
        self.assertIsInstance(cm.exception.__cause__, de.ErrorFechaInvalida)
        with self.assertRaises(ab.ErrorFechaAdaptador):
            self.adaptar(payload([{"Fecha": 20261102, "Valor": 6.96}]))
        with self.assertRaises(ab.ErrorDominioEconomico):
            self.adaptar(payload([{"Fecha": "2026-11-02", "Valor": 6.96}, {"Fecha": "2026-11-02", "Valor": 6.97}]))

    def test_dominio_cero_negativo(self):
        for v in ("0", "0.0", "-0", "-6.96"):
            raw = crudo('{"variable":"Tipo de cambio","unidad":"%s","datos":[{"Fecha":"2026-11-02","Valor":%s}]}'
                        % (ab.UNIDAD_ESPERADA, v))
            with self.assertRaises(ab.ErrorDominioEconomico, msg=v):
                self.adaptar(raw)

    def test_valor_fuera_de_limites(self):
        raw = crudo('{"variable":"Tipo de cambio","unidad":"%s","datos":[{"Fecha":"2026-11-02","Valor":1e30}]}'
                    % ab.UNIDAD_ESPERADA)
        with self.assertRaises(ab.ErrorValorAdaptador):
            self.adaptar(raw)

    def test_no_decimal_float(self):
        # 0.1 no debe pasar por float: el texto canónico es exacto
        r = self.adaptar(payload([{"Fecha": "2026-11-02", "Valor": 0.1}]))
        self.assertEqual(r.observaciones[0].valor_decimal_texto, "0.1")
        raw = crudo('{"variable":"Tipo de cambio","unidad":"%s","datos":[{"Fecha":"2026-11-02","Valor":6.96000000000000000001}]}'
                    % ab.UNIDAD_ESPERADA)
        self.assertEqual(self.adaptar(raw).observaciones[0].valor_decimal_texto, "6.96000000000000000001")

    def test_limite_filas(self):
        filas = [{"Fecha": "2026-11-02", "Valor": 1}] * (ab.MAX_FILAS_DATOS + 1)
        raw = payload(filas)
        with self.assertRaises(ab.ErrorContratoJSONEconomico):
            self.adaptar(raw)

    def test_http_no_200(self):
        raw = payload([{"Fecha": "2026-11-02", "Valor": 6.96}])
        with self.assertRaises(ab.ErrorRespuestaHTTPNoAceptada):
            ab.adaptar_json_bcb(raw, meta(raw, http_status=503))


class TestCSV(unittest.TestCase):
    def test_feliz(self):
        obs = ab.parsear_csv_bcb_auxiliar("\ufeffFecha;Valor\r\n2026-11-02;6.96\r\n2026-11-03;6.960\r\n".encode())
        self.assertEqual([o.valor_decimal_texto for o in obs], ["6.96", "6.96"])
        self.assertEqual(obs[1].localizador, "csv_row=1")
        self.assertEqual(obs[1].escala_fuente, 3)

    def test_rechazos(self):
        malos = [
            b"", b"\xff", b"Fecha,Valor\n2026-11-02,6.96\n", b"Valor;Fecha\n", b"Fecha;Valor\n",
            b"Fecha;Valor\n2026-11-02;6.96;x\n", b"Fecha;Valor\n2026-11-02\n",
            b"Fecha;Valor\n2026-11-02;6,96\n", b"Fecha;Valor\n2026-11-02; 6.96\n",
            b"Fecha;Valor\n2026-11-02;6.96 \n", b"Fecha;Valor\n2026-11-02;6e0\n",
            b"Fecha;Valor\n2026-11-02;1_0\n", b"Fecha;Valor\n2026-11-02;06.96\n",
            b"Fecha;Valor\n2026-11-02;0\n", b"Fecha;Valor\n2026-11-02;-1\n",
            b"Fecha;Valor\n2026-11-02;-0\n", b"Fecha;Valor\n2026-02-30;1\n",
            b"Fecha;Valor\n2026-11-02;1\n2026-11-02;2\n",
            b"Fecha;Valor\n2026-11-02;1\n\n", b'Fecha;Valor\n2026-11-02;"1\n2"\n',
            ("Fecha;Valor\n2026-11-02;" + "1" * 39 + "\n").encode(),
            ("Fecha;Valor\n2026-11-02;1." + "1" * 70 + "\n").encode(),
        ]
        for raw in malos:
            with self.assertRaises(ab.ErrorParseoCSVEconomico, msg=repr(raw)):
                ab.parsear_csv_bcb_auxiliar(raw)

    def test_tipo(self):
        with self.assertRaises(ab.ErrorParseoCSVEconomico):
            ab.parsear_csv_bcb_auxiliar("texto")


class TestComparador(unittest.TestCase):
    def setUp(self):
        raw, m = OK()
        self.r = ab.adaptar_json_bcb(raw, m)

    def test_igual_con_diferencia_lexica(self):
        csv_ = ab.parsear_csv_bcb_auxiliar(
            b"Fecha;Valor\n2026-11-02;6.96\n2026-11-03;6.96\n2026-11-06;9.50\n")
        antes = self.r
        d = ab.comparar_json_vs_csv_offline(self.r, csv_)
        self.assertIs(self.r, antes)
        self.assertTrue(d["coincide_contenido"])
        self.assertEqual([x["fecha"] for x in d["diferencias_lexicas"]], ["2026-11-03", "2026-11-06"])
        self.assertEqual(d["diferencias_valor"], ())

    def test_diferencias(self):
        csv_ = ab.parsear_csv_bcb_auxiliar(
            b"Fecha;Valor\n2026-11-02;6.97\n2026-11-03;6.96\n2026-11-09;1\n")
        d = ab.comparar_json_vs_csv_offline(self.r, csv_)
        self.assertFalse(d["coincide_contenido"])
        self.assertEqual(d["solo_en_json"], ("2026-11-06",))
        self.assertEqual(d["solo_en_csv"], ("2026-11-09",))
        self.assertEqual(d["diferencias_valor"], ({"fecha": "2026-11-02", "json": "6.96", "csv": "6.97"},))

    def test_tipos(self):
        with self.assertRaises(ab.ErrorAdaptadorBCB):
            ab.comparar_json_vs_csv_offline("x", ())
        with self.assertRaises(ab.ErrorAdaptadorBCB):
            ab.comparar_json_vs_csv_offline(self.r, [])


if __name__ == "__main__":
    unittest.main()
