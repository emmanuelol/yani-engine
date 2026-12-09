# ADR-004: Four-Plane MCP Governance, Deterministic Gates & Token Budgets

## Status
**Accepted**

## Date
2026-12-07

## Context
`yani-engine` and `yani-skill` execute across multiple host environments (Antigravity `agy`, Gemini CLI, Claude Code) and invoke external MCP servers, local static-analysis/security CLIs, and multi-wave LLM workers. Without explicit architectural boundaries:
- Tool surfaces diverge across host configs (`C2`), causing schema pin or whitelist failures.
- Static-analysis and security gates run as LLM prompts rather than deterministic pre-LLM subprocesses.
- AST-only blast radius misses cross-paradigm LSP references, while naive unions double-count symbols.
- Long-session worker context grows $O(N)$ across waves and breaks provider prompt caching.
- Third-party MCP servers can mutate tool schemas mid-session (`listChanged`) or leak unbounded outputs into worker context.

## Decision
We partition all execution into four orthogonal planes (**Plane A**, **Plane B**, **Plane C**, **Plane T**) governed by `policies/yani-safety.toml` (Schema `2.0`) as the single source of truth and enforced at runtime by `McpPolicyGuard` (`yani_engine/core/mcp_policy.py`) and `.mcp.hashes.json`.

### Plane Architecture
1. **Plane A — Orchestration & Control Plane**: Engine scheduler, wave dispatcher, `McpManager` + `McpPolicyGuard`, and `PersistentCircuitBreaker`.
2. **Plane B — Read-Only Code Intelligence Plane**: Cross-paradigm AST (`codegraph`) + LSP (`mcp-language-server`) symbol resolution and 1-hop scoped diagnostics behind read-only whitelists and `SpanBudgetClass` timeouts.
3. **Plane C — Deterministic Security & Parity Gate Plane**: Stdlib-only pre-LLM CLI gates (`gitleaks`, `semgrep`, `trivy`, `socket_preinstall`, `ast_grep_policy`) shared byte-identically between engine (`audit_handler.py`) and keyless lite scripts (`_gate_core.py`).
4. **Plane T — Token, Cache & Context Plane**: Provider-cached static prefixes, radius-scoped progressive disclosure, $O(1)$ fresh wave workers, targeted test selection, and bounded output envelopes (`ToolEnvelope` / `lite_script_stdout_max_chars = 1200`).

### Six Normative Rules
1. **Deterministic Gate Boundary**: A tool is a gate iff the engine or a hook calls it directly (never delegated to LLM discretion).
2. **Canonical Blast Radius**: Blast radius is `|AST ∪ LSP|` computed over canonical symbol identity (`repo_relpath::qualified_name`) on the base revision, bounded by `max_union_symbols`.
3. **Four-State Gate Verdict**: Every gate returns a 4-state `GateStatus` (`passed`, `failed`, `skipped_missing_tool`, `skipped_policy`) with explicit `fail_mode` (`fail_closed` vs `fail_open`) and credential separation.
4. **Byte-Stable Worker Tool Arrays**: Worker tool arrays and static system prefixes are byte-stable per wave to preserve provider prompt cache hits.
5. **Append-Only O(1) Waves**: Waves are append-only with $O(1)$ context per worker; raw tool/gate outputs are offloaded to `.yani/evidence/` and only bounded summaries enter worker context.
6. **Zero-Trust MCP Supply Chain**: Third-party MCP surfaces are version-pinned and runtime-hash-pinned in `.mcp.hashes.json` (covering sorted tools and surface-shaping env vars), verified unconditionally on connect and `tools/list` notifications via `McpPolicyGuard`.

### Supply-Chain CI Gate Deviation (`T43` / `R-04` / `T60`)
CI (`mcp-supply-chain` in `.github/workflows/ci.yml`) enforces `scripts/verify_mcp_hashes.py --scan-poisoning` (homegrown, static, zero-execution walker over `.mcp.json`, `claude-plugin/.mcp.json`, `gemini-extension.json`, `profiles/*.mcp.json`, `tests/fixtures/mcp_tools_list.json`, and `skills/*/SKILL.md`) **instead of** third-party `mcp-scan` / `snyk-agent-scan` (`--dangerously-run-mcp-servers`).
- **Rationale**: Zero third-party MCP server execution in CI, deterministic offline repeatability, and zero external scanner supply-chain dependency.
- **Fail-Closed Contract**: `--scan-poisoning` exits non-zero on bidirectional/zero-width Unicode controls, prompt-injection/exfiltration patterns, unpinned specs (`-y`/`--yes`/`@latest`), forbidden shell/downloader commands, shell metacharacters, or inline `-c`/`-e` arguments.
