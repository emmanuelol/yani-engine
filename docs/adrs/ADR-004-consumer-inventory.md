# ADR-004 Consumer Inventory: `policies/yani-safety.toml`

Audit of all readers, parsers, and keys consuming `policies/yani-safety.toml` (and `.yani/config.toml`) across `yani-engine` and `yani-skill`.

| Consumer | File | Parser Method | Keys Read | Status |
|---|---|---|---|---|
| Gemini CLI Extension | `gemini-extension.json` / Gemini CLI host | Host native TOML loader | `[[rule]]` (`toolName`, `commandPrefix`, `commandRegex`, `decision`, `priority`) | Preserved as legacy alias in v2.0 |
| Policy & Install Tests | `tests/test_install_and_policy.py` | `tomllib.loads()` | `schema_version`, `[gate_policy.gates.*]`, `rule` (`commandRegex` literal check) | Migrated & verified |
| Multi-Host Hook Bridge | `skills/yani-skill/scripts/hook_bridge.py` & `claude-plugin/skills/yani-skill/scripts/hook_bridge.py` | Guarded `tomllib.loads()` (`load_safety_policy()`, fail-closed on `<3.11`) | `[gate_policy.gates.*]`, `[mcp_servers.*]`, `[span_budgets]`, `[plane_t]`, `[[rule]]` (plus `.yani/config.toml` `enforcement`) | Migrated in T3 |
| Installer | `install.sh` | `--dry-run` flag across all install targets | N/A (installs skills/plugins; delegates policy checks to `test_install_and_policy.py`) | Migrated in T3 |
| Runtime MCP Guard | `yani_engine/core/mcp_policy.py` | `tomllib.loads()` (`from_repo()` with `ENGINE_ROOT` fallback) | `[mcp_security]`, `[mcp_servers.*]`, `[span_budgets]`, `[plane_t]` | Implemented in T6 |
| Plane-C Gate Core | `yani_engine/core/_gate_core.py` & `skills/yani-skill/scripts/_gate_core.py` | Guarded `tomllib.loads()` | `[gate_policy.*]`, `[plane_t].lite_script_stdout_max_chars` | Planned in Phase 1 (T12) |
