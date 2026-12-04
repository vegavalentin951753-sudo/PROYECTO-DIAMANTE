"""persistencia_economica.py - Persistencia transaccional economica (C-02 + C-05 + C-06 + C-09).

Capa 4 de la arquitectura:
    decimal_economico -> adaptador_bcb -> almacen_economico -> persistencia_economica

Se apoya en db_migracion_economica (conectar_economico, ejecutar_en_transaccion,
verificar_esquema_v5, nacer_version, transicionar, ...). No modifica el esquema.

Flujo de una captura exitosa (persistir_captura_bcb):
    adaptar_json_bcb -> conectar + verificar esquema v5 -> custodiar original y manifiesto
    en disco -> UNA transaccion (serie, ingesta, identidades/versiones/eventos/procedencia,
    contadores, estado 'persistida') con reintento SOLO ante SQLITE_BUSY / SQLITE_LOCKED.

Reglas de transicion por observacion (por fecha de referencia):
    * Fecha sin versiones                      -> T1: nace 'actual' (alta_actual); filas_nuevas.
    * Valor igual al de la version 'actual'    -> sin cambios; filas_sin_cambios.
    * Valor distinto del 'actual' y huella
      nueva                                    -> T2: nace 'pendiente_revision'
                                                  (conflicto_pendiente); filas_con_cambio_o_conflicto.
    * Reaparece una version 'sustituida'       -> T3: pasa a 'pendiente_revision'
                                                  (conflicto_pendiente); filas_con_cambio_o_conflicto.
    * Reaparece una 'pendiente_revision'       -> sin cambios; filas_sin_cambios.
    * Reaparece una 'descartada'               -> NUNCA se reabre sola; filas_sin_cambios.

procedencia_captura solo se registra por delta de (valor_lexico, escala_fuente) frente a
ultimo_vinculo_procedencia() de la version (o si no hay vinculo previo).

Errores de este modulo nunca silencian ErrorAdaptadorBCB ni ErrorDecimalEconomico: se propagan.
Solo libreria estandar. Sin red, sin numeros de coma flotante, sin sentencias de asercion.
"""

import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone

import adaptador_bcb as ab
import almacen_economico as ae
from db_migracion_economica import (
    EsquemaV5Incompleto,
    buscar_version_por_huella,
    calcular_huella_contenido,
    conectar_economico,
    ejecutar_en_transaccion,
    nacer_version,
    transicionar,
    ultimo_vinculo_procedencia,
    verificar_esquema_v5,
)

# ---------------------------------------------------------------- constantes
MAX_INTENTOS_TRANSACCION = 4
NOMBRE_ARCHIVO_JSON_BCB = "%s.json" % ab.CODIGO_SERIE_BCB

# Los tres archivos fuente no definen estos dos valores; son decision de este modulo (v1).
SEMANTICA_TEMPORAL_BCB_V1 = "valor_publicado_por_fecha_de_referencia"
ESTADO_CADENCIA_BCB_V1 = "pendiente_verificacion"

_CAMPOS_SERIE_V1 = (
    ("fuente", ab.FUENTE_BCB),
    ("recurso", ab.RECURSO_BCB),
    ("codigo_fuente", ab.CODIGO_SERIE_BCB),
    ("nombre_fuente", ab.VARIABLE_ESPERADA),
    ("unidad_fuente", ab.UNIDAD_ESPERADA),
    ("semantica_temporal", SEMANTICA_TEMPORAL_BCB_V1),
    ("cadencia_declarada", None),
    ("estado_cadencia", ESTADO_CADENCIA_BCB_V1),
    ("referencia_cadencia", None),
    ("activa", 1),
)

_CATEGORIA_NUEVA = "nueva"
_CATEGORIA_CONFLICTO = "conflicto"
_CATEGORIA_SIN_CAMBIOS = "sin_cambios"

# Codigos de error SQLite (se clasifican siempre desde exc.sqlite_errorcode).
_SQLITE_BUSY_SNAPSHOT = sqlite3.SQLITE_BUSY_SNAPSHOT
_PRIMARIOS_SIN_REINTENTO = frozenset(
    {sqlite3.SQLITE_FULL, sqlite3.SQLITE_IOERR, sqlite3.SQLITE_CORRUPT}
)
_PRIMARIOS_REINTENTABLES = frozenset({sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED})

_SQL_IDENTIDAD = (
    "SELECT identidad_observacion_id FROM identidades_observacion "
    "WHERE serie_id = ? AND fecha_referencia = ?"
)
_SQL_INSERT_IDENTIDAD = (
    "INSERT INTO identidades_observacion (serie_id, fecha_referencia, creada_en_utc) VALUES (?, ?, ?)"
)
_SQL_CUENTA_VERSIONES = (
    "SELECT COUNT(*) FROM versiones_observacion WHERE identidad_observacion_id = ?"
)
_SQL_ACTUAL = (
    "SELECT version_observacion_id, valor_decimal_texto, estado_valor, metodologia_estado "
    "FROM versiones_observacion WHERE identidad_observacion_id = ? AND estado_seleccion = 'actual'"
)
_SQL_INSERT_PROCEDENCIA = (
    "INSERT INTO ingesta_observaciones (tipo_registro, version_observacion_id, registrado_en_utc, "
    "ingesta_id, localizador, valor_lexico, escala_fuente, resultado_validacion) "
    "VALUES ('procedencia_captura', ?, ?, ?, ?, ?, ?, ?)"
)
_SQL_INSERT_INGESTA = (
    "INSERT INTO ingestas_economicas (serie_id, uuid_captura, url_solicitada, url_final, "
    "metodo_http, capturada_en_utc, http_status, content_type, formato, nombre_archivo, sha256, "
    "tamano_bytes, ruta_original, ruta_manifiesto, version_adaptador, cobertura, fecha_minima, "
    "fecha_maxima, estado, diagnostico) "
    "VALUES (:serie_id, :uuid_captura, :url_solicitada, :url_final, :metodo_http, "
    ":capturada_en_utc, :http_status, :content_type, :formato, :nombre_archivo, :sha256, "
    ":tamano_bytes, :ruta_original, :ruta_manifiesto, :version_adaptador, :cobertura, "
    ":fecha_minima, :fecha_maxima, :estado, :diagnostico)"
)
_SQL_ACTUALIZAR_INGESTA = (
    "UPDATE ingestas_economicas SET filas_recibidas = ?, filas_nuevas = ?, "
    "filas_con_cambio_o_conflicto = ?, filas_sin_cambios = ?, estado = 'persistida' "
    "WHERE ingesta_id = ? AND estado = 'validada'"
)


# ---------------------------------------------------------------- errores
class ErrorPersistenciaEconomica(Exception):
    """Base de los errores propios de la persistencia."""


class ErrorSerieDivergente(ErrorPersistenciaEconomica):
    """La serie existe pero algun campo difiere del esperado. No se repara sola."""

    def __init__(self, divergencias):
        super().__init__(
            "la serie BCB v1 existe con campos distintos: "
            + "; ".join("%s: real=%r esperado=%r" % (k, v[0], v[1]) for k, v in sorted(divergencias.items()))
        )
        self.divergencias = dict(divergencias)


class ErrorCapturaDuplicada(ErrorPersistenciaEconomica):
    """Ya existe una ingesta con ese uuid_captura."""


class ErrorCapturaFallidaSinEvidencia(ErrorPersistenciaEconomica):
    """Una captura 'fallida' solo se persiste con evidencia custodiada y verificable en disco."""


class ErrorContadoresIncoherentes(ErrorPersistenciaEconomica):
    """Los contadores de la ingesta no suman filas_recibidas."""


class ErrorEstadoVersionInesperado(ErrorPersistenciaEconomica):
    """Una version quedo en un estado que el flujo automatico no deberia encontrar."""


class ErrorEstadoTransaccionalSQLite(ErrorPersistenciaEconomica):
    """La conexion SQLite entra o reintenta con una transaccion ya abierta (in_transaction=True)."""


# ------------------------------------------------------------ dataclasses
@dataclass(frozen=True)
class ResultadoPersistencia:
    ingesta_id: int
    serie_id: int
    uuid_captura: str
    estado: str
    filas_recibidas: "int | None"
    filas_nuevas: "int | None"
    filas_con_cambio_o_conflicto: "int | None"
    filas_sin_cambios: "int | None"
    procedencias_registradas: int
    ruta_original: str
    ruta_manifiesto: str
    sha256: str
    tamano_bytes: int
    intentos: int


# ------------------------------------------------------------------ utilidades
def _ahora(reloj):
    if reloj is None:
        return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    valor = reloj()
    if not isinstance(valor, str):
        raise ErrorPersistenciaEconomica("reloj debe devolver un str UTC AAAA-MM-DDTHH:MM:SSZ")
    return valor


def _conectar_verificado(db_path):
    """conectar_economico + verificar_esquema_v5. Cierra la conexion si algo falla."""
    conn = conectar_economico(db_path)
    try:
        res = verificar_esquema_v5(conn)
        if not res.ok:
            raise EsquemaV5Incompleto(res.problemas)
    except BaseException:
        conn.close()
        raise
    return conn


def _contexto_manifiesto(m):
    return {
        "url_solicitada": m.url_solicitada,
        "url_final": m.url_final,
        "cadena_redirecciones": list(m.cadena_redirecciones),
        "metodo_http": m.metodo_http,
        "http_status": m.http_status,
        "content_type": m.content_type,
        "capturada_en_utc": m.capturada_en_utc,
    }


# ------------------------------------------------- errores SQLite y reintentos
def _clasificar_error_sqlite(exc):
    """'abortar' | 'reintentable' | 'otro', siempre segun exc.sqlite_errorcode.

    SQLITE_BUSY_SNAPSHOT (extendido de BUSY) se evalua ANTES que BUSY: nunca se reintenta.
    SQLITE_FULL, SQLITE_IOERR y SQLITE_CORRUPT (y sus extendidos) tampoco.
    SQLITE_BUSY y SQLITE_LOCKED (y sus extendidos) se reintentan la transaccion completa."""
    codigo = getattr(exc, "sqlite_errorcode", None)
    if not isinstance(codigo, int):
        return "otro"
    if codigo == _SQLITE_BUSY_SNAPSHOT:
        return "abortar"
    primario = codigo & 0xFF
    if primario in _PRIMARIOS_SIN_REINTENTO:
        return "abortar"
    if primario in _PRIMARIOS_REINTENTABLES:
        return "reintentable"
    return "otro"


def _rollback_sin_ocultar(conn):
    """Rollback de mejor esfuerzo para rutas que abortan: nunca oculta el error original."""
    try:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
    except sqlite3.Error:
        pass


def _ejecutar_con_reintentos(conn, trabajo):
    """Ejecuta ``ejecutar_en_transaccion(conn, trabajo)`` con reintento transaccional COMPLETO
    solo ante SQLITE_BUSY / SQLITE_LOCKED, maximo MAX_INTENTOS_TRANSACCION intentos en total.
    Devuelve (resultado, intentos). ``trabajo`` debe poder repetirse desde cero.
    Valida que conn.in_transaction sea False al entrar y antes de cada reintento."""
    if conn.in_transaction:
        raise ErrorEstadoTransaccionalSQLite(
            "la conexion entra con una transaccion ya abierta (in_transaction=True)"
        )
    intento = 0
    while True:
        intento += 1
        try:
            resultado = ejecutar_en_transaccion(conn, trabajo)
            return resultado, intento
        except sqlite3.Error as exc:
            clase = _clasificar_error_sqlite(exc)
            if clase == "reintentable" and intento < MAX_INTENTOS_TRANSACCION:
                if conn.in_transaction:
                    conn.execute("ROLLBACK")
                if conn.in_transaction:
                    raise ErrorEstadoTransaccionalSQLite(
                        "la conexion sigue en transaccion antes de reintento (in_transaction=True)"
                    )
                continue
            if conn.in_transaction:
                _rollback_sin_ocultar(conn)
            raise


# ------------------------------------------------------------------- serie BCB v1
def _asegurar_serie_en_tx(conn, ahora):
    columnas = [c for c, _ in _CAMPOS_SERIE_V1]
    fila = conn.execute(
        "SELECT serie_id, " + ", ".join(columnas) + " FROM series_economicas "
        "WHERE fuente = ? AND recurso = ? AND codigo_fuente = ?",
        (ab.FUENTE_BCB, ab.RECURSO_BCB, ab.CODIGO_SERIE_BCB),
    ).fetchone()
    if fila is None:
        marcas = ", ".join("?" for _ in range(len(columnas) + 2))
        cur = conn.execute(
            "INSERT INTO series_economicas (" + ", ".join(columnas)
            + ", creada_en_utc, actualizada_en_utc) VALUES (" + marcas + ")",
            tuple(v for _, v in _CAMPOS_SERIE_V1) + (ahora, ahora),
        )
        return cur.lastrowid
    divergencias = {}
    for pos, (columna, esperado) in enumerate(_CAMPOS_SERIE_V1, start=1):
        real = fila[pos]
        if real != esperado or type(real) is not type(esperado):
            divergencias[columna] = (real, esperado)
    if divergencias:
        raise ErrorSerieDivergente(divergencias)
    return fila[0]


def asegurar_serie_bcb_v1(conn, *, reloj=None):
    """Idempotente y estricta: crea la serie BCB v1 si no existe; si existe verifica TODOS los
    campos esperados y lanza ErrorSerieDivergente ante cualquier divergencia (no repara).
    Devuelve serie_id. Si ``conn`` ya esta en una transaccion se une a ella; si no, abre una
    propia con reintento SQLITE_BUSY/SQLITE_LOCKED."""
    if conn.in_transaction:
        return _asegurar_serie_en_tx(conn, _ahora(reloj))

    def trabajo(c, ctx):
        return _asegurar_serie_en_tx(c, _ahora(reloj))

    serie_id, _intentos = _ejecutar_con_reintentos(conn, trabajo)
    return serie_id


# ------------------------------------------------------- observaciones (T1/T2/T3)
def _registrar_procedencia_si_delta(conn, *, version_id, ingesta_id, obs, resultado_validacion, ahora):
    """Inserta procedencia_captura solo si no hay vinculo previo o cambia (valor_lexico,
    escala_fuente) respecto del ultimo vinculo de la version. Devuelve True si inserto."""
    ultimo = ultimo_vinculo_procedencia(conn, version_id)
    if ultimo is not None and (ultimo["valor_lexico"], ultimo["escala_fuente"]) == (
        obs.valor_lexico, obs.escala_fuente
    ):
        return False
    conn.execute(
        _SQL_INSERT_PROCEDENCIA,
        (version_id, ahora, ingesta_id, obs.localizador, obs.valor_lexico, obs.escala_fuente,
         resultado_validacion),
    )
    return True


def _procesar_observacion(conn, ctx, *, serie_id, ingesta_id, obs, resultado, uuid_captura,
                          resultado_validacion, ahora):
    """Aplica T1/T2/T3 o 'sin cambios' a una observacion. Devuelve (categoria, procedencia_insertada)."""
    actor = resultado.actor_automatico
    fila_ident = conn.execute(_SQL_IDENTIDAD, (serie_id, obs.fecha_referencia)).fetchone()
    if fila_ident is None:
        identidad_id = conn.execute(
            _SQL_INSERT_IDENTIDAD, (serie_id, obs.fecha_referencia, ahora)
        ).lastrowid
        total_versiones = 0
    else:
        identidad_id = fila_ident[0]
        total_versiones = conn.execute(_SQL_CUENTA_VERSIONES, (identidad_id,)).fetchone()[0]

    if total_versiones == 0:
        # T1: fecha sin observacion -> nace 'actual' con alta_actual.
        version_id = nacer_version(
            conn, ctx,
            identidad_observacion_id=identidad_id,
            valor_decimal_texto=obs.valor_decimal_texto,
            estado_valor=obs.estado_valor,
            metodologia_estado=resultado.metodologia_estado,
            accion="alta_actual",
            ingesta_id=ingesta_id,
            actor=actor,
            motivo="captura automatica %s: primera observacion de la fecha" % uuid_captura,
            registrado_en_utc=ahora,
        )
        categoria = _CATEGORIA_NUEVA
    else:
        actual = conn.execute(_SQL_ACTUAL, (identidad_id,)).fetchone()
        if (actual is not None
                and actual[1] == obs.valor_decimal_texto
                and actual[2] == obs.estado_valor
                and actual[3] == resultado.metodologia_estado):
            version_id = actual[0]
            categoria = _CATEGORIA_SIN_CAMBIOS
        else:
            huella = calcular_huella_contenido(
                obs.valor_decimal_texto, obs.estado_valor, resultado.metodologia_estado
            )
            campos = {
                "valor_decimal_texto": obs.valor_decimal_texto,
                "estado_valor": obs.estado_valor,
                "metodologia_estado": resultado.metodologia_estado,
                "metodologia_codigo": None,
                "metodologia_referencia": None,
                "metodologia_hash": None,
            }
            existente = buscar_version_por_huella(conn, identidad_id, huella, campos)
            if existente is None:
                # T2: valor distinto del vigente -> nace 'pendiente_revision'.
                version_id = nacer_version(
                    conn, ctx,
                    identidad_observacion_id=identidad_id,
                    valor_decimal_texto=obs.valor_decimal_texto,
                    estado_valor=obs.estado_valor,
                    metodologia_estado=resultado.metodologia_estado,
                    accion="conflicto_pendiente",
                    ingesta_id=ingesta_id,
                    actor=actor,
                    motivo="captura automatica %s: valor distinto del vigente" % uuid_captura,
                    registrado_en_utc=ahora,
                )
                categoria = _CATEGORIA_CONFLICTO
            else:
                version_id = existente["version_observacion_id"]
                estado = existente["estado_seleccion"]
                if estado == "sustituida":
                    # T3: reaparece una version sustituida -> 'pendiente_revision'.
                    transicionar(
                        conn, ctx, version_id, "conflicto_pendiente",
                        actor=actor,
                        motivo="captura automatica %s: reaparece un valor sustituido" % uuid_captura,
                        ingesta_id=ingesta_id,
                        registrado_en_utc=ahora,
                    )
                    categoria = _CATEGORIA_CONFLICTO
                elif estado in ("pendiente_revision", "descartada"):
                    # 'descartada' nunca se reabre automaticamente.
                    categoria = _CATEGORIA_SIN_CAMBIOS
                else:
                    raise ErrorEstadoVersionInesperado(
                        "version %s en estado %r con valor distinto del vigente"
                        % (version_id, estado)
                    )

    insertada = _registrar_procedencia_si_delta(
        conn, version_id=version_id, ingesta_id=ingesta_id, obs=obs,
        resultado_validacion=resultado_validacion, ahora=ahora,
    )
    return categoria, insertada


def _insertar_ingesta(conn, **params):
    if conn.execute(
        "SELECT 1 FROM ingestas_economicas WHERE uuid_captura = ?", (params["uuid_captura"],)
    ).fetchone() is not None:
        raise ErrorCapturaDuplicada("ya existe una ingesta con uuid_captura=%s" % params["uuid_captura"])
    return conn.execute(_SQL_INSERT_INGESTA, params).lastrowid


def _trabajo_persistir(conn, ctx, *, resultado, metadatos, artefacto, nombre_archivo, reloj):
    ahora = _ahora(reloj)
    serie_id = _asegurar_serie_en_tx(conn, ahora)
    ingesta_id = _insertar_ingesta(
        conn,
        serie_id=serie_id,
        uuid_captura=metadatos.uuid_captura,
        url_solicitada=metadatos.url_solicitada,
        url_final=metadatos.url_final,
        metodo_http=metadatos.metodo_http,
        capturada_en_utc=metadatos.capturada_en_utc,
        http_status=metadatos.http_status,
        content_type=metadatos.content_type,
        formato="json",
        nombre_archivo=nombre_archivo,
        sha256=artefacto.sha256,
        tamano_bytes=artefacto.tamano_bytes,
        ruta_original=artefacto.ruta_original,
        ruta_manifiesto=artefacto.ruta_manifiesto,
        version_adaptador=resultado.version_adaptador,
        cobertura=resultado.cobertura,
        fecha_minima=resultado.fecha_minima,
        fecha_maxima=resultado.fecha_maxima,
        estado="validada",
        diagnostico=None,
    )

    resultado_validacion = "valida_con_advertencias" if resultado.advertencias else "valida"
    nuevas = conflictos = sin_cambios = procedencias = 0
    for obs in resultado.observaciones:
        categoria, insertada = _procesar_observacion(
            conn, ctx,
            serie_id=serie_id, ingesta_id=ingesta_id, obs=obs, resultado=resultado,
            uuid_captura=metadatos.uuid_captura, resultado_validacion=resultado_validacion,
            ahora=ahora,
        )
        if categoria == _CATEGORIA_NUEVA:
            nuevas += 1
        elif categoria == _CATEGORIA_CONFLICTO:
            conflictos += 1
        else:
            sin_cambios += 1
        if insertada:
            procedencias += 1

    recibidas = resultado.filas_recibidas
    if nuevas + conflictos + sin_cambios != recibidas:
        raise ErrorContadoresIncoherentes(
            "nuevas=%d + cambio_o_conflicto=%d + sin_cambios=%d != recibidas=%d"
            % (nuevas, conflictos, sin_cambios, recibidas)
        )
    cur = conn.execute(_SQL_ACTUALIZAR_INGESTA, (recibidas, nuevas, conflictos, sin_cambios, ingesta_id))
    if cur.rowcount != 1:
        raise ErrorPersistenciaEconomica("no se pudo marcar la ingesta %d como persistida" % ingesta_id)
    return {
        "ingesta_id": ingesta_id,
        "serie_id": serie_id,
        "filas_recibidas": recibidas,
        "filas_nuevas": nuevas,
        "filas_con_cambio_o_conflicto": conflictos,
        "filas_sin_cambios": sin_cambios,
        "procedencias_registradas": procedencias,
    }


def persistir_captura_bcb(db_path, raiz_almacen, raw_bytes, metadatos, *,
                          nombre_archivo=NOMBRE_ARCHIVO_JSON_BCB, reloj=None):
    """Punto de entrada de compatibilidad que delega directamente en el flujo canonico
    C-07 ``procesar_captura_bcb_integral()``. Garantiza custodia previa obligatoria,
    validacion estricta de evidencia fisica y registro de 'fallida' ante cualquier rechazo."""
    return procesar_captura_bcb_integral(
        db_path,
        raiz_almacen,
        raw_bytes,
        metadatos,
        nombre_archivo=nombre_archivo,
        reloj=reloj,
    )


def _registrar_fallida_con_evidencia(conn, ctx, *, metadatos, diagnostico, artefacto,
                                     formato, version_adaptador, reloj):
    """Registra ingesta 'fallida' con evidencia ya custodiada. Contadores NULL, 0 observaciones."""
    ahora = _ahora(reloj)
    serie_id = _asegurar_serie_en_tx(conn, ahora)
    ingesta_id = _insertar_ingesta(
        conn,
        serie_id=serie_id,
        uuid_captura=metadatos.uuid_captura,
        url_solicitada=metadatos.url_solicitada,
        url_final=metadatos.url_final,
        metodo_http=metadatos.metodo_http,
        capturada_en_utc=metadatos.capturada_en_utc,
        http_status=metadatos.http_status,
        content_type=metadatos.content_type,
        formato=formato,
        nombre_archivo=artefacto.nombre_archivo,
        sha256=artefacto.sha256,
        tamano_bytes=artefacto.tamano_bytes,
        ruta_original=artefacto.ruta_original,
        ruta_manifiesto=artefacto.ruta_manifiesto,
        version_adaptador=version_adaptador,
        cobertura="cobertura_no_demostrada",
        fecha_minima=None,
        fecha_maxima=None,
        estado="fallida",
        diagnostico=diagnostico,
    )
    return {"ingesta_id": ingesta_id, "serie_id": serie_id}


def procesar_captura_bcb_integral(db_path, raiz_almacen, raw_bytes, metadatos, *,
                                  nombre_archivo=NOMBRE_ARCHIVO_JSON_BCB, reloj=None):
    """Flujo integrado C-07 (H-C-02): valida metadatos, custodia evidencia, valida HTTP/parsea,
    y ante rechazo HTTP o error de adaptación registra 'fallida' CON evidencia íntegra custodiada.

    Pasos:
      1. validar_metadatos_captura(raw_bytes, metadatos)  -- integridad y coherencia
      2. guardar_captura_economica(...)                   -- custodia original + manifiesto
      3. validar_respuesta_bcb_exitosa(raw_bytes, metadatos) -- HTTP 200, JSON, redirecciones OK
      4. adaptar_json_bcb(raw_bytes, metadatos)           -- parseo estricto

    Si el paso 3 o 4 falla: registra ingesta 'fallida' usando el artefacto del paso 2
    (contadores NULL, 0 observaciones, diagnostico del error). NUNCA registra 'fallida'
    sin evidencia custodiada y verificada en disco.

    Errores de decimales (ErrorDecimalEconomico) se propagan desde el adaptador.
    Errores de custodia (ErrorAlmacenEconomico) se propagan.
    Errores de BD/transacción se propagan (la evidencia queda en disco para reconciliación)."""
    # Paso 1: validar metadatos e integridad (tamano, SHA-256, tipos, coherencia)
    ab.validar_metadatos_captura(raw_bytes, metadatos)

    # Paso 2: custodia atómica de original y manifiesto (ahora permite 0 bytes)
    artefacto = ae.guardar_captura_economica(
        raiz_almacen,
        uuid_captura=metadatos.uuid_captura,
        nombre_archivo=nombre_archivo,
        raw_bytes=raw_bytes,
        sha256_esperado=metadatos.sha256_bytes,
        contexto=_contexto_manifiesto(metadatos),
    )

    # Paso 3: validar respuesta HTTP exitosa (200, JSON, allowlist, redirecciones, cuerpo > 0)
    try:
        ab.validar_respuesta_bcb_exitosa(raw_bytes, metadatos)
    except ab.ErrorRespuestaHTTPNoAceptada as exc_http:
        # C-FINAL-01: delega en persistir_captura_fallida, que verifica fidedignamente
        # en disco original y manifiesto via leer_captura_custodiada.
        return persistir_captura_fallida(
            db_path,
            raiz_almacen,
            metadatos,
            diagnostico="HTTP no aceptado: %s" % exc_http,
            evidencia=artefacto,
            formato="json",
            reloj=reloj,
        )

    # Paso 4: parseo y adaptación estricta (propaga ErrorAdaptadorBCB, ErrorDecimalEconomico)
    try:
        resultado = ab.adaptar_json_bcb(raw_bytes, metadatos)
    except ab.ErrorAdaptadorBCB as exc_adapt:
        # C-FINAL-01: delega en persistir_captura_fallida, que verifica fidedignamente
        # en disco original y manifiesto via leer_captura_custodiada.
        return persistir_captura_fallida(
            db_path,
            raiz_almacen,
            metadatos,
            diagnostico="Error de adaptacion: %s" % exc_adapt,
            evidencia=artefacto,
            formato="json",
            reloj=reloj,
        )

    # Éxito: persistir captura completa (transacción única con reintento)
    conn = _conectar_verificado(db_path)
    try:
        def trabajo(c, ctx):
            return _trabajo_persistir(
                c, ctx, resultado=resultado, metadatos=metadatos, artefacto=artefacto,
                nombre_archivo=nombre_archivo, reloj=reloj,
            )
        datos, intentos = _ejecutar_con_reintentos(conn, trabajo)
    finally:
        conn.close()

    return ResultadoPersistencia(
        ingesta_id=datos["ingesta_id"],
        serie_id=datos["serie_id"],
        uuid_captura=metadatos.uuid_captura,
        estado="persistida",
        filas_recibidas=datos["filas_recibidas"],
        filas_nuevas=datos["filas_nuevas"],
        filas_con_cambio_o_conflicto=datos["filas_con_cambio_o_conflicto"],
        filas_sin_cambios=datos["filas_sin_cambios"],
        procedencias_registradas=datos["procedencias_registradas"],
        ruta_original=artefacto.ruta_original,
        ruta_manifiesto=artefacto.ruta_manifiesto,
        sha256=artefacto.sha256,
        tamano_bytes=artefacto.tamano_bytes,
        intentos=intentos,
    )


# ------------------------------------------------------------- capturas fallidas
def _trabajo_fallida(conn, ctx, *, metadatos, diagnostico, evidencia, formato, reloj):
    ahora = _ahora(reloj)
    serie_id = _asegurar_serie_en_tx(conn, ahora)
    ingesta_id = _insertar_ingesta(
        conn,
        serie_id=serie_id,
        uuid_captura=metadatos.uuid_captura,
        url_solicitada=metadatos.url_solicitada,
        url_final=metadatos.url_final,
        metodo_http=metadatos.metodo_http,
        capturada_en_utc=metadatos.capturada_en_utc,
        http_status=metadatos.http_status,
        content_type=metadatos.content_type,
        formato=formato,
        nombre_archivo=evidencia.nombre_archivo,
        sha256=evidencia.sha256,
        tamano_bytes=evidencia.tamano_bytes,
        ruta_original=evidencia.ruta_original,
        ruta_manifiesto=evidencia.ruta_manifiesto,
        version_adaptador=ab.VERSION_ADAPTADOR,
        cobertura="cobertura_no_demostrada",
        fecha_minima=None,
        fecha_maxima=None,
        estado="fallida",
        diagnostico=diagnostico,
    )
    return {"ingesta_id": ingesta_id, "serie_id": serie_id}


def persistir_captura_fallida(db_path, raiz_almacen, metadatos, diagnostico, evidencia, *,
                              formato="json", reloj=None):
    """Registra una captura 'fallida'. SOLO se permite si ``evidencia`` (ArtefactoGuardado) esta
    custodiada en disco con ruta y SHA-256 verificables (original y manifiesto, releidos aqui);
    si no, se rechaza explicitamente con ErrorCapturaFallidaSinEvidencia o
    ErrorEvidenciaNoVerificable y no se toca la base de datos."""
    if not isinstance(metadatos, ab.MetadatosCaptura):
        raise ErrorPersistenciaEconomica("metadatos debe ser MetadatosCaptura")
    if not isinstance(diagnostico, str) or diagnostico.strip() == "":
        raise ErrorPersistenciaEconomica("el diagnostico de una captura fallida no puede estar vacio")
    if formato not in ("json", "csv"):
        raise ErrorPersistenciaEconomica("formato debe ser 'json' o 'csv'")
    if not isinstance(evidencia, ae.ArtefactoGuardado):
        raise ErrorCapturaFallidaSinEvidencia(
            "una captura fallida solo se persiste con evidencia custodiada en disco (ArtefactoGuardado)"
        )
    if evidencia.uuid_captura != metadatos.uuid_captura:
        raise ErrorCapturaFallidaSinEvidencia("la evidencia pertenece a otra captura (uuid distinto)")

    # Relee el disco: ruta, tamano, SHA-256 y manifiesto deben coincidir (ErrorEvidenciaNoVerificable).
    bytes_evidencia = ae.leer_captura_custodiada(
        raiz_almacen, evidencia.ruta_original, evidencia.ruta_manifiesto,
        evidencia.sha256, evidencia.tamano_bytes,
    )
    ab.validar_metadatos_captura(bytes_evidencia, metadatos)

    conn = _conectar_verificado(db_path)
    try:
        def trabajo(c, ctx):
            return _trabajo_fallida(
                c, ctx, metadatos=metadatos, diagnostico=diagnostico, evidencia=evidencia,
                formato=formato, reloj=reloj,
            )

        datos, intentos = _ejecutar_con_reintentos(conn, trabajo)
    finally:
        conn.close()

    return ResultadoPersistencia(
        ingesta_id=datos["ingesta_id"],
        serie_id=datos["serie_id"],
        uuid_captura=metadatos.uuid_captura,
        estado="fallida",
        filas_recibidas=None,
        filas_nuevas=None,
        filas_con_cambio_o_conflicto=None,
        filas_sin_cambios=None,
        procedencias_registradas=0,
        ruta_original=evidencia.ruta_original,
        ruta_manifiesto=evidencia.ruta_manifiesto,
        sha256=evidencia.sha256,
        tamano_bytes=evidencia.tamano_bytes,
        intentos=intentos,
    )


# ------------------------------------------------------------ reconciliacion
def reconciliar_almacen_con_db(db_path, raiz_almacen):
    """Diagnostico de solo lectura disco vs. base: lee con SELECT las rutas/SHA-256/tamanos de
    ingestas_economicas y delega en almacen_economico.reconciliar_almacen. No escribe en la
    base ni en el disco."""
    conn = _conectar_verificado(db_path)
    try:
        filas = conn.execute(
            "SELECT ruta_original, ruta_manifiesto, sha256, tamano_bytes "
            "FROM ingestas_economicas ORDER BY ingesta_id"
        ).fetchall()
    finally:
        conn.close()
    esperados = [ae.EntradaEsperada(f[0], f[1], f[2], f[3]) for f in filas]
    return ae.reconciliar_almacen(raiz_almacen, esperados)
