## [2026-12-05] - Cierre de Fase C (capa económica) + rotación de keys

* **Estado:** CERRADA. HEAD `876a0415c2876ad135bcebbe01d245ab58ca0468`. Auditoría ChatGPT aprobada. Push a `origin/main`.
* **Tests:** 434 passed + 461 subtests passed (~51s, pytest, Python 3.14.x).
* **Núcleo (6 módulos, intocables sin autorización explícita):** `adaptador_bcb.py`, `almacen_economico.py`, `db_migracion_economica.py`, `db_setup.py`, `decimal_economico.py`, `persistencia_economica.py`. SHA-256 documentados en `Estado.md §0`; los archivos **no se modificaron**, solo se documentó su hash.
* **Producción intacta:** `diamante-prod` sigue en DB v4 con `crudos=991`, `documentos=941`, `ejecuciones=760`, `hechos=20`, `versiones=991`. El recolector vivo no se tocó.
* **Rotación de keys (2026-12-05):** 7 keys + Cloudflare `account_id` (8 líneas) rotadas y validadas contra sus endpoints. `SAMBANOVA` y `GITHUB` eliminadas (pago / revocada). `GEMINI` agregada (key GCP, no AI Studio). Procedimiento estándar: **nunca en `.bashrc`**, siempre en `~/.diamante_keys_tmp`.
* **Arsenal free (según validación registrada en `AGENTS.md §4`, no verificada en esta auditoría):** NVIDIA (31 modelos), OPENROUTER (432), COHERE (20), GROQ (11), GEMINI (50), CLOUDFLARE Workers AI (52), COARENA (24 — `coarena.ai/api/v1`, $1 USD/día real, no $5).
* **Próxima fase:** D — recolectores vivos BCB → INE → Aduana → MEFP. **No iniciada.**

## [2026-12-05] - Cierre documental y contrato multi-IA (sesión 2)

* **Contexto:** Sesión de limpieza, sanitización y actualización del contrato. HEAD al inicio: `32227ba` (Fase C cerrada). HEAD al cierre: `5586cd2`.

* **Decisión: `AGENTS.md` versionado.** Antes era untracked (excluido por `.git/info/exclude`). Ahora está en `origin/main` (commit `7250f29`) con §1-§8: roles multi-IA, reglas #14-#25, criterios de evaluación. **Motivo:** el contrato del proyecto debe estar versionado para auditoría y recuperación tras pérdida de disco. **Trade-off:** el contenido debe sanitizarse (sin IPs/usuarios/alias/rutas internas).

* **Decisión: separación info pública / info operativa local (regla #25).**
  * **Versionado (repo):** contratos, arquitectura, decisiones, reglas, criterios, estado.
  * **Local (NO versionado):** `~/.diamante_ops_local.md` con IPs, puertos, usuarios, alias SSH, rutas internas de producción, correspondencias entre dispositivos.
  * **Motivo:** exponer conjuntamente datos de infraestructura revela topología y organización. Aunque la IP sea privada, la combinación es sensible.

* **Decisión: reglas #14-#25 (contrato multi-IA).**
  * **#14** Lista cerrada de "es arquitectónico" → escala a Sonnet.
  * **#15** Un dueño por archivo por ronda (anti-spaghetti).
  * **#16** Diff acotado (≤50 L normal, ≤30 L degradado).
  * **#17** Presupuesto Sonnet 40/30/30 (diseño/corrección/reserva).
  * **#18** Test de regresión obligatorio en cada corrección.
  * **#19** Auditoría cruzada solo si Hydrogen y Kimi discrepan.
  * **#20** Código de producción solo Sonnet (patches ≤10 L por otros).
  * **#21** Modo degradado: Sonnet ausente → Qwen/Hydrogen/Kimi con esqueleto, patch ≤30 L, test obligatorio.
  * **#22** Ratificación obligatoria de parches provisionales (2 ventanas máx).
  * **#23** Máximo 3 parches provisionales por ventana de Sonnet.
  * **#24** Paquete a medida para agentes-app.
  * **#25** Sanitización documental: sin IPs/usuarios/alias/rutas internas de producción en archivos versionados.
  * **Estado:** documentadas en `AGENTS.md §3.5`. **NO auditadas arquitectónicamente.** Pendiente: revisión individual (ChatGPT H-05: especialmente #19, #20, #21). Se aplican como contrato operativo vigente pero pueden ser revisadas.

* **Decisión: CoArena y cron nocturno NO son arquitectura.**
  * **CoArena** es herramienta externa (24 modelos, $1/día, 1M ctx, según validación registrada en `AGENTS.md §4`, no verificada en esta auditoría). Uso: batch nocturno **opcional** para auditorías/resúmenes masivos. **Pendiente #11 (opcional).**
  * **Cron nocturno** para CoArena: experimento, **NO parte de la arquitectura**. La arquitectura v2.0 solo prevé `termux-job-scheduler` (decisión 2026-11-24).
  * **No existe un cron operativo del proyecto.** La planificación de tareas prevista en la arquitectura v2.0 utiliza `termux-job-scheduler`, conforme a la decisión del 2026-11-24.
  * **Motivo:** evitar que ChatGPT (o cualquier agente) diseñe un cron que no debe existir.

* **Decisión: aclaración de nomenclatura `adaptador_bcb.py` vs `bcb_adapter.py`.**
  * **`adaptador_bcb.py`** (con "a") = módulo núcleo Fase C. **Existe.** SHA-256 en `Estado.md §0`. Intocable.
  * **`bcb_adapter.py`** (sin "a") = nombre conceptual que ChatGPT usa para "el diseño de Fase D". **NO existe como archivo.**
  * **Decisión pendiente:** ¿Fase D reutiliza `adaptador_bcb.py` o crea `bcb_adapter.py` nuevo? **Requiere dictamen de ChatGPT.**
  * **Motivo:** evitar que ChatGPT asuma que `bcb_adapter.py` ya existe o que hay que reescribir `adaptador_bcb.py`.

* **Organización de trabajo propuesta: líneas A/B/C/D (dictamen ChatGPT, NO arquitectura aprobada).**
  * **A — Fase D: arquitectura** (Guardián + `bcb_adapter.py` + 5 decisiones `Estado.md §3`). **AHORA.**
  * **B — Validación multi-IA** (#2 Qwen + #3 Kimi). Paralela.
  * **C — Harness y entorno** (#5, #6, #8, #9). Después de A.
  * **D — Infraestructura** (#4, Fase E, #11). **Sujeta a autorización independiente. La publicación de esta sección NO autoriza ninguna operación de infraestructura.**

* **Estado:** el commit `5586cd2` está en `origin/main`. `AGENTS.md` y `CONTINUIDAD.md` están versionados en el estado publicado identificado por `5586cd2`. La actualización de `Decisiones.md` incorpora el resumen de continuidad de esta sesión.

* **Pendiente (Fase D):**
  * Guardián: auditar `extractor_json.py` (SIN modificar).
  * `bcb_adapter.py`: diseñar contrato (5 decisiones en `Estado.md §3`).

* **Pendiente (multi-IA):**
  * #2: 3 tareas ciegas Qwen 4 Max (90/100).
  * #3: 5 escenarios ciegos Kimi 3.1 Pro (100% críticos, 80% importantes, max 1 FP).

* **Pendiente (harness):**
  * #5: refrescar `~/diamante_lab/` desde `origin/main`.
  * #6: consolidar `~/.ssh/config` (2 bloques duplicados).
  * #8: pulir `~/.config/opencode/`. **Separar en subtareas** (H-04). No borrar `.bak` sin inventario. No modificar permisos globales sin justificación.
  * #9: revisión del patrón `.json0` en `.gitignore` (posible typo `.json0` vs `.json`).

* **Pendiente (infraestructura):**
  * #4: archivar clone histórico en producción (SSH + autorización).
  * #11: experimento CoArena ($1/día, 1M ctx) para batch nocturno de auditorías/resúmenes. **NO es arquitectura. NO autoriza ejecución.**

# Registro de Decisiones Arquitectónicas (ADR)

## [2026-11-24] - Fase 0: Python 3.14 y Dependencias
*   **Problema:** `spaCy` falló al compilar en Python 3.14 (Android ARM64) por falta de wheels precompiladas de `numpy` y `blis`.
*   **Decisión:** Se descarta `spaCy` para el MVP-1. Se usará `regex` nativo de Python y diccionarios propios (gazetteers) para instituciones bolivianas.
*   **Problema 2:** `lxml` falló al compilar.
*   **Solución:** Se instalaron los paquetes de sistema `libxml2` y `libxslt` mediante `pkg`, y luego `python-lxml`.

## [2026-11-24] - Eliminación del "Agente Crítico" LLM
*   **Decisión:** No usar un modelo local para revisar lo que escribió otro modelo.
*   **Razón:** Un modelo de 1.5B revisando a otro de 1.5B tiene los mismos sesgos y alucinaciones. Se reemplaza por validación determinista en Python (comprobar que las cifras y citas existan literalmente en el texto original).

## [2026-11-24] - Uso de `termux-job-scheduler`
*   **Decisión:** No usar `cron` de Termux.
*   **Razón:** Android mata los procesos de `cron` cuando cierra la app. `termux-job-scheduler` usa el API nativo de Android (JobScheduler), que sobrevive en segundo plano.

## [2026-11-24] - Longitud de los Informes
*   **Decisión:** Los informes no tendrán una longitud fija de 2000 palabras.
*   **Razón:** Si hay pocos hechos, el modelo rellenará con "paja" o inventará relaciones. La longitud será proporcional a la cantidad de hechos validados disponibles.

## [2026-11-24] - Enrutador de Nube
*   **Decisión:** No usar `LiteLLM`.
*   **Razón:** Tiene demasiadas dependencias pesadas para Termux. Se usará la librería nativa `urllib` o `httpx` para hacer peticiones HTTP directas a las APIs, con lógica de reintentos propia.

## [2026-11-24] - Migración a F-Droid (Firmas y Estabilidad)
*   **Problema:** El Termux instalado desde GitHub tenía una firma de depuración ("debug") que impedía la actualización automática y bloqueaba la integración con `Termux:API`.
*   **Decisión:** Desinstalar Termux de GitHub e instalar la versión oficial de **F-Droid**, junto con `Termux:API` (también de F-Droid).
*   **Consecuencia:** Se restableció la base de datos desde un backup (`diamante_backup.db`) y se reconfiguró el acceso SSH (puerto 8022). El entorno ahora es 100% estable y seguro.

## [2026-11-24] - Límite de Frecuencia en `termux-job-scheduler`
*   **Problema:** Se intentó programar un "tick" de prueba cada 60,000 ms (1 minuto). El sistema respondió forzando el intervalo a 900,000 ms (15 minutos).
*   **Decisión:** Aceptar la restricción de Android. Los "ticks" del sistema (Despachador) se programarán con un mínimo de 15 a 30 minutos. Para tareas que requieran inmediatez, se dependerá del flujo manual o de la nube.

## [2026-11-24] - Creación Exitosa del Esquema SQLite
*   **Decisión:** Se implementó el script `db_setup.py` para crear las tablas `documentos`, `hechos` y `tareas`. 
*   **Detalle técnico:** Se utilizó el comando `cat << 'EOF'` en Termux para evitar errores de indentación de Termius (el editor `nano` pegaba el código en una sola línea). Se habilitó el modo WAL y `synchronous=NORMAL` para balancear velocidad y durabilidad.
## [2026-11-24] - Módulo 1 (Recolector) validado en el teléfono
* Hecho: 10 noticias reales de La Razón guardadas; la segunda corrida dio 0 nuevas y 10 ya conocidas (idempotencia por URL verificada en el teléfono).
* Problema: el feed respondió HTTP 403 con el User-Agent propio.
* Decisión: usar el User-Agent de Chrome en Android para leer feeds. Riesgo: sortea un bloqueo del sitio. Mitigación: uso personal, máx. 10 descargas por tick, pausa de 2 s, sin redistribuir texto.
* Pendiente: revisar robots.txt y términos de La Razón; trafilatura.fetch_url usa su propio User-Agent (unificar si hace falta).
## [2026-11-24] - Esquema v2
* documentos (una fila por URL) separado de versiones (una por texto distinto) + crudos (HTML comprimido); hechos cuelga de version_id.
* Fechas en UTC ISO 8601 con Z; ON CONFLICT DO NOTHING en vez de INSERT OR IGNORE; tope de 10 descargas y 6 min por tick; candado de ejecución; tabla ejecuciones como latido.
## [2026-11-25] - Validación de Ingesta y Limitaciones de Plataforma
* Se confirma el funcionamiento del Recolector v2 en hardware real (Realme 8 Pro/Termux).
* Se adopta la política de "Fail Closed" para robots.txt, verificada en pruebas unitarias y reales.
* Se acepta la limitación de suspensión de procesos de Android (Doze) como riesgo conocido para la MVP. Los ticks nocturnos pueden demorarse significativamente (>1h). No se implementan soluciones complejas de Wakelock hasta validar la utilidad real de los datos nocturnos.
* La fuente "Opinión" permanece deshabilitada técnicamente pese a cumplir requisitos de robots.txt, aguardando aprobación legal explícita.
* Se autoriza el inicio de la Fase 0 (Integración LLM Local) dado que la capa de datos estructurada es estable.
## [2026-11-25] - Convención de fechas y husos horarios

* La base de datos y los logs técnicos usan UTC ISO 8601 con sufijo Z.
* La documentación humana del proyecto usa fecha local de Bolivia, salvo indicación contraria.
* Cuando exista discrepancia entre fecha local y UTC, se registrará ambas si es relevante.
* Motivo: evitar confusiones en ADRs, benchmarks y auditorías entre IAs con distintos relojes base.

## [2026-11-25] - Fase 0 LLM validada en hardware real

* Se confirma `llama.cpp` compilado en Termux ARM64.
* Se usa `llama-completion` como binario principal.
* Se valida Qwen2.5-1.5B-Instruct Q4_K_M GGUF, archivo `qwen2.5-1.5b-instruct-q4_k_m.gguf`, ~1117 MB.
* RAM pico observada: ~2048 MB.
* Temperatura observada: ~30.3–30.9 °C, sin throttling térmico evidente.
* Opciones soportadas detectadas: `--json-schema`, `--perf`, `-no-cnv`, `--no-display-prompt`, `--no-escape`.
* Benchmark `llama-bench` muestra que para generación de tokens, 2 hilos supera a 4 y 6 hilos en este dispositivo.
* Decisión: el extractor usará `-t 2` por defecto para generación, priorizando tg32 sobre pp128.

## [2026-11-25] - Extractor JSON en borrador, no aceptado

* Sonnet entregó un borrador de `extractor_json.py`.
* El diseño es coherente con la arquitectura Data-Centric:
  - LLM aislado vía `llm_runner`;
  - sin acceso a SQLite desde el proceso del modelo;
  - validación dura de `cita_literal`;
  - rechazo de cifras fuera de la cita;
  - manejo de JSON inválido/incompleto;
  - tareas con lease y reintentos.
* Sin embargo, no se acepta como estable todavía porque:
  - se detectó error de indentación en `main()`;
  - no se entregaron pruebas ejecutadas;
  - no se entregaron mutaciones;
  - no se validó contra el teléfono más allá del benchmark base.
* Regla operativa: no usar `--guardar` hasta pasar pruebas offline y demo controlada.

## [2026-11-25] - BCB: serie confirmada limitada a tipo de cambio

* Se inspeccionó una muestra JSON del BCB correspondiente al Gráfico Evolutivo.
* La serie observada es tipo de cambio en bolivianos por dólar estadounidense.
* Estructura mínima observada:
  - `variable`
  - `unidad`
  - `datos[]`
  - campos `Fecha` y `Valor`
* Decisión: BCB sigue siendo fuente institucional prioritaria, pero su adaptador se pospone.
* Razón: primero debe validarse el extractor semántico local; después se integrarán series estructuradas sin LLM.
## [2026-11-26] - Extractor validado en teléfono (Dry-Run)
*   **Hecho:** El `extractor_json.py` de Sonnet corrió con Qwen 1.5B real en el Realme 8 Pro. Se procesó un texto de la BD y se extrajeron 4 hechos válidos.
*   **Decisión sobre `unittest` vs `pytest`:** Se adopta `unittest` (librería estándar) para las pruebas del extractor. Evita depender de la red para instalar dependencias en Termux. `pytest` puede correrlos si se desea, pero no es obligatorio.
*   **Decisión sobre el esquema JSON:** `llm_runner.py` hace el `json.dumps` internamente. Por lo tanto, el extractor debe pasarle el diccionario (`SCHEMA_COMO_TEXTO = False`).
*   **Aislamiento Confirmado:** El script usa un import perezoso de `llm_runner`. Si no se va a usar el modelo, se puede importar el archivo sin que colapse.
*   **Pendiente de mejora:** Fragmentación por oraciones y prompt de sistema más estricto para evitar sujetos genéricos.
## [2026-11-26] - Modulo 2.1: Afinacion del Extractor (Cerrado)
*   **Problema 1:** `fragmentar()` cortaba oraciones a mitad de palabra (ej. terminaba en "los puestos de vent").
*   **Problema 2:** El prompt generico hacia que Qwen extrayera sujetos ambiguos ("la institucion", "el gobierno") y atribuyera mal las citas.
*   **Solucion fragmentacion:** `_corte_seguro` corta por `; `, `, ` y espacio; nunca a mitad de palabra. `_cortar_largo` itera hasta que el resto cabe. Corte forzado solo si no hay ningun espacio (palabra > `max_chars`).
*   **Solucion prompt:** Se agregaron 3 reglas de sujeto al `SYSTEM_PROMPT`: (1) sujeto debe ser nombre propio, cargo con nombre o institucion nombrada explicitamente en la cita; (2) prohibido pronombres, anaforicos y genericos; (3) prohibido inferir atribuciones ("segun X, Y hizo Z" -> sujeto es Y, salvo accion "declarar"/"afirmar").
*   **Solucion Guardian:** Dos chequeos nuevos al final de `validar_hecho`: `sujeto_generico` (lista negra `SUJETOS_GENERICOS`, comparada sin tildes via `_clave_sujeto`) y `sujeto_no_en_cita` (al menos una palabra significativa del sujeto debe aparecer como substring en la cita normalizada sin tildes).
*   **Ampliacion de lista negra (no solicitada, aprobada):** "la empresa", "el ministerio", "la autoridad", "las autoridades", "el organismo", "esta entidad", "dicha institucion". Motivo: cubren variantes que Qwen produce cuando el sujeto real esta en un parrafo anterior.
*   **Comportamiento conocido, documentado en test:** "Banco" matchea dentro de "bancos" por substring. Si se endurece la regla (exigir >= 2 palabras o la mitad), actualizar `test_guardian_acepta_sujeto_corto_con_match_parcial`.
*   **MAX_HECHOS_POR_FRAGMENTO:** se mantiene en 5. TODO abierto: evaluar subir a 6-8 si el prompt endurecido no degrada calidad (pruebas actuales sin problemas de rendimiento).
*   **Tests:** `test_extractor_21.py` con 7 tests nuevos. Total: 69/69 OK en Termux (Python 3.14.10).
*   **Commit:** `a1c4163` en `main`.
## [2026-11-26] - Correccion de test preexistente (SCHEMA_COMO_TEXTO)
*   **Contexto:** `SCHEMA_COMO_TEXTO` paso de `True` a `False` en una sesion anterior (validado en hardware real: `llm_runner.py` ya hace `json.dumps` internamente; con `True` se producia doble serializacion y Qwen no interpretaba el esquema).
*   **Problema:** El test `test_llamada_al_runner_usa_parametros_acordados` asumia `str` y hacia `json.loads(kw["json_schema"])`, fallando con `TypeError` al recibir un dict. El error era preexistente; el Modulo 2.1 solo lo hizo evidente al correr la suite completa.
*   **Decision:** Corregir el test, no el codigo. Se normaliza a dict si vino como `str` y se compara contra `ESQUEMA_HECHOS`. Cubre ambos modos (`True` y `False`).
*   **Archivo tocado:** `test_extractor_json.py` (linea unica). `extractor_json.py` no cambio por esto.
*   **Resultado:** 69/69 tests en verde.
## [2026-11-26] - Pendientes post-2.1 y adaptador BCB
*   **Demo `--dry-run`:** pendiente correr el extractor nuevo contra texto real de la BD para medir si el prompt endurecido mejora la calidad de los hechos aceptados o solo aumenta los rechazos. Criterio: aceptados bajan o se mantienen, rechazados suben.
*   **`bcb_adapter.py`:** contrato de entrada y salida aprobado (analisis de ChatGPT). Pendiente definir 5 puntos antes de programar: (1) tabla destino (`series_temporales` nueva o extension de `hechos`); (2) idempotencia (`DO NOTHING` por `(serie_id, fecha)`); (3) hash del archivo (SHA-256 del archivo entero, no del array `datos`); (4) reloj (`db.ahora_utc()` inyectado como dependencia o llamado interno); (5) ubicacion del modulo (`adapters/bcb_adapter.py` si habra mas fuentes, sino raiz).
*   **Primera corrida con `--guardar`:** pendiente validar insercion en tabla `hechos` (actualmente en 0 filas). No hacer hasta cerrar la demo.


## [2026-11-26] - Demo dry-run post-2.1 CERRADA (con corrección)

**Corrección:** la primera comparación fue inválida: `extractor_json.py` y `extractor_original.py` tenían el mismo MD5 (`fc8297ca...`); se corrió el original dos veces. El "empate" reportado era un artefacto. Se restauró el 2.1 real desde `a1c4163:extractor_json.py` y se repitió.

**Comparación válida (2.1 real vs original):**

| Noticia | Original | 2.1 real |
|---|---|---|
| v244 | 2 aceptados, 2 rechazados, 0 err | 4 aceptados, 0 rechazados, 0 err |
| v243 | 4 aceptados, 3 rechazados, 1 err | 4 aceptados, 2 rechazados, 0 err |
| v231 | 4 aceptados, 0 rechazados, 1 err | 2 aceptados, 2 rechazados, 0 err |

**Veredicto: 2.1 gana.** Elimina los 2 truncados por fragmentación robusta. Rechaza falsos positivos que el original aceptaba ("Marka", "Balderrama", "Rodrigo Paz"). Genera sujetos más específicos. Cambia `tipo` a `declaracion` cuando corresponde. Único retroceso: en v244 aceptó "el país" como sujeto genérico (deuda menor para 2.3).

**Bug A:** truncado por `max_tokens=384`, no control character. Parche defensivo aplicado (`strict=False` + rescate de hechos completos antes del corte). 9 tests nuevos en `test_extractor_22.py`. Total 78/78 OK. No cambia comportamiento en v244/v243/v231; protege contra noticias largas futuras.

**Bug B:** falso positivo (archivo equivocado). El 2.1 rechaza "Marka" por `sujeto_no_en_cita`. Test conservado como contrato.

**Modelo local:** no se cambia. Qwen 1.5B + 2.1 es suficiente. Reevaluar si truncado reaparece o falsos positivos suben con corpus completo.

**Pendiente post-cierre (lunes 2026-12-01):** `--guardar` sobre v244/v243/v231 · higiene de BDs duplicadas · fix UX `--input` · decidir MAX_TOKENS/MAX_HECHOS/maxLength cita · `bcb_adapter.py`.

## [2026-11-27] - Parche defensivo 2.2 (Bug A) registrado como entrada propia
*   **Hecho:** salida del LLM truncada por `MAX_TOKENS_LLM=384` → `strict=False` + rescate de los hechos completos anteriores al corte (`_recuperar_hechos_completos`). Los rescatados pasan por el Guardian como cualquier otro. `meta["salida_recuperada"]` lo marca.
*   **Estado:** 9 tests en `test_extractor_22.py`; suite entonces 78/78. Hasta 2026-11-27 constaba solo dentro de la entrada de la demo y **sin commit**: se commitea aparte, antes de 2.3.
*   **No cambia** `MAX_TOKENS_LLM`: eso se decide con las métricas de la 1.ª persistencia.

## [2026-11-27] - Idempotencia de `hechos`: esquema v4 e índice único
*   **Problema:** `hechos` no tenía restricción UNIQUE; `ON CONFLICT DO NOTHING` no producía ningún conflicto y reejecutar el extractor multiplicaba filas. Probado: sin índice 2 filas; con UNIQUE simple y objeto NULL, 3 filas (NULL ≠ NULL).
*   **Decisión:** índice único `ux_hechos_identidad` sobre `(version_id, tipo, estado, COALESCE(sujeto,''), COALESCE(accion,''), COALESCE(objeto,''), cita_literal)`. `user_version` pasa a 4.
*   **Por qué esa clave:** `estado` entra para que, si el Guardian cambia, una cita rechazada antes y validada ahora convivan sin pisarse (queda historial; `auditar` marca los contradictorios). `tipo` entra para no descartar información por una reclasificación del modelo. La fecha no entra (cambia en cada corrida). `motivo_rechazo` no entra (deriva del estado).
*   **Alternativas descartadas:** (a) UNIQUE simple: falla con NULL. (b) columna `huella` con hash: obliga a `ALTER TABLE` y a que todo escritor la calcule; más piezas. (c) `INSERT OR IGNORE`: silenciaría también errores de FK/CHECK/NOT NULL (ya descartado el 2026-11-24). (d) borrar duplicados para poder crear el índice: prohibido.
*   **Migración v3→v4:** una transacción `BEGIN IMMEDIATE`: revisa duplicados → crea índice → `user_version=4`. Si hay duplicados no cambia nada y los lista. Si falla el COMMIT revierte todo (probado). Nunca borra ni modifica filas.
*   **Límite conocido:** la clave compara texto exacto. Una cita con distinta puntuación o espacios cuenta como otro hecho. Con `--temp 0` el modelo es determinista, así que una reejecución sobre el mismo texto produce las mismas filas. Un Guardian más estricto en el futuro no retira filas ya validadas: requeriría un módulo de revalidación.
*   **Enforcement:** `--guardar` verifica el índice antes de llamar al modelo (código de salida 4).

## [2026-11-27] - Conteo real de inserciones y códigos de salida
*   **Problema:** `guardar_resultado` devolvía filas preparadas y el resumen las llamaba "insertadas".
*   **Decisión:** se cuenta con `rowcount` de cada INSERT (1 = nueva, 0 = omitida por duplicado; otro valor → error y rollback). El resumen separa veredicto del Guardian, `filas_insertadas`, `omitidas_por_duplicado`, `rechazados_sin_registro` y errores (`proceso` + `guardado`).
*   **Códigos:** 3 = todos los fragmentos fallaron; 4 = esquema sin índice (no se llamó al modelo); 5 = algún fragmento no se guardó (el resto sí). Un fallo de guardado parcial ya no sale con 0.

## [2026-11-27] - `--input`: una ruta inexistente es un error
*   **Decisión:** si el valor empieza con `/`, `./`, `~/`, `../` o termina en `.txt/.md/.json/.html` (sin saltos de línea) y no existe → `FileNotFoundError` (salida 1), nunca texto. Carpeta → `IsADirectoryError`. `~` se expande. Un archivo existente sin pinta de ruta se sigue leyendo (compatibilidad). El resto es texto literal.

## [2026-11-27] - `diagnostico_db.py` y política de backup
*   **Decisión:** herramienta de solo lectura (`mode=ro` + `query_only`) en Python estándar, para no depender del CLI de sqlite en Termux. Subcomandos: `base`, `version`, `hechos`, `exportar`, `auditar`, `backup`.
*   **Backup:** `VACUUM INTO` a un archivo nuevo (se niega a sobrescribir), con verificación (`integrity_check`, conteos por tabla, `user_version`) y permisos 600. `cp diamante.db` **no sirve** con WAL: se probó que el archivo principal puede pesar 4 KB mientras los datos viven en el `-wal`. El backup debe copiarse además fuera del teléfono.
*   **Exportar:** `exportar ID RUTA` entrega el `texto_limpio` exacto de la versión para usarlo como `--input`.

## [2026-11-27] - Métricas antes de tocar `MAX_TOKENS_LLM`, `MAX_HECHOS_POR_FRAGMENTO` o la longitud de cita
*   **Decisión:** no se cambia ninguno. El extractor imprime al final de cada corrida los datos para decidir (tokens generados vs tope, salidas recuperadas, hechos por fragmento y veredicto por posición, percentiles del largo de cita, motivos de rechazo, tiempos). Criterios propuestos en `PROCEDIMIENTO_PRIMERA_ESCRITURA.md`. Tres noticias permiten detectar un problema, no descartarlo.

## [2026-11-27] - Corrección de fixture de test (no de lógica)
*   `ESQUEMA_PRUEBA` de `test_extractor_json.py` era una copia mínima sin el índice y, al exigir `--guardar` el esquema v4, 4 tests pasaron a código 4. Se añadieron 4 líneas: el fixture toma `db_setup.SQL_INDICE_HECHOS` (una sola definición). Ningún test cambió de lógica ni de aserciones; los contratos del Guardian no se tocaron.

## [2026-11-27] - Pendiente de decisión: vínculo texto ↔ `version_id`
*   El extractor no comprueba que `--input` sea el texto de `--version-id` (por contrato de aislamiento no puede leer la base). Un cruce guarda hechos en la versión equivocada; `diagnostico_db.py auditar` lo detecta a posteriori. Opciones: (1) mantener el procedimiento manual; (2) leer el texto desde la base en un módulo aparte, o relajar `TestAislamiento` de forma explícita. No se implementa sin Go.

## [2026-11-28] - Identidad textual texto ↔ `version_id` (implementada y probada en sandbox; NO desplegada en Termux)
*   **Hallazgo confirmado:** `extractor_json.py` no comprobaba que `--input` fuera el texto de `--version-id`; la clave foránea solo prueba que el id existe. Cierra el pendiente del 2026-11-27 "vínculo texto ↔ version_id".
*   **Contrato investigado:** `versiones.hash_texto` = sha256 de UTF-8 del texto con blancos colapsados y recortado (`recolector.hash_texto`), calculado sobre un texto que `procesar_documento` ya pasó por NFC + `strip`; `texto_limpio` guarda ese texto (sin colapsar blancos). El Guardian usa **otra** normalización (NFC + blancos + `casefold`) solo para comparar citas; no es identidad.
*   **Decisión (representación oficial):** `identidad(t) = sha256(utf8(strip(colapsar_blancos(NFC(t)))))`, definida **una sola vez** en `identidad_texto.py` (solo stdlib). El recolector delega en ella. Para todo texto histórico (ya NFC) da el mismo hash: ningún hash ni texto almacenado se modifica.
*   **Qué cuenta como el mismo texto:** diferencias solo de blancos (espacios, tabuladores, `\n`/`\r\n`, NBSP) y NFC/NFD. **No** lo son: mayúsculas, tildes, cifras, signos, caracteres de ancho cero, ligaduras de compatibilidad (no se aplica NFKC) ni el BOM (U+FEFF): `forma_canonica` lo **conserva** como un carácter más (no es blanco para `\\s`), por lo que **cambia la identidad**; un texto con BOM no coincide con una versión equivalente almacenada sin BOM (`texto_no_corresponde`). No se elimina ni se prohíbe explícitamente: hacerlo cambiaría hashes históricos y exige estudiar antes los registros existentes.
*   **Dónde:** `verificar_identidad(conn, version_id, texto)` se ejecuta en `main()` con `--guardar`, **antes** de llamar al modelo y de cualquier INSERT (código de salida **6**). Es solo lectura. Exige además que `hash_texto` guardado coincida con el hash de su propio `texto_limpio` (`version_inconsistente`); si no, no se escribe sobre esa fila hasta revisarla.
*   **Errores con código estable:** `texto_ausente`, `texto_no_codificable`, `version_invalida`, `version_inexistente`, `version_inconsistente`, `texto_no_corresponde` (con aviso de cómo exportar el texto exacto).
*   **Cambio de contrato visible:** una `version_id` inexistente ya no falla por FK tras procesar (código 3); ahora se rechaza antes con código 6 y sin llamar al modelo.
*   **Aislamiento (ampliación explícita, requiere ratificación del usuario):** `TestAislamiento` permite ahora importar `identidad_texto` y `db_setup` en `extractor_json.py` (imports perezosos). Se mantiene la prohibición de `sqlite3` y de `SELECT/DELETE/UPDATE/DROP/ALTER` dentro de `extractor_json.py`: el `SELECT` vive en `identidad_texto.py`. Un test fija que `identidad_texto` solo importa `hashlib`, `re`, `unicodedata`.
*   **Alternativas descartadas:** (a) procedimiento manual (sigue permitiendo el error); (b) que el extractor lea el texto de la base por sí mismo (rompe el aislamiento del proceso de extracción); (c) hash solo del `texto_limpio` sin comparar `hash_texto` (no detecta filas inconsistentes); (d) pasar un hash opcional a `guardar_resultado` (un valor por defecto sería un hueco); (e) reutilizar `normalizar_texto` del Guardian (casefold: dos textos distintos serían "iguales").
*   **Límite conocido:** `guardar_resultado` sigue siendo el escritor de bajo nivel y **no** verifica identidad por sí mismo; el único llamador de producción es `main()`. Cualquier futuro llamador debe invocar `verificar_identidad` antes. Las versiones no cambian después de insertarse (el recolector solo inserta), por eso no hay verificación repetida por fragmento.
*   **Sin cerrar:** la verificación contra la base real de Termux (¿todas las versiones históricas cumplen `hash_texto == identidad(texto_limpio)`?) está pendiente; ver Estado.md.

## [2026-11-28] - Verificación fuerte del índice `ux_hechos_identidad`
*   **Problema:** `indice_hechos_existe` y `esquema_listo_para_guardar` solo miraban nombre y `UNIQUE`; un índice homónimo con otras columnas/expresiones pasaba, y `CREATE ... IF NOT EXISTS` no lo reemplaza (la migración habría marcado v4 sobre un índice incorrecto).
*   **Decisión:** `db_setup.estado_indice_hechos(conn)` → `ok | ausente | no_unico | definicion_incorrecta`. Compara una huella (PRAGMA `index_list`: único/parcial; `index_xinfo`: columnas clave por nombre, orden y collation; SQL de `sqlite_master` en forma canónica para el texto de las expresiones). La huella **esperada** se obtiene creando `ESQUEMA` + `SQL_INDICE_HECHOS` en una base en memoria: la definición vive solo en `SQL_INDICE_HECHOS`. El formato del SQL (blancos, mayúsculas fuera de literales) es irrelevante; `''` y `' '` siguen siendo distintos.
*   **Una sola implementación:** `extractor_json.estado_esquema_para_guardar` delega en `db_setup` (salida 4 con estado y detalle).
*   **Migración:** `migrar_v3_a_v4` verifica tras crear el índice y, si no es el esperado, lanza `IndiceHechosIncorrecto` y revierte (`user_version` no cambia). `db_setup.py` imprime el procedimiento de reparación; **no repara solo ni borra nada**.
*   **No cambia** la clave de identidad de `hechos` ni el índice.
*   **Nota:** la bandera `parcial` de la huella es redundante con el SQL (un índice parcial siempre cambia el SQL); se conserva como defensa.

## [2026-11-28] - Backup: se corrige el mensaje, no el procedimiento
*   **Hallazgo:** `cmd_backup` comprueba `integrity_check` de la copia, filas por tabla y `user_version`; el `sha256` es del archivo de la copia y no se contrasta con el origen. Eso **no** demuestra equivalencia fila por fila; el mensaje "la copia es identica en contenido" no era justificable.
*   **Decisión:** el mensaje ahora dice "OK (integridad, filas por tabla y user_version coinciden; no se comparo el contenido fila por fila)". `VACUUM INTO`, permisos 600 y negativa a sobrescribir no cambian.
*   **Descartado por ahora:** checksum por tabla origen vs. copia: coste de lectura doble en el teléfono y falso FALLO si el recolector escribe entre el `VACUUM` y la comparación; requiere medirse antes. Queda como pendiente.

## [2026-11-28] - Corrección post-auditoría (acotada; previa al despliegue en Termux)
*   **`diagnostico_db.py base`:** su comprobación del índice era débil (nombre + UNIQUE) y podía decir PRESENTE ante un índice homónimo incorrecto. Ahora `_indice_ok`/`_estado_indice` usan `db_setup.estado_indice_hechos` (import perezoso; sin lógica duplicada; sigue en solo lectura y respeta `--db`). Salida: `PRESENTE` (ok), `FALTA` (ausente) o `INCORRECTO (estado: detalle)` (no UNIQUE o definición distinta).
*   **BOM:** corregido el contrato documental (ver la entrada de identidad textual): se conserva y cambia la identidad; no hay prohibición explícita. El algoritmo y los hashes históricos **no cambian**.
*   **Compatibilidad histórica:** un test reproduce de forma independiente `sha256(" ".join(t.split()).encode("utf-8"))` y comprueba que coincide con `hash_identidad` para textos NFC, incluidos todos los blancos Unicode que `str.isspace()` reconoce como separador y como borde. Verificado también, fuera de la suite, que esa fórmula y `re.sub(r"\s+", " ", t).strip()` coinciden para todos los puntos de código (Python 3.12.3; no repetido en 3.14.10).
*   **Se conserva documentado:** `guardar_resultado()` es un escritor de bajo nivel y no verifica identidad; cualquier futuro llamador debe pasar antes por `identidad_texto.verificar_identidad`. En `main()` la verificación sigue ocurriendo antes del modelo.
*   **Abierto:** `extractor_json.leer_entrada` lee con `utf-8` (no `utf-8-sig`): un archivo con BOM se procesa con el BOM y no coincidirá con una versión sin él. Si se quiere tolerarlo, es una decisión aparte con estudio previo de registros históricos.

