# CONTINUIDAD — sesión 2026-11-28 (identidad texto↔version_id)
Estado: EN CURSO. Sandbox: Python 3.12.3 / SQLite 3.45.1 (NO Termux). db.py real no estaba subido: se usó un stub (solo sandbox).

## Hecho y probado en sandbox
- identidad_texto.py (nuevo): contrato único sha256(strip(colapsar_blancos(NFC(texto)))) + verificar_identidad(conn, version_id, texto).
- recolector.py: hash_texto delega en identidad_texto (misma salida para texto ya NFC; verificado a mano).
- db_setup.py: estado_indice_hechos (index_list + index_xinfo + SQL canónico; huella esperada derivada de SQL_INDICE_HECHOS), IndiceHechosIncorrecto, migrar_v3_a_v4 valida y revierte si hay índice homónimo incorrecto.
- extractor_json.py: --guardar verifica identidad ANTES del modelo (salida 6) y el índice con db_setup.estado_indice_hechos (salida 4).
- Suites existentes: 153/153 OK tras ajustar FIXTURES (versión 1 con texto/hash reales) y 2 tests de "version inexistente" (ahora código 6) + lista de imports permitidos en TestAislamiento (+identidad_texto, db_setup).

## Pendiente (en este orden)
1. test_identidad_texto.py (12 casos del brief + compat recolector con stubs).
2. tests del índice (correcto/ausente/homónimo incorrecto/no único/idempotencia).
3. diagnostico_db.py cmd_backup: revisar mensaje "idéntica" (solo integridad+conteos+user_version) y tests.
4. Regresión completa; actualizar Estado/Arquitectura/Decisiones; informe A–J. Sin commit.

## ACTUALIZACIÓN FINAL (misma sesión)
Pasos 1–4 del plan HECHOS en sandbox: 207/207 OK (153 previas + 35 identidad + 19 índice/backup). Entregables en /mnt/user-data/outputs/diamante_cambios/ (código, tests y 3 .md). Sin commit.
Queda: desplegar en Termux, correr suites + 42 tests del recolector, revisar versiones históricas (solo lectura), ratificar ampliación de TestAislamiento y salida 6, y decidir commit.
Si un chat nuevo continúa: inspeccionar primero el repo real; este archivo describe el sandbox, no necesariamente tu copia.

## ACTUALIZACIÓN — corrección post-auditoría (misma fecha)
Hecho (sandbox): `diagnostico_db.py` usa `db_setup.estado_indice_hechos` (base: PRESENTE/FALTA/INCORRECTO); docstring del BOM corregido (se conserva y cambia la identidad); tests nuevos (compat. histórica independiente, BOM real, diagnostico base). Total sandbox: 219/219 (62+7+9+38+37+42+24). Algoritmo/hashes sin cambios (código desde `_RE_BLANCOS` idéntico byte a byte).
Archivos tocados en esta ronda: diagnostico_db.py, identidad_texto.py (solo docstring), test_identidad_texto.py, test_integridad_indice_backup.py, Estado.md, Arquitectura.md, Decisiones.md. Entregables completos en /mnt/user-data/outputs/diamante_cambios/.
Git: no verificable aquí (sin repositorio); sin commit ni push. Comprobar `git log -5 --oneline` en el repo real antes de tocar el historial de Estado.md.
Pendiente: desplegar en Termux, correr suites + 42 tests del recolector, revisión histórica de hashes (solo lectura), ratificar TestAislamiento ampliado y salida 6, decidir tolerancia a BOM en leer_entrada (opcional, con estudio previo), backup por contenido (opcional).
