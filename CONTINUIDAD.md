# CONTINUIDAD — cierre Persistencia 2.4 (2026-11-29)
Estado: **COMPLETADO Y DESPLEGADO** en Termux (`~/diamante`) y consolidado en `main` (commit `f57dc24`).

## Verificado en producción / Termux (Python 3.14.10 / SQLite 3.54.1)
- **Suites `unittest`:** 219/219 OK en 26.586s (`test_extractor_json` 62, `test_extractor_21` 7, `test_extractor_22` 9, `test_extractor_23` 38, `test_db_setup_v4` 37, `test_identidad_texto` 42, `test_integridad_indice_backup` 24).
- **Recolector v2 (`prueba_recolector.py`):** 42/42 PASS (caso `7a` actualizado a `v2→v4` / `user_version == 4`).
- **Revisión histórica de hashes (`?mode=ro` sobre `~/diamante/diamante.db`):** 419/419 versiones consistentes con `identidad_texto.hash_identidad(texto_limpio)` (0 inconsistencias).
- **Diagnóstico `diagnostico_db.py base`:** `user_version=4`, `journal_mode=wal`, `ux_hechos_identidad: PRESENTE`, `crudos=419`, `documentos=407`, `ejecuciones=332`, `hechos=20` (`validado=11`, `rechazado=9`), `versiones=419`.
- **Despliegue en `~/diamante`:** todos los módulos y tests actualizados sin modificar `db.py`, `llm_runner.py` ni `diamante.db`.

## Siguiente etapa
- Abrir sesión de diseño para `bcb_adapter.py` (definir las 5 decisiones de diseño antes de implementar con fixtures JSON).
