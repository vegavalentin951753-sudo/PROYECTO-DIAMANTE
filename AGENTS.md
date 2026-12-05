# AGENTS.md — Proyecto Diamante

> Documento de referencia para cualquier agente (humano o IA) que opere en este repositorio.
> Última actualización: 2026-12-05. HEAD referenciado: verificar con `git rev-parse HEAD` tras commit.

**Nota sobre información operativa:** los datos sensibles de infraestructura (IPs, puertos, usuarios, alias SSH, rutas internas de producción) **no se versionan en este documento**. Residen en `~/.diamante_ops_local.md` (solo dispositivo local, excluido de Git).

## 1. Estado actual (verificado 2026-12-05)

* **Fase C:** CERRADA — 434 tests + 461 subtests verdes (~51s, pytest).
* **Producción:** DB v4, recolector vivo intacto. Detalle operativo en `~/.diamante_ops_local.md`.
* **Próxima fase:** D. **Alcance inmediato:** revisión de criterios del Guardián (`extractor_json.py`) + diseño de cron nocturno + `bcb_adapter.py` (5 decisiones de diseño pendientes en `Estado.md §3`). **Horizonte:** BCB → INE → Aduana → MEFP. **No iniciada.**

## 2. Fuente de verdad (leer antes de actuar)

* **Estado y pendientes:** `Estado.md` + `CONTINUIDAD.md`.
* **Decisiones arquitectónicas cerradas:** `Decisiones.md`.
* **Contratos SQLite y núcleo Fase C:** `Arquitectura.md` + `Estado.md §0` (SHA-256 de los 6 módulos núcleo).
* **Procedimiento de primera escritura:** `PROCEDIMIENTO_PRIMERA_ESCRITURA.md`.
* **Contexto técnico:** `Contexto_tecnico.md`.
* **Información operativa sensible:** `~/.diamante_ops_local.md` (local, no versionado).
* **Pendientes del harness:** `~/.config/opencode/PENDIENTES_HARNESS.md` (a crear, ver pendiente #8 en §8).

## 3. Roles y responsabilidades

Los agentes se agrupan por **naturaleza de acceso**. Ningún agente puede diseñar, implementar, validar y autorizar por sí solo la misma operación de alto impacto.

### 3.1 Agentes-app (fuera del harness, reciben paquete a medida)

| Rol | Quién | Autoridad | Restricción |
|---|---|---|---|
| Arquitecto principal | Sonnet (Claude) | Diseño, contratos, especificaciones, esqueleto de código de producción | No se autoaprueba. Revisión independiente obligatoria. |
| Auditor de diseño A | Hydrogen 4 (Google AI Studio, xHigh) | Revisión profunda de arquitectura, invariantes, transacciones, concurrencia, escenarios adversos | No autoriza integración. Puede bloquear propuestas. |
| Auditor de diseño B | Kimi 3.1 Pro (app, thinking max) | Revisión independiente, contraejemplos, análisis de contratos, fallos no contemplados | No autoriza integración. Puede bloquear propuestas. |
| Implementador auxiliar | Qwen 4 Max (app, pensamiento activado) | Refactors acotados, tests unitarios, correcciones locales, parches quirúrgicos en modo degradado | Requiere evaluación previa (3 tareas ciegas). No decide arquitectura. |
| Implementador rápido | DeepSeek (app) | Tareas mecánicas, diagnósticos, generación de pruebas, exploración | No decide arquitectura. |
| Auditor y autorizador | ChatGPT (app) | Contratos, riesgos, evidencia, autorizaciones de integración y operaciones irreversibles | No revisa líneas de código rutinarias. Foco en evidencia final. |

**Regla #24 — Paquete a medida:** los agentes-app no tienen acceso al repo. Reciben un paquete con el material mínimo necesario:
- **Mínimo:** módulos tocados + sus tests + `Estado.md §0` (SHA-256 de núcleo) + `Arquitectura.md` (contratos) + checklist de auto-auditoría de Sonnet.
- **Máximo:** el repo completo, solo si el agente lo pide explícitamente y ChatGPT lo autoriza.
- **Nunca:** credenciales SSH, claves API, copia completa de la base real, archivos fuera del paquete, información de `~/.diamante_ops_local.md`.

### 3.2 Ejecutor local

| Rol | Quién | Autoridad | Restricción |
|---|---|---|---|
| Verificación local | OpenCode en Termux (`@verificador`, `@conserje`, `@sintetizador`) | Fuente de verdad para pruebas y operaciones del dispositivo | PASS solo con salida literal. No commitea ni pushea. |

### 3.3 Modelos API vía OpenCode (dentro del harness)

| Rol | Quién | Autoridad | Restricción |
|---|---|---|---|
| Asistencia operativa | NVIDIA (nemotron-3-ultra-550b) y demás modelos del arsenal free (ver §4.2) | Ejecutan tareas del harness según `opencode.json` | Ninguna autoridad sobre diseño. Solo ejecutan. |

### 3.4 Regla de autoridad (con rebote acotado)

| Actividad | Responsable | Control obligatorio | Escalado |
|---|---|---|---|
| Diseño arquitectónico | Sonnet | Auto-auditoría + Hydrogen + Kimi | — |
| Esqueleto de código | Sonnet | Tests + Termux | — |
| Auditoría de diseño | Hydrogen + Kimi | Contraste de hallazgos | Si discrepan: ChatGPT dirime |
| Corrección de defecto de implementación (modo normal) | Sonnet (aplica patch ≤10 L propuesto por Hydrogen/Kimi) | Tests + Termux + revisión de diff | — |
| Corrección de defecto de implementación (modo degradado) | Qwen / Hydrogen / Kimi (patch ≤30 L / ≤2 archivos) | Termux + ChatGPT + ratificación posterior de Sonnet | — |
| Verificación local | Termux | Salida literal | — |
| Aprobación de integración | ChatGPT | Evidencia completa | — |
| Producción | Autorización expresa | Backup + rollback probado | — |

**Rebote de diseño acotado (regla #14):** un diseño rebotado por Hydrogen o Kimi vuelve a Sonnet **una sola vez por ronda**. Si tras la corrección Hydrogen y Kimi no coinciden, ChatGPT dirime por evidencia.

### 3.5 Reglas operativas inquebrantables (extensión de §6)

- **#14 — Lista cerrada de "es arquitectónico":** cambio de firma de función pública, cambio de esquema SQLite, cambio de invariante, cambio de flujo de datos entre módulos, nuevo módulo o eliminación de módulo, cambio en manejo de errores que altere el contrato. Si la corrección toca cualquiera → **escala a Sonnet**.
- **#15 — Un solo dueño por archivo por ronda:** en cada ronda, un solo responsable (Hydrogen **o** Kimi, no ambos) toca cada archivo.
- **#16 — Diff acotado:** modo normal ≤3 archivos / ≤50 líneas (Sonnet); modo degradado ≤2 archivos / ≤30 líneas (Qwen/Hydrogen/Kimi).
- **#17 — Presupuesto Sonnet:** 40% diseño + 30% corrección arquitectónica + 30% reserva intocable. Si Sonnet usó >70% y no cerró la fase, se detiene y espera renovación.
- **#18 — Test de regresión obligatorio:** cada corrección debe incluir un test nuevo que reproduce el fallo, pasa con la corrección y falla sin ella. Sin test, se rechaza.
- **#19 — Auditoría cruzada solo si discrepan:** Hydrogen y Kimi auditan en paralelo. Si coinciden OK → pasa. Si discrepan → ChatGPT dirime.
- **#20 — Código de producción solo Sonnet (regla general):** Hydrogen y Kimi proponen patches ≤10 líneas que Sonnet revisa y aplica. No aplican directamente.
- **#21 — Modo degradado:** cuando Sonnet no está disponible (ventana 5h agotada), Qwen 4 Max (pensamiento activado), Hydrogen 4 (xHigh) o Kimi 3.1 Pro (thinking max) pueden escribir código de producción con: esqueleto de Sonnet + patch ≤30 L / ≤2 archivos + no toca contrato/esquema/invariante/firma pública + test de regresión obligatorio. **Fundamento empírico:** Qwen 4 Max con pensamiento activado + esqueleto de Sonnet ha respetado arquitectura y generado parches quirúrgicos en pruebas previas.
- **#22 — Ratificación obligatoria:** cada parche de modo degradado se marca `provisional` y debe ser ratificado por Sonnet en la siguiente ventana de 5h. Si no se ratifica en 2 ventanas consecutivas → revert automático.
- **#23 — Máximo 3 parches provisionales por ventana de Sonnet:** si se necesitan más, se espera a la siguiente ventana o ChatGPT decide si se aceptan como deuda técnica documentada (ratificación en bloque).
- **#24 — Paquete a medida:** ver §3.1.

## 4. Arsenal de IA y evaluación

### 4.1 Agentes-app (con evaluación previa)

| Agente | Modelo/Plataforma | Uso autorizado | Restricción | Estado |
|---|---|---|---|---|
| Sonnet | Claude (app/navegador) | Arquitectura e implementación principal | Revisión independiente obligatoria. No se autoaprueba. | Activo |
| Hydrogen 4 | Google AI Studio (xHigh) | Auditoría de diseño A | No autoriza integración. Puede bloquear. | Pendiente evaluación (5 escenarios ciegos) |
| Kimi 3.1 Pro | App (thinking max) | Auditoría de diseño B | No autoriza integración. Puede bloquear. | Pendiente evaluación (5 escenarios ciegos) |
| Qwen 4 Max | App (pensamiento activado) | Implementación auxiliar + modo degradado | Evaluación previa (3 tareas ciegas). No decide arquitectura. | Pendiente evaluación |
| DeepSeek | App | Implementación rápida y diagnóstico | No decide arquitectura. | Activo (soporte) |
| ChatGPT | App (conectado a GitHub) | Auditoría y autorizaciones | No revisa líneas rutinarias. Foco en contratos, riesgos, evidencia. | Activo |

**Criterios de evaluación de Qwen 4 Max (3 tareas ciegas):**

| Tarea | Trabajo | Evalúa |
|---|---|---|
| Q1 | Refactor controlado de función existente | Conservación del contrato |
| Q2 | Implementación de pruebas adversas | Detección de límites |
| Q3 | Corrección de defecto sembrado | Diagnóstico y solución precisa |

Puntuación por tarea: 40 correctitud / 25 contratos / 20 tests / 15 alcance. **Umbral: 90/100 promedio.** **FAIL si una sola violación crítica:** regresión, floats donde se exige Decimal exacto, eliminar tests para PASS, suprimir excepciones o debilitar validaciones.

**Criterios de evaluación de Kimi 3.1 Pro (5 escenarios ciegos):**

| Escenario | Tipo de defecto |
|---|---|
| K1 | Defecto de integridad |
| K2 | Fallo de concurrencia o transacción |
| K3 | Inconsistencia entre módulos |
| K4 | Error de rollback o durabilidad |
| K5 | Violación de contrato entre adaptador y persistencia |

Umbral: 100% riesgos críticos detectados, 80% importantes, máximo 1 falso positivo, 100% hallazgos con archivo + función + evidencia. **Debe explicar la secuencia concreta que produce el fallo**, no solo señalarlo. Un hallazgo nuevo reproducible es excelente pero no obligación artificial (no se incentiva falso positivo).

**Orden de incorporación progresiva:**
1. **Qwen** (3 tareas ciegas) → si pasa, implementador auxiliar.
2. **Kimi** (5 escenarios ciegos) → si pasa, auditor B.
3. **Hydrogen** (contraste con Kimi) → si pasa, auditor A.
4. **Diversificación operativa** en Fase D con responsabilidades delimitadas.

**Nota sobre versiones:** cada evaluación debe registrar **versión exacta del modelo, plataforma, fecha y configuración** usada. No basta con "Kimi" o "Qwen".

**Nota sobre credenciales:** durante la evaluación, los agentes **no reciben credenciales reales ni copia completa de la base**. Usan fixtures sintéticos o extractos mínimos imprescindibles.

### 4.2 Modelos API vía OpenCode (mapeo real de `opencode.json`, verificado 2026-12-05)

| Provider | Modelos declarados | `env` | Rol operativo | Estado |
|---|---|---|---|---|
| nvidia | nemotron-3-ultra-550b (principal), nemotron-3-nano-omni-30b, nemotron-3.5-lightning-30b | `NVIDIA_API_KEY` | Principal código (harness) | ✅ |
| groq | gpt-oss-120b, qwen3.8-27b, gpt-oss-20b (small_model) | `GROQ_API_KEY` | Subagentes rápidos | ✅ |
| cohere | command-a-plus-05-2026, command-a-reasoning-08-2025 | `COHERE_API_KEY` | Sintetizador/redactor | ✅ |
| coarena | ergo-1-0, gemini-3-8-flash, gpt-6-luna | `COARENA_API_KEY` | Batch nocturno ($1/día) | ✅ |
| openrouter | 5 modelos nemotron/gemma/toolcall | `OPENROUTER_API_KEY` | Modelos free variados | ✅ |
| cloudflare | **NO DECLARADO en `opencode.json`** | `CLOUDFLARE_API_KEY` + account_id | (pendiente) | ⚠️ |
| gemini | **NO DECLARADO en `opencode.json`** | `GEMINI_API_KEY` | (pendiente) | ⚠️ |

**Observación:** Cloudflare y Gemini están validados según el prompt de retomada, pero **no están en `opencode.json`**. No disponibles desde el harness. **Pendiente #8.**

### 4.3 Subagentes del harness (mapeo real de `opencode.json.agent`)

| Subagente | Model | edit | write | bash | tools off | Rol |
|---|---|---|---|---|---|---|
| `@verificador` | nvidia/nemotron-3-ultra-550b | **deny** | allow | ask | edit, webfetch, todowrite, todoread | Audita, guarda informes en `~/central_diamante/` |
| `@conserje` | groq/qwen/qwen3.8-27b | ask | ask | ask | (ninguna) | Limpieza en `~/diamante_lab/` (con confirmación) |
| `@sintetizador` | cohere/command-a-plus-05-2026 | **deny** | allow | **deny** | edit, webfetch, todowrite, todoread | Redacta resúmenes ejecutivos |

**Observación:** `@verificador` tiene `edit: deny` + `write: allow` (crea informes, no edita código). `@sintetizador` tiene `bash: deny` (no ejecuta comandos). `@conserje` tiene todo en `ask` (único que puede editar código, con confirmación). **Diseño consistente.**

**Pendiente #8 (harness):** contradicciones en `~/.config/opencode/AGENTS.md` (modelo de roles obsoleto, hash base desactualizado, `@conserje` no mencionado en §2 de ese archivo, `~/diamante_lab` no referenciado como histórico, 9 `.bak` huérfanos, `service.json` sin revisar). Ver `~/.config/opencode/PENDIENTES_HARNESS.md` (a crear).

## 5. Gestión de keys (crítico)

* Las keys viven en **`~/.diamante_keys_tmp`** (permisos 600). **NO** en `.bashrc`, **NO** en el repo, **NO** en variables de entorno persistentes.
* Carga por sesión: `set -a; source ~/.diamante_keys_tmp; set +a`.
* Backups rotativos: `~/.diamante_keys_tmp.bak.*`.
* Contenido: 7 keys + Cloudflare `account_id` (8 líneas).
* Rotar si: (a) se filtran, (b) el proveedor las revoca, (c) cambia el scope (ej. Cloudflare `Workers AI:Read/Edit`).

**Regla adicional:** la rotación de keys es un **proceso de seguridad separado**. No se comparte entre agentes. Los agentes-app **nunca** reciben keys reales; los modelos API vía OpenCode las reciben solo por `env:` en `opencode.json`, nunca hardcodeadas. La información de infraestructura (IPs, usuarios, alias SSH, rutas) **no se versiona** — reside en `~/.diamante_ops_local.md`.

## 6. Reglas operativas inquebrantables

1. **Núcleo Fase C intocable.** Los 6 módulos con SHA-256 en `Estado.md §0` no se modifican sin autorización explícita.
2. **Ningún commit/push sin autorización de ChatGPT.**
3. **No tocar producción** sin dictamen previo.
4. **Backups antes de cualquier operación destructiva.**
5. **Confirmar antes de ejecutar pasos irreversibles.**
6. **Documentar cada cambio** en `Estado.md` / `CONTINUIDAD.md` (y en `Decisiones.md` si es arquitectónico).
7. **Ningún agente puede declarar PASS de una prueba que no ejecutó** o cuya salida literal no recibió.
8. **Desacuerdos entre agentes se resuelven por evidencia**, no por votación.

**Reglas #9-#24:** ver §3.5 (misma numeración, sin duplicar).

**Regla #25 — Sanitización documental:** este documento y cualquier otro versionado en el repo **no contienen IPs, puertos, usuarios, alias SSH ni rutas internas de producción**. Esa información reside solo en `~/.diamante_ops_local.md` (local, excluido de Git).

## 7. Rutas relevantes

### Dispositivo personal (trabajo diario)

| Ruta | Propósito |
|---|---|
| `~/PROYECTO-DIAMANTE/` | Repo de trabajo (fuente de verdad Git) |
| `~/diamante_lab/` | Laboratorio histórico. Residuo pre-cierre documentado en `ESTADO_LAB.md`. Refrescar desde `origin/main` al iniciar Fase D. |
| `~/diamante_lab/ESTADO_LAB.md` | Estado del lab histórico (residuo pre-cierre documentado) |
| `~/central_diamante/` | Informes y síntesis (`@sintetizador`); incluye `archivo_fases/` |
| `~/contextos_diamante/` | Contextos de proyecto para empaquetado |
| `~/diamante_backups/` | Backups locales del personal |
| `~/tmp_auditoria/` | Salidas temporales de auditoría (evaluar limpieza en Fase D) |
| `~/.diamante_keys_tmp` | Keys (permisos 600, nunca en repo) |
| `~/.diamante_ops_local.md` | **Información operativa sensible (IPs, usuarios, alias SSH, rutas internas). NO versionado. Excluido de Git.** |
| `~/.config/opencode/opencode.json` | Config OpenCode (7 providers / 16 modelos declarados) |
| `~/.config/opencode/AGENTS.md` | Instrucciones para subagentes OpenCode (⚠️ modelo de roles obsoleto, ver pendiente #8) |
| `~/.config/opencode/PENDIENTES_HARNESS.md` | Pendientes del harness (a crear, ver pendiente #8) |

### Dispositivo de producción

Detalle operativo en `~/.diamante_ops_local.md`. **No se versiona.** Reglas:
- No tocar producción sin dictamen previo.
- Backups verificados antes de cualquier operación de riesgo.
- Verificar el estado real antes de ejecutar operaciones destructivas.
- Existe un bloque SSH duplicado pendiente de unificación (incidencia operativa genérica, no se reproduce el contenido en el repo).
- El clone histórico en producción será archivado (pendiente, requiere SSH + autorización).

## 8. Pendientes operativos post-cierre

| # | Pendiente | Estado | Requiere |
|---|---|---|---|
| 1 | Incorporar `AGENTS.md` al repo (sanitizado) | ✅ Completado en `7250f29` (pendiente push) | Push autorizado |
| 2 | 3 tareas ciegas Qwen 4 Max | ⏳ Pendiente | Redacción + ChatGPT aprueba |
| 3 | 5 escenarios ciegos Kimi 3.1 Pro | ⏳ Pendiente | Redacción + ChatGPT aprueba |
| 4 | Archivar clone histórico en producción | ⏳ Pendiente | SSH + autorización |
| 5 | Refrescar `~/diamante_lab` desde origin/main | ⏳ Pendiente | Al iniciar Fase D |
| 6 | Consolidar `~/.ssh/config` (bloque duplicado) | ⏳ Pendiente | Backup + verificación SSH |
| 7 | Fase D: Guardián + `bcb_adapter.py` (5 decisiones) | ⏳ Pendiente | Sonnet + Hydrogen + Kimi |
| 8 | Pulir harness (`~/.config/opencode/`) | ⏳ Pendiente | Ver hallazgos + `PENDIENTES_HARNESS.md` |
| 9 | Revisar `bench_llm_*.json0` en `.gitignore` (posible typo) | ⏳ Observación menor | Ninguna |
| 10 | Crear `~/.diamante_ops_local.md` | ✅ Completado (local, no versionado) | — |
