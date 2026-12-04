"""adaptador_bcb.py - Adaptador puro BCB Gráfico Evolutivo v1 (tipo_de_cambio).

Recibe bytes ya capturados + metadatos de la captura y devuelve datos
parseados. Nunca abre SQLite, archivos ni sockets. Solo librería estándar.
Sin ``float`` en rutas numéricas y sin ``assert``.

Decisiones de interpretación (la especificación era ambigua):
* Los errores de fecha/valor del JSON se envuelven en ``ErrorFechaAdaptador``
  y ``ErrorValorAdaptador`` (subclases de ``ErrorContratoJSONEconomico``,
  con ``from exc``); ``ErrorDominioEconomico`` queda para cero/negativo y
  fecha duplicada.
* Advertencias: una sola por código, con ``detalle`` resumido (cantidad +
  hasta ``MAX_EJEMPLOS_ADVERTENCIA`` ejemplos por ``json_index``).
* ``valor_repetido`` compara observaciones consecutivas en el orden del JSON.
* Localizador CSV: ``csv_row=N`` con N base 0 sobre las filas de datos
  (sin contar el encabezado), igual que ``json_index``.
"""

import csv
import datetime
import hashlib
import io
import json
import re
import unicodedata
import urllib.parse
from dataclasses import dataclass
from decimal import Decimal

from decimal_economico import (
    MAX_LONGITUD_TOKEN_NUMERICO,
    ErrorDecimalEconomico,
    ErrorFechaInvalida,
    decimal_a_texto_canonico,
    validar_fecha_referencia,
)

MAX_BYTES_ARTEFACTO = 5 * 1024 * 1024  # 5 MiB; compartida con almacen_economico.py
MAX_FILAS_DATOS = 50_000
VERSION_ADAPTADOR = "bcb_grafico_evolutivo_v1.0.0"
ACTOR_AUTOMATICO = f"adaptador:bcb_grafico_evolutivo/{VERSION_ADAPTADOR}"
FUENTE_BCB = "BCB"
RECURSO_BCB = "grafico_evolutivo"
CODIGO_SERIE_BCB = "tipo_de_cambio"
VARIABLE_ESPERADA = "Tipo de cambio"
UNIDAD_ESPERADA = "En bolivianos por dólar estadounidense"
URL_ALLOWLIST = (
    "https://www.bcb.gob.bo/grafico_evolutivo/download.php"
    "?serie=tipo_de_cambio&format=json"
)
HOST_AUTORIZADO = "www.bcb.gob.bo"
PATH_AUTORIZADO = "/grafico_evolutivo/download.php"

MAX_EJEMPLOS_ADVERTENCIA = 10

_RE_UTC = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z")
_RE_SHA256 = re.compile(r"[0-9a-f]{64}")
_RE_DECIMAL_CSV = re.compile(r"-?(?:0|[1-9][0-9]*)(?:\.[0-9]+)?")


# ---------------------------------------------------------------- errores
class ErrorAdaptadorBCB(Exception):
    """Base de los errores del adaptador."""


class ErrorMetadatosCapturaInvalidos(ErrorAdaptadorBCB):
    pass


class ErrorRespuestaHTTPNoAceptada(ErrorAdaptadorBCB):
    pass


class ErrorRedireccionNoAutorizada(ErrorRespuestaHTTPNoAceptada):
    pass


class ErrorParseoJSONEconomico(ErrorAdaptadorBCB):
    pass


class ErrorContratoJSONEconomico(ErrorAdaptadorBCB):
    pass


class ErrorDominioEconomico(ErrorAdaptadorBCB):
    pass


class ErrorParseoCSVEconomico(ErrorAdaptadorBCB):
    pass


class ErrorFechaAdaptador(ErrorContratoJSONEconomico):
    """Fecha inválida dentro del JSON (envuelve ``ErrorFechaInvalida``)."""


class ErrorValorAdaptador(ErrorContratoJSONEconomico):
    """Valor numérico inválido dentro del JSON (envuelve el error Decimal)."""


# ------------------------------------------------------------- dataclasses
@dataclass(frozen=True)
class MetadatosCaptura:
    uuid_captura: str
    url_solicitada: str
    url_final: str
    cadena_redirecciones: tuple
    metodo_http: str
    http_status: int
    content_type: "str | None"
    capturada_en_utc: str
    tamano_bytes: int
    sha256_bytes: str


@dataclass(frozen=True)
class ObservacionParseada:
    fecha_referencia: str
    valor_decimal: Decimal
    valor_decimal_texto: str
    estado_valor: str
    valor_lexico: str
    escala_fuente: int
    localizador: str


@dataclass(frozen=True)
class AdvertenciaAdaptador:
    codigo: str
    mensaje: str
    detalle: "dict | None" = None


@dataclass(frozen=True)
class ResultadoAdaptador:
    fuente: str
    recurso: str
    codigo_fuente: str
    nombre_fuente: str
    unidad_fuente: str
    version_adaptador: str
    actor_automatico: str
    cobertura: str
    metodologia_estado: str
    fecha_minima: str
    fecha_maxima: str
    filas_recibidas: int
    observaciones: tuple
    advertencias: tuple


# ------------------------------------------------------------------- URLs
def _tiene_caracteres_prohibidos(url):
    return any(c.isspace() or ord(c) < 32 or ord(c) == 127 for c in url)


def _partir_url(url):
    """ParseResult o None si no es str, está vacía, tiene blancos/control."""
    if not isinstance(url, str) or url == "" or _tiene_caracteres_prohibidos(url):
        return None
    try:
        return urllib.parse.urlparse(url)
    except ValueError:
        return None


def _es_url_allowlist_bcb(url):
    """Allowlist exacta. Exige además que el texto empiece por ``https://``
    (urlparse pasa el esquema a minúsculas y aceptaría ``HTTPS://``)."""
    if not isinstance(url, str) or not url.startswith("https://") or "#" in url:
        return False
    p = _partir_url(url)
    if p is None:
        return False
    if (
        p.scheme != "https"
        or p.netloc != HOST_AUTORIZADO
        or p.path != PATH_AUTORIZADO
        or p.fragment != ""
        or p.params != ""
        or p.username is not None
        or p.password is not None
    ):
        return False
    try:
        pares = urllib.parse.parse_qsl(
            p.query, keep_blank_values=True, strict_parsing=True
        )
    except ValueError:
        return False
    claves = [k for k, _ in pares]
    if len(set(claves)) != len(claves):
        return False
    return dict(pares) == {"serie": CODIGO_SERIE_BCB, "format": "json"}


def _es_url_http_bien_formada(url):
    p = _partir_url(url)
    return p is not None and p.scheme in ("http", "https") and p.netloc != ""


# -------------------------------------------------------------- metadatos
def validar_metadatos_captura(raw_bytes, metadatos):
    """Valida tipos y coherencia de los metadatos. No exige HTTP 200 ni
    host autorizado en ``url_final``/redirecciones (eso lo hace
    ``validar_respuesta_bcb_exitosa``)."""
    if not isinstance(raw_bytes, (bytes, bytearray)):
        raise ErrorMetadatosCapturaInvalidos("raw_bytes debe ser bytes")
    if not isinstance(metadatos, MetadatosCaptura):
        raise ErrorMetadatosCapturaInvalidos("metadatos debe ser MetadatosCaptura")

    m = metadatos
    if not isinstance(m.uuid_captura, str) or len(m.uuid_captura.strip()) == 0:
        raise ErrorMetadatosCapturaInvalidos("uuid_captura inválido")

    if not isinstance(m.capturada_en_utc, str) or _RE_UTC.fullmatch(
        m.capturada_en_utc
    ) is None:
        raise ErrorMetadatosCapturaInvalidos("capturada_en_utc inválida")
    try:
        datetime.datetime.strptime(m.capturada_en_utc, "%Y-%m-%dT%H:%M:%SZ")
    except ValueError as exc:
        raise ErrorMetadatosCapturaInvalidos("capturada_en_utc inexistente") from exc

    if not isinstance(m.metodo_http, str) or m.metodo_http != "GET":
        raise ErrorMetadatosCapturaInvalidos("metodo_http debe ser GET")

    if type(m.http_status) is not int or not (100 <= m.http_status <= 599):
        raise ErrorMetadatosCapturaInvalidos("http_status inválido")

    if m.content_type is not None and not isinstance(m.content_type, str):
        raise ErrorMetadatosCapturaInvalidos("content_type debe ser str o None")

    if not isinstance(m.url_solicitada, str) or not _es_url_allowlist_bcb(
        m.url_solicitada
    ):
        raise ErrorMetadatosCapturaInvalidos("url_solicitada fuera de la allowlist")

    if not isinstance(m.url_final, str) or not _es_url_http_bien_formada(m.url_final):
        raise ErrorMetadatosCapturaInvalidos("url_final mal formada")

    if not isinstance(m.cadena_redirecciones, tuple):
        raise ErrorMetadatosCapturaInvalidos("cadena_redirecciones debe ser tuple")
    for u in m.cadena_redirecciones:
        if not isinstance(u, str) or not _es_url_http_bien_formada(u):
            raise ErrorMetadatosCapturaInvalidos("redirección mal formada")

    if (
        type(m.tamano_bytes) is not int
        or not (0 <= m.tamano_bytes <= MAX_BYTES_ARTEFACTO)
        or m.tamano_bytes != len(raw_bytes)
    ):
        raise ErrorMetadatosCapturaInvalidos("tamano_bytes inválido o no coincide")

    if (
        not isinstance(m.sha256_bytes, str)
        or _RE_SHA256.fullmatch(m.sha256_bytes) is None
        or m.sha256_bytes != hashlib.sha256(bytes(raw_bytes)).hexdigest()
    ):
        raise ErrorMetadatosCapturaInvalidos("sha256_bytes inválido o no coincide")


def validar_respuesta_bcb_exitosa(raw_bytes, metadatos):
    """Exige respuesta BCB aceptable: redirecciones solo a https del host
    autorizado, URL final en la allowlist, HTTP 200, JSON y tamaño > 0.
    Se llama después de ``validar_metadatos_captura``; aun así comprueba los
    tipos que toca para no fallar con AttributeError."""
    if not isinstance(metadatos, MetadatosCaptura) or not isinstance(
        metadatos.cadena_redirecciones, tuple
    ):
        raise ErrorMetadatosCapturaInvalidos("metadatos inválidos")
    if not isinstance(raw_bytes, (bytes, bytearray)):
        raise ErrorMetadatosCapturaInvalidos("raw_bytes debe ser bytes")

    for u in metadatos.cadena_redirecciones:
        p = _partir_url(u)
        if p is None or p.scheme != "https" or p.netloc != HOST_AUTORIZADO:
            raise ErrorRedireccionNoAutorizada("Redirección a destino no autorizado")

    if not _es_url_allowlist_bcb(metadatos.url_final):
        raise ErrorRedireccionNoAutorizada("url_final fuera de la allowlist")

    if type(metadatos.http_status) is not int or metadatos.http_status != 200:
        raise ErrorRespuestaHTTPNoAceptada("HTTP %r no aceptado" % (metadatos.http_status,))

    ct = metadatos.content_type
    if not isinstance(ct, str) or ct.split(";", 1)[0].strip().lower() != "application/json":
        raise ErrorRespuestaHTTPNoAceptada("Content-Type no es application/json")

    if not (0 < len(raw_bytes) <= MAX_BYTES_ARTEFACTO):
        raise ErrorRespuestaHTTPNoAceptada("Cuerpo vacío o excede el tamaño máximo")


# ------------------------------------------------------------- JSON estricto
class _NumeroCrudo:
    """Número JSON conservado como Decimal + texto original."""

    __slots__ = ("valor_decimal", "valor_lexico")

    def __init__(self, valor_decimal, valor_lexico):
        self.valor_decimal = valor_decimal
        self.valor_lexico = valor_lexico


def _hook_sin_duplicados(pares):
    resultado = {}
    for clave, valor in pares:
        if clave in resultado:
            raise ErrorParseoJSONEconomico("Clave JSON duplicada: %r" % (clave,))
        resultado[clave] = valor
    return resultado


def _rechazar_constante(nombre):
    raise ErrorParseoJSONEconomico("Constante JSON no permitida: %s" % nombre)


def _parsear_numero(token):
    if len(token) > MAX_LONGITUD_TOKEN_NUMERICO:
        raise ErrorParseoJSONEconomico(
            "Token numérico de más de %d caracteres" % MAX_LONGITUD_TOKEN_NUMERICO
        )
    try:
        d = Decimal(token)
    except ArithmeticError as exc:  # InvalidOperation
        raise ErrorParseoJSONEconomico("Token numérico no convertible") from exc
    return _NumeroCrudo(d, token)


def _cargar_json_estricto(raw_bytes):
    try:
        texto = bytes(raw_bytes).decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ErrorParseoJSONEconomico("El cuerpo no es UTF-8 válido") from exc
    try:
        return json.loads(
            texto,
            object_pairs_hook=_hook_sin_duplicados,
            parse_constant=_rechazar_constante,
            parse_float=_parsear_numero,
            parse_int=_parsear_numero,
        )
    except ErrorAdaptadorBCB:
        raise
    except (ValueError, RecursionError) as exc:  # incluye JSONDecodeError
        raise ErrorParseoJSONEconomico("JSON inválido") from exc


def _normalizar_cadena(s):
    return unicodedata.normalize("NFC", s).strip()


def _construir_advertencias(observaciones):
    advertencias = []
    n = MAX_EJEMPLOS_ADVERTENCIA

    # valor_repetido: consecutivas en orden de payload con igual valor canónico
    repetidos = []
    for i in range(1, len(observaciones)):
        if observaciones[i].valor_decimal_texto == observaciones[i - 1].valor_decimal_texto:
            repetidos.append(
                {
                    "json_index": i,
                    "fecha": observaciones[i].fecha_referencia,
                    "valor": observaciones[i].valor_decimal_texto,
                }
            )
    if repetidos:
        advertencias.append(
            AdvertenciaAdaptador(
                "valor_repetido",
                "Observaciones consecutivas con el mismo valor canónico.",
                {"cantidad": len(repetidos), "ejemplos": repetidos[:n]},
            )
        )

    # hueco_temporal: fechas ordenadas con diferencia > 1 día
    fechas = sorted(o.fecha_referencia for o in observaciones)
    huecos = []
    for a, b in zip(fechas, fechas[1:]):
        dias = (datetime.date.fromisoformat(b) - datetime.date.fromisoformat(a)).days
        if dias > 1:
            huecos.append({"desde": a, "hasta": b, "dias_faltantes": dias - 1})
    if huecos:
        advertencias.append(
            AdvertenciaAdaptador(
                "hueco_temporal",
                "Hay fechas faltantes entre observaciones.",
                {"cantidad": len(huecos), "ejemplos": huecos[:n]},
            )
        )

    # variacion_lexica: mismo valor canónico escrito de formas distintas
    lexicos = {}
    primero = {}
    for i, o in enumerate(observaciones):
        lexicos.setdefault(o.valor_decimal_texto, set()).add(o.valor_lexico)
        primero.setdefault(o.valor_decimal_texto, i)
    variados = [
        {"valor": v, "lexicos": sorted(s), "primer_json_index": primero[v]}
        for v, s in lexicos.items()
        if len(s) > 1
    ]
    variados.sort(key=lambda x: x["primer_json_index"])
    if variados:
        advertencias.append(
            AdvertenciaAdaptador(
                "variacion_lexica",
                "El mismo valor canónico aparece con distinta representación.",
                {"cantidad": len(variados), "ejemplos": variados[:n]},
            )
        )
    return tuple(advertencias)


def adaptar_json_bcb(raw_bytes, metadatos):
    """Valida la captura y convierte el JSON del BCB en un ResultadoAdaptador."""
    validar_metadatos_captura(raw_bytes, metadatos)
    validar_respuesta_bcb_exitosa(raw_bytes, metadatos)

    raiz = _cargar_json_estricto(raw_bytes)

    if not isinstance(raiz, dict) or set(raiz.keys()) != {"variable", "unidad", "datos"}:
        raise ErrorContratoJSONEconomico("Raíz con claves distintas de variable/unidad/datos")

    variable, unidad, datos = raiz["variable"], raiz["unidad"], raiz["datos"]
    if not isinstance(variable, str) or not isinstance(unidad, str):
        raise ErrorContratoJSONEconomico("variable y unidad deben ser texto")
    if _normalizar_cadena(variable) != VARIABLE_ESPERADA:
        raise ErrorContratoJSONEconomico("variable inesperada")
    if _normalizar_cadena(unidad) != UNIDAD_ESPERADA:
        raise ErrorContratoJSONEconomico("unidad inesperada")

    if not isinstance(datos, list) or len(datos) == 0 or len(datos) > MAX_FILAS_DATOS:
        raise ErrorContratoJSONEconomico("datos debe ser lista no vacía de hasta %d filas" % MAX_FILAS_DATOS)

    observaciones = []
    fechas_vistas = set()
    for idx, fila in enumerate(datos):
        if not isinstance(fila, dict) or set(fila.keys()) != {"Fecha", "Valor"}:
            raise ErrorContratoJSONEconomico("Fila %d: claves distintas de Fecha/Valor" % idx)

        try:
            fecha = validar_fecha_referencia(fila["Fecha"])
        except ErrorFechaInvalida as exc:
            raise ErrorFechaAdaptador("Fila %d: fecha inválida" % idx) from exc
        if fecha in fechas_vistas:
            raise ErrorDominioEconomico("Fila %d: fecha duplicada %s" % (idx, fecha))
        fechas_vistas.add(fecha)

        num = fila["Valor"]
        if not isinstance(num, _NumeroCrudo):
            raise ErrorContratoJSONEconomico("Fila %d: Valor no es un número JSON" % idx)
        try:
            texto, estado, escala = decimal_a_texto_canonico(num.valor_decimal)
        except ErrorDecimalEconomico as exc:
            raise ErrorValorAdaptador("Fila %d: valor numérico inválido" % idx) from exc
        if estado != "positivo":
            raise ErrorDominioEconomico("Fila %d: el tipo de cambio debe ser positivo (%s)" % (idx, estado))

        observaciones.append(
            ObservacionParseada(
                fecha_referencia=fecha,
                valor_decimal=num.valor_decimal,
                valor_decimal_texto=texto,
                estado_valor=estado,
                valor_lexico=num.valor_lexico,
                escala_fuente=escala,
                localizador="json_index=%d" % idx,
            )
        )

    observaciones = tuple(observaciones)
    return ResultadoAdaptador(
        fuente=FUENTE_BCB,
        recurso=RECURSO_BCB,
        codigo_fuente=CODIGO_SERIE_BCB,
        nombre_fuente=VARIABLE_ESPERADA,
        unidad_fuente=UNIDAD_ESPERADA,
        version_adaptador=VERSION_ADAPTADOR,
        actor_automatico=ACTOR_AUTOMATICO,
        cobertura="cobertura_no_demostrada",
        metodologia_estado="pendiente_verificacion",
        fecha_minima=min(o.fecha_referencia for o in observaciones),
        fecha_maxima=max(o.fecha_referencia for o in observaciones),
        filas_recibidas=len(observaciones),
        observaciones=observaciones,
        advertencias=_construir_advertencias(observaciones),
    )


# ------------------------------------------------- CSV auxiliar y comparador
def parsear_csv_bcb_auxiliar(raw_bytes):
    """Parsea el CSV auxiliar (``;``, encabezado ``Fecha;Valor``). Offline.
    ``localizador`` = ``csv_row=N``, N base 0 sobre filas de datos."""
    if not isinstance(raw_bytes, (bytes, bytearray)):
        raise ErrorParseoCSVEconomico("raw_bytes debe ser bytes")
    if not (0 < len(raw_bytes) <= MAX_BYTES_ARTEFACTO):
        raise ErrorParseoCSVEconomico("CSV vacío o excede el tamaño máximo")
    try:
        texto = bytes(raw_bytes).decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise ErrorParseoCSVEconomico("El CSV no es UTF-8 válido") from exc

    lector = csv.reader(io.StringIO(texto, newline=""), delimiter=";", strict=True)
    observaciones = []
    fechas_vistas = set()
    try:
        encabezado = next(lector, None)
        if encabezado != ["Fecha", "Valor"]:
            raise ErrorParseoCSVEconomico("Encabezado distinto de Fecha;Valor")
        for idx, fila in enumerate(lector):
            if idx >= MAX_FILAS_DATOS:
                raise ErrorParseoCSVEconomico("Más de %d filas de datos" % MAX_FILAS_DATOS)
            if len(fila) != 2:
                raise ErrorParseoCSVEconomico("Fila %d: se esperan 2 columnas" % idx)
            fecha_txt, valor_txt = fila
            try:
                fecha = validar_fecha_referencia(fecha_txt)
            except ErrorFechaInvalida as exc:
                raise ErrorParseoCSVEconomico("Fila %d: fecha inválida" % idx) from exc
            if fecha in fechas_vistas:
                raise ErrorParseoCSVEconomico("Fila %d: fecha duplicada %s" % (idx, fecha))
            fechas_vistas.add(fecha)

            if len(valor_txt) > MAX_LONGITUD_TOKEN_NUMERICO or _RE_DECIMAL_CSV.fullmatch(valor_txt) is None:
                raise ErrorParseoCSVEconomico("Fila %d: valor con formato inválido" % idx)
            d = Decimal(valor_txt)
            try:
                texto_c, estado, escala = decimal_a_texto_canonico(d)
            except ErrorDecimalEconomico as exc:
                raise ErrorParseoCSVEconomico("Fila %d: valor fuera de límites" % idx) from exc
            if estado != "positivo":
                raise ErrorParseoCSVEconomico("Fila %d: el valor debe ser positivo (%s)" % (idx, estado))
            observaciones.append(
                ObservacionParseada(
                    fecha_referencia=fecha,
                    valor_decimal=d,
                    valor_decimal_texto=texto_c,
                    estado_valor=estado,
                    valor_lexico=valor_txt,
                    escala_fuente=escala,
                    localizador="csv_row=%d" % idx,
                )
            )
    except csv.Error as exc:
        raise ErrorParseoCSVEconomico("CSV mal formado") from exc

    if not observaciones:
        raise ErrorParseoCSVEconomico("El CSV no tiene filas de datos")
    return tuple(observaciones)


def _indexar_por_fecha(observaciones):
    indice = {}
    for o in observaciones:
        if not isinstance(o, ObservacionParseada):
            raise ErrorAdaptadorBCB("Se esperaban ObservacionParseada")
        if o.fecha_referencia in indice:
            raise ErrorAdaptadorBCB("Fecha repetida: %s" % o.fecha_referencia)
        indice[o.fecha_referencia] = o
    return indice


def comparar_json_vs_csv_offline(resultado_json, obs_csv):
    """Diagnóstico JSON vs CSV por fecha. No muta nada.

    ``coincide_contenido`` es True si no hay fechas exclusivas ni
    diferencias de valor canónico; las diferencias solo léxicas (``6.96`` vs
    ``6.960``) se informan aparte y no lo invalidan.
    """
    if not isinstance(resultado_json, ResultadoAdaptador):
        raise ErrorAdaptadorBCB("resultado_json debe ser ResultadoAdaptador")
    if not isinstance(obs_csv, tuple):
        raise ErrorAdaptadorBCB("obs_csv debe ser tuple")

    ij = _indexar_por_fecha(resultado_json.observaciones)
    ic = _indexar_por_fecha(obs_csv)

    solo_json = tuple(sorted(set(ij) - set(ic)))
    solo_csv = tuple(sorted(set(ic) - set(ij)))
    dif_valor = []
    dif_lex = []
    for fecha in sorted(set(ij) & set(ic)):
        a, b = ij[fecha], ic[fecha]
        if a.valor_decimal_texto != b.valor_decimal_texto:
            dif_valor.append(
                {"fecha": fecha, "json": a.valor_decimal_texto, "csv": b.valor_decimal_texto}
            )
        elif a.valor_lexico != b.valor_lexico or a.escala_fuente != b.escala_fuente:
            dif_lex.append(
                {
                    "fecha": fecha,
                    "json_lexico": a.valor_lexico,
                    "csv_lexico": b.valor_lexico,
                    "json_escala": a.escala_fuente,
                    "csv_escala": b.escala_fuente,
                }
            )
    return {
        "coincide_contenido": not (solo_json or solo_csv or dif_valor),
        "solo_en_json": solo_json,
        "solo_en_csv": solo_csv,
        "diferencias_valor": tuple(dif_valor),
        "diferencias_lexicas": tuple(dif_lex),
    }
