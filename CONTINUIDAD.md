# CONTINUIDAD — Proyecto Diamante

## Estado actual (2026-12-05)

**HEAD:** `876a0415c2876ad135bcebbe01d245ab58ca0468` (`main`)
**Fase C:** CERRADA (auditoría ChatGPT aprobada)
**Producción:** `diamante-prod:~/diamante/` intacta — DB v4, `crudos=991`, `documentos=941`, `ejecuciones=760`, `hechos=20`, `versiones=991`

## Qué se hizo el 2026-12-05

1. **Rotación de keys:** 7 keys + Cloudflare `account_id` rotadas en `~/.diamante_keys_tmp`. `SAMBANOVA` y `GITHUB` eliminadas. `GEMINI` agregada (key GCP).
2. **Validación en vivo de providers:** 7/7 operativos (NVIDIA, OPENROUTER, COHERE, GROQ, GEMINI, CLOUDFLARE, COARENA). CoArena corregido de `api.coarena.ai` (falla DNS) a `coarena.ai/api/v1` (funciona, 24 modelos, $1 USD/día).
3. **Documentación cerrada:** `AGENTS.md` (repo + OpenCode), `Estado.md §0`, `Decisiones.md`, este archivo — todos alineados a `HEAD=876a041`.

## Pendientes post-cierre (documentados para no perderlos)

- [ ] **Mover `~/repo_github/`** en Realme (HEAD `543907d`, sin commits sin pushear, sin cambios locales) a `~/diamante_backups/repo_github_legacy_20261205/`. Seguro, no se pierde nada.
- [ ] **Refrescar `~/diamante_lab/`** (personal, HEAD `543907d`, 1 commit atrás) desde `origin/main` (`876a041`). Hacer **al iniciar Fase D**, no antes.
- [ ] **Consolidar `~/.ssh/config`** — hay dos bloques `Host diamante-prod` duplicados. Unificar en uno solo con `User u0_a300`.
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
