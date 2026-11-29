# Arquitectura del Proyecto Diamante v2.0

## 1. Filosofía Principal
El proyecto es **Data-Centric**, no AI-Centric. La inteligencia del sistema reside en la estructura de los datos, la trazabilidad y el código determinista (Python). El LLM local (Qwen 1.5B) es un "extractor especializado" (texto a JSON), y el LLM en la nube (DeepSeek/Gemini) es un "editor final". Ninguno tiene autoridad sobre la base de datos.

## 2. Stack Tecnológico (Fase 0 Validada)
*   **Hardware:** Realme 8 Pro (Snapdragon 720G, 8GB RAM, sin root).
*   **Entorno:** Termux (instalado oficialmente desde **F-Droid**, no GitHub, para asegurar firmas y actualizaciones). Uso de `termux-api` y `termux-job-scheduler`.
*   **Lenguaje:** Python 3.14.10.
*   **Base de Datos:** SQLite (modo WAL, `synchronous=NORMAL`). Archivo: `diamante.db`. Esquema v4: `documentos`, `versiones`, `crudos`, `hechos`, `tareas`, `ejecuciones` (v3 añadió columnas de revisión a `documentos`; v4 añade el índice único `ux_hechos_identidad` sobre `hechos`).
*   **Librerías Locales:** `trafilatura` (limpieza HTML). `rapidfuzz` (se usará en un módulo posterior para similitud). `regex`/diccionarios (NER, en lugar de spaCy).
*   **Programación de Tareas:** `termux-job-scheduler`. **Nota crítica:** Android impone un mínimo de 15 minutos (900,000 ms) para tareas periódicas en segundo plano.
*   **LLM Local:** Qwen 1.5B Q4 (GGUF) vía `llama.cpp` (Uso exclusivo: extracción estructurada a JSON).
*   **LLM Nube:** Cliente HTTP propio (sin LiteLLM) hacia DeepSeek/Gemini con contabilidad de tokens.

## 3. El Pipeline (Flujo de Datos)
1.  **Ingesta (Recolector):** Descarga RSS/HTML. Extrae texto limpio con `trafilatura`. Guarda originales comprimidos (`crudos`), textos (`versiones`) y hashes.
2.  **Deduplicación:** Identificación por `url_canonica` + hash del cuerpo del texto. Las copias de un mismo texto en diferentes URLs se guardan para mantener la procedencia. La similitud con `rapidfuzz`/SimHash va en un módulo posterior.
3.  **Extracción Determinista:** Python puro (`regex`) extrae fechas, números de decretos e instituciones bolivianas (Aduana, BCB, INE) usando un diccionario propio (gazetteer).
4. **Extracción Semántica:** Qwen 1.5B recibe fragmentos cortos (cortados por oraciones, no por caracteres) y devuelve JSON estricto con hechos (`sujeto`, `accion`, `objeto`, `cita_literal`).
5. **Validación (El Guardián):** Python verifica que la cita literal exista en el texto original y que las cifras coincidan. Los hechos rechazados se guardan con `estado='rechazado'` y su motivo.
    **Identidad textual (antes de persistir):** con `--guardar`, `identidad_texto.verificar_identidad` comprueba que el texto procesado es el de `--version-id` (ver §5). Si no coincide, salida 6, sin llamar al modelo y sin escribir.
6.  **Almacenamiento:** Todo va a SQLite. Máquina de estados para las tareas (`pendiente`, `running`, `completed`, `failed`, `dead`). Los hechos se guardan en una transacción por fragmento y son **idempotentes**: la identidad de un hecho es `(version_id, tipo, estado, sujeto, accion, objeto, cita_literal)` (NULL y vacío equivalen) y un repetido se omite y se cuenta, no se duplica. Solo un conflicto de unicidad se silencia; cualquier otro error revierte el fragmento y se informa. `--guardar` se niega a correr sin el índice (esquema v4).
7.  **Generación de Informe:** Un script empaqueta los hechos JSON validados y los envía a la nube. El prompt exige que cada párrafo cite un ID de hecho (`[F123]`).
8.  **Distribución:** El informe final (Markdown) se envía por Telegram como archivo `.md`.

## 4. Reglas de Seguridad Críticas
*   **Aislamiento del LLM:** Qwen no tiene acceso a internet, ni a la base de datos, ni a claves API. Solo recibe texto y devuelve JSON.
*   **Anti-Prompt Injection:** Las noticias se tratan como "datos no confiables". Nunca se ejecutan instrucciones que vengan dentro del texto de una noticia.
*   **Validación Estricta:** El JSON del LLM se valida con reglas deterministas propias en Python (`extractor_json.py`, El Guardián). Python inyecta los metadatos (URL, fuente, fecha de captura), el LLM no puede inventarlos.

## 5. Contratos de integridad (2026-11-28)
*   **Identidad textual:** `identidad(t) = sha256(utf8(strip(colapsar_blancos(NFC(t)))))`, definida solo en `identidad_texto.py` (stdlib). `versiones.hash_texto` la usa (el recolector delega en ella); los hashes históricos no cambian. Blancos y NFC/NFD no alteran la identidad; mayúsculas, tildes, cifras, ancho cero y NFKC sí. El BOM (U+FEFF) se conserva como un carácter más y cambia la identidad (no se elimina ni se rechaza explícitamente): un texto con BOM no coincide con una versión equivalente guardada sin él. `extractor_json.normalizar_texto` (con `casefold`) solo sirve para comparar citas.
*   **Responsabilidades:** `identidad_texto.py` define y verifica la identidad (solo lectura sobre una conexión recibida); `recolector.py` la calcula al guardar; `extractor_json.py` la exige antes del modelo y de insertar, y no contiene `SELECT` ni importa `sqlite3`; `diagnostico_db.py` audita a posteriori (no sustituye la comprobación previa) y reutiliza `db_setup.estado_indice_hechos` para informar del índice. `guardar_resultado` es escritor de bajo nivel: cualquier futuro llamador debe pasar antes por `verificar_identidad`. `guardar_resultado` es el escritor de bajo nivel y no verifica por sí mismo.
*   **Índice único de `hechos`:** `db_setup.estado_indice_hechos` verifica existencia, `UNIQUE`, columnas, expresiones, orden, collation y que no sea parcial; la usan `db_setup` (migración), `extractor_json` (`--guardar`) y `diagnostico_db.py base`. Un índice homónimo incorrecto no se repara solo.
*   **Backup (`diagnostico_db.py backup`):** `VACUUM INTO` a un archivo nuevo (nunca sobrescribe), permisos 600; verifica `integrity_check`, filas por tabla y `user_version`. No garantiza equivalencia fila por fila.

