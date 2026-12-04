"""almacen_economico.py - Custodia fisica de artefactos economicos (C-03 + C-09).

Capa 3 de la arquitectura:
    decimal_economico -> adaptador_bcb -> almacen_economico -> persistencia_economica

Responsabilidades:
  * Guardar bytes en disco de forma atomica y durable (protocolo de 6 pasos).
  * Escribir el manifiesto de cada captura junto al original.
  * Verificar evidencia ya custodiada (existencia, tamano, SHA-256, manifiesto).
  * Reconciliar de forma 100% diagnostica y de SOLO LECTURA el disco contra una
    lista de entradas esperadas (la entrega quien llama; este modulo no abre SQLite).

Reglas que respeta:
  * Solo libreria estandar. Sin red, sin SQLite, sin numeros de coma flotante.
  * No captura ni silencia ErrorAdaptadorBCB ni ErrorDecimalEconomico (ni los importa).
  * os.fsync() sobre archivos NUNCA tolera OSError: siempre aborta y propaga.
  * _fsync_directorio() SOLO tolera errno.ENOTSUP y errno.EOPNOTSUPP en el fsync;
    cualquier otro OSError (EINVAL, EBADF, EACCES, EIO, ...) aborta siempre.
  * La reconciliacion nunca borra, mueve ni repara nada.
"""

import errno
import hashlib
import json
import os
import re
import stat
import uuid
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from adaptador_bcb import MAX_BYTES_ARTEFACTO

PREFIJO_TEMPORAL = ".tmp_"
SUFIJO_TEMPORAL = ".part"
NOMBRE_MANIFIESTO = "manifiesto.json"
VERSION_MANIFIESTO = 1

_ERRNOS_FSYNC_DIRECTORIO_TOLERADOS = frozenset({errno.ENOTSUP, errno.EOPNOTSUPP})
_O_CLOEXEC = getattr(os, "O_CLOEXEC", 0)
_O_DIRECTORY = getattr(os, "O_DIRECTORY", 0)
_TAM_BLOQUE = 1024 * 1024

_RE_SHA256 = re.compile(r"[0-9a-f]{64}")
_RE_TEMPORAL = re.compile(r"\.tmp_[0-9a-f]{32}\.part")
_RE_SEGMENTO = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}")
_CLAVES_RESERVADAS_MANIFIESTO = frozenset(
    {"version_manifiesto", "uuid_captura", "nombre_archivo", "ruta_original", "sha256", "tamano_bytes"}
)


# ---------------------------------------------------------------- errores
class ErrorAlmacenEconomico(Exception):
    """Base de los errores propios del almacen."""


class ErrorRutaAlmacen(ErrorAlmacenEconomico):
    """Ruta invalida, insegura o que no corresponde a un archivo/directorio regular."""


class ErrorTamanoArtefacto(ErrorAlmacenEconomico):
    """El artefacto excede MAX_BYTES_ARTEFACTO o no es bytes."""


class ErrorHashArtefacto(ErrorAlmacenEconomico):
    """SHA-256 mal formado o que no coincide con los bytes."""


class ErrorArtefactoExistente(ErrorAlmacenEconomico):
    """El destino ya existe con contenido distinto: la evidencia custodiada no se pisa."""


class ErrorEvidenciaNoVerificable(ErrorAlmacenEconomico):
    """La evidencia no esta custodiada en disco o no coincide con ruta/tamano/SHA-256."""


class ErrorContextoManifiesto(ErrorAlmacenEconomico):
    """El contexto adicional del manifiesto no es JSON simple valido."""


class ErrorDurabilidadAlmacen(ErrorAlmacenEconomico):
    """Fallo de durabilidad: fsync o cierre de descriptor en archivo o directorio."""


# ------------------------------------------------------------ dataclasses
@dataclass(frozen=True)
class ResultadoGuardado:
    ruta: str
    sha256: str
    tamano_bytes: int
    ya_existia: bool
    directorio_sincronizado: bool


@dataclass(frozen=True)
class ArtefactoGuardado:
    """Evidencia de una captura custodiada. Las rutas son relativas (POSIX) a la raiz."""

    uuid_captura: str
    nombre_archivo: str
    ruta_original: str
    ruta_manifiesto: str
    sha256: str
    tamano_bytes: int
    sha256_manifiesto: str
    tamano_manifiesto: int
    original_ya_existia: bool
    manifiesto_ya_existia: bool


@dataclass(frozen=True)
class EntradaEsperada:
    """Lo que el llamador (p. ej. la base de datos) afirma que debe existir en disco."""

    ruta_original: str
    ruta_manifiesto: str
    sha256: str
    tamano_bytes: int


@dataclass(frozen=True)
class InformeReconciliacion:
    """Diagnostico de solo lectura. Cada campo es una tupla ordenada."""

    huerfanos: tuple
    temporales_residuales: tuple
    faltantes: tuple              # (ruta_relativa, rol) con rol "original" | "manifiesto"
    hash_distinto: tuple          # (ruta_relativa, sha256_esperado, sha256_real)
    tamano_distinto: tuple        # (ruta_relativa, tamano_esperado, tamano_real)
    manifiestos_inconsistentes: tuple   # (ruta_relativa, motivo)
    rutas_invalidas: tuple        # (ruta_declarada, motivo)
    no_regulares: tuple           # rutas que existen pero no son archivos regulares
    ilegibles: tuple              # (ruta, errno) de lecturas que fallaron

    @property
    def ok(self):
        return not (
            self.huerfanos or self.temporales_residuales or self.faltantes
            or self.hash_distinto or self.tamano_distinto
            or self.manifiestos_inconsistentes or self.rutas_invalidas
            or self.no_regulares or self.ilegibles
        )


# ------------------------------------------------------------- validaciones
def _exigir_sha256(valor, nombre="sha256"):
    if not isinstance(valor, str) or _RE_SHA256.fullmatch(valor) is None:
        raise ErrorHashArtefacto("%s invalido: se exigen 64 hex en minusculas" % nombre)
    return valor


def _validar_bytes_y_hash(raw_bytes, sha256_esperado):
    """Paso 1 (tamano y SHA-256). Devuelve los bytes como ``bytes``.
    Permite 0 <= tamano <= MAX_BYTES_ARTEFACTO (cuerpo vacío válido para custodia
    de evidencia HTTP 400/500)."""
    if not isinstance(raw_bytes, (bytes, bytearray)):
        raise ErrorTamanoArtefacto("raw_bytes debe ser bytes")
    if not (0 <= len(raw_bytes) <= MAX_BYTES_ARTEFACTO):
        raise ErrorTamanoArtefacto(
            "el artefacto debe tener entre 0 y %d bytes" % MAX_BYTES_ARTEFACTO
        )
    _exigir_sha256(sha256_esperado, "sha256_esperado")
    datos = bytes(raw_bytes)
    if hashlib.sha256(datos).hexdigest() != sha256_esperado:
        raise ErrorHashArtefacto("el SHA-256 calculado no coincide con el esperado")
    return datos


def _ruta_absoluta(valor, nombre):
    try:
        texto = os.fspath(valor)
    except TypeError as exc:
        raise ErrorRutaAlmacen("%s debe ser str o PathLike" % nombre) from exc
    if not isinstance(texto, str) or texto == "" or "\x00" in texto:
        raise ErrorRutaAlmacen("%s invalida" % nombre)
    ruta = Path(texto)
    if not ruta.is_absolute():
        raise ErrorRutaAlmacen("%s debe ser absoluta" % nombre)
    return ruta


def _validar_raiz(raiz):
    ruta = _ruta_absoluta(raiz, "raiz")
    if not ruta.is_dir():
        raise ErrorRutaAlmacen("la raiz del almacen no existe o no es un directorio: %s" % ruta)
    return ruta


def _validar_destino(destino_final):
    destino = _ruta_absoluta(destino_final, "destino_final")
    nombre = destino.name
    if (
        nombre in ("", ".", "..")
        or nombre.startswith(PREFIJO_TEMPORAL)
        or nombre.endswith(SUFIJO_TEMPORAL)
    ):
        raise ErrorRutaAlmacen("nombre de destino no permitido: %r" % nombre)
    if not destino.parent.is_dir():
        raise ErrorRutaAlmacen("el directorio destino no existe: %s" % destino.parent)
    return destino


def _validar_segmento(valor, nombre):
    if not isinstance(valor, str) or _RE_SEGMENTO.fullmatch(valor) is None:
        raise ErrorRutaAlmacen("%s no es un segmento de ruta seguro" % nombre)
    if valor.startswith(PREFIJO_TEMPORAL) or valor.endswith(SUFIJO_TEMPORAL):
        raise ErrorRutaAlmacen("%s usa un patron reservado de temporales" % nombre)
    return valor


def _resolver_ruta_relativa(raiz_p, ruta_relativa):
    """Ruta relativa POSIX estricta -> Path absoluto dentro de la raiz."""
    if (
        not isinstance(ruta_relativa, str)
        or ruta_relativa == ""
        or "\x00" in ruta_relativa
        or "\\" in ruta_relativa
    ):
        raise ErrorRutaAlmacen("ruta relativa invalida: %r" % (ruta_relativa,))
    pura = PurePosixPath(ruta_relativa)
    if (
        pura.is_absolute()
        or str(pura) != ruta_relativa
        or any(parte in ("", ".", "..") for parte in pura.parts)
    ):
        raise ErrorRutaAlmacen("ruta relativa no canonica o con escape: %r" % ruta_relativa)
    destino = raiz_p.joinpath(*pura.parts)
    raiz_real = os.path.realpath(raiz_p)
    padre_real = os.path.realpath(destino.parent)
    if os.path.commonpath([raiz_real, padre_real]) != raiz_real:
        raise ErrorRutaAlmacen("la ruta sale de la raiz del almacen: %r" % ruta_relativa)
    return destino


def _validar_contexto(contexto):
    if contexto is None:
        return {}
    if not isinstance(contexto, dict):
        raise ErrorContextoManifiesto("el contexto debe ser un dict")
    limpio = {}
    for clave, valor in contexto.items():
        if not isinstance(clave, str) or clave == "" or clave in _CLAVES_RESERVADAS_MANIFIESTO:
            raise ErrorContextoManifiesto("clave de contexto no permitida: %r" % (clave,))
        if valor is None or type(valor) in (str, int, bool):
            limpio[clave] = valor
        elif isinstance(valor, (list, tuple)) and all(isinstance(x, str) for x in valor):
            limpio[clave] = list(valor)
        else:
            raise ErrorContextoManifiesto("valor de contexto no permitido en %r" % clave)
    return limpio


# --------------------------------------------------------- utilidades de disco
def _hash_archivo(ruta):
    """(sha256_hex, tamano) leyendo por bloques."""
    h = hashlib.sha256()
    total = 0
    with open(ruta, "rb") as f:
        while True:
            bloque = f.read(_TAM_BLOQUE)
            if not bloque:
                break
            h.update(bloque)
            total += len(bloque)
    return h.hexdigest(), total


def _cerrar_fd_sin_ocultar(fd):
    try:
        os.close(fd)
    except OSError:
        pass


def _limpiar_temporal(ruta_tmp):
    """Intenta borrar el temporal propio; nunca oculta el error original."""
    try:
        os.unlink(ruta_tmp)
    except OSError:
        pass


def _fsync_directorio(dir_path):
    """fsync del directorio. Devuelve True si sincronizo, False si el sistema de archivos no lo
    soporta (SOLO errno.ENOTSUP / errno.EOPNOTSUPP en el fsync). Todo otro OSError (EINVAL,
    EBADF, EACCES, EIO, ...) y cualquier fallo en os.close(fd) lanza ErrorDurabilidadAlmacen."""
    fd = os.open(dir_path, os.O_RDONLY | _O_DIRECTORY | _O_CLOEXEC)
    try:
        try:
            os.fsync(fd)
            sincronizado = True
        except OSError as exc:
            if exc.errno not in _ERRNOS_FSYNC_DIRECTORIO_TOLERADOS:
                raise ErrorDurabilidadAlmacen(
                    "fallo de durabilidad en directorio (fsync): errno=%d" % exc.errno
                ) from exc
            sincronizado = False
    except BaseException:
        _cerrar_fd_sin_ocultar(fd)
        raise
    try:
        os.close(fd)
    except OSError as exc:
        raise ErrorDurabilidadAlmacen(
            "fallo de durabilidad en directorio (close): errno=%d" % exc.errno
        ) from exc
    return sincronizado


def _escribir_y_sincronizar(fd, datos):
    """Pasos 3 y 4: escribir todo, flush(), os.fsync(fd) y cerrar el descriptor.
    Cualquier OSError (incluido el de fsync y el de close) se envuelve en
    ErrorDurabilidadAlmacen; nunca se tolera en archivos."""
    try:
        f = os.fdopen(fd, "wb")
    except BaseException:
        _cerrar_fd_sin_ocultar(fd)
        raise
    try:
        f.write(datos)
        f.flush()
        os.fsync(f.fileno())
    except OSError as exc:
        try:
            f.close()
        except OSError:
            pass
        raise ErrorDurabilidadAlmacen("fallo de durabilidad en archivo (fsync/write)") from exc
    except BaseException:
        try:
            f.close()
        except OSError:
            pass
        raise
    try:
        f.close()
    except OSError as exc:
        raise ErrorDurabilidadAlmacen("fallo de durabilidad en archivo (close)") from exc


def _coincide_con_existente(destino, sha256_esperado, tamano):
    """True si el destino ya tiene exactamente ese contenido; False si no existe;
    ErrorArtefactoExistente si existe con otro contenido."""
    try:
        st = os.lstat(destino)
    except FileNotFoundError:
        return False
    if not stat.S_ISREG(st.st_mode):
        raise ErrorRutaAlmacen("el destino existe y no es un archivo regular: %s" % destino)
    if st.st_size == tamano and _hash_archivo(destino)[0] == sha256_esperado:
        return True
    raise ErrorArtefactoExistente("el destino ya existe con contenido distinto: %s" % destino)


# ------------------------------------------------------- almacenamiento atomico
def guardar_artefacto_atomico(destino_final, raw_bytes, sha256_esperado):
    """Protocolo de 6 pasos. El temporal ``.tmp_<uuid>.part`` vive en el MISMO directorio.

      1. Validar ruta/tamano (0 < len <= MAX_BYTES_ARTEFACTO) y SHA-256.
      2. Crear el temporal de forma exclusiva (O_EXCL).
      3. Escribir todos los bytes, flush() y os.fsync(fd).
      4. Cerrar el descriptor.
      5. os.replace(tmp, destino_final).
      6. _fsync_directorio(directorio) tras el os.replace().

    Si algo falla antes del os.replace se intenta borrar el temporal sin ocultar el error
    original. Si el destino ya existe con contenido identico es idempotente (solo vuelve a
    sincronizar el directorio); con contenido distinto lanza ErrorArtefactoExistente."""
    destino = _validar_destino(destino_final)
    datos = _validar_bytes_y_hash(raw_bytes, sha256_esperado)
    directorio = destino.parent

    if _coincide_con_existente(destino, sha256_esperado, len(datos)):
        sincronizado = _fsync_directorio(directorio)
        return ResultadoGuardado(str(destino), sha256_esperado, len(datos), True, sincronizado)

    ruta_tmp = directorio / ("%s%s%s" % (PREFIJO_TEMPORAL, uuid.uuid4().hex, SUFIJO_TEMPORAL))
    fd = os.open(ruta_tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | _O_CLOEXEC, 0o600)
    try:
        _escribir_y_sincronizar(fd, datos)
        os.replace(ruta_tmp, destino)
    except BaseException:
        _limpiar_temporal(ruta_tmp)
        raise

    sincronizado = _fsync_directorio(directorio)
    return ResultadoGuardado(str(destino), sha256_esperado, len(datos), False, sincronizado)


def asegurar_raiz_almacen(raiz):
    """Crea la raiz (y sus padres) si no existe y devuelve su Path. Hace fsync del padre
    inmediato solo si la creo. No toca nada si ya existe."""
    ruta = _ruta_absoluta(raiz, "raiz")
    if ruta.exists():
        if not ruta.is_dir():
            raise ErrorRutaAlmacen("la raiz existe y no es un directorio: %s" % ruta)
        return ruta
    os.makedirs(ruta, exist_ok=True)
    _fsync_directorio(ruta.parent)
    return ruta


def _asegurar_directorio_captura(raiz_p, dir_captura):
    try:
        os.mkdir(dir_captura, 0o700)
    except FileExistsError:
        st = os.lstat(dir_captura)
        if not stat.S_ISDIR(st.st_mode):
            raise ErrorRutaAlmacen("la ruta de captura existe y no es un directorio: %s" % dir_captura)
        return
    _fsync_directorio(raiz_p)


def _serializar_manifiesto(doc):
    texto = json.dumps(doc, sort_keys=True, ensure_ascii=True, separators=(",", ":"), allow_nan=False)
    return (texto + "\n").encode("utf-8")


def guardar_captura_economica(raiz, *, uuid_captura, nombre_archivo, raw_bytes, sha256_esperado,
                              contexto=None):
    """Guarda el original y su manifiesto en ``<raiz>/<uuid_captura>/``. Devuelve ArtefactoGuardado
    con rutas RELATIVAS (POSIX) a la raiz. El original se guarda primero; si el manifiesto falla
    el original queda como evidencia (la reconciliacion lo reportara como huerfano)."""
    raiz_p = _validar_raiz(raiz)
    seg_uuid = _validar_segmento(uuid_captura, "uuid_captura")
    seg_nombre = _validar_segmento(nombre_archivo, "nombre_archivo")
    if seg_nombre == NOMBRE_MANIFIESTO:
        raise ErrorRutaAlmacen("nombre_archivo no puede ser el nombre reservado del manifiesto")
    extra = _validar_contexto(contexto)
    datos = _validar_bytes_y_hash(raw_bytes, sha256_esperado)

    dir_captura = raiz_p / seg_uuid
    _asegurar_directorio_captura(raiz_p, dir_captura)

    res_original = guardar_artefacto_atomico(dir_captura / seg_nombre, datos, sha256_esperado)

    ruta_original = "%s/%s" % (seg_uuid, seg_nombre)
    ruta_manifiesto = "%s/%s" % (seg_uuid, NOMBRE_MANIFIESTO)
    doc = {
        "version_manifiesto": VERSION_MANIFIESTO,
        "uuid_captura": seg_uuid,
        "nombre_archivo": seg_nombre,
        "ruta_original": ruta_original,
        "sha256": sha256_esperado,
        "tamano_bytes": len(datos),
    }
    doc.update(extra)
    bytes_manifiesto = _serializar_manifiesto(doc)
    sha_manifiesto = hashlib.sha256(bytes_manifiesto).hexdigest()
    res_manifiesto = guardar_artefacto_atomico(
        dir_captura / NOMBRE_MANIFIESTO, bytes_manifiesto, sha_manifiesto
    )

    return ArtefactoGuardado(
        uuid_captura=seg_uuid,
        nombre_archivo=seg_nombre,
        ruta_original=ruta_original,
        ruta_manifiesto=ruta_manifiesto,
        sha256=sha256_esperado,
        tamano_bytes=len(datos),
        sha256_manifiesto=sha_manifiesto,
        tamano_manifiesto=len(bytes_manifiesto),
        original_ya_existia=res_original.ya_existia,
        manifiesto_ya_existia=res_manifiesto.ya_existia,
    )


# ------------------------------------------------------ verificacion de evidencia
def _motivo_manifiesto_inconsistente(datos, ruta_original, sha256, tamano):
    """None si el manifiesto es coherente con lo esperado; si no, el motivo."""
    try:
        doc = json.loads(datos.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return "el manifiesto no es JSON UTF-8 valido"
    if not isinstance(doc, dict):
        return "el manifiesto no es un objeto JSON"
    if doc.get("version_manifiesto") != VERSION_MANIFIESTO:
        return "version_manifiesto distinta de la esperada"
    
    # Derivar uuid_captura y nombre_archivo esperados de ruta_original (ej: "uuid/nombre.json")
    partes_ruta = Path(ruta_original).parts
    if len(partes_ruta) != 2:
        return "ruta_original debe tener exactamente dos componentes (uuid/nombre)"
    uuid_esperado = partes_ruta[0]
    nombre_esperado = partes_ruta[1]

    for clave, esperado in (
        ("ruta_original", ruta_original),
        ("sha256", sha256),
        ("tamano_bytes", tamano),
        ("uuid_captura", uuid_esperado),
        ("nombre_archivo", nombre_esperado),
    ):
        if doc.get(clave) != esperado:
            return "manifiesto: %s distinto del esperado" % clave
    return None


def _leer_archivo_regular(raiz_p, ruta_relativa, limite):
    destino = _resolver_ruta_relativa(raiz_p, ruta_relativa)
    try:
        st = os.lstat(destino)
    except (FileNotFoundError, NotADirectoryError) as exc:
        raise ErrorEvidenciaNoVerificable("falta el archivo: %s" % ruta_relativa) from exc
    if not stat.S_ISREG(st.st_mode):
        raise ErrorEvidenciaNoVerificable("no es un archivo regular: %s" % ruta_relativa)
    if st.st_size > limite:
        raise ErrorEvidenciaNoVerificable("excede el tamano maximo: %s" % ruta_relativa)
    with open(destino, "rb") as f:
        datos = f.read(limite + 1)
    return datos


def leer_captura_custodiada(raiz, ruta_original, ruta_manifiesto, sha256, tamano_bytes):
    """Verifica en disco original (existe, regular, tamano, SHA-256) y manifiesto (existe, JSON
    y coherente) y devuelve los bytes del original. Solo lectura. Ante cualquier discrepancia
    lanza ErrorEvidenciaNoVerificable. Permite 0 bytes (cuerpo vacío HTTP 400/500)."""
    raiz_p = _validar_raiz(raiz)
    try:
        _exigir_sha256(sha256)
    except ErrorHashArtefacto as exc:
        raise ErrorEvidenciaNoVerificable(str(exc)) from exc
    if type(tamano_bytes) is not int or not (0 <= tamano_bytes <= MAX_BYTES_ARTEFACTO):
        raise ErrorEvidenciaNoVerificable("tamano_bytes invalido para evidencia custodiada")

    datos = _leer_archivo_regular(raiz_p, ruta_original, MAX_BYTES_ARTEFACTO)
    if len(datos) != tamano_bytes:
        raise ErrorEvidenciaNoVerificable("tamano distinto del esperado: %s" % ruta_original)
    if hashlib.sha256(datos).hexdigest() != sha256:
        raise ErrorEvidenciaNoVerificable("SHA-256 distinto del esperado: %s" % ruta_original)

    datos_m = _leer_archivo_regular(raiz_p, ruta_manifiesto, MAX_BYTES_ARTEFACTO)
    motivo = _motivo_manifiesto_inconsistente(datos_m, ruta_original, sha256, tamano_bytes)
    if motivo is not None:
        raise ErrorEvidenciaNoVerificable("%s (%s)" % (motivo, ruta_manifiesto))
    return datos


def verificar_captura_custodiada(raiz, ruta_original, ruta_manifiesto, sha256, tamano_bytes):
    """Igual que leer_captura_custodiada pero sin devolver los bytes."""
    leer_captura_custodiada(raiz, ruta_original, ruta_manifiesto, sha256, tamano_bytes)


# --------------------------------------------------------- reconciliacion (solo lectura)
def reconciliar_almacen(raiz, esperados):
    """Diagnostico 100% de SOLO LECTURA: no borra, no mueve, no repara.

    Reporta: huerfanos (archivos no referenciados), temporales residuales (.tmp_<uuid>.part),
    faltantes, hash distinto, tamano distinto, manifiestos inconsistentes, rutas invalidas,
    no regulares e ilegibles. ``esperados`` es un iterable de EntradaEsperada."""
    raiz_p = _validar_raiz(raiz)
    entradas = list(esperados)
    for e in entradas:
        if not isinstance(e, EntradaEsperada):
            raise ErrorAlmacenEconomico("esperados solo admite EntradaEsperada")

    faltantes, hash_distinto, tamano_distinto = [], [], []
    manifiestos, invalidas, no_regulares, ilegibles = [], [], [], []
    referenciados = set()

    for e in entradas:
        for rol, ruta in (("original", e.ruta_original), ("manifiesto", e.ruta_manifiesto)):
            try:
                destino = _resolver_ruta_relativa(raiz_p, ruta)
            except ErrorRutaAlmacen as exc:
                invalidas.append((str(ruta), str(exc)))
                continue
            referenciados.add(ruta)
            try:
                st = os.lstat(destino)
            except (FileNotFoundError, NotADirectoryError):
                faltantes.append((ruta, rol))
                continue
            except OSError as exc:
                ilegibles.append((ruta, exc.errno))
                continue
            if not stat.S_ISREG(st.st_mode):
                no_regulares.append(ruta)
                continue
            try:
                if rol == "original":
                    if st.st_size != e.tamano_bytes:
                        tamano_distinto.append((ruta, e.tamano_bytes, st.st_size))
                    else:
                        real, _ = _hash_archivo(destino)
                        if real != e.sha256:
                            hash_distinto.append((ruta, e.sha256, real))
                elif st.st_size > MAX_BYTES_ARTEFACTO:
                    manifiestos.append((ruta, "el manifiesto excede el tamano maximo"))
                else:
                    with open(destino, "rb") as f:
                        datos = f.read()
                    motivo = _motivo_manifiesto_inconsistente(
                        datos, e.ruta_original, e.sha256, e.tamano_bytes
                    )
                    if motivo is not None:
                        manifiestos.append((ruta, motivo))
            except OSError as exc:
                ilegibles.append((ruta, exc.errno))

    huerfanos, temporales = [], []

    def _registrar_error_recorrido(exc):
        ilegibles.append((str(getattr(exc, "filename", "")), exc.errno))

    for dirpath, dirnames, filenames in os.walk(str(raiz_p), onerror=_registrar_error_recorrido,
                                                followlinks=False):
        dirnames.sort()
        for nombre in sorted(filenames):
            rel = (Path(dirpath) / nombre).relative_to(raiz_p).as_posix()
            if _RE_TEMPORAL.fullmatch(nombre):
                temporales.append(rel)
            elif rel not in referenciados:
                huerfanos.append(rel)

    return InformeReconciliacion(
        huerfanos=tuple(sorted(huerfanos)),
        temporales_residuales=tuple(sorted(temporales)),
        faltantes=tuple(sorted(faltantes)),
        hash_distinto=tuple(sorted(hash_distinto)),
        tamano_distinto=tuple(sorted(tamano_distinto)),
        manifiestos_inconsistentes=tuple(sorted(manifiestos)),
        rutas_invalidas=tuple(sorted(invalidas)),
        no_regulares=tuple(sorted(no_regulares)),
        ilegibles=tuple(sorted(ilegibles, key=lambda x: (x[0], x[1] if x[1] is not None else -1))),
    )
