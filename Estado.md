# ESTADO (2026-11-28, hora local Bolivia; registros técnicos en UTC)

## 1. Estado actual verificado (Realme 8 Pro / Termux)
- **Entorno:** Termux oficial (F-Droid), Python 3.14.10, SQLite 3.54.1, modo WAL.
- **Tests:** 153/153 OK en Termux (`test_extractor_json`, `test_extractor_21`, `test_extractor_22`, `test_extractor_23`, `test_db_setup_v4`) en 13.627s sobre bases temporales. Recolector v2 con 42/42 pruebas previas en verde y sin colisiones con `user_version=4`.
- **Base de producción (`~/diamante/diamante.db`):**
  - Migrada atómicamente de esquema v3 a **v4** (`user_version=4`, índice único `ux_hechos_identidad` presente, `integrity_check=ok`, ninguna fila previa modificada).
  - Conteo previo base: `documentos=333`, `versiones=347`, `crudos=347`, `ejecuciones=235`, `tareas=0`.
- **Backups externos verificados (`VACUUM INTO`, copiados fuera del teléfono vía `scp`):**
  - Pre-v4: `pre_v4_20261127.db` (`integrity_check=ok`, conteos idénticos).
  - Post-v4 / pre-escritura: `pre_escritura_20261127.db` (`integrity_check=ok`, conteos idénticos).
- **Primera escritura real (`--guardar`) e idempotencia:**
  - `v244`: `6` hechos guardados (`4` validados, `2` rechazados). 2.ª corrida idempotente (`filas_insertadas=0`, `omitidas_por_duplicado=6`).
  - `v243`: `7` hechos guardados (`5` validados, `2` rechazados). 2.ª corrida idempotente (`filas_insertadas=0`, `omitidas_por_duplicado=7`).
  - `v231`: `7` hechos guardados (`2` validados, `5` rechazados). 2.ª corrida idempotente (`filas_insertadas=0`, `omitidas_por_duplicado=7`).
  - **Auditoría global (`244`, `243`, `231`):** `20` hechos (`11` validados, `9` rechazados), `0` duplicados, `0` citas validadas ausentes del texto, `0` estados contradictorios, `AUDITORIA: sin problemas`.
- **Métricas Paso 14 y parámetros del extractor:**
  - `salida_recuperada=0`, `json_invalido=0`, `fragmentos_en_tope(5)=0`; máximo `208/384` tokens generados y máximo `3` hechos/fragmento; `cita_literal` máx. `300` chars.
  - **Decisión:** mantener `MAX_TOKENS_LLM=384`, `MAX_HECHOS_POR_FRAGMENTO=5`, `HILOS_LLM=2`, `SCHEMA_COMO_TEXTO=False` y sin tope adicional de `cita_literal`.
- **LLM local:** `llama-completion` + `Qwen2.5-1.5B-Instruct` (`q4_k_m.gguf`, ~1117 MB), temperatura en corridas `28.5–33.7 °C`.
- **Ingesta:** Recolector v2 activo con `termux-job-scheduler` (900000 ms), `robots.txt` fail-closed, La Razón estable; Opinión deshabilitada.

## 1b. Cambios del 2026-11-28 (+ corrección post-auditoría) — probados SOLO en sandbox, sin desplegar ni commitear
**Entorno de prueba:** sandbox Linux, Python 3.12.3, SQLite 3.45.1 (NO Termux, NO Python 3.14.10). `db.py` real y `llm_runner.py` no estaban disponibles (se usó un stub de `db` solo para pruebas; el modelo se simula). No se tocó ninguna base de producción.
- **Problema resuelto:** `--guardar` podía guardar hechos de un texto bajo el `version_id` de otro texto (la FK solo prueba que el id existe).
- **Garantías nuevas:** (1) identidad textual única en `identidad_texto.py` (sha256 de NFC + blancos colapsados + strip), verificada antes del modelo y de cualquier INSERT (salida 6); (2) verificación completa del índice `ux_hechos_identidad` (columnas, expresiones, orden, collation, parcial, UNIQUE) en `db_setup.estado_indice_hechos`, usada por `db_setup` y por el extractor; la migración revierte ante un índice homónimo incorrecto y no repara solo; (3) el mensaje del backup ya no afirma identidad de contenido.
- **Corrección post-auditoría:** (a) `diagnostico_db.py base` usa ahora `db_setup.estado_indice_hechos` (antes: nombre + UNIQUE; podía decir PRESENTE ante un índice homónimo incorrecto); (b) contrato del BOM corregido: se **conserva** y **cambia la identidad**, no se rechaza explícitamente (el algoritmo y los hashes históricos no cambiaron: el código de `identidad_texto.py` desde `_RE_BLANCOS` es idéntico byte a byte; solo cambió el docstring); (c) test independiente de la fórmula histórica `" ".join(t.split())` en textos NFC con todos los blancos Unicode. `guardar_resultado` sigue sin verificar identidad: todo futuro llamador debe pasar antes por `verificar_identidad`.
- **Archivos afectados:** nuevos `identidad_texto.py`, `test_identidad_texto.py`, `test_integridad_indice_backup.py`; modificados `recolector.py` (1 import + `hash_texto` delega; mismo hash para texto NFC), `db_setup.py`, `extractor_json.py`, `diagnostico_db.py` (solo el mensaje), `test_extractor_json.py` y `test_extractor_23.py` (fixtures + 2 tests de "versión inexistente" + lista de imports permitidos). Sin cambios: `test_db_setup_v4.py`, `test_extractor_21.py`, `test_extractor_22.py`, y la migración v3→v4 salvo la validación añadida.
- **Pruebas ejecutadas (sandbox):** `test_extractor_json` 62, `test_extractor_21` 7, `test_extractor_22` 9, `test_extractor_23` 38, `test_db_setup_v4` 37 (las 153 previas, OK), `test_identidad_texto` 42, `test_integridad_indice_backup` 24 → **219/219 OK**, también con `-W error::ResourceWarning`. Mutaciones: 8 de identidad, 8 de índice/backup y 4 de la corrección; todas detectadas salvo 1 equivalente (bandera `parcial` redundante con el SQL).
- **Pruebas NO ejecutadas:** suite en Termux/Python 3.14.10/SQLite 3.54.1; los 42 tests del recolector v2 (no estaban entre los archivos subidos; solo se probó que `hash_texto` y `guardar_version` siguen coherentes con identidad usando stubs); `diagnostico_db.py` y `db_setup.py` contra `diamante.db` real; modelo real.
- **Cambio de contrato:** versión inexistente → salida 6 antes del modelo (antes: salida 3 por FK tras procesar). `TestAislamiento` ahora permite importar `identidad_texto` y `db_setup` (sigue prohibido `sqlite3`/`SELECT` en `extractor_json.py`). **Requiere ratificación del usuario.**
- **Git:** sin commit ni push. En este entorno no hay repositorio, así que **no se pudo verificar la versión real de `main`** ni la sincronización con GitHub; `4abc271` figura en la sección 2 tal como estaba documentado y no se confirma como último commit. Comprobar con `git log -5 --oneline` y `git status` antes de actualizar el historial.

## 2. Últimos cambios y commits (`main`) — según lo documentado el 2026-11-27, no verificado después
- `4ccaea3`: parche defensivo 2.2 (Bug A: `strict=False` y rescate de hechos completos).
- `4d7736a`: entrega Persistencia 2.3 (`db_setup.py`, `extractor_json.py`, `diagnostico_db.py`, `test_extractor_json.py`, `test_extractor_23.py`, `test_db_setup_v4.py`).
- `4abc271`: actualización y estandarización de `.md` (`Arquitectura.md`, `Decisiones.md`, `Estado.md`, `PROCEDIMIENTO_PRIMERA_ESCRITURA.md`, `Contexto_tecnico.md`).

## 3. Pendientes técnicos ordenados por prioridad
1. **Desplegar y verificar en Termux los cambios del 2026-11-28 (prioridad 1):** copiar los archivos, correr las 7 suites y los 42 tests del recolector, y revisar en modo solo lectura que todas las versiones históricas cumplen `hash_texto == identidad(texto_limpio)` (un incumplimiento bloquearía `--guardar` sobre esa versión; no se corrige ningún hash en silencio). El vínculo texto ↔ `version_id` está implementado, pero **no se da por cerrado** hasta esa verificación.
2. **Ratificar** la ampliación de `TestAislamiento` (imports de `identidad_texto` y `db_setup`) y el cambio de salida 3 → 6 para versión inexistente.
3. **Backup:** decidir si se quiere comparación de contenido por tabla (medir coste en el teléfono; riesgo de falso FALLO si el recolector escribe a la vez). Hoy solo se garantiza integridad + filas por tabla + `user_version`.
4. **`bcb_adapter.py`:** resolver las 5 decisiones de diseño (tabla destino, idempotencia, hash de archivo, reloj, ubicación) antes de programar; ver recomendación en el informe de la sesión. Implementar primero con fixtures JSON.
5. **Observaciones menores:** `import hashlib` sin uso en `recolector.py`; `guardar_resultado` no verifica identidad (documentado); `diagnostico_db.py auditar` aún no comprueba identidad texto/hash (no se pidió).
6. **Higiene y alcance futuro:** revisar términos legales de La Razón y Opinión si se amplían diarios; inventariar otras series (BCB, INE, Gaceta, Aduana, SIN). Nube, Telegram, informes y Opinión siguen fuera de alcance.

## 4. Próximo ciclo de trabajo
1. Despliegue en Termux y verificación de los cambios del 2026-11-28 (ver §3.1), con commit solo tras autorización del usuario.
2. Auditoría independiente de continuidad sobre `vegavalentin951753-sudo/PROYECTO-DIAMANTE` (`main`) con estos cambios incluidos.
3. Sesión aparte de diseño de `bcb_adapter.py` (decisiones antes de código).
