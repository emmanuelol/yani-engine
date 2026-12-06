# Session Handoff Log — Multi-Host Evolution (`agy` + Gemini CLI + Claude Code)

- **Fecha:** 2026-12-04
- **Rama activa:** `dev` (Tasks 0–11 implementados en working tree, sin commit todavía)
- **Estado actual:** **COMPLETADO (`Tasks 0–11`) — Verificado en `yani-engine:test` (`108 passed`) + `gemini extensions validate .` + doble `claude plugin validate --strict`**

---

## 1. Trabajo Completado y Verificado (Fase 1)

### Task 1 — Entorno Docker de Pruebas + SSOT de Dependencias
- `pyproject.toml`: actualizado como SSOT con las 13 dependencias runtime directas verificadas por AST (`google-genai`, `mcp`, `pydantic`, `pydantic-settings`, `python-dotenv`, `rich`, `filelock`, `markdown-it-py`, `httpx`, `structlog`, `opentelemetry-api`, `opentelemetry-sdk`, `opentelemetry-exporter-otlp-proto-http`), eliminado `typer` muerto, agregado `[project.optional-dependencies].test` (`pytest>=8.0.0`, `pytest-asyncio>=0.23.0`, `pyyaml>=6.0`).
- `requirements.txt`: sincronizado 1:1 con `pyproject.toml` (`dependencies ∪ optional-dependencies.test`) para mantener compatibilidad con `install.sh` (`agy`) y el CI actual.
- `scripts/check_deps_parity.py`: validador stdlib-only (`tomllib` + `ast`) que verifica paridad `pyproject.toml` ↔ `requirements.txt` ↔ imports directos en `yani_engine/` → `{"ok": true, "runtime_count": 13, "test_count": 3}`.
- `.dockerignore`: excluye `.env*`, `.venv*`, `.git`, `.yani`, `.codegraph`, `__pycache__`, `node_modules`, `yani-engine_part_*.txt`.
- `Dockerfile.test`: imagen `yani-engine:test` (`python:3.11-slim`, `git 2.47.3`, `node v20.20.2`, `@anthropic-ai/claude-code 2.1.197`, `uv 0.13.12`, `ENV GEMINI_API_KEY="mock_key_for_testing"` con `# gitleaks:allow`, `PYTHONPATH=/workspace`). `Dockerfile` sandbox intacto (`git diff Dockerfile` vacío).
- **Verificación ejecutada:** `76 passed` dentro de `yani-engine:test`, `.env` ausente dentro de la imagen.
  - Si mañana la imagen no está en caché, reconstruir con: `docker build -f Dockerfile.test -t yani-engine:test .`

### Task 0 — Spike Empírico (`/tmp/yani-spike`) + `ADR-002`
- Documento firmado con evidencia literal de los 7 criterios GO: `docs/adrs/ADR-002-multi-host-contracts.md`.
- Binarios probados: `gemini 0.46.0` (host) y `claude 2.1.197` (dentro de `yani-engine:test`).
- Nota: `/tmp/yani-spike` vive en `/tmp` (efímero); la evidencia completa quedó registrada en `ADR-002`. La extensión temporal `yani-spike` ya fue desinstalada de Gemini CLI (`gemini extensions list` limpio).

---

## 2. Decisiones Congeladas en `ADR-002` (Para aprobar en el GATE)

1. **Topología obligatoria — Ruta B (Bundle Claude aislado por copia real, cero symlinks):**
   - *Por qué murió Ruta A:* `claude plugin validate --strict` rechazó `hooks/hooks.json` compartido con 4 errores (`BeforeTool`, `AfterTool`, `AfterAgent`, `PreCompress`: `Invalid key in record`) y además `SessionStart` colisiona en `${extensionPath}` vs `${CLAUDE_PLUGIN_ROOT}` y `timeout: 10000` (ms) vs `10` (s).
   - *Layout Ruta B:*
     - Raíz del repo (Gemini Extension + `agy` intacto): `gemini-extension.json`, `hooks/hooks.json` (solo eventos Gemini, `timeout: 10000` ms, `${extensionPath}`), `policies/yani-safety.toml`, `.claude-plugin/marketplace.json` (`"source": "./claude-plugin"`, con `description` y `owner`; **sin** `.claude-plugin/plugin.json` en raíz).
     - Bundle generado por `scripts/build_claude_bundle.py` (copias reales, **cero symlinks**, verificable con `--check` en CI): `claude-plugin/.claude-plugin/plugin.json` (con `author`), `claude-plugin/hooks/hooks.json` (solo eventos Claude, `timeout: 10` s, `${CLAUDE_PLUGIN_ROOT}`, `"onFailure": "block"` **únicamente** en `PreToolUse`), `claude-plugin/agents/agnes.md`, `claude-plugin/skills/`, `claude-plugin/.mcp.json`.
2. **Hallazgo crítico de validación Claude:**
   - `claude plugin validate . --strict` valida **únicamente** `.claude-plugin/marketplace.json` cuando existe. En Task 5 y Task 10 (CI) ejecutar **siempre ambos**:
     1. `claude plugin validate . --strict`
     2. `claude plugin validate ./claude-plugin --strict`
   - Omitir `PreSkillShellCommand` (requiere `v2.1.332+` y ningún skill usa `!`cmd``).
3. **Subagente portable (`agents/agnes.md`):**
   - Frontmatter con `name` y `description` únicamente (**omitir `tools`** para heredar las tools de sesión ya gobernadas por hooks + policy y evitar conflicto Gemini `snake_case` vs Claude `PascalCase`).
   - Preservar intactos `plugin.json`, `commands/*.json`, `hooks/workspace-load.json`, `agents/agnes.json` (contrato `agy`).

---

## 3. Guardrails Críticos de Auditoría (No Perder en Tasks 2–11)

- **Task 2 (`validate_plan.py`, `diff_audit.py`, `hook_bridge.py`):**
  - `validate_plan.py`: exigir `isinstance(plan, dict)`, `isinstance(tasks, list)` y `len(tasks) >= 1` (rechazar `{}`, `[]`, `{"tasks": []}`).
  - `diff_audit.py`: incluir `"dev"` en ramas base y soportar `--base <ref>`.
  - `hook_bridge.py` (stdlib-only):
    - Leer unión de `plan["tasks"][*]["files_touched"]` (NO existe `plan.files_touched` en raíz).
    - `pre_edit` shell sin plan: parsear con `shlex.split`, bloquear operadores compuestos/redirecciones/multilínea (`;`, `&&`, `||`, `|`, `>`, `>>`, `$(`, `` ` ``, `\n`, `<(`, `>(`).
    - `post_turn`: guard `if payload.get("stop_hook_active"): return allow` primero; auditar `git status --porcelain` (incluyendo untracked `??`) + `git diff --name-only HEAD` contra `tasks[*].files_touched`; permitir sin bloqueo turnos donde el único cambio sea bootstrap (`plan.json`, `memory.md`, `.yani/**`) para no bloquear la pausa de confirmación humana de Fase 2; **nunca** invocar `verify_evidence.py` ni `cochange.py` en `post_turn`.
- **Task 3 (`policies/yani-safety.toml`):**
  - Reservar `deny`/`ask_user` solo para destructivos (`rm -rf`, `git push --force`, `git reset --hard`); **no** poner `ask_user` en `git commit` ni `pytest` (en modo headless `-p` Gemini trata `ask_user` como `deny`).
- **Tasks 7–8 (13 Skills):**
  - **PROHIBIDO borrar o mover `skills/*/INSTRUCTIONS.md`**: `yani_engine/core/prompt_builder.py:137-141` los carga en runtime.
  - Clasificación exacta:
    - **9 Proxy + fallback `INSTRUCTIONS.md`:** `start`, `iterate`, `execute`, `audit`, `status`, `rollback`, `report`, `resume`, `update-docs`.
    - **2 Nativos puros:** `caveman`, `obsidian-markdown` (retirar stubs rotos que hoy invocan `run_yani.sh`).
    - **2 Standalone con scripts:** `yani-skill` (quitar/degradar `Headroom`, migrar a `<skill_dir>/scripts/...`) y `generate-demo` (migrar `skills/generate-demo/...` a `<skill_dir>/...`).
  - Cero referencias a `${extensionPath}` dentro de `skills/*/SKILL.md`.
- **Task 9 (`AnthropicProvider` — Track paralelo):**
  - **Regla matemática crítica en `AnthropicProvider.prune_history`:** como `history[0]` es `role: "user"`, al construir `[history[0]] + history[slice_index:]` el índice `slice_index` **DEBE caer en `role == "assistant"`** (jamás en `role == "user"`, lo que dejaría dos `user` seguidos → HTTP 400 y nunca matchearía dentro de `_run_with_tools`). Cortar en `assistant` garantiza alternancia `user -> assistant -> user`, preserva bloques `thinking` + `signature` en su turno `assistant` y mantiene cada `tool_result` emparejado con su `tool_use`.
  - Actualizar los **4** callers de `create_chat_session`: `yani_engine/commands/llm_handlers.py` (`handle_start` y `handle_iterate`), `yani_engine/core/task_executor.py` y `yani_engine/commands/audit_handler.py`.
  - `prompt_builder.py`: mantener prefijo estático contiguo al inicio (`SYSTEM_INSTRUCTIONS.md + lib/*.md + INSTRUCTIONS.md`) antes del bloque dinámico (`knowledge + memory.md`).
  - `agent_loop.py`: inicializar cliente Anthropic con `max_retries=0`, añadir `"529"` / `"overloaded"` (+ `retry-after`) en `_send_message_with_backoff`, y mapear `input_tokens`, `cache_creation_input_tokens`, `cache_read_input_tokens` y `output_tokens` en `_record_tokens`.
  - `config.py`: añadir `provider: str = "auto"` con precedencia sobre `import agy`, mapear modelos default Claude cuando `provider == "anthropic"`, y declarar formalmente `model: str | None = None` y `model_overridden: bool = False` (arregla bug vivo `--model`).

---

## 4. Checklist Pendiente (Post-GATE GO)

- [x] **Task 1:** `Dockerfile.test`, `.dockerignore`, `pyproject.toml` SSOT, `requirements.txt`, `scripts/check_deps_parity.py`
- [x] **Task 0:** Spike `/tmp/yani-spike` + `docs/adrs/ADR-002-multi-host-contracts.md` (**Accepted — Ruta B Frozen**)
- [x] **Task 2:** Corregidos `validate_plan.py` y `diff_audit.py` (`dev` + `--base` en cualquier posición) + implementado `skills/yani-skill/scripts/hook_bridge.py` (stdlib-only)
- [x] **Task 3:** Creados `gemini-extension.json`, `hooks/hooks.json` (Gemini-only, `timeout: 10000` ms) y `policies/yani-safety.toml` (solo destructivos `deny`/`ask_user`)
- [x] **Task 4:** Creado `agents/agnes.md` (sin `tools`), manteniendo contrato `agy` (`plugin.json`, `commands/*.json`, `hooks/workspace-load.json`, `agents/agnes.json`) intacto
- [x] **Task 5:** Creados `.claude-plugin/marketplace.json` + `scripts/build_claude_bundle.py` -> `claude-plugin/` (42 archivos reales, cero symlinks) + doble `claude plugin validate --strict` (`✔ Validation passed`)
- [x] **Task 6:** Limpiado `SYSTEM_INSTRUCTIONS.md` (sin `[cite:`, con Project Marker Gating)
- [x] **Task 7:** Portabilizados `skills/yani-skill/SKILL.md` y `skills/generate-demo/SKILL.md` (`<skill_dir>/...`, sin Headroom obligatorio, cero `${extensionPath}`)
- [x] **Task 8:** Rediseñados los 11 skills auxiliares (9 Proxy + fallback `INSTRUCTIONS.md`, 2 Nativos `caveman` + `obsidian-markdown`), conservando los 11 `INSTRUCTIONS.md` intactos
- [x] **Task 9:** Implementado `AnthropicProvider` (`max_retries=0`, prompt caching en prefijo estático contiguo, `prune_history` con corte estricto en `role == "assistant"`, `529`/`overloaded` + `retry-after`, contabilización `input + cache_create + cache_read + output`, precedencia `provider` sobre `agy`, `--model`/`model_overridden`, 4 callers actualizados)
- [x] **Task 10:** Creados `tests/test_hook_bridge.py` y `tests/test_anthropic_provider.py` (`108 passed`) + actualizado `.github/workflows/ci.yml` (`dev` + `main`, release solo `main`, paridad + bundle check + `gemini extensions validate` + doble `claude plugin validate --strict`)
- [x] **Task 11:** Actualizados `install.sh` (`--agy`, `--gemini-extension`, `--gemini-skill-only`, `--claude-plugin`, `--docker-test`) y `README.md`

---

## 5. Prompt Listo para Reanudar Mañana

```text
Lee docs/SESSION_LOG_MULTI_HOST.md y docs/adrs/ADR-002-multi-host-contracts.md.
Doy GO a ADR-002 (Ruta B). Continúa desde Task 2 hasta Task 11 siguiendo todos los guardrails del log y validando todo dentro de yani-engine:test (Dockerfile.test).
```
