# ESTADO — Proyecto Diamante

## 0. Cierre de Fase C (2026-12-05) — VIGENTE

* **HEAD:** `876a0415c2876ad135bcebbe01d245ab58ca0468` (`main`, sincronizado con `origin/main`).
* **Fase C:** CERRADA. Auditoría ChatGPT aprobada el 2026-12-05.
* **Tests:** **434 passed + 461 subtests passed** (~51s, pytest, Python 3.14.x, SQLite 3.54.x, modo WAL).
* **Módulos núcleo de Fase C (intocables sin autorización explícita — regla 1):**

| Módulo | SHA-256 |
|---|---|
| `adaptador_bcb.py` | `5f03ea39e00612702d8d2769828b3a51e38a0dcea130351e035af8f0452cf078` |
| `almacen_economico.py` | `6566560edbb18f687e30d53f038553b421c72b7d2dc31906e6f33b35f1318e97` |
| `db_migracion_economica.py` | `34b2888c9b7c6c0259b6cb73c7d7be07650e5eb90a954b8e3417d4eeff12c764` |
| `db_setup.py` | `d976b265679d3ac2cdca0a38f784ab5f9c019bf7d4747351810519fa73bf5a9a` |
| `decimal_economico.py` | `526f44829d2bba569e762d832786df81d7360b32e0776ff602f268103fcc774f` |
| `persistencia_economica.py` | `0e2f259bf9facd658fc3aee451116129545cd031301bf5ec28c4b943ce2e91d7` |

Los hashes documentan el estado aprobado; **los archivos no se modificaron** al escribir esta sección.

* **Producción (`diamante-prod:~/diamante/diamante.db`, solo lectura):** `user_version=4`, `crudos=991`, `documentos=941`, `ejecuciones=760`, `hechos=20`, `versiones=991`. Recolector vivo intacto.
* **Keys:** 7 keys + Cloudflare `account_id` rotadas el 2026-12-05. Almacenadas en `~/.diamante_keys_tmp` (permisos 600). **Nunca en `.bashrc`.** Carga por sesión: `set -a; source ~/.diamante_keys_tmp; set +a`.
* **Arsenal free validado:** NVIDIA, OPENROUTER, COHERE, GROQ, GEMINI, CLOUDFLARE Workers AI, COARENA. Detalle y uso previsto en `AGENTS.md §4`.
* **Próxima fase:** D — recolectores vivos BCB → INE → Aduana → MEFP. **No iniciada.**

---


## 1. Estado actual verificado (Realme 8 Pro / Termux)
- **Entorno:** Termux oficial (F-Droid), Python 3.14.10, SQLite 3.54.1, modo WAL.
- **Tests:** **219/219 OK** en Termux (`test_extractor_json` 62, `test_extractor_21` 7, `test_extractor_22` 9, `test_extractor_23` 38, `test_db_setup_v4` 37, `test_identidad_texto` 42, `test_integridad_indice_backup` 24) en 26.586s sobre bases temporales + **42/42 PASS** en `prueba_recolector.py` (test legado `7a` actualizado a `v2→v4` / `user_version == 4`).
- **Base de producción (`~/diamante/diamante.db`):**
  - Esquema **v4** (`user_version=4`, índice único `ux_hechos_identidad` validado como `PRESENTE` por `diagnostico_db.py base`, `journal_mode=wal`, tamaño `45408256 bytes`).
  - Conteo actual verificado (solo lectura): `crudos=419`, `documentos=407`, `ejecuciones=332`, `hechos=20` (`validado=11`, `rechazado=9`), `tareas=0`, `versiones=419`.
  - **Revisión histórica de hashes (solo lectura `?mode=ro`):** **419/419** versiones cumplen `hash_texto == identidad_texto.hash_identidad(texto_limpio)` (**0 inconsistencias**).
- **Backups externos verificados (`VACUUM INTO`, copiados fuera del teléfono vía `scp`):**
  - Pre-v4: `pre_v4_20261127.db` (`integrity_check=ok`).
  - Post-v4 / pre-escritura: `pre_escritura_20261127.db` (`integrity_check=ok`).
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

## 1b. Cierre de Persistencia 2.4 (desplegado y verificado el 2026-11-29)
- **Problema resuelto:** `--guardar` podía guardar hechos de un texto bajo el `version_id` de otro texto (la FK solo prueba que el id existe).
- **Garantías desplegadas en `~/diamante`:**
  1. Identidad textual única en `identidad_texto.py` (`sha256` de `NFC` + blancos colapsados + `strip`), verificada antes del modelo y de cualquier `INSERT` (código de salida `6`).
  2. Verificación completa del índice `ux_hechos_identidad` (columnas, expresiones, orden, collation, parcial, `UNIQUE`) en `db_setup.estado_indice_hechos`, usada por `db_setup`, `extractor_json` y `diagnostico_db base`.
  3. El mensaje de `diagnostico_db backup` ya no afirma identidad de contenido (solo integridad SQLite, `user_version` y filas por tabla).
- **Contrato ratificado:** versión inexistente → salida `6` antes del modelo (antes: salida `3` por FK tras procesar). `TestAislamiento` permite importar `identidad_texto` y `db_setup` (sigue prohibido `sqlite3`/`SELECT` en `extractor_json.py`).

## 2. Últimos cambios y commits (`main`)
- `4ccaea3`: parche defensivo 2.2 (Bug A: `strict=False` y rescate de hechos completos).
- `4d7736a`: entrega Persistencia 2.3 (`db_setup.py`, `extractor_json.py`, `diagnostico_db.py`, `test_extractor_json.py`, `test_extractor_23.py`, `test_db_setup_v4.py`).
- `4abc271`: actualización y estandarización de `.md` (`Arquitectura.md`, `Decisiones.md`, `Estado.md`, `PROCEDIMIENTO_PRIMERA_ESCRITURA.md`, `Contexto_tecnico.md`).
- `6b9d106`: registro de despliegue real 2.3 en `Estado.md` y corrección de referencia de validación en `Arquitectura.md`.
- `f57dc24`: Persistencia 2.4 — guardián de identidad textual (`identidad_texto.py`), validación completa de índice único en `db_setup`/`extractor_json`/`diagnostico_db`, 219/219 tests `unittest` + ajuste test legado `v2→v4` (42/42 en `prueba_recolector.py`).

## 3. Pendientes técnicos ordenados por prioridad
1. **`bcb_adapter.py` (prioridad 1):** resolver las 5 decisiones de diseño (tabla destino, idempotencia, hash de archivo, reloj, ubicación) antes de programar; implementar primero con fixtures JSON.
2. **Backup (opcional):** decidir si se quiere comparación de contenido por tabla (medir coste en el teléfono; riesgo de falso FALLO si el recolector escribe a la vez).
3. **Tolerancia a BOM en `leer_entrada` (opcional):** decidir con estudio previo si `extractor_json.leer_entrada` debe seguir usando `utf-8` estricto (conservando BOM) o aceptar `utf-8-sig`.
4. **Observaciones menores:** `import hashlib` sin uso en `recolector.py`; `guardar_resultado` no verifica identidad (documentado: todo futuro llamador debe pasar antes por `verificar_identidad`); `diagnostico_db.py auditar` aún no comprueba identidad texto/hash.
5. **Higiene y alcance futuro:** revisar términos legales de La Razón y Opinión si se amplían diarios; inventariar otras series (BCB, INE, Gaceta, Aduana, SIN). Nube, Telegram, informes y Opinión siguen fuera de alcance.

## 4. Próximo ciclo de trabajo
1. Sesión de diseño de `bcb_adapter.py` (5 decisiones de arquitectura antes de escribir código).
2. Implementación y pruebas offline de `bcb_adapter.py` con fixtures JSON.
