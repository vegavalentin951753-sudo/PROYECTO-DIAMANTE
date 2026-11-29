#!/usr/bin/env python3
"""identidad_texto.py - UNICA definicion de la identidad textual de Diamante.

Contrato (heredado del recolector v2; los hashes historicos NO cambian):

    identidad(texto) = sha256( utf8( strip( colapsar_blancos( NFC(texto) ) ) ) )

  - NFC: formas Unicode canonicamente equivalentes cuentan como el mismo texto
    (el recolector ya guarda `texto_limpio` en NFC, asi que para todo texto
    historico NFC(texto) == texto y el hash no cambia).
  - Blancos: toda secuencia de espacios, tabuladores, saltos de linea (\\n, \\r\\n)
    y demas blancos Unicode (\\s, incluye NBSP) vale UN espacio; se recortan
    los extremos. Las diferencias SOLO de blancos no cambian la identidad.
  - NO se aplica: casefold, quitar tildes, NFKC, quitar BOM/caracteres de ancho
    cero. "Hola" y "hola" son textos distintos; "e" + U+0301 y "é" son el mismo.
  - BOM (U+FEFF): NO es blanco para \\s y `forma_canonica` NO lo elimina ni lo
    rechaza: se CONSERVA como un caracter mas y por eso CAMBIA la identidad.
    Consecuencia: un texto con BOM inicial no coincide con una version
    equivalente almacenada sin BOM (la verificacion falla con
    `texto_no_corresponde`). No hay una prohibicion explicita del BOM; cualquier
    otro texto con BOM (p. ej. una version historica que lo contuviera) se trata
    igual que cualquier otro caracter. Quitarlo o prohibirlo cambiaria hashes
    historicos y requiere estudiar antes los registros existentes.

Solo libreria estandar; no abre la base: recibe una conexion ya abierta.
Lo usan el recolector (al guardar `versiones.hash_texto`) y el extractor
(antes de escribir hechos). `extractor_json.normalizar_texto` es OTRA cosa
(comparar citas, con casefold) y no se usa para identidad.
"""
import hashlib
import re
import unicodedata

_RE_BLANCOS = re.compile(r"\s+")


class IdentidadError(Exception):
    """El texto no es el de la version indicada (o no se puede comprobar).
    `codigo` es estable y sirve para tests y diagnostico."""

    def __init__(self, codigo, mensaje):
        super().__init__(f"{codigo}: {mensaje}")
        self.codigo = codigo
        self.mensaje = mensaje


def forma_canonica(texto):
    """Representacion oficial sobre la que se calcula el hash."""
    return _RE_BLANCOS.sub(" ", unicodedata.normalize("NFC", texto)).strip()


def hash_identidad(texto):
    """sha256 hexadecimal de la forma canonica. Lanza TypeError si no es str y
    UnicodeEncodeError si contiene sustitutos sueltos (no codificables en UTF-8)."""
    if not isinstance(texto, str):
        raise TypeError(f"el texto debe ser str, no {type(texto).__name__}")
    return hashlib.sha256(forma_canonica(texto).encode("utf-8")).hexdigest()


def _corto(h):
    return h[:16] if isinstance(h, str) else repr(h)


def verificar_identidad(conn, version_id, texto):
    """Comprueba, SOLO LEYENDO, que `texto` es el texto de `versiones.id = version_id`.
    Devuelve el hash de identidad si todo coincide; si no, lanza IdentidadError:

      texto_ausente        texto None, no-str o vacio tras normalizar
      texto_no_codificable el texto tiene caracteres que UTF-8 no puede codificar
      version_invalida     version_id no es un entero
      version_inexistente  no hay fila con ese id
      version_inconsistente la fila existe pero su hash_texto no coincide con el
                           hash de su propio texto_limpio (fila historica rara):
                           no se escribe sobre ella hasta revisarla
      texto_no_corresponde el texto recibido tiene otra identidad que la version

    Una clave foranea solo prueba que el id existe; esto prueba que el texto es el suyo."""
    if not isinstance(texto, str) or not forma_canonica(texto):
        raise IdentidadError("texto_ausente", "no hay texto que comparar (vacio, solo blancos o no es texto)")
    if isinstance(version_id, bool) or not isinstance(version_id, int):
        raise IdentidadError("version_invalida", f"version_id debe ser un entero, no {version_id!r}")
    try:
        h_texto = hash_identidad(texto)
    except UnicodeEncodeError as e:
        raise IdentidadError("texto_no_codificable", f"el texto no es UTF-8 valido ({e.reason})") from e
    fila = conn.execute("SELECT hash_texto, texto_limpio FROM versiones WHERE id = ?",
                        (version_id,)).fetchone()
    if fila is None:
        raise IdentidadError("version_inexistente", f"no existe versiones.id={version_id}")
    h_guardado, texto_guardado = fila[0], fila[1]
    try:
        h_recalculado = hash_identidad(texto_guardado)
    except (TypeError, UnicodeEncodeError) as e:
        raise IdentidadError("version_inconsistente",
                             f"versiones.id={version_id}: su texto_limpio no se puede procesar ({e})") from e
    if h_recalculado != h_guardado:
        raise IdentidadError(
            "version_inconsistente",
            f"versiones.id={version_id}: hash_texto guardado {_corto(h_guardado)}... no coincide con el "
            f"hash de su texto_limpio {_corto(h_recalculado)}...; no se escribe hasta revisar esa fila")
    if h_texto != h_guardado:
        raise IdentidadError(
            "texto_no_corresponde",
            f"el texto recibido ({len(texto)} caracteres, hash {_corto(h_texto)}...) no es el de "
            f"versiones.id={version_id} (hash {_corto(h_guardado)}...). Exporta el texto exacto con: "
            f"python diagnostico_db.py exportar {version_id} RUTA")
    return h_texto
