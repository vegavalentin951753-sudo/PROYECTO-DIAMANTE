"""decimal_economico.py - Canonicalización Decimal y validación de fechas.

Módulo genérico (sin reglas de dominio BCB). Solo librería estándar.
No usa sqlite3, disco, red, ``float`` ni aritmética ``Decimal``: el valor se
descompone únicamente con ``Decimal.as_tuple()`` y el texto se arma con
cadenas.
"""

import datetime
import re
from decimal import Decimal

MAX_LONGITUD_TOKEN_NUMERICO = 64
MAX_DIGITOS_COEFICIENTE = 38
MIN_EXPONENTE_AJUSTADO = -18
MAX_EXPONENTE_AJUSTADO = 18
SQLITE_INT64_MIN = -(2**63)
SQLITE_INT64_MAX = (2**63) - 1

_RE_FECHA = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")


class ErrorDecimalEconomico(ValueError):
    """Base de los errores de este módulo."""


class ErrorTipoDecimalInvalido(ErrorDecimalEconomico):
    """La entrada no es un ``Decimal``."""


class ErrorDecimalNoFinito(ErrorDecimalEconomico):
    """NaN, sNaN o infinito."""


class ErrorDecimalFueraDeLimites(ErrorDecimalEconomico):
    """Escala, dígitos o exponente ajustado fuera de los límites."""


class ErrorFechaInvalida(ErrorDecimalEconomico):
    """Fecha que no es ``AAAA-MM-DD`` ASCII y real."""


def decimal_a_texto_canonico(d):
    """Devuelve ``(valor_decimal_texto, estado_valor, escala_fuente)``.

    ``estado_valor`` es ``"cero"``, ``"positivo"`` o ``"negativo"``.
    ``escala_fuente`` es ``-exponente`` tal como vino (ceros finales
    conservados: ``Decimal("6.960")`` -> escala 3, texto ``"6.96"``).
    """
    if not isinstance(d, Decimal):
        raise ErrorTipoDecimalInvalido(
            "Se exige Decimal; llegó %s" % type(d).__name__
        )

    tupla = d.as_tuple()
    signo_bit, digitos_tupla, exp = tupla

    # 'n', 'N' (NaN) y 'F' (infinito) no son enteros.
    if not isinstance(exp, int):
        raise ErrorDecimalNoFinito("Decimal no finito")

    escala_fuente = -exp
    if not (SQLITE_INT64_MIN <= escala_fuente <= SQLITE_INT64_MAX):
        raise ErrorDecimalFueraDeLimites("Escala fuera de rango int64")

    if not (1 <= len(digitos_tupla) <= MAX_DIGITOS_COEFICIENTE):
        raise ErrorDecimalFueraDeLimites(
            "Cantidad de dígitos fuera de [1, %d]" % MAX_DIGITOS_COEFICIENTE
        )

    es_cero = all(dig == 0 for dig in digitos_tupla)
    if es_cero:
        return ("0", "cero", escala_fuente)

    idx0 = 0
    while digitos_tupla[idx0] == 0:
        idx0 += 1

    exp_ajustado = (len(digitos_tupla) - idx0) + exp - 1
    if not (MIN_EXPONENTE_AJUSTADO <= exp_ajustado <= MAX_EXPONENTE_AJUSTADO):
        raise ErrorDecimalFueraDeLimites(
            "Exponente ajustado %d fuera de [%d, %d]"
            % (exp_ajustado, MIN_EXPONENTE_AJUSTADO, MAX_EXPONENTE_AJUSTADO)
        )

    signo = "-" if signo_bit else ""
    estado_valor = "negativo" if signo_bit else "positivo"
    digitos = "".join(str(x) for x in digitos_tupla[idx0:])

    if exp >= 0:
        texto = signo + digitos + ("0" * exp)
    else:
        pos_punto = len(digitos) + exp
        if pos_punto <= 0:
            parte_frac = (("0" * (-pos_punto)) + digitos).rstrip("0")
            texto = signo + "0." + parte_frac
        else:
            parte_entera = digitos[:pos_punto]
            parte_frac = digitos[pos_punto:].rstrip("0")
            if parte_frac:
                texto = signo + parte_entera + "." + parte_frac
            else:
                texto = signo + parte_entera

    return (texto, estado_valor, escala_fuente)


def validar_fecha_referencia(texto):
    """Valida ``AAAA-MM-DD`` (solo dígitos ASCII, fecha real) y la devuelve."""
    if not isinstance(texto, str):
        raise ErrorFechaInvalida("La fecha debe ser str")
    if _RE_FECHA.fullmatch(texto) is None:
        raise ErrorFechaInvalida("Formato de fecha inválido")
    try:
        datetime.date.fromisoformat(texto)
    except ValueError as exc:
        raise ErrorFechaInvalida("Fecha inexistente") from exc
    return texto
