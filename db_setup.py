"""Crea, migra o verifica el esquema de diamante.db (v4). Se puede ejecutar varias veces sin riesgo.

v5 (economico): este modulo NO migra a v5 ni crea tablas economicas (eso es db_migracion_economica.py).
Solo RECONOCE una user_version=5 valida (arranca normal, sin migrar) y se detiene con una
excepcion clara si la v5 esta incompleta/danada o si user_version > 5.

v4 (2026-11-27): indice unico ux_hechos_identidad sobre `hechos`, para que reejecutar el
extractor sobre una misma version no multiplique hechos identicos. La migracion v3 -> v4
NO borra ni modifica filas: si ya hay duplicados, se detiene y los lista.
"""
import sqlite3
import sys

from db import DB_PATH, conectar

VERSION_ESQUEMA = 4
VERSION_ESQUEMA_ECONOMICO = 5     # solo se reconoce; db_setup nunca migra a 5

ESQUEMA = """
CREATE TABLE IF NOT EXISTS documentos (
    id                 INTEGER PRIMARY KEY,
    url_canonica       TEXT NOT NULL UNIQUE,
    url_original       TEXT NOT NULL,
    fuente             TEXT NOT NULL,
    titulo             TEXT,
    fecha_publicacion  TEXT,                       -- ISO 8601 UTC o NULL
    primera_captura    TEXT NOT NULL,              -- ISO 8601 UTC
    estado             TEXT NOT NULL DEFAULT 'ok'
        CHECK (estado IN ('ok','sin_texto','bloqueado_robots','descarga_fallida')),
    intentos           INTEGER NOT NULL DEFAULT 0,
    ultima_revision    TEXT,                       -- v3: última vez que se intentó
    proxima_revision   TEXT,                       -- v3: cuándo toca volver a mirar (9999-12-31 = abandonado)
    ultimo_error       TEXT                        -- v3: motivo del último fallo
);
CREATE INDEX IF NOT EXISTS idx_documentos_fecha        ON documentos(fecha_publicacion);
CREATE INDEX IF NOT EXISTS idx_documentos_fuente_fecha ON documentos(fuente, fecha_publicacion);
CREATE INDEX IF NOT EXISTS idx_documentos_estado       ON documentos(estado);
CREATE INDEX IF NOT EXISTS idx_documentos_revision     ON documentos(fuente, proxima_revision);

CREATE TABLE IF NOT EXISTS versiones (
    id             INTEGER PRIMARY KEY,
    documento_id   INTEGER NOT NULL REFERENCES documentos(id),
    hash_texto     TEXT NOT NULL,                  -- sha256 del texto normalizado
    texto_limpio   TEXT NOT NULL,
    fecha_captura  TEXT NOT NULL,
    UNIQUE (documento_id, hash_texto)
);
CREATE INDEX IF NOT EXISTS idx_versiones_hash ON versiones(hash_texto);

CREATE TABLE IF NOT EXISTS crudos (                -- HTML original comprimido, aparte para no ensanchar versiones
    version_id  INTEGER PRIMARY KEY REFERENCES versiones(id),
    html_zlib   BLOB NOT NULL
);

CREATE TABLE IF NOT EXISTS hechos (
    id                INTEGER PRIMARY KEY,
    version_id        INTEGER NOT NULL REFERENCES versiones(id),
    sujeto            TEXT,
    accion            TEXT,
    objeto            TEXT,
    cita_literal      TEXT NOT NULL,
    tipo              TEXT NOT NULL DEFAULT 'hecho'
        CHECK (tipo IN ('hecho','declaracion','opinion','proyeccion')),
    estado            TEXT NOT NULL DEFAULT 'pendiente_validacion'
        CHECK (estado IN ('pendiente_validacion','validado','rechazado')),
    motivo_rechazo    TEXT,
    fecha_creacion    TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_hechos_version ON hechos(version_id);
CREATE INDEX IF NOT EXISTS idx_hechos_estado  ON hechos(estado);

CREATE TABLE IF NOT EXISTS tareas (
    id                   INTEGER PRIMARY KEY,
    tipo_tarea           TEXT NOT NULL,
    entidad_id           INTEGER NOT NULL,
    estado               TEXT NOT NULL DEFAULT 'pendiente'
        CHECK (estado IN ('pendiente','running','completed','failed','dead')),
    intentos             INTEGER NOT NULL DEFAULT 0,
    max_intentos         INTEGER NOT NULL DEFAULT 3,
    retry_at             TEXT,
    locked_at            TEXT,
    ultimo_error         TEXT,
    fecha_creacion       TEXT NOT NULL,
    fecha_actualizacion  TEXT NOT NULL,
    UNIQUE (tipo_tarea, entidad_id)
);
CREATE INDEX IF NOT EXISTS idx_tareas_cola ON tareas(estado, retry_at);

CREATE TABLE IF NOT EXISTS ejecuciones (           -- una fila por corrida; sirve de latido (heartbeat)
    id        INTEGER PRIMARY KEY,
    modulo    TEXT NOT NULL,
    inicio    TEXT NOT NULL,
    fin       TEXT,
    estado    TEXT NOT NULL DEFAULT 'running'
        CHECK (estado IN ('running','ok','error','interrumpida')),
    resumen   TEXT
);
CREATE INDEX IF NOT EXISTS idx_ejecuciones_modulo ON ejecuciones(modulo, id);
"""

COLUMNAS_V3 = (("ultima_revision", "TEXT"), ("proxima_revision", "TEXT"), ("ultimo_error", "TEXT"))


def migrar_v2_a_v3(conn):
    """Añade las columnas nuevas a documentos sin tocar los datos. Segura si se repite."""
    existentes = {f[1] for f in conn.execute("PRAGMA table_info(documentos)")}
    for nombre, tipo in COLUMNAS_V3:
        if nombre not in existentes:
            conn.execute(f"ALTER TABLE documentos ADD COLUMN {nombre} {tipo}")
    conn.commit()


NOMBRE_INDICE_HECHOS = "ux_hechos_identidad"

# Identidad de un hecho = version + tipo + estado + sujeto + accion + objeto + cita literal.
# COALESCE: en SQLite un UNIQUE normal NO detecta repetidos si alguna columna es NULL
# (NULL != NULL), y sujeto/accion/objeto admiten NULL. Con COALESCE, NULL y '' son lo mismo.
# `estado` entra en la clave a proposito: si el Guardian cambia, una misma cita puede quedar
# como 'rechazado' (historial) y luego como 'validado' sin pisarse.
SQL_INDICE_HECHOS = f"""
CREATE UNIQUE INDEX IF NOT EXISTS {NOMBRE_INDICE_HECHOS} ON hechos (
    version_id, tipo, estado,
    COALESCE(sujeto, ''), COALESCE(accion, ''), COALESCE(objeto, ''),
    cita_literal
);
"""

SQL_DUPLICADOS_HECHOS = """
SELECT version_id, tipo, estado, COALESCE(sujeto, ''), COALESCE(accion, ''),
       COALESCE(objeto, ''), cita_literal, COUNT(*) AS n, GROUP_CONCAT(id)
FROM hechos
GROUP BY 1, 2, 3, 4, 5, 6, 7
HAVING COUNT(*) > 1
ORDER BY n DESC, version_id
LIMIT ?
"""


class DuplicadosEnHechos(Exception):
    """Ya existen hechos repetidos: no se puede crear el indice unico sin decidir cual conservar."""

    def __init__(self, grupos):
        super().__init__(f"{len(grupos)} grupo(s) de hechos duplicados")
        self.grupos = grupos


class EsquemaDesconocido(Exception):
    def __init__(self, version):
        super().__init__(f"user_version={version}")
        self.version = version


class EsquemaV5Invalido(Exception):
    """user_version=5 pero el esquema economico esta incompleto o danado. No se repara solo."""

    def __init__(self, problemas):
        super().__init__(f"esquema v5 incompleto o danado: {len(problemas)} problema(s)")
        self.problemas = list(problemas)


def duplicados_en_hechos(conn, limite=20):
    """Solo lectura. Lista de (version_id, tipo, estado, sujeto, accion, objeto, cita, n, ids)."""
    return [tuple(f) for f in conn.execute(SQL_DUPLICADOS_HECHOS, (limite,))]


class IndiceHechosIncorrecto(Exception):
    """Existe un indice con el nombre esperado pero NO es el esperado (o no es UNIQUE).
    No se repara solo: no se borra ni se recrea nada sin decision del usuario."""

    def __init__(self, estado, detalle):
        super().__init__(f"{estado}: {detalle}")
        self.estado = estado
        self.detalle = detalle


def _sql_canonico(sql):
    """Quita blancos y pasa a minusculas SOLO fuera de literales '...'; asi
    COALESCE(a, '') y coalesce(a,'') son iguales, pero '' y ' ' siguen distintos."""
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


def _huella_indice(conn, nombre):
    """Descripcion comparable del indice `nombre` sobre hechos, o None si no existe.
    Combina PRAGMA index_list (unico / parcial), PRAGMA index_xinfo (columnas clave
    por nombre, orden y collation; las expresiones salen con nombre NULL) y el SQL
    guardado en sqlite_master (unico sitio donde esta el texto de las expresiones)."""
    fila = next((f for f in conn.execute("PRAGMA index_list(hechos)") if f[1] == nombre), None)
    if fila is None:
        return None
    claves = tuple((x[2], x[3], x[4]) for x in conn.execute(f"PRAGMA index_xinfo({nombre})") if x[5] == 1)
    sql = conn.execute("SELECT sql FROM sqlite_master WHERE type='index' AND name=?", (nombre,)).fetchone()
    return {"unico": fila[2] == 1, "parcial": fila[4] == 1, "claves": claves,
            "sql": _sql_canonico(sql[0] or "") if sql else ""}


def _huella_esperada():
    """La huella del indice correcto, sacada de crear ESQUEMA + SQL_INDICE_HECHOS en una
    base en memoria: la definicion vive solo en SQL_INDICE_HECHOS."""
    m = sqlite3.connect(":memory:")
    try:
        m.executescript(ESQUEMA)
        m.executescript(SQL_INDICE_HECHOS)
        return _huella_indice(m, NOMBRE_INDICE_HECHOS)
    finally:
        m.close()


def estado_indice_hechos(conn):
    """Solo lectura. Devuelve (estado, detalle):
      'ok'                     existe, es UNIQUE y es exactamente el esperado
      'ausente'                no hay indice con ese nombre
      'no_unico'               existe con el nombre pero no es UNIQUE
      'definicion_incorrecta'  existe y es UNIQUE pero difiere en columnas, expresiones,
                               orden, collation o es parcial (WHERE)"""
    real = _huella_indice(conn, NOMBRE_INDICE_HECHOS)
    if real is None:
        return "ausente", f"no existe el indice {NOMBRE_INDICE_HECHOS}"
    if not real["unico"]:
        return "no_unico", f"{NOMBRE_INDICE_HECHOS} existe pero no es UNIQUE"
    esperado = _huella_esperada()
    difs = [k for k in ("parcial", "claves", "sql") if real[k] != esperado[k]]
    if difs:
        return "definicion_incorrecta", (f"{NOMBRE_INDICE_HECHOS} difiere de la definicion esperada en: "
                                         f"{', '.join(difs)}")
    return "ok", "indice correcto"


def indice_hechos_existe(conn):
    """True solo si el indice existe Y su definicion es la esperada (antes solo miraba nombre y UNIQUE)."""
    return estado_indice_hechos(conn)[0] == "ok"


def migrar_v3_a_v4(conn):
    """Crea el indice unico y marca user_version=4, TODO en una transaccion.

    Si hay duplicados, lanza DuplicadosEnHechos sin cambiar nada (ni el indice ni la
    version). Nunca borra filas. Segura si se repite (el indice usa IF NOT EXISTS)."""
    conn.execute("BEGIN IMMEDIATE")      # bloquea escritores: la revision y el CREATE ven lo mismo
    try:
        grupos = duplicados_en_hechos(conn)
        if grupos:
            raise DuplicadosEnHechos(grupos)
        conn.execute(SQL_INDICE_HECHOS)   # IF NOT EXISTS: un indice homonimo incorrecto NO se reemplaza...
        estado, detalle = estado_indice_hechos(conn)
        if estado != "ok":                # ...asi que se detecta aqui y se revierte todo
            raise IndiceHechosIncorrecto(estado, detalle)
        conn.execute(f"PRAGMA user_version={VERSION_ESQUEMA}")
        conn.commit()
    except BaseException:
        if conn.in_transaction:
            conn.rollback()
        raise


def aplicar_esquema(conn):
    """Crea o migra hasta la version actual. Lanza EsquemaDesconocido, EsquemaV5Invalido o DuplicadosEnHechos."""
    version = conn.execute("PRAGMA user_version").fetchone()[0]
    if version > VERSION_ESQUEMA_ECONOMICO:
        raise EsquemaDesconocido(version)
    if version == VERSION_ESQUEMA_ECONOMICO:
        # v5 oficial valida: arranque normal SIN migrar (migrar_v3_a_v4 la rebajaria a 4).
        from db_migracion_economica import verificar_esquema_v5     # import perezoso
        resultado = verificar_esquema_v5(conn)
        if not resultado.ok:
            raise EsquemaV5Invalido(resultado.problemas)
        return {"version_previa": version, "migrado_v2": False}
    tablas = {f[0] for f in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    migrado_v2 = False
    if "documentos" in tablas:
        if version == 2:
            migrar_v2_a_v3(conn)
            version, migrado_v2 = 3, True
        elif version not in (3, VERSION_ESQUEMA):
            raise EsquemaDesconocido(version)
    conn.executescript(ESQUEMA)          # solo CREATE ... IF NOT EXISTS; no toca filas
    if version < VERSION_ESQUEMA or not indice_hechos_existe(conn):
        migrar_v3_a_v4(conn)
    return {"version_previa": version, "migrado_v2": migrado_v2}


def main():
    conn = conectar()
    try:
        info = aplicar_esquema(conn)
    except EsquemaDesconocido as e:
        conn.close()
        print("Hay una base con un esquema desconocido (user_version=%d) en: %s" % (e.version, DB_PATH))
        print("Renómbrala y vuelve a ejecutar este script:")
        print("    mv diamante.db diamante_viejo.db")
        return 1
    except EsquemaV5Invalido as e:
        conn.close()
        print("NO se cambió nada: la base está en user_version=5 pero su esquema económico está incompleto o dañado.")
        for problema in e.problemas[:10]:
            print("  -", problema)
        print("No se repara solo. Restaura un backup verificado o revisa con db_migracion_economica.verificar_esquema_v5.")
        return 1
    except IndiceHechosIncorrecto as e:
        conn.close()
        print("NO se cambió nada: hay un índice %s con definición incorrecta (%s)." % (NOMBRE_INDICE_HECHOS, e.estado))
        print("Detalle:", e.detalle)
        print("No se repara solo. Procedimiento (con un backup hecho antes: python diagnostico_db.py backup):")
        print("  1) sqlite3/python: DROP INDEX %s;   (solo borra el índice; ninguna fila de hechos)" % NOMBRE_INDICE_HECHOS)
        print("  2) python db_setup.py               (lo recrea con la definición correcta)")
        print("Riesgo: si hay hechos duplicados, el paso 2 se detendrá y los listará (no borra nada).")
        return 1
    except DuplicadosEnHechos as e:
        conn.close()
        print("NO se migró a v4: la tabla hechos ya tiene filas repetidas (no se borró ni cambió nada).")
        print("Base:", DB_PATH)
        for v, tipo, estado, suj, acc, obj, cita, n, ids in e.grupos[:10]:
            print("  version_id=%s %s/%s x%d ids=%s | %s | %s" % (v, tipo, estado, n, ids, suj[:40], cita[:60]))
        print("Decide qué filas conservar (con un backup hecho) y vuelve a ejecutar este script.")
        return 1
    if info["migrado_v2"]:
        print("Migrado de esquema v2 a v3 (columnas de revisión añadidas).")
    if info["version_previa"] < VERSION_ESQUEMA:
        print("Migrado a esquema v%d (índice único %s creado; ninguna fila modificada)." % (
            VERSION_ESQUEMA, NOMBRE_INDICE_HECHOS))

    try:
        conn.execute("CREATE VIRTUAL TABLE temp._prueba_fts USING fts5(x)")
        conn.execute("DROP TABLE temp._prueba_fts")
        fts5 = "disponible"
    except sqlite3.Error as e:
        fts5 = f"NO disponible ({e})"

    print("Base de datos:", DB_PATH)
    print("Esquema v%d | journal_mode=%s | integrity_check=%s | FTS5: %s | índice único hechos: %s" % (
        conn.execute("PRAGMA user_version").fetchone()[0],
        conn.execute("PRAGMA journal_mode").fetchone()[0],
        conn.execute("PRAGMA integrity_check").fetchone()[0],
        fts5,
        "ok" if indice_hechos_existe(conn) else "FALTA",
    ))
    print("Tablas:", ", ".join(sorted(
        f[0] for f in conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")
    )))
    conn.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
