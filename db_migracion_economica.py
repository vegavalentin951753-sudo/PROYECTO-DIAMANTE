"""Migracion economica v4 -> v5 de diamante.db (propuesta v5.3, Fase B).

Este modulo no importa db.py, recolector.py ni extractor_json.py y solo usa libreria estandar.
UNICA excepcion: importa db_setup de forma PEREZOSA (dentro de funciones) para obtener, en una
base EN MEMORIA, la definicion oficial del esquema documental v4 (columnas, indice
ux_hechos_identidad, objetos autorizados). Nunca llama a db_setup sobre la base real. Contiene:

  1. El DDL v5 (cinco tablas economicas, CHECK, FKs RESTRICT, indices parciales unicos
     y triggers append-only / de transicion T1-T10).
  2. migrar_v4_a_v5(db_path), verificar_esquema_v5(db_path_o_conn), detectar_estado_migracion(db_path).
  3. Helpers de ciclo de vida de `versiones_observacion` (evento PRIMERO, luego estados),
     auditoria Python pre-COMMIT y promocion metodologica en lote.

Reglas que este modulo respeta:
  - La migracion usa una conexion dedicada con isolation_level=None, BEGIN IMMEDIATE y DDL
    sentencia por sentencia con conn.execute(): NUNCA el ejecutor de scripts de sqlite3.
  - Triggers con RAISE(ABORT) (nunca FAIL). Sin trigger BEFORE INSERT anti-duplicado.
  - SQLite no tiene triggers diferidos: los nacimientos T1/T2 (version + evento en la misma
    transaccion) los verifica la auditoria Python antes del COMMIT, no un trigger.
  - registro_id (D4): es INTEGER PRIMARY KEY sin AUTOINCREMENT. La GARANTIA REAL es esta: los
    helpers de este modulo NUNCA lo asignan y, en el flujo normal, lo genera SQLite. SQLite NO
    puede impedir que un INSERT directo fije explicitamente el siguiente valor (max+1): un
    trigger no distingue ese caso de un id autogenerado. Lo unico que el trigger AFTER INSERT
    rechaza es un id explicito DISTINTO de max+1 (huecos, saltos o ids menores al maximo).
  - Evitar bases accidentales (H1): una ruta inexistente o no regular se rechaza ANTES de abrir
    ninguna conexion y no crea .db, -wal ni -shm. migrar_v4_a_v5 valida primero, en SOLO LECTURA
    (mode=ro), que haya una base v4 migrable; solo despues abre la conexion de escritura.
  - Los PRAGMA anteriores a BEGIN IMMEDIATE NO los revierte el ROLLBACK de la transaccion.
    journal_mode=WAL se guarda en el propio archivo y es persistente; foreign_keys, synchronous
    y busy_timeout son de la conexion. Por eso nada de eso se toca hasta pasar la validacion.
  - Nada aqui se ejecuta solo: no hay CLI. La migracion solo corre si alguien llama a
    migrar_v4_a_v5() con una ruta, y la propuesta exige hacerlo primero en una COPIA.
"""
import functools
import hashlib
import json
import sqlite3
import unicodedata
from collections import namedtuple
from datetime import datetime, timezone
from pathlib import Path

VERSION_DOCUMENTAL = 4
VERSION_ECONOMICA = 5

TABLAS_V4 = ("documentos", "versiones", "crudos", "hechos", "tareas", "ejecuciones")
TABLAS_V5 = ("series_economicas", "ingestas_economicas", "identidades_observacion",
             "versiones_observacion", "ingesta_observaciones")
_TABLAS_CON_FK = ("ingestas_economicas", "identidades_observacion",
                  "versiones_observacion", "ingesta_observaciones")
_INDICE_HECHOS = "ux_hechos_identidad"


# ------------------------------------------------------------------ errores
class ErrorMigracion(Exception):
    """Fallo de la migracion o de sus precondiciones. No se cambio nada (ROLLBACK)."""


class RutaInvalida(ErrorMigracion):
    """La ruta no existe o no es un archivo regular. No se abrio ninguna conexion ni se creo nada."""


class BaseDocumentalInvalida(ErrorMigracion):
    """La base v4 no cumple la estructura documental esperada. Nada se altero ni se reparo."""

    def __init__(self, problemas):
        super().__init__(f"base documental v4 no valida: {len(problemas)} problema(s): "
                         + "; ".join(problemas[:5]))
        self.problemas = list(problemas)


class EstadoNoMigrable(ErrorMigracion):
    """user_version distinto de 4 (migrable) y de 5 (ya migrada)."""

    def __init__(self, version):
        super().__init__(f"user_version={version}: solo se migra desde 4; 5 ya esta migrada")
        self.version = version


class EsquemaV5Incompleto(ErrorMigracion):
    """El esquema v5 no coincide con el esperado. No se repara solo."""

    def __init__(self, problemas):
        super().__init__(f"esquema v5 incompleto o distinto: {len(problemas)} problema(s): "
                         + "; ".join(problemas[:5]))
        self.problemas = list(problemas)


class AuditoriaFallida(Exception):
    """La auditoria pre-COMMIT encontro inconsistencias: se hace ROLLBACK total."""

    def __init__(self, problemas):
        super().__init__(f"auditoria pre-COMMIT fallida: {len(problemas)} problema(s): "
                         + "; ".join(problemas[:5]))
        self.problemas = list(problemas)


class TransicionInvalida(Exception):
    """La accion pedida no es una transicion permitida para el estado actual de la version."""


class PromocionMetodologicaRechazada(Exception):
    """Una candidata del lote no cumple 'el unico cambio es metodologico'."""

    def __init__(self, version_id, razon):
        super().__init__(f"version {version_id}: {razon}")
        self.version_id = version_id
        self.razon = razon


class IntegridadHuella(Exception):
    """Misma huella con campos semanticos distintos: nunca debe pasar."""


# ------------------------------------------------------------------ DDL v5
def _ck_utc(c):
    return (f"({c} GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T[0-9][0-9]:[0-9][0-9]:[0-9][0-9]Z' "
            f"AND strftime('%Y-%m-%dT%H:%M:%SZ', {c}) IS {c})")


def _ck_fecha(c):
    return (f"({c} GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]' AND date({c}) IS {c})")


def _ck_hex64(c):
    return f"(length({c}) = 64 AND {c} NOT GLOB '*[^0-9a-f]*')"


_ESTADOS_SEL = "('actual','sustituida','pendiente_revision','descartada')"
_ESTADOS_METOD = "('documentada','no_documentada','pendiente_verificacion')"

_SQL_SERIES = f"""CREATE TABLE series_economicas (
    serie_id             INTEGER PRIMARY KEY,
    fuente               TEXT NOT NULL CHECK (length(trim(fuente)) > 0),
    recurso              TEXT NOT NULL CHECK (length(trim(recurso)) > 0),
    codigo_fuente        TEXT NOT NULL CHECK (length(trim(codigo_fuente)) > 0),
    nombre_fuente        TEXT NOT NULL CHECK (length(trim(nombre_fuente)) > 0),
    unidad_fuente        TEXT NOT NULL CHECK (length(trim(unidad_fuente)) > 0),
    semantica_temporal   TEXT NOT NULL CHECK (length(trim(semantica_temporal)) > 0),
    cadencia_declarada   TEXT CHECK (cadencia_declarada IS NULL OR length(trim(cadencia_declarada)) > 0),
    estado_cadencia      TEXT NOT NULL CHECK (estado_cadencia IN {_ESTADOS_METOD}),
    referencia_cadencia  TEXT CHECK (referencia_cadencia IS NULL OR length(trim(referencia_cadencia)) > 0),
    activa               INTEGER NOT NULL DEFAULT 1 CHECK (activa IN (0, 1)),
    creada_en_utc        TEXT NOT NULL CHECK {_ck_utc('creada_en_utc')},
    actualizada_en_utc   TEXT NOT NULL CHECK {_ck_utc('actualizada_en_utc')},
    CONSTRAINT ck_series_cadencia CHECK (estado_cadencia <> 'documentada'
        OR (cadencia_declarada IS NOT NULL AND referencia_cadencia IS NOT NULL)),
    CONSTRAINT ux_series_identidad UNIQUE (fuente, recurso, codigo_fuente)
)"""

_SQL_INGESTAS = f"""CREATE TABLE ingestas_economicas (
    ingesta_id                    INTEGER PRIMARY KEY,
    serie_id                      INTEGER NOT NULL REFERENCES series_economicas(serie_id) ON DELETE RESTRICT,
    uuid_captura                  TEXT NOT NULL UNIQUE CHECK (length(trim(uuid_captura)) > 0),
    url_solicitada                TEXT NOT NULL CHECK (length(url_solicitada) > 0),
    url_final                     TEXT CHECK (url_final IS NULL OR length(url_final) > 0),
    metodo_http                   TEXT NOT NULL CHECK (length(metodo_http) > 0 AND metodo_http = upper(metodo_http)),
    capturada_en_utc              TEXT NOT NULL CHECK {_ck_utc('capturada_en_utc')},
    http_status                   INTEGER NOT NULL CHECK (http_status BETWEEN 100 AND 599),
    content_type                  TEXT,
    formato                       TEXT NOT NULL CHECK (formato IN ('json','csv')),
    nombre_archivo                TEXT NOT NULL CHECK (length(nombre_archivo) > 0),
    sha256                        TEXT NOT NULL CHECK {_ck_hex64('sha256')},
    tamano_bytes                  INTEGER NOT NULL CHECK (tamano_bytes >= 0),
    ruta_original                 TEXT NOT NULL CHECK (length(ruta_original) > 0),
    ruta_manifiesto               TEXT NOT NULL CHECK (length(ruta_manifiesto) > 0),
    version_adaptador             TEXT NOT NULL CHECK (length(version_adaptador) > 0),
    cobertura                     TEXT NOT NULL DEFAULT 'cobertura_no_demostrada'
        CHECK (cobertura IN ('snapshot_completo_de_recurso','cobertura_no_demostrada')),
    fecha_minima                  TEXT CHECK (fecha_minima IS NULL OR {_ck_fecha('fecha_minima')}),
    fecha_maxima                  TEXT CHECK (fecha_maxima IS NULL OR {_ck_fecha('fecha_maxima')}),
    filas_recibidas               INTEGER CHECK (filas_recibidas IS NULL OR filas_recibidas >= 0),
    filas_nuevas                  INTEGER CHECK (filas_nuevas IS NULL OR filas_nuevas >= 0),
    filas_con_cambio_o_conflicto  INTEGER CHECK (filas_con_cambio_o_conflicto IS NULL OR filas_con_cambio_o_conflicto >= 0),
    filas_sin_cambios             INTEGER CHECK (filas_sin_cambios IS NULL OR filas_sin_cambios >= 0),
    estado                        TEXT NOT NULL DEFAULT 'capturada'
        CHECK (estado IN ('capturada','validada','persistida','fallida')),
    diagnostico                   TEXT,
    CONSTRAINT ck_ing_rango CHECK ((fecha_minima IS NULL AND fecha_maxima IS NULL)
        OR (fecha_minima IS NOT NULL AND fecha_maxima IS NOT NULL AND fecha_minima <= fecha_maxima)),
    CONSTRAINT ck_ing_contadores CHECK (
        (filas_recibidas IS NULL AND filas_nuevas IS NULL
            AND filas_con_cambio_o_conflicto IS NULL AND filas_sin_cambios IS NULL)
        OR (filas_recibidas IS NOT NULL AND filas_nuevas IS NOT NULL
            AND filas_con_cambio_o_conflicto IS NOT NULL AND filas_sin_cambios IS NOT NULL
            AND filas_recibidas = filas_nuevas + filas_con_cambio_o_conflicto + filas_sin_cambios)),
    CONSTRAINT ck_ing_persistida CHECK (estado <> 'persistida' OR filas_recibidas IS NOT NULL),
    CONSTRAINT ck_ing_fallida CHECK (estado <> 'fallida' OR (diagnostico IS NOT NULL AND length(diagnostico) > 0))
)"""

_SQL_IDENTIDADES = f"""CREATE TABLE identidades_observacion (
    identidad_observacion_id  INTEGER PRIMARY KEY,
    serie_id                  INTEGER NOT NULL REFERENCES series_economicas(serie_id) ON DELETE RESTRICT,
    fecha_referencia          TEXT NOT NULL CHECK {_ck_fecha('fecha_referencia')},
    creada_en_utc             TEXT NOT NULL CHECK {_ck_utc('creada_en_utc')},
    CONSTRAINT ux_identidad UNIQUE (serie_id, fecha_referencia)
)"""

_SQL_VERSIONES = f"""CREATE TABLE versiones_observacion (
    version_observacion_id    INTEGER PRIMARY KEY,
    identidad_observacion_id  INTEGER NOT NULL
        REFERENCES identidades_observacion(identidad_observacion_id) ON DELETE RESTRICT,
    secuencia                 INTEGER NOT NULL CHECK (secuencia >= 1),
    valor_decimal_texto       TEXT NOT NULL,
    estado_valor              TEXT NOT NULL CHECK (estado_valor IN ('positivo','cero','negativo')),
    metodologia_estado        TEXT NOT NULL CHECK (metodologia_estado IN {_ESTADOS_METOD}),
    metodologia_codigo        TEXT CHECK (metodologia_codigo IS NULL OR length(trim(metodologia_codigo)) > 0),
    metodologia_etiqueta      TEXT CHECK (metodologia_etiqueta IS NULL OR length(trim(metodologia_etiqueta)) > 0),
    metodologia_referencia    TEXT CHECK (metodologia_referencia IS NULL OR length(trim(metodologia_referencia)) > 0),
    metodologia_hash          TEXT CHECK (metodologia_hash IS NULL OR length(trim(metodologia_hash)) > 0),
    huella_contenido          TEXT NOT NULL CHECK {_ck_hex64('huella_contenido')},
    registrada_en_utc         TEXT NOT NULL CHECK {_ck_utc('registrada_en_utc')},
    estado_seleccion          TEXT NOT NULL CHECK (estado_seleccion IN {_ESTADOS_SEL}),
    CONSTRAINT ck_vo_valor CHECK (
        length(valor_decimal_texto) BETWEEN 1 AND 80
        AND (valor_decimal_texto GLOB '[0-9]*' OR valor_decimal_texto GLOB '-[0-9]*')
        AND valor_decimal_texto NOT GLOB '*[^0-9.-]*'
        AND instr(substr(valor_decimal_texto, 2), '-') = 0
        AND valor_decimal_texto NOT GLOB '*.'
        AND length(valor_decimal_texto) - length(replace(valor_decimal_texto, '.', '')) <= 1
        AND (instr(valor_decimal_texto, '.') = 0 OR valor_decimal_texto NOT GLOB '*0')
        AND valor_decimal_texto NOT GLOB '0[0-9]*'
        AND valor_decimal_texto NOT GLOB '-0[0-9]*'
        AND valor_decimal_texto <> '-0'),
    CONSTRAINT ck_vo_estado_valor CHECK (
        (estado_valor = 'cero' AND valor_decimal_texto = '0')
        OR (estado_valor = 'negativo' AND substr(valor_decimal_texto, 1, 1) = '-')
        OR (estado_valor = 'positivo' AND substr(valor_decimal_texto, 1, 1) <> '-' AND valor_decimal_texto <> '0')),
    CONSTRAINT ck_vo_metodologia CHECK (
        (metodologia_estado = 'documentada' AND metodologia_referencia IS NOT NULL)
        OR (metodologia_estado <> 'documentada' AND metodologia_codigo IS NULL
            AND metodologia_referencia IS NULL AND metodologia_hash IS NULL)),
    CONSTRAINT ux_vo_secuencia UNIQUE (identidad_observacion_id, secuencia),
    CONSTRAINT ux_vo_huella UNIQUE (identidad_observacion_id, huella_contenido)
)"""

_SQL_INGESTA_OBS = f"""CREATE TABLE ingesta_observaciones (
    registro_id             INTEGER PRIMARY KEY,
    tipo_registro           TEXT NOT NULL CHECK (tipo_registro IN ('procedencia_captura','evento_seleccion')),
    version_observacion_id  INTEGER NOT NULL
        REFERENCES versiones_observacion(version_observacion_id) ON DELETE RESTRICT,
    registrado_en_utc       TEXT NOT NULL CHECK {_ck_utc('registrado_en_utc')},
    ingesta_id              INTEGER REFERENCES ingestas_economicas(ingesta_id) ON DELETE RESTRICT,
    localizador             TEXT,
    valor_lexico            TEXT,
    escala_fuente           INTEGER,
    resultado_validacion    TEXT,
    accion_seleccion        TEXT,
    estado_anterior         TEXT,
    estado_nuevo            TEXT,
    version_desplazada_id   INTEGER REFERENCES versiones_observacion(version_observacion_id) ON DELETE RESTRICT,
    actor                   TEXT,
    motivo                  TEXT,
    CONSTRAINT ck_io_desplazada_distinta CHECK (
        version_desplazada_id IS NULL OR version_desplazada_id <> version_observacion_id),
    CONSTRAINT ck_io_procedencia CHECK (tipo_registro <> 'procedencia_captura' OR (
        ingesta_id IS NOT NULL
        AND localizador IS NOT NULL
        AND localizador GLOB 'json_index=[0-9]*'
        AND localizador NOT GLOB 'json_index=*[^0-9]*'
        AND localizador NOT GLOB 'json_index=0[0-9]*'
        AND valor_lexico IS NOT NULL AND length(valor_lexico) BETWEEN 1 AND 64
        AND escala_fuente IS NOT NULL
        AND resultado_validacion IS NOT NULL
        AND resultado_validacion IN ('valida','valida_con_advertencias')
        AND accion_seleccion IS NULL AND estado_anterior IS NULL AND estado_nuevo IS NULL
        AND version_desplazada_id IS NULL AND actor IS NULL AND motivo IS NULL)),
    CONSTRAINT ck_io_evento CHECK (tipo_registro <> 'evento_seleccion' OR (
        localizador IS NULL AND valor_lexico IS NULL AND escala_fuente IS NULL
        AND resultado_validacion IS NULL
        AND actor IS NOT NULL AND length(trim(actor)) > 0
        AND motivo IS NOT NULL AND length(trim(motivo)) > 0
        AND accion_seleccion IS NOT NULL AND estado_nuevo IS NOT NULL
        AND estado_nuevo IN {_ESTADOS_SEL}
        AND (estado_anterior IS NULL OR estado_anterior IN {_ESTADOS_SEL})
        AND (
            (accion_seleccion = 'alta_actual' AND estado_nuevo = 'actual'
                AND estado_anterior IS NULL AND version_desplazada_id IS NULL
                AND ingesta_id IS NOT NULL AND actor NOT GLOB 'manual:*')
            OR (accion_seleccion = 'conflicto_pendiente' AND estado_nuevo = 'pendiente_revision'
                AND (estado_anterior IS NULL OR estado_anterior = 'sustituida')
                AND version_desplazada_id IS NULL
                AND ingesta_id IS NOT NULL AND actor NOT GLOB 'manual:*')
            OR (accion_seleccion = 'promocion_manual' AND estado_nuevo = 'actual'
                AND estado_anterior IS NOT NULL AND estado_anterior = 'pendiente_revision'
                AND actor GLOB 'manual:?*')
            OR (accion_seleccion = 'reversion_manual' AND estado_nuevo = 'actual'
                AND estado_anterior IS NOT NULL AND estado_anterior = 'sustituida'
                AND actor GLOB 'manual:?*')
            OR (accion_seleccion = 'descarte_manual' AND estado_nuevo = 'descartada'
                AND estado_anterior IS NOT NULL
                AND estado_anterior IN ('pendiente_revision','sustituida','actual')
                AND version_desplazada_id IS NULL AND actor GLOB 'manual:?*')
            OR (accion_seleccion = 'reapertura_manual' AND estado_nuevo = 'pendiente_revision'
                AND estado_anterior IS NOT NULL AND estado_anterior = 'descartada'
                AND version_desplazada_id IS NULL
                AND ingesta_id IS NULL AND actor GLOB 'manual:?*')
        )))
)"""

_SQL_INDICES = (
    "CREATE INDEX ix_ingestas_serie ON ingestas_economicas (serie_id, capturada_en_utc)",
    "CREATE INDEX ix_ingestas_sha256 ON ingestas_economicas (sha256)",
    "CREATE UNIQUE INDEX ux_vo_actual_por_identidad ON versiones_observacion (identidad_observacion_id) "
    "WHERE estado_seleccion = 'actual'",
    "CREATE UNIQUE INDEX ux_io_procedencia ON ingesta_observaciones "
    "(ingesta_id, version_observacion_id, localizador) WHERE tipo_registro = 'procedencia_captura'",
    "CREATE INDEX ix_io_version ON ingesta_observaciones (version_observacion_id, tipo_registro)",
    "CREATE INDEX ix_io_desplazada ON ingesta_observaciones (version_desplazada_id)",
    "CREATE INDEX ix_io_ingesta ON ingesta_observaciones (ingesta_id)",
    "CREATE INDEX ix_io_tipo_fecha ON ingesta_observaciones (tipo_registro, registrado_en_utc)",
)


def _cambia(columnas):
    return " OR ".join(f"OLD.{c} IS NOT NEW.{c}" for c in columnas)


def _trigger_bloqueo(nombre, momento, tabla, mensaje, cuando=None):
    cond = f"\nWHEN {cuando}" if cuando else ""
    return (f"CREATE TRIGGER {nombre} BEFORE {momento} ON {tabla}{cond}\n"
            f"BEGIN SELECT RAISE(ABORT, '{mensaje}'); END")


# Ultimo evento que referencia a la version OLD (como objetivo o como desplazada). Un evento
# solo autoriza un UPDATE si es el ULTIMO y su estado_anterior sigue siendo el estado actual
# de la fila: una vez usado, el estado cambia y el evento queda "consumido". Asi se liga el
# evento a la transaccion sin necesitar un id de transaccion (SQLite no lo tiene).
_ULTIMO_EVENTO = """e.tipo_registro = 'evento_seleccion'
      AND e.registro_id = (SELECT MAX(r.registro_id) FROM ingesta_observaciones r
                           WHERE r.tipo_registro = 'evento_seleccion'
                             AND (r.version_observacion_id = OLD.version_observacion_id
                                  OR r.version_desplazada_id = OLD.version_observacion_id))"""


def _trigger_transicion(nombre, tid, viejo, nuevo, accion, desplazada_sustituida=False):
    extra = ""
    if desplazada_sustituida:
        extra = f"""
  SELECT RAISE(ABORT, '{tid}: la version desplazada debe quedar sustituida antes de promover')
  WHERE EXISTS (
    SELECT 1 FROM ingesta_observaciones e
    WHERE {_ULTIMO_EVENTO}
      AND e.version_desplazada_id IS NOT NULL
      AND (SELECT d.estado_seleccion FROM versiones_observacion d
           WHERE d.version_observacion_id = e.version_desplazada_id) <> 'sustituida'
  );"""
    return f"""CREATE TRIGGER {nombre} BEFORE UPDATE OF estado_seleccion ON versiones_observacion
WHEN OLD.estado_seleccion = '{viejo}' AND NEW.estado_seleccion = '{nuevo}'
BEGIN
  SELECT RAISE(ABORT, '{tid}: falta el evento_seleccion {accion} autorizador ({viejo} -> {nuevo})')
  WHERE NOT EXISTS (
    SELECT 1 FROM ingesta_observaciones e
    WHERE {_ULTIMO_EVENTO}
      AND e.version_observacion_id = OLD.version_observacion_id
      AND e.accion_seleccion = '{accion}'
      AND e.estado_anterior = '{viejo}' AND e.estado_nuevo = '{nuevo}'
  );{extra}
END"""


_COLS_VERSION_INMUTABLES = (
    "version_observacion_id", "identidad_observacion_id", "secuencia", "valor_decimal_texto",
    "estado_valor", "metodologia_estado", "metodologia_codigo", "metodologia_etiqueta",
    "metodologia_referencia", "metodologia_hash", "huella_contenido", "registrada_en_utc")
_COLS_INGESTA_INMUTABLES = (
    "ingesta_id", "serie_id", "uuid_captura", "url_solicitada", "url_final", "metodo_http",
    "capturada_en_utc", "http_status", "content_type", "formato", "nombre_archivo", "sha256",
    "tamano_bytes", "ruta_original", "ruta_manifiesto", "version_adaptador")
_COLS_SERIE_INMUTABLES = ("serie_id", "fuente", "recurso", "codigo_fuente", "unidad_fuente", "creada_en_utc")

_SQL_TRIGGERS = (
    # ---- series / ingestas / identidades
    _trigger_bloqueo("trg_series_no_delete", "DELETE", "series_economicas",
                     "append-only: delete prohibido en series_economicas"),
    _trigger_bloqueo("trg_series_inmutables", "UPDATE", "series_economicas",
                     "inmutable: identidad y unidad de la serie no se modifican",
                     _cambia(_COLS_SERIE_INMUTABLES)),
    _trigger_bloqueo("trg_ingestas_no_delete", "DELETE", "ingestas_economicas",
                     "append-only: delete prohibido en ingestas_economicas"),
    _trigger_bloqueo("trg_ingestas_inmutables", "UPDATE", "ingestas_economicas",
                     "inmutable: la evidencia de la captura no se modifica",
                     _cambia(_COLS_INGESTA_INMUTABLES)),
    _trigger_bloqueo("trg_identidades_no_delete", "DELETE", "identidades_observacion",
                     "append-only: delete prohibido en identidades_observacion"),
    _trigger_bloqueo("trg_identidades_no_update", "UPDATE", "identidades_observacion",
                     "append-only: update prohibido en identidades_observacion"),
    # ---- versiones_observacion
    _trigger_bloqueo("trg_vo_no_delete", "DELETE", "versiones_observacion",
                     "append-only: delete prohibido"),
    _trigger_bloqueo("trg_vo_inmutable", "UPDATE", "versiones_observacion",
                     "append-only: update contenido prohibido", _cambia(_COLS_VERSION_INMUTABLES)),
    # Nacimiento: solo se nace 'actual' (T1) o 'pendiente_revision' (T2). El EVENTO de nacimiento
    # NO lo valida un trigger (no hay triggers diferidos): lo audita Python antes del COMMIT.
    _trigger_bloqueo("trg_vo_nacimiento_estado", "INSERT", "versiones_observacion",
                     "transicion no permitida: una version solo nace actual o pendiente_revision",
                     "NEW.estado_seleccion NOT IN ('actual','pendiente_revision')"),
    # Transiciones permitidas (T3..T8, T10) + desplazamiento (efecto de T4/T5)
    _trigger_transicion("trg_vo_t3_reaparicion", "T3", "sustituida", "pendiente_revision",
                        "conflicto_pendiente"),
    _trigger_transicion("trg_vo_t4_promocion", "T4", "pendiente_revision", "actual",
                        "promocion_manual", desplazada_sustituida=True),
    _trigger_transicion("trg_vo_t5_reversion", "T5", "sustituida", "actual",
                        "reversion_manual", desplazada_sustituida=True),
    _trigger_transicion("trg_vo_t6_descarte_pendiente", "T6", "pendiente_revision", "descartada",
                        "descarte_manual"),
    _trigger_transicion("trg_vo_t7_descarte_sustituida", "T7", "sustituida", "descartada",
                        "descarte_manual"),
    _trigger_transicion("trg_vo_t8_descarte_actual", "T8", "actual", "descartada",
                        "descarte_manual"),
    _trigger_transicion("trg_vo_t10_reapertura", "T10", "descartada", "pendiente_revision",
                        "reapertura_manual"),
    f"""CREATE TRIGGER trg_vo_desplazamiento_t4_t5 BEFORE UPDATE OF estado_seleccion ON versiones_observacion
WHEN OLD.estado_seleccion = 'actual' AND NEW.estado_seleccion = 'sustituida'
BEGIN
  SELECT RAISE(ABORT, 'desplazamiento: falta el evento promocion_manual/reversion_manual que desplaza a esta version')
  WHERE NOT EXISTS (
    SELECT 1 FROM ingesta_observaciones e
    WHERE {_ULTIMO_EVENTO}
      AND e.version_desplazada_id = OLD.version_observacion_id
      AND e.accion_seleccion IN ('promocion_manual','reversion_manual')
      AND e.estado_nuevo = 'actual'
  );
END""",
    """CREATE TRIGGER trg_vo_transicion_prohibida BEFORE UPDATE OF estado_seleccion ON versiones_observacion
WHEN OLD.estado_seleccion <> NEW.estado_seleccion AND NOT (
       (OLD.estado_seleccion = 'pendiente_revision' AND NEW.estado_seleccion IN ('actual','descartada'))
    OR (OLD.estado_seleccion = 'sustituida' AND NEW.estado_seleccion IN ('pendiente_revision','actual','descartada'))
    OR (OLD.estado_seleccion = 'actual' AND NEW.estado_seleccion IN ('descartada','sustituida'))
    OR (OLD.estado_seleccion = 'descartada' AND NEW.estado_seleccion = 'pendiente_revision'))
BEGIN SELECT RAISE(ABORT, 'transicion de estado_seleccion no permitida'); END""",
    # ---- ingesta_observaciones
    _trigger_bloqueo("trg_io_no_update", "UPDATE", "ingesta_observaciones",
                     "append-only: update prohibido en ingesta_observaciones"),
    _trigger_bloqueo("trg_io_no_delete", "DELETE", "ingesta_observaciones",
                     "append-only: delete prohibido en ingesta_observaciones"),
    """CREATE TRIGGER trg_io_desplazada_misma_identidad BEFORE INSERT ON ingesta_observaciones
WHEN NEW.version_desplazada_id IS NOT NULL
BEGIN
  SELECT RAISE(ABORT, 'version desplazada de otra identidad que la version objetivo')
  WHERE (SELECT v.identidad_observacion_id FROM versiones_observacion v
         WHERE v.version_observacion_id = NEW.version_desplazada_id)
     IS NOT (SELECT v.identidad_observacion_id FROM versiones_observacion v
             WHERE v.version_observacion_id = NEW.version_observacion_id);
END""",
    # D4 (garantia real, ver docstring del modulo): los helpers nunca asignan registro_id y, en el
    # flujo normal, lo genera SQLite. Este trigger NO puede distinguir un INSERT directo que fija
    # explicitamente max+1 de un id autogenerado (ambos se aceptan); solo rechaza un id explicito
    # DISTINTO de max+1: huecos, saltos o ids menores al maximo.
    """CREATE TRIGGER trg_io_registro_secuencial AFTER INSERT ON ingesta_observaciones
WHEN NEW.registro_id <> COALESCE((SELECT MAX(r.registro_id) FROM ingesta_observaciones r
                                  WHERE r.registro_id < NEW.registro_id), 0) + 1
  OR EXISTS (SELECT 1 FROM ingesta_observaciones r WHERE r.registro_id > NEW.registro_id)
BEGIN SELECT RAISE(ABORT, 'registro_id: solo se acepta el siguiente (max+1); asignacion explicita de otro id prohibida'); END""",
)

# Orden de ejecucion: tablas (dependencias primero), indices, triggers.
DDL_V5 = (_SQL_SERIES, _SQL_INGESTAS, _SQL_IDENTIDADES, _SQL_VERSIONES, _SQL_INGESTA_OBS) \
    + _SQL_INDICES + _SQL_TRIGGERS


# ------------------------------------------------------------------ verificacion de estructura
def _sql_canonico(sql):
    """Sin blancos y en minusculas SOLO fuera de literales '...'."""
    out, en_literal = [], False
    for ch in sql:
        if ch == "'":
            en_literal = not en_literal
            out.append(ch)
        elif en_literal:
            out.append(ch)
        elif not ch.isspace():
            out.append(ch.lower())
    return "".join(out)


@functools.lru_cache(maxsize=8)
def _esperado(ddl):
    """{(tipo, nombre): sql_canonico} del esquema v5, creado en una base en memoria."""
    m = sqlite3.connect(":memory:")
    try:
        for sentencia in ddl:
            m.execute(sentencia)
        return {(t, n): _sql_canonico(s) for t, n, s in
                m.execute("SELECT type, name, sql FROM sqlite_master WHERE sql IS NOT NULL")}
    finally:
        m.close()


@functools.lru_cache(maxsize=1)
def _esperado_documental():
    """Retrato COMPLETO del esquema documental v4 OFICIAL, obtenido con db_setup.aplicar_esquema()
    sobre una base EN MEMORIA (import perezoso). Nunca toca la base real.

    Devuelve la tupla (columnas, objetos, sqls):
      columnas : {tabla: {columna: tipo_declarado_en_mayusculas}} de las 6 tablas documentales.
      objetos  : frozenset de (tipo, nombre) de TODOS los objetos oficiales (table, index, trigger,
                 view), ignorando los internos de SQLite (sqlite_*, p. ej. autoindices).
      sqls     : {(tipo, nombre): _sql_canonico(sql)} de TODOS esos objetos, no solo de las tablas:
                 un indice, trigger o vista reescrito con el mismo nombre tambien es otra base.
    Las tres posiciones conservan su significado: _oficiales_v5() sigue leyendo objetos ([1])."""
    import db_setup                                              # import perezoso
    m = sqlite3.connect(":memory:")
    try:
        db_setup.aplicar_esquema(m)
        columnas = {t: {r[1]: (r[2] or "").upper() for r in m.execute(f"PRAGMA table_info({t})")}
                    for t in TABLAS_V4}
        filas = [(t, n, s) for t, n, s in m.execute("SELECT type, name, sql FROM sqlite_master")
                 if not n.startswith("sqlite_")]
        objetos = frozenset((t, n) for t, n, _s in filas)
        sqls = {(t, n): _sql_canonico(s) for t, n, s in filas if s is not None}
        return columnas, objetos, sqls
    finally:
        m.close()


def objetos_v5():
    """Lista ordenada de (tipo, nombre) de los objetos economicos que debe tener un esquema v5 completo."""
    return sorted(_esperado(tuple(DDL_V5)))


def _oficiales_v5():
    """Conjunto de TODOS los objetos autorizados en una base v5: documentales v4 + economicos v5."""
    return _esperado_documental()[1] | frozenset(_esperado(tuple(DDL_V5)))


def _problemas_objetos_no_autorizados(conn, oficiales):
    """H3, sentido inverso: cualquier tabla, indice explicito, trigger o vista que no pertenezca al
    conjunto oficial. Se ignoran los objetos internos de SQLite (nombre sqlite_*, p. ej. autoindices)."""
    problemas = []
    for tipo, nombre in conn.execute("SELECT type, name FROM sqlite_master"):
        if nombre.startswith("sqlite_"):
            continue
        if (tipo, nombre) not in oficiales:
            problemas.append(f"objeto no autorizado {tipo} {nombre}")
    return sorted(problemas)


def _problemas_estructura(conn):
    """Objetos v5 que faltan o difieren (definicion exacta) + objetos NO autorizados (H3)."""
    esperado = _esperado(tuple(DDL_V5))
    real = {(t, n): _sql_canonico(s) for t, n, s in
            conn.execute("SELECT type, name, sql FROM sqlite_master WHERE sql IS NOT NULL")}
    problemas = []
    for clave in sorted(esperado):
        tipo, nombre = clave
        if clave not in real:
            problemas.append(f"falta {tipo} {nombre}")
        elif real[clave] != esperado[clave]:
            problemas.append(f"{tipo} {nombre} difiere de la definicion esperada")
    problemas.extend(_problemas_objetos_no_autorizados(conn, _oficiales_v5()))
    return problemas


def _tablas_existentes(conn):
    return {f[0] for f in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}


def _problemas_base_documental(conn):
    """H2. Solo lectura. Prevalidacion BIDIRECCIONAL de la base documental v4 ANTES de tocar
    journal_mode o ejecutar DDL economico. NO repara nada.

    Sentido oficial -> real: todo objeto de _esperado_documental() (las 6 tablas y TODOS sus
    indices, triggers y vistas) debe existir aqui con la misma definicion canonica _sql_canonico.
    Se comprueban ademas, para un diagnostico fino, nombre y tipo declarado de las columnas
    documentales, y la unicidad real (PRAGMA index_list: unique == 1) + la huella oficial
    (db_setup.estado_indice_hechos: columnas, expresiones, orden, collation, parcial) de
    ux_hechos_identidad.
    Sentido real -> oficial (H3): cualquier objeto ajeno al esquema v4 es un problema; se ignoran
    los internos de SQLite (sqlite_*).
    Nada se tolera por parecido: una columna extra, un PK/FK/CHECK/UNIQUE distinto o un indice
    reescrito con el mismo nombre cambian el SQL guardado en sqlite_master y se rechazan."""
    import db_setup                                              # import perezoso
    columnas_esp, objetos_esp, sqls_esp = _esperado_documental()
    existentes = _tablas_existentes(conn)
    reales = {(t, n): s for t, n, s in conn.execute("SELECT type, name, sql FROM sqlite_master")
              if not n.startswith("sqlite_")}
    problemas = []

    # (1) oficial -> real: existencia y definicion de TODOS los objetos, no solo de las 6 tablas.
    for tipo, nombre in sorted(objetos_esp):
        clave = (tipo, nombre)
        if clave not in reales:
            if tipo == "table" and nombre in TABLAS_V4:
                problemas.append(f"falta la tabla documental {nombre}")
            else:
                problemas.append(f"falta {tipo} {nombre}")
            continue
        sql_esp, sql_real = sqls_esp.get(clave), reales[clave]
        if sql_esp is not None and (sql_real is None or _sql_canonico(sql_real) != sql_esp):
            problemas.append(f"{tipo} {nombre} difiere de la definicion SQL oficial")

    # (2) columnas documentales: nombre y tipo declarado segun la definicion oficial.
    for t in TABLAS_V4:
        if t not in existentes:
            continue
        cols = {r[1]: (r[2] or "").upper() for r in conn.execute(f"PRAGMA table_info({t})")}
        for col, tipo in sorted(columnas_esp[t].items()):
            if col not in cols:
                problemas.append(f"falta la columna documental {t}.{col}")
            elif cols[col] != tipo:
                problemas.append(f"columna documental {t}.{col}: tipo {cols[col]!r}, "
                                 f"se esperaba {tipo!r}")

    # (3) ux_hechos_identidad: unicidad real y huella oficial. Su ausencia o su texto distinto
    #     ya los reporto (1); aqui no se duplica el diagnostico.
    if "hechos" in existentes:
        fila = next((r for r in conn.execute("PRAGMA index_list(hechos)")
                     if r[1] == _INDICE_HECHOS), None)
        if fila is not None:
            if fila[2] != 1:
                problemas.append(f"el indice {_INDICE_HECHOS} no es UNIQUE (unique != 1)")
            estado, _detalle = db_setup.estado_indice_hechos(conn)
            if estado != "ok":
                problemas.append(f"el indice {_INDICE_HECHOS} no tiene la definicion esperada "
                                 f"(estado: {estado})")

    # (4) real -> oficial: nada que no pertenezca al esquema v4.
    problemas.extend(_problemas_objetos_no_autorizados(conn, objetos_esp))
    return sorted(problemas)


def _problemas_fk(conn, tablas=None):
    """foreign_key_check: de toda la base si tablas es None; si no, solo de esas tablas."""
    problemas = []
    if tablas is None:
        filas = list(conn.execute("PRAGMA foreign_key_check"))
        problemas = [f"foreign_key_check: tabla {f[0]} rowid {f[1]} -> {f[2]}" for f in filas]
    else:
        existentes = _tablas_existentes(conn)
        for t in tablas:
            if t in existentes:
                for f in conn.execute(f"PRAGMA foreign_key_check({t})"):
                    problemas.append(f"foreign_key_check: tabla {f[0]} rowid {f[1]} -> {f[2]}")
    return problemas


ResultadoVerificacion = namedtuple("ResultadoVerificacion", "ok problemas user_version pragmas")


def _user_version(conn):
    return conn.execute("PRAGMA user_version").fetchone()[0]


def _exigir_archivo_regular(db_path):
    """H1. Rechaza rutas inexistentes o no regulares ANTES de abrir cualquier conexion: asi sqlite3
    jamas llega a crear un .db, -wal o -shm por un error de ruta. Devuelve un Path."""
    try:
        ruta = Path(db_path)
    except TypeError as e:
        raise RutaInvalida(f"ruta invalida: {db_path!r}") from e
    if not ruta.exists():
        raise RutaInvalida(f"la ruta no existe: {ruta}")
    if not ruta.is_file():
        raise RutaInvalida(f"la ruta no es un archivo regular: {ruta}")
    return ruta


def _abrir_solo_lectura(db_path):
    uri = Path(db_path).resolve().as_uri() + "?mode=ro"
    return sqlite3.connect(uri, uri=True, timeout=30.0)


def verificar_esquema_v5(db_path_o_conn):
    """Solo lectura. Devuelve ResultadoVerificacion(ok, problemas, user_version, pragmas).

    Comprueba user_version=5, tablas documentales v4, las cinco tablas y TODOS los indices y
    triggers con su definicion exacta (comparada con la que sale de crear el DDL en memoria),
    foreign_key_check de las tablas economicas y, en sentido inverso (H3), que NO exista ninguna
    tabla, indice explicito, trigger o vista fuera del conjunto oficial v4 + v5. Los PRAGMA son
    informativos: foreign_keys, synchronous y busy_timeout son por conexion, no del archivo."""
    propia = not isinstance(db_path_o_conn, sqlite3.Connection)
    conn = _abrir_solo_lectura(db_path_o_conn) if propia else db_path_o_conn
    try:
        problemas = []
        uv = _user_version(conn)
        if uv != VERSION_ECONOMICA:
            problemas.append(f"user_version={uv}, se esperaba {VERSION_ECONOMICA}")
        existentes = _tablas_existentes(conn)
        for t in TABLAS_V4:
            if t not in existentes:
                problemas.append(f"falta la tabla documental {t}")
        problemas.extend(_problemas_estructura(conn))
        problemas.extend(_problemas_fk(conn, TABLAS_V5))
        pragmas = {"journal_mode": conn.execute("PRAGMA journal_mode").fetchone()[0],
                   "foreign_keys": conn.execute("PRAGMA foreign_keys").fetchone()[0],
                   "synchronous": conn.execute("PRAGMA synchronous").fetchone()[0]}
        return ResultadoVerificacion(not problemas, problemas, uv, pragmas)
    finally:
        if propia:
            conn.close()


def detectar_estado_migracion(db_path):
    """'v4' | 'v5_completa' | 'v5_incompleta' | 'desconocido'. Solo lectura; nunca crea el archivo.
    'v4' exige user_version=4 Y que la base documental pase la prevalidacion (H2)."""
    try:
        conn = _abrir_solo_lectura(db_path)
    except (sqlite3.Error, OSError, ValueError):
        return "desconocido"
    try:
        uv = _user_version(conn)
        if uv == VERSION_ECONOMICA:
            return "v5_completa" if verificar_esquema_v5(conn).ok else "v5_incompleta"
        if uv == VERSION_DOCUMENTAL:
            return "v4" if not _problemas_base_documental(conn) else "desconocido"
        return "desconocido"
    except sqlite3.Error:
        return "desconocido"
    finally:
        conn.close()


# ------------------------------------------------------------------ conexion y migracion
def conectar_economico(db_path):
    """Conexion dedicada de la ruta economica (no toca db.conectar()). Verifica cada PRAGMA.

    H1: exige un archivo regular existente y abre con mode=rw, que NUNCA crea el archivo.
    ATENCION: `PRAGMA journal_mode = WAL` queda guardado en el archivo y NINGUN ROLLBACK lo
    revierte (tampoco los PRAGMA de la conexion se deshacen con la transaccion). Por eso quien
    migra debe validar en solo lectura ANTES de llamar a esta funcion, como hace migrar_v4_a_v5."""
    ruta = _exigir_archivo_regular(db_path)
    uri = ruta.resolve().as_uri() + "?mode=rw"
    conn = sqlite3.connect(uri, uri=True, timeout=30.0, isolation_level=None)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA foreign_keys = ON")
        if conn.execute("PRAGMA foreign_keys").fetchone()[0] != 1:
            raise ErrorMigracion("foreign_keys no quedo activo (== 1)")
        modo = conn.execute("PRAGMA journal_mode = WAL").fetchone()[0]
        if str(modo).lower() != "wal":
            raise ErrorMigracion(f"journal_mode={modo!r}, se esperaba 'wal'")
        conn.execute("PRAGMA synchronous = FULL")
        if conn.execute("PRAGMA synchronous").fetchone()[0] != 2:       # 2 = FULL
            raise ErrorMigracion("synchronous no quedo en FULL (2)")
        conn.execute("PRAGMA busy_timeout = 30000")
        if conn.execute("PRAGMA busy_timeout").fetchone()[0] != 30000:
            raise ErrorMigracion("busy_timeout no quedo en 30000")
    except BaseException:
        conn.close()
        raise
    return conn


def _pragmas_efectivos(conn):
    return {"foreign_keys": conn.execute("PRAGMA foreign_keys").fetchone()[0],
            "journal_mode": conn.execute("PRAGMA journal_mode").fetchone()[0],
            "synchronous": conn.execute("PRAGMA synchronous").fetchone()[0],
            "busy_timeout": conn.execute("PRAGMA busy_timeout").fetchone()[0]}


def migrar_v4_a_v5(db_path):
    """Migra user_version 4 -> 5 en UNA transaccion. Devuelve un dict con el resultado.

    Orden (H1/H2):
      1. La ruta debe ser un archivo regular existente (RutaInvalida; no se crea nada).
      2. FASE DE SOLO LECTURA (mode=ro): user_version y prevalidacion completa de la base
         documental v4 (6 tablas, columnas, indice ux_hechos_identidad unique y exacto, sin objetos
         no autorizados). Si algo falla: excepcion, sin cambiar journal_mode, user_version ni
         crear -wal/-shm, y sin reparar nada.
      3. Solo entonces conexion de escritura (PRAGMA incl. journal_mode=WAL), BEGIN IMMEDIATE,
         nueva comprobacion ya con el bloqueo, DDL sentencia por sentencia, validacion y COMMIT.

    - v5 completa: no hace nada y ni siquiera abre escritura (estado 'ya_v5'). v5 incompleta:
      EsquemaV5Incompleto. user_version distinto de 4/5: EstadoNoMigrable.
    - Ante una excepcion DENTRO de la transaccion: ROLLBACK total; user_version sigue en 4.
      Los PRAGMA anteriores a BEGIN IMMEDIATE (journal_mode=WAL persiste en el archivo) NO los
      revierte ese ROLLBACK.
    Sin downgrade. No usar sobre produccion sin backup restaurado y verificado (§12.7)."""
    ruta = _exigir_archivo_regular(db_path)
    try:
        ro = _abrir_solo_lectura(ruta)
    except sqlite3.Error as e:
        raise ErrorMigracion(f"no se pudo abrir en solo lectura: {e}") from e
    try:
        try:
            uv = _user_version(ro)
            if uv == VERSION_ECONOMICA:
                res = verificar_esquema_v5(ro)
                if not res.ok:
                    raise EsquemaV5Incompleto(res.problemas)
                return {"estado": "ya_v5", "user_version": uv, "pragmas": dict(res.pragmas)}
            if uv != VERSION_DOCUMENTAL:
                raise EstadoNoMigrable(uv)
            problemas = _problemas_base_documental(ro)
            if problemas:
                raise BaseDocumentalInvalida(problemas)
        except sqlite3.DatabaseError as e:
            raise ErrorMigracion(f"la ruta no es una base SQLite legible: {e}") from e
    finally:
        ro.close()

    conn = conectar_economico(ruta)
    try:
        conn.execute("BEGIN IMMEDIATE")
        try:
            uv2 = _user_version(conn)                # releer ya con el bloqueo: otro proceso pudo migrar
            if uv2 != VERSION_DOCUMENTAL:
                raise EstadoNoMigrable(uv2)
            problemas = _problemas_base_documental(conn)
            if problemas:
                raise BaseDocumentalInvalida(problemas)
            existentes = _tablas_existentes(conn)
            previas = [t for t in TABLAS_V5 if t in existentes]
            if previas:
                raise ErrorMigracion("user_version=4 pero ya existen tablas economicas: " + ", ".join(previas))
            for sentencia in tuple(DDL_V5):          # sentencia por sentencia; sin ejecutor de scripts
                conn.execute(sentencia)
            problemas = _problemas_estructura(conn) + _problemas_fk(conn)
            if problemas:
                raise EsquemaV5Incompleto(problemas)
            conn.execute(f"PRAGMA user_version = {VERSION_ECONOMICA}")
            conn.execute("COMMIT")
        except BaseException:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise
        return {"estado": "migrada", "user_version": _user_version(conn),
                "pragmas": _pragmas_efectivos(conn), "tablas": list(TABLAS_V5)}
    finally:
        conn.close()


# ------------------------------------------------------------------ huella (A-S5-01 / A-S5-03)
_ESTADOS_VALOR = ("positivo", "cero", "negativo")
_ESTADOS_METODOLOGIA = ("documentada", "no_documentada", "pendiente_verificacion")
_CAMPOS_SEMANTICOS = ("valor_decimal_texto", "estado_valor", "metodologia_estado",
                      "metodologia_codigo", "metodologia_referencia", "metodologia_hash")


def _normalizar(valor, nombre, opcional):
    """NFC; strip solo en los campos opcionales; rechaza subrogados sueltos y categoria Cc."""
    if valor is None:
        if opcional:
            return None
        raise ValueError(f"{nombre} es obligatorio")
    if not isinstance(valor, str):
        raise ValueError(f"{nombre} debe ser str, no {type(valor).__name__}")
    t = unicodedata.normalize("NFC", valor)
    if opcional:
        t = t.strip()
        if not t:
            raise ValueError(f"{nombre} vacio: use None")
    for ch in t:
        if 0xD800 <= ord(ch) <= 0xDFFF:
            raise ValueError(f"{nombre} contiene un subrogado suelto")
        if unicodedata.category(ch) == "Cc":
            raise ValueError(f"{nombre} contiene un caracter de control (Cc) U+{ord(ch):04X}")
    return t


def _campos_normalizados(valor_decimal_texto, estado_valor, metodologia_estado,
                         metodologia_codigo=None, metodologia_referencia=None, metodologia_hash=None):
    c = {"valor_decimal_texto": _normalizar(valor_decimal_texto, "valor_decimal_texto", False),
         "estado_valor": _normalizar(estado_valor, "estado_valor", False),
         "metodologia_estado": _normalizar(metodologia_estado, "metodologia_estado", False),
         "metodologia_codigo": _normalizar(metodologia_codigo, "metodologia_codigo", True),
         "metodologia_referencia": _normalizar(metodologia_referencia, "metodologia_referencia", True),
         "metodologia_hash": _normalizar(metodologia_hash, "metodologia_hash", True)}
    if c["estado_valor"] not in _ESTADOS_VALOR:
        raise ValueError(f"estado_valor invalido: {c['estado_valor']!r}")
    if c["metodologia_estado"] not in _ESTADOS_METODOLOGIA:
        raise ValueError(f"metodologia_estado invalido: {c['metodologia_estado']!r}")
    if c["metodologia_estado"] == "documentada":
        if c["metodologia_referencia"] is None:
            raise ValueError("metodologia documentada exige metodologia_referencia")
    elif any(c[k] is not None for k in ("metodologia_codigo", "metodologia_referencia", "metodologia_hash")):
        raise ValueError("si la metodologia no esta documentada, codigo/referencia/hash deben ser None")
    return c


def _huella_de_campos(c):
    lista = ["h1", c["valor_decimal_texto"], c["estado_valor"], c["metodologia_estado"],
             c["metodologia_codigo"], c["metodologia_referencia"], c["metodologia_hash"]]
    texto = json.dumps(lista, ensure_ascii=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(texto.encode("utf-8")).hexdigest()


def calcular_huella_contenido(valor_decimal_texto, estado_valor, metodologia_estado,
                              metodologia_codigo=None, metodologia_referencia=None,
                              metodologia_hash=None):
    """Huella de 7 elementos (h1 + 6 campos). `metodologia_etiqueta` queda FUERA (A-S5-01)."""
    return _huella_de_campos(_campos_normalizados(
        valor_decimal_texto, estado_valor, metodologia_estado,
        metodologia_codigo, metodologia_referencia, metodologia_hash))


# ------------------------------------------------------------------ ciclo de vida
_MATRIZ_T = {
    ("alta_actual", None, "actual"): "T1",
    ("conflicto_pendiente", None, "pendiente_revision"): "T2",
    ("conflicto_pendiente", "sustituida", "pendiente_revision"): "T3",
    ("promocion_manual", "pendiente_revision", "actual"): "T4",
    ("reversion_manual", "sustituida", "actual"): "T5",
    ("descarte_manual", "pendiente_revision", "descartada"): "T6",
    ("descarte_manual", "sustituida", "descartada"): "T7",
    ("descarte_manual", "actual", "descartada"): "T8",
    ("reapertura_manual", "descartada", "pendiente_revision"): "T10",
}
# accion -> {estado actual de la version: estado nuevo}. Los nacimientos T1/T2 van por nacer_version.
_DESTINOS = {
    "conflicto_pendiente": {"sustituida": "pendiente_revision"},
    "promocion_manual": {"pendiente_revision": "actual"},
    "reversion_manual": {"sustituida": "actual"},
    "descarte_manual": {"pendiente_revision": "descartada", "sustituida": "descartada",
                        "actual": "descartada"},
    "reapertura_manual": {"descartada": "pendiente_revision"},
}

# NUNCA lleva registro_id: los helpers no lo asignan; en el flujo normal lo genera SQLite.
_SQL_INSERT_EVENTO = (
    "INSERT INTO ingesta_observaciones (tipo_registro, version_observacion_id, registrado_en_utc, "
    "ingesta_id, accion_seleccion, estado_anterior, estado_nuevo, version_desplazada_id, actor, motivo) "
    "VALUES ('evento_seleccion', ?, ?, ?, ?, ?, ?, ?, ?, ?)")
_SQL_INSERT_VERSION = (
    "INSERT INTO versiones_observacion (identidad_observacion_id, secuencia, valor_decimal_texto, "
    "estado_valor, metodologia_estado, metodologia_codigo, metodologia_etiqueta, metodologia_referencia, "
    "metodologia_hash, huella_contenido, registrada_en_utc, estado_seleccion) "
    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)")
_SQL_TIMELINE = (
    "SELECT registro_id, version_observacion_id, version_desplazada_id, accion_seleccion, "
    "estado_anterior, estado_nuevo FROM ingesta_observaciones "
    "WHERE tipo_registro = 'evento_seleccion' AND (version_observacion_id = ? OR version_desplazada_id = ?) "
    "ORDER BY registro_id")


class ContextoTransaccion:
    """Versiones tocadas (nacidas o cambiadas) dentro de la transaccion en curso."""

    def __init__(self):
        self.versiones = set()


def _ahora_utc():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _exigir_tx(conn):
    if not conn.in_transaction:
        raise RuntimeError("requiere una transaccion abierta (BEGIN IMMEDIATE) del propietario")


def _fila(conn, sql, params=()):
    cur = conn.execute(sql, params)
    fila = cur.fetchone()
    return None if fila is None else dict(zip([d[0] for d in cur.description], fila))


def _huella_de_fila(fila):
    return calcular_huella_contenido(
        fila["valor_decimal_texto"], fila["estado_valor"], fila["metodologia_estado"],
        fila["metodologia_codigo"], fila["metodologia_referencia"], fila["metodologia_hash"])


def buscar_version_por_huella(conn, identidad_observacion_id, huella, campos=None):
    """Version de la identidad con esa huella, o None. Si se dan `campos` (dict normalizado) y la
    version hallada difiere en algun campo semantico: IntegridadHuella (misma huella, distinto contenido)."""
    fila = _fila(conn, "SELECT * FROM versiones_observacion WHERE identidad_observacion_id = ? "
                       "AND huella_contenido = ?", (identidad_observacion_id, huella))
    if fila is not None and campos is not None:
        difs = [k for k in _CAMPOS_SEMANTICOS if fila[k] != campos[k]]
        if difs:
            raise IntegridadHuella(f"version {fila['version_observacion_id']}: misma huella con campos "
                                   f"distintos ({', '.join(difs)})")
    return fila


def nacer_version(conn, ctx, *, identidad_observacion_id, valor_decimal_texto, estado_valor,
                  metodologia_estado, accion, ingesta_id, actor, motivo, metodologia_codigo=None,
                  metodologia_etiqueta=None, metodologia_referencia=None, metodologia_hash=None,
                  registrado_en_utc=None):
    """Nacimiento T1 (accion='alta_actual') o T2 (accion='conflicto_pendiente'): inserta la version y
    su evento de nacimiento en la MISMA transaccion. Lo verifica la auditoria pre-COMMIT."""
    _exigir_tx(conn)
    if accion not in ("alta_actual", "conflicto_pendiente"):
        raise ValueError(f"nacimiento solo con alta_actual o conflicto_pendiente, no {accion!r}")
    campos = _campos_normalizados(valor_decimal_texto, estado_valor, metodologia_estado,
                                  metodologia_codigo, metodologia_referencia, metodologia_hash)
    etiqueta = _normalizar(metodologia_etiqueta, "metodologia_etiqueta", True)
    huella = _huella_de_campos(campos)
    n, maxseq = conn.execute("SELECT COUNT(*), COALESCE(MAX(secuencia), 0) FROM versiones_observacion "
                             "WHERE identidad_observacion_id = ?", (identidad_observacion_id,)).fetchone()
    if accion == "alta_actual" and n > 0:
        raise ValueError("alta_actual solo para la primera revision de una identidad")
    if accion == "conflicto_pendiente" and n == 0:
        raise ValueError("conflicto_pendiente exige una revision previa; la primera es alta_actual")
    if buscar_version_por_huella(conn, identidad_observacion_id, huella, campos) is not None:
        raise ValueError("ya existe una version con esa huella: se enlaza, no se crea otra")
    estado = "actual" if accion == "alta_actual" else "pendiente_revision"
    ts = registrado_en_utc or _ahora_utc()
    vid = conn.execute(_SQL_INSERT_VERSION, (
        identidad_observacion_id, maxseq + 1, campos["valor_decimal_texto"], campos["estado_valor"],
        campos["metodologia_estado"], campos["metodologia_codigo"], etiqueta,
        campos["metodologia_referencia"], campos["metodologia_hash"], huella, ts, estado)).lastrowid
    conn.execute(_SQL_INSERT_EVENTO, (vid, ts, ingesta_id, accion, None, estado, None, actor, motivo))
    ctx.versiones.add(vid)
    return vid


def _cambiar_estado(conn, vid, esperado, nuevo):
    cur = conn.execute("UPDATE versiones_observacion SET estado_seleccion = ? "
                       "WHERE version_observacion_id = ? AND estado_seleccion = ?", (nuevo, vid, esperado))
    if cur.rowcount != 1:
        raise TransicionInvalida(f"version {vid}: no estaba en estado {esperado!r}")


def transicionar(conn, ctx, version_observacion_id, accion, *, actor, motivo, ingesta_id=None,
                 registrado_en_utc=None):
    """Transiciones T3..T8 y T10 con el orden D3: 1) evento_seleccion PRIMERO; 2) si hay una actual
    previa, actual -> sustituida; 3) la candidata cambia de estado. Los triggers exigen el evento."""
    _exigir_tx(conn)
    destinos = _DESTINOS.get(accion)
    if destinos is None:
        raise TransicionInvalida(f"accion {accion!r} no es una transicion (los nacimientos usan nacer_version)")
    fila = _fila(conn, "SELECT identidad_observacion_id, estado_seleccion FROM versiones_observacion "
                       "WHERE version_observacion_id = ?", (version_observacion_id,))
    if fila is None:
        raise TransicionInvalida(f"la version {version_observacion_id} no existe")
    viejo = fila["estado_seleccion"]
    nuevo = destinos.get(viejo)
    if nuevo is None:
        raise TransicionInvalida(f"{accion} no es posible desde {viejo!r}")
    desplazada = None
    if nuevo == "actual":
        r = conn.execute("SELECT version_observacion_id FROM versiones_observacion "
                         "WHERE identidad_observacion_id = ? AND estado_seleccion = 'actual' "
                         "AND version_observacion_id <> ?",
                         (fila["identidad_observacion_id"], version_observacion_id)).fetchone()
        desplazada = r[0] if r else None
    ts = registrado_en_utc or _ahora_utc()
    conn.execute(_SQL_INSERT_EVENTO, (version_observacion_id, ts, ingesta_id, accion, viejo, nuevo,
                                      desplazada, actor, motivo))
    if desplazada is not None:
        _cambiar_estado(conn, desplazada, "actual", "sustituida")
        ctx.versiones.add(desplazada)
    _cambiar_estado(conn, version_observacion_id, viejo, nuevo)
    ctx.versiones.add(version_observacion_id)
    return {"transicion": _MATRIZ_T[(accion, viejo, nuevo)], "estado_anterior": viejo,
            "estado_nuevo": nuevo, "version_desplazada_id": desplazada}


def ultimo_vinculo_procedencia(conn, version_observacion_id):
    """Ultimo vinculo de procedencia de la version = el de MAYOR registro_id (A-S6-04), o None."""
    return _fila(conn, "SELECT * FROM ingesta_observaciones WHERE tipo_registro = 'procedencia_captura' "
                       "AND version_observacion_id = ? ORDER BY registro_id DESC LIMIT 1",
                 (version_observacion_id,))


# ------------------------------------------------------------------ auditoria pre-COMMIT
def _problemas_version(conn, v):
    vid = v["version_observacion_id"]
    p = []
    pasos = []        # (registro_id, anterior, nuevo)
    for rid, own, desp, accion, ant, nuevo in conn.execute(_SQL_TIMELINE, (vid, vid)):
        if own == vid:
            if (accion, ant, nuevo) not in _MATRIZ_T:
                p.append(f"version {vid}: evento {rid} con combinacion no listada ({accion}, {ant}->{nuevo})")
            if desp is not None:
                ident = conn.execute("SELECT identidad_observacion_id FROM versiones_observacion "
                                     "WHERE version_observacion_id = ?", (desp,)).fetchone()
                if ident is None or ident[0] != v["identidad_observacion_id"]:
                    p.append(f"version {vid}: evento {rid} desplaza una version de otra identidad")
            if ant is None:
                if accion == "alta_actual" and v["secuencia"] != 1:
                    p.append(f"version {vid}: alta_actual solo es valida para la secuencia 1")
                if accion == "conflicto_pendiente" and v["secuencia"] == 1:
                    p.append(f"version {vid}: conflicto_pendiente exige una revision previa")
            pasos.append((rid, ant, nuevo))
        else:                                    # la desplazan: actual -> sustituida
            if accion not in ("promocion_manual", "reversion_manual"):
                p.append(f"version {vid}: evento {rid} la desplaza con accion {accion}")
            pasos.append((rid, "actual", "sustituida"))
    if not pasos:
        p.append(f"version {vid}: sin evento de nacimiento (T1/T2) en ingesta_observaciones")
    else:
        estado = None
        for rid, ant, nuevo in pasos:
            if ant != estado:
                p.append(f"version {vid}: cadena rota en el evento {rid} (espera estado anterior {ant!r}, "
                         f"la version estaba en {estado!r})")
            estado = nuevo
        if estado != v["estado_seleccion"]:
            p.append(f"version {vid}: estado_seleccion={v['estado_seleccion']!r} pero los eventos "
                     f"llevan a {estado!r}")
    try:
        if _huella_de_fila(v) != v["huella_contenido"]:
            p.append(f"version {vid}: huella_contenido no coincide con sus campos")
    except ValueError as e:
        p.append(f"version {vid}: campos invalidos para la huella ({e})")
    return p


def problemas_ciclo_vida(conn, versiones=None):
    """Solo lectura. Lista de problemas (vacia = consistente). `versiones`=None audita todo;
    un conjunto de ids audita solo esas versiones y sus identidades."""
    problemas = []
    if versiones is None:
        ids = [r[0] for r in conn.execute("SELECT version_observacion_id FROM versiones_observacion ORDER BY 1")]
    else:
        ids = sorted(set(versiones))
    identidades = set()
    for vid in ids:
        v = _fila(conn, "SELECT * FROM versiones_observacion WHERE version_observacion_id = ?", (vid,))
        if v is None:
            problemas.append(f"version {vid}: no existe")
            continue
        identidades.add(v["identidad_observacion_id"])
        problemas.extend(_problemas_version(conn, v))
    for ident in sorted(identidades):
        n = conn.execute("SELECT COUNT(*) FROM versiones_observacion WHERE identidad_observacion_id = ? "
                         "AND estado_seleccion = 'actual'", (ident,)).fetchone()[0]
        if n > 1:
            problemas.append(f"identidad {ident}: {n} versiones actuales (maximo 1)")
    problemas.extend(_problemas_fk(conn, _TABLAS_CON_FK))
    if versiones is None:
        n, mn, mx = conn.execute("SELECT COUNT(*), COALESCE(MIN(registro_id), 1), COALESCE(MAX(registro_id), 0) "
                                 "FROM ingesta_observaciones").fetchone()
        if n and (mn != 1 or mx != n):
            problemas.append(f"registro_id no es 1..N sin huecos (n={n}, min={mn}, max={mx})")
    return problemas


def auditar_pre_commit(conn, versiones=None):
    """Lanza AuditoriaFallida si algo no cuadra. Se llama justo antes del COMMIT."""
    problemas = problemas_ciclo_vida(conn, versiones)
    if problemas:
        raise AuditoriaFallida(problemas)


def ejecutar_en_transaccion(conn, trabajo):
    """BEGIN IMMEDIATE -> trabajo(conn, ctx) -> auditoria pre-COMMIT -> COMMIT.
    Cualquier excepcion (del trabajo, de un trigger o de la auditoria) = ROLLBACK total.
    Si el trabajo hace DML directo sobre versiones, debe anotarlas en ctx.versiones."""
    if conn.in_transaction:
        raise RuntimeError("la conexion ya tiene una transaccion abierta")
    conn.execute("BEGIN IMMEDIATE")
    try:
        ctx = ContextoTransaccion()
        resultado = trabajo(conn, ctx)
        auditar_pre_commit(conn, ctx.versiones)
        conn.execute("COMMIT")
        return resultado
    except BaseException:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        raise


# ------------------------------------------------------------------ promocion metodologica en lote (D5)
_CAMPOS_METODOLOGIA = ("metodologia_estado", "metodologia_codigo", "metodologia_referencia", "metodologia_hash")


def _validar_elegibilidad_metodologica(cand, actual):
    vid = cand["version_observacion_id"]
    if cand["estado_seleccion"] != "pendiente_revision":
        raise PromocionMetodologicaRechazada(vid, f"no esta pendiente_revision ({cand['estado_seleccion']})")
    if actual is None:
        raise PromocionMetodologicaRechazada(vid, "su identidad no tiene version actual con la que comparar")
    if actual["identidad_observacion_id"] != cand["identidad_observacion_id"]:
        raise PromocionMetodologicaRechazada(vid, "la actual es de otra identidad")
    for k in ("valor_decimal_texto", "estado_valor"):
        if cand[k] != actual[k]:
            raise PromocionMetodologicaRechazada(
                vid, f"cambia {k} ({actual[k]!r} -> {cand[k]!r}): no es un cambio solo metodologico")
    if all(cand[k] == actual[k] for k in _CAMPOS_METODOLOGIA):
        raise PromocionMetodologicaRechazada(vid, "no hay cambio metodologico respecto de la actual")
    for fila in (cand, actual):
        try:
            if _huella_de_fila(fila) != fila["huella_contenido"]:
                raise PromocionMetodologicaRechazada(
                    vid, f"huella de la version {fila['version_observacion_id']} no coincide con sus campos")
        except ValueError as e:
            raise PromocionMetodologicaRechazada(vid, f"campos invalidos para la huella ({e})")


def _problemas_promocion(conn, plan, max_previo, actor, motivo):
    """Auditoria del lote: identidad, contenido restante y que el UNICO cambio sea metodologico."""
    p = []
    for cand0, actual0 in plan:
        vid = cand0["version_observacion_id"]
        if actual0 is None:
            p.append(f"version {vid}: no habia actual que desplazar")
            continue
        cand1 = _fila(conn, "SELECT * FROM versiones_observacion WHERE version_observacion_id = ?", (vid,))
        act1 = _fila(conn, "SELECT * FROM versiones_observacion WHERE version_observacion_id = ?",
                     (actual0["version_observacion_id"],))
        if cand1["estado_seleccion"] != "actual":
            p.append(f"version {vid}: no quedo actual")
        if act1["estado_seleccion"] != "sustituida":
            p.append(f"version {actual0['version_observacion_id']}: no quedo sustituida")
        for antes, despues in ((cand0, cand1), (actual0, act1)):
            difs = [k for k in antes if k != "estado_seleccion" and antes[k] != despues[k]]
            if difs:
                p.append(f"version {antes['version_observacion_id']}: cambio contenido inmutable ({', '.join(difs)})")
        if cand1["identidad_observacion_id"] != act1["identidad_observacion_id"]:
            p.append(f"version {vid}: la promovida y la desplazada son de identidades distintas")
        for k in ("valor_decimal_texto", "estado_valor"):
            if cand1[k] != act1[k]:
                p.append(f"version {vid}: el lote cambiaria {k} ({act1[k]!r} -> {cand1[k]!r}); "
                         "el unico cambio autorizado es metodologico")
        if all(cand1[k] == act1[k] for k in _CAMPOS_METODOLOGIA):
            p.append(f"version {vid}: no hay cambio metodologico respecto de la desplazada")
        eventos = conn.execute(
            "SELECT accion_seleccion, estado_anterior, estado_nuevo, version_desplazada_id, actor, motivo "
            "FROM ingesta_observaciones WHERE tipo_registro = 'evento_seleccion' "
            "AND version_observacion_id = ? AND registro_id > ?", (vid, max_previo)).fetchall()
        esperado = ("promocion_manual", "pendiente_revision", "actual",
                    actual0["version_observacion_id"], actor, motivo)
        if len(eventos) != 1 or tuple(eventos[0]) != esperado:
            p.append(f"version {vid}: el evento de promocion no es el esperado ({len(eventos)} evento/s)")
    nuevos = conn.execute("SELECT COUNT(*) FROM ingesta_observaciones WHERE registro_id > ?",
                          (max_previo,)).fetchone()[0]
    if nuevos != len(plan):
        p.append(f"el lote creo {nuevos} registros y se esperaban {len(plan)}")
    return p


def promover_metodologia_en_lote(conn, version_ids, *, actor, motivo, registrado_en_utc=None):
    """Promueve (T4) en una sola transaccion las candidatas cuyo UNICO cambio frente a la actual es
    metodologico (mismo valor y estado_valor). Si UNA falla la validacion o la auditoria previa al
    COMMIT, se revierte TODO el lote: no se promueve ninguna. Una candidata por identidad.
    Devuelve la lista de version_ids promovidas."""
    ids = list(version_ids)
    if not ids:
        raise ValueError("el lote esta vacio")
    if len(set(ids)) != len(ids):
        raise ValueError("el lote repite una version")

    def trabajo(c, ctx):
        max_previo = c.execute("SELECT COALESCE(MAX(registro_id), 0) FROM ingesta_observaciones").fetchone()[0]
        plan, identidades = [], set()
        for vid in ids:
            cand = _fila(c, "SELECT * FROM versiones_observacion WHERE version_observacion_id = ?", (vid,))
            if cand is None:
                raise PromocionMetodologicaRechazada(vid, "no existe")
            ident = cand["identidad_observacion_id"]
            if ident in identidades:
                raise PromocionMetodologicaRechazada(vid, "otra candidata del lote es de la misma identidad")
            identidades.add(ident)
            actual = _fila(c, "SELECT * FROM versiones_observacion WHERE identidad_observacion_id = ? "
                              "AND estado_seleccion = 'actual'", (ident,))
            _validar_elegibilidad_metodologica(cand, actual)
            plan.append((cand, actual))
        for cand, _actual in plan:
            transicionar(c, ctx, cand["version_observacion_id"], "promocion_manual", actor=actor,
                         motivo=motivo, registrado_en_utc=registrado_en_utc)
        problemas = _problemas_promocion(c, plan, max_previo, actor, motivo)
        if problemas:
            raise AuditoriaFallida(problemas)
        return ids

    return ejecutar_en_transaccion(conn, trabajo)
