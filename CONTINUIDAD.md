# CONTINUIDAD — Proyecto Diamante

## Estado actual (2026-12-05)

**Commit base de código (Fase C):** `876a0415c2876ad135bcebbe01d245ab58ca0468`
**Fase C:** CERRADA (auditoría ChatGPT aprobada)
**Producción:** host de producción intacto — DB v4, `crudos=991`, `documentos=941`, `ejecuciones=760`, `hechos=20`, `versiones=991`. Detalle operativo en `~/.diamante_ops_local.md` (local, no versionado).

## Qué se hizo el 2026-12-05

1. **Rotación de keys:** 7 keys + Cloudflare `account_id` rotadas en `~/.diamante_keys_tmp`. `SAMBANOVA` y `GITHUB` eliminadas. `GEMINI` agregada (key GCP).
2. **Validación en vivo de providers:** 7/7 operativos (NVIDIA, OPENROUTER, COHERE, GROQ, GEMINI, CLOUDFLARE, COARENA). CoArena corregido de `api.coarena.ai` (falla DNS) a `coarena.ai/api/v1` (funciona, 24 modelos, $1 USD/día).
3. **Documentación cerrada:** `AGENTS.md` (repo + OpenCode), `Estado.md §0`, `Decisiones.md`, este archivo — todos alineados a `HEAD=876a041`.

## Pendientes post-cierre (documentados para no perderlos)

- [ ] **Archivar clone histórico en producción** (HEAD `543907d`, sin commits sin pushear, sin cambios locales) a un directorio de backups. Requiere SSH + autorización. Seguro, no se pierde nada. Detalle operativo en `~/.diamante_ops_local.md`.
- [ ] **Refrescar laboratorio local** (1 commit atrás) desde `origin/main`. Hacer **al iniciar Fase D**, no antes.
- [ ] **Consolidar `~/.ssh/config`** — hay dos bloques `Host` duplicados para el host de producción. Unificar en uno solo. Detalle en `~/.diamante_ops_local.md`.
- [ ] **`~/tmp_auditoria/`** (personal) — evaluar limpieza en Fase D.

## Qué sigue (Fase D) — orden propuesto

1. **Revisión de criterios del Guardián** (`extractor_json.py`) para diseñar cron nocturno con sentido.
2. **Diseño de uso nocturno de CoArena** ($1 USD/día, 1M contexto, batch de auditorías/resúmenes).
3. **`bcb_adapter.py` en vivo** (5 decisiones de diseño pendientes en `Estado.md §3` — tabla destino, idempotencia, hash de archivo, reloj, ubicación).
4. **`ine_adapter.py`, `aduana_adapter.py`, `mefp_adapter.py`** en ese orden.

## Reglas operativas vigentes

Ver `AGENTS.md §6`. Recordatorio rápido:
- Núcleo Fase C intocable sin autorización explícita.
- Ningún commit/push sin OK de ChatGPT.
- No tocar producción sin dictamen previo.
- Backups antes de operaciones destructivas.
- Confirmar antes de pasos irreversibles.
- Documentar cada cambio en `Estado.md` / `CONTINUIDAD.md`.

## Limpieza de relevo (2026-12-05)

Para evitar confusión en relevos futuros:

- **Laboratorio local (`~/diamante_lab/`)** → conservado como histórico. Residuo pre-cierre documentado en `~/diamante_lab/ESTADO_LAB.md` y silenciado vía `.git/info/exclude` local + `git update-index --skip-worktree db_setup.py` (**advertencia:** `--skip-worktree` oculta modificaciones locales de archivos rastreados; no reproducir sin inspección previa del estado del archivo y justificación explícita). Los 5 módulos núcleo del lab son byte-idénticos a los del repo principal (SHA-256 verificado 2026-12-05).
- **Clone histórico en producción** → **no existe en el dispositivo personal**. El pendiente #4 del prompt de retomada se refiere al dispositivo de producción. Ese movimiento NO se ejecutó desde este dispositivo; queda pendiente en producción y requiere autorización + acceso SSH. Detalle operativo en `~/.diamante_ops_local.md`.
- **`~/.ssh/config`** → **PENDIENTE** (bloque `Host` duplicado para el host de producción, unificar en próxima sesión, con backup previo). Detalle operativo en `~/.diamante_ops_local.md`.

Nada de esto toca los 6 módulos núcleo ni producción.

## Mapa de dispositivos (referencia para relevos)

**Dispositivo personal** — dispositivo de trabajo diario.
- Ruta del repo: `~/PROYECTO-DIAMANTE/`
- Lab histórico: `~/diamante_lab/` (ver `~/diamante_lab/ESTADO_LAB.md`)
- Backups locales: `~/diamante_backups/`
- Comandos del prompt de inicio se ejecutan ACÁ.
- **NO hay clone histórico de producción acá. NO hay acceso a producción desde acá sin SSH explícito.**
- Detalle operativo en `~/.diamante_ops_local.md`.

**Dispositivo de producción** — dispositivo de producción.
- Ruta del repo vivo, base de datos, backups y conexión SSH: **detalle en `~/.diamante_ops_local.md` (local, no versionado)**.
- **NO TOCAR sin dictamen previo + backup + rollback probado.**

**Regla de oro:** cualquier pendiente que mencione "producción" se refiere al dispositivo de producción, NO al personal. Verificar con `hostname` antes de ejecutar `mv`, `rm`, o cualquier operación destructiva.
