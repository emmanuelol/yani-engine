# yani-engine / yani-skill — SOTA Execution Plan v2.1 (Frozen Consensus)

> **Execution rule:** No phase is marked complete until every task's DoD command passes inside `Dockerfile.test` (using `--network=none` for all offline claims) and `claude-plugin/` is re-synced via `scripts/build_claude_bundle.py`.

---

## 📊 Phase & Task Progress Tracker

| Phase | Title | Tasks | Status | Completed |
|---|---|---|---|---|
| **Phase 0** | Four-Plane ADR, Unified Policy Contract & Runtime MCP Guard | T1–T9 | Done | `9 / 9` |
| **Phase 1** | Container Toolchain & Plane-C Dual-Mode Deterministic Gates | T10–T17 | Done | `8 / 8` |
| **Phase 2** | Plane-B Cross-Paradigm AST+LSP Consensus & Scoped Diagnostics | T18–T21 | Done (engine parity completed in T36–T40) | `4 / 4` |
| **Phase 3** | Plane-T Long-Session Token/Cache Engine, Targeted Tests & Mechanical Waves | T22–T27 | Done | `6 / 6` |
| **Phase 4** | Zero-Trust MCP Supply Chain, Pinned Profiles & CI Verification | T28–T31 | Done (static hardening completed in T36–T44) | `4 / 4` |
| **Phase 5** | `yani-mcp` FastMCP Read/Verify Facade & Authz-Hardened Gated Execute | T32–T35 | Done | `4 / 4` |
| **Phase 5 Remediation** | Engine Parity, Supply-Chain Lockfile, QA Gaps & Release Hardening | T36–T51 | Done | `16 / 16` |
| **DOC-01** | `README.md` & ADR-004 Reconciliation with v1.0.1 Runtime | T52–T61 | Done | `10 / 10` |
| **Total** | | **T1–T61** | **100%** | **`61 / 61`** |

### Quick Checklist

- **Phase 0:**
  - [x] Task 1: Enforce Python 3.11 Floor & Define Guarded-Import Contract (`C1`)
  - [x] Task 2: Author ADR-004 & Register Contract Test
  - [x] Task 3: Inventory & Migrate All `yani-safety.toml` Consumers (`C6`)
  - [x] Task 4: Upgrade `policies/yani-safety.toml` to Schema v2.0 (`C3`, `C4`, `C6`)
  - [x] Task 5: Normalize Surface-Shaping Env Across All Three Host Configs (`C2`)
  - [x] Task 6: Implement `McpPolicyGuard`, `ToolEnvelope` & Core Unit Tests
  - [x] Task 7: Add Hash-Pinning Script & Fixture-Backed Provisional Lockfile
  - [x] Task 8: Wire `McpPolicyGuard` into `McpManager` with Span-Budget Classes
  - [x] Task 9: Extend `tests/test_mcp_circuit.py` with Full Policy & Live-Surface Regression Suite
- **Phase 1:**
  - [x] Task 10: Bake Offline Toolchain, Pinned npm Servers & `difftastic` into Both Images (`C5`)
  - [x] Task 11: Vendor Pinned Offline SAST Ruleset
  - [x] Task 12: Implement Stdlib `_gate_core.py` Harness & Harness Unit Tests (`C1`, `C3`)
  - [x] Task 13: Implement Offline Scanner Runners & Scanner Unit Tests (`C3`)
  - [x] Task 14: Sync Parity Copy & Extend `tests/test_parity_gate.py`
  - [x] Task 15: Wire Plane-C Gates into Engine Audit & Lite Skill Scripts
  - [x] Task 16: Add Credential-Aware Socket Pre-Install Gate to `hook_bridge.py` (`C4`)
  - [x] Task 17: Complete Gate-Matrix Tests & Rebuild `claude-plugin/` Bundle
- **Phase 2:**
  - [x] Task 18: Bake `mcp-language-server` + Language Server & Author `profiles/lsp.mcp.json`
  - [x] Task 19: Implement Canonical `SymbolRef` & Union Consensus in `planner.py`
  - [x] Task 20: Add Warmup Span in `start` & Worktree Env Injection in `sandbox.py`
  - [x] Task 21: Implement Scoped Post-Edit Diagnostics Sweep & Unit Tests
- **Phase 3:**
  - [x] Task 22: Enforce Cache-Safe Static Prefix & Provider Caching Metadata
  - [x] Task 23: Upgrade `context_assembler.py` to Radius-Scoped Progressive Disclosure
  - [x] Task 24: Implement $O(1)$ Fresh Wave Workers & Fail-Closed Ceiling Split
  - [x] Task 25: Add Targeted Test Selection & Failure-Only Output Compression
  - [x] Task 26: Emit Token/Cache Telemetry & Surface Per-Wave Metrics in Report
  - [x] Task 27: Add `mechanical_rewrite` Wave Type via `ast-grep-py`
- **Phase 4:**
  - [x] Task 28: Pin All Host Configs & Author Composable `profiles/*.mcp.json` (`C2`)
  - [x] Task 29: Implement `verify_mcp_hashes.py` & Regenerate Lockfile
  - [x] Task 30: Add CI Supply-Chain Job & Measured Schema Budget Gate
  - [x] Task 31: Add Headless Docker MCP Gateway Profile & Update Architecture Docs
- **Phase 5:**
  - [x] Task 32: Implement Transport Guard, `AuthzMiddleware` & Transport/Authz Tests
  - [x] Task 33: Register Facade Tools, Sandbox-Routed Audit, CLI Entrypoint & Tool Tests
  - [x] Task 34: Complete Concurrency, Isolation & Gated-Execute Security Suite
  - [x] Task 35: Finalize Documentation, Release Parity & Full-Suite Gate
- **Phase 5 Remediation & Release Hardening (`T36–T51`):**
  - [x] Task 36: Unify Engine MCP Connector on the Pinned Plane-B Path
  - [x] Task 37: Enforce Per-Call Circuit Breaker & Unify `fail_closed` Timeout Semantics
  - [x] Task 38: Pin Planner Impact CLI & Remove Silent Fail-Open
  - [x] Task 39: Require LSP Schema Pin (Remove Relaxed Guard)
  - [x] Task 40: Remove Bare-Server Lockfile Fallback
  - [x] Task 41: Engine-Path Plane-B Integration & Bounded Tail-Read Tests
  - [x] Task 42: Exclude `.yani` from Gitleaks Scan & Scope Offloaded Artifact
  - [x] Task 43: Replace CI Dynamic `snyk-agent-scan` Step with Static Zero-Execution Poisoning Gate
  - [x] Task 44: Resync `uv.lock` & Add CI `uv lock --check`
  - [x] Task 45: Per-Client Quota Identity & Document `stdio` Authz Boundary
  - [x] Task 46: Reconcile Plan Tracker, Docs, Accepted Risks & Release Version (`1.0.1`)
  - [x] Task 47: Full Offline Container Verification Gate (`Dockerfile.test --network=none`)
  - [x] Task 48: Fail-Closed / Flagged CodeGraph Absence in Consensus
  - [x] Task 49: Offload Ephemeral Sandbox Copy Off Event Loop (Downgraded: Regression Check)
  - [x] Task 50: Unify Gitleaks `dir` Scan Mode Across Facade Audit Paths
  - [x] Task 51: Guard Sub-Marker `bound_output` Limits Without Slicing `artifact_ref`
- **DOC-01 — README & ADR Reconciliation (`v1.0.1`, `T52–T61`):**
  - [x] Task 52: Refresh Test-Count Badge & Verification Section
  - [x] Task 53: Rewrite Blast-Radius Model to `|AST ∪ LSP|` Consensus
  - [x] Task 54: Update Circuit-Breaker Pillar to Pinned Runtime & Per-Call Enforcement
  - [x] Task 55: Reconcile OpenTelemetry Metrics with `telemetry.py`
  - [x] Task 56: Add Zero-Trust MCP Supply Chain Pillar
  - [x] Task 57: Add Plane-C Deterministic Gates Pillar
  - [x] Task 58: Add `yani serve-mcp` Facade Quickstart
  - [x] Task 59: Update Architecture Diagram, Tradeoffs Links & Release Badge
  - [x] Task 60: Record Static Poisoning-Walker Deviation in ADR-004 & Plan
  - [x] Task 61: Final Documentation Gate, Bundle Resync & Commit

---

## 📁 Baseline & File Inventory

**Verified existing files on `dev` (extend, never blindly overwrite):**
- Root & Infra: `pyproject.toml`, `requirements.txt`, `Dockerfile`, `Dockerfile.test`, `install.sh`, `.mcp.json`, `claude-plugin/.mcp.json`, `gemini-extension.json`, `hooks/hooks.json`, `policies/yani-safety.toml`, `README.md`, `ROADMAP.md`
- Docs: `docs/02-configuration.md`, `docs/05-architecture.md`
- Engine: `yani_engine/cli/main.py`, `yani_engine/core/{mcp_manager,task_executor,executor,planner,prompt_builder,llm_provider,orchestrator,telemetry,sandbox,types,archiver,review_ui,locks,state,_journal_core}.py`, `yani_engine/commands/{handlers,audit_handler,resume_handler,docs_handler,llm_handlers}.py`
- Lite / Scripts: all 8 `skills/yani-skill/scripts/*.py`, `scripts/{context_assembler,check_deps_parity,build_claude_bundle,map_repository,lint_frontmatter}.py`
- Tests: `tests/{test_adr_contracts,test_anthropic_provider,test_command_handlers,test_diff_audit,test_diff_gate_ui,test_execute_bash_cleanup,test_frontmatter_lint,test_graph_and_schema_integrity,test_hook_bridge,test_install_and_policy,test_mapping,test_mcp_circuit,test_parity_gate,test_refactoring,test_repo_hygiene_and_docs,test_sandbox_worktree_resilience,test_split_brain_sandbox,test_sre_hardening,test_state_integrity,test_telemetry,test_token_bleed,test_waves}.py`

**New files to create:**
- `docs/adrs/ADR-004-four-plane-mcp-and-token-budgets.md`
- `docs/adrs/ADR-004-consumer-inventory.md`
- `yani_engine/core/mcp_policy.py`
- `yani_engine/core/_gate_core.py`
- `skills/yani-skill/scripts/_gate_core.py`
- `yani_engine/mcp_server.py`
- `scripts/pin_mcp_hashes.py`
- `scripts/verify_mcp_hashes.py`
- `policies/semgrep-rules.yml`
- `profiles/{lsp,security,ci,web,observability,enterprise,data,gateway}.mcp.json`
- `.mcp.hashes.json`
- `tests/fixtures/mcp_tools_list.json`
- `tests/test_mcp_server.py`

**Condition traceability:** `C1→T1,T12 · C2→T5,T28 · C3→T4,T12,T13 · C4→T4,T16 · C5→T10 · C6→T3,T4`.

---

# Phase 0: Four-Plane ADR, Unified Policy Contract & Runtime MCP Guard

### (A) Architecture Diagnosis

Phase 0 inserts a deterministic governance layer between `yani_engine/core/mcp_manager.py` (transport and `PersistentCircuitBreaker`) and every MCP consumer (`core/planner.py`, `core/task_executor.py`, `core/orchestrator.py`). It exposes two frozen contracts: `McpPolicyGuard` (`yani_engine/core/mcp_policy.py`, enforcing live-surface hash pinning, read/write tool whitelists, deterministic sort ordering, and bounded output envelopes) and `policies/yani-safety.toml` v2.0 (declaring gate statuses, fail modes, span budget classes, canonical blast-radius identity, and Plane-T ceilings). Nothing downstream may invoke an MCP tool outside `authorize_call()` or emit tool output outside `bound_output()`, making `policies/yani-safety.toml` the single source of truth shared by engine, keyless skill scripts, and CI.

### (B) Risks and Errors (Bugs/Blockers)

* **C1 — Interpreter floor escapes the package boundary:** `requires-python >= 3.11` governs the engine only; keyless lite scripts run under the host `python3`, where a top-level `import tomllib` raises `ModuleNotFoundError` on 3.9/3.10 and crashes gates instead of failing closed.
* **C2 — Surface-shaping env divergence across three hosts:** Setting `CODEGRAPH_MCP_TOOLS` in `.mcp.json` while omitting it from `claude-plugin/.mcp.json` or `gemini-extension.json` exposes a 1-tool surface against a 6-tool whitelist, causing `RuntimeSchemaPinError` to brick that host.
* **C6 — Existing policy readers break on v2 rewrite:** `install.sh` parses TOML via regex and `hook_bridge.py` reads keys directly; replacing `policies/yani-safety.toml` without migrating readers silently disables existing guards.
* **Live-surface whitelist mismatch:** Hardcoding guessed tool names (`find_symbol`, `query-docs`) causes `authorize_call()` to raise `PermissionError` on every call; real names are `codegraph_explore` (+ `CODEGRAPH_MCP_TOOLS` opt-ins) and `get-library-docs`.
* **Silent mid-session drift:** Checking hashes only on explicit refresh calls misses `listChanged` tool-poisoning mutations; session hash verification must execute unconditionally on every `verify_and_filter_tools()` call and include surface-shaping env vars.
* **Envelope cap overflow:** Slicing head/tail before subtracting the variable-length truncation marker (which contains `artifact_ref`) produces strings exceeding `max_output_chars`.
* **Fail-closed silent no-op:** Filtering a missing whitelisted tool down to an empty list masks broken server config instead of raising `RuntimeSchemaPinError`.
* **Premature live container snapshotting:** Running live `npx` hashing before Phase 1 bakes pinned npm binaries fails offline; Phase 0 must validate the snapshotter against recorded `tools/list` fixtures and run live local snapshotting once binaries are baked in Task 10.

### (C) Execution Action Plan

### - [x] Task 1: Enforce Python 3.11 Floor & Define Guarded-Import Contract (C1)

* **Target File:** `pyproject.toml`, `Dockerfile`, `Dockerfile.test`
* **Location:** `[project].requires-python`; base `FROM` image tags
* **Required Action:** Set `requires-python = ">=3.11"` in `pyproject.toml`; ensure both `Dockerfile` and `Dockerfile.test` use `python:3.11-slim` or newer. Add a normative comment in `pyproject.toml` requiring guarded `tomllib` imports in all stdlib-only parity modules consumed by host-executed `yani-skill` scripts.
* **Definition of Done (DoD):** `requires-python` is `>=3.11`, both Dockerfiles build on Python ≥3.11, and `import tomllib` succeeds inside `yani-test`.
* **Validation Method:** `docker build -f Dockerfile.test -t yani-test . && docker run --rm yani-test python -c "import sys, tomllib; assert sys.version_info >= (3, 11)"`

### - [x] Task 2: Author ADR-004 & Register Contract Test

* **Target File:** `docs/adrs/ADR-004-four-plane-mcp-and-token-budgets.md`, `tests/test_adr_contracts.py`
* **Location:** New ADR file; ADR registry list in `tests/test_adr_contracts.py`
* **Required Action:** Author ADR-004 with Status `Accepted`, defining Planes A/B/C/T and six normative rules: (1) a tool is a gate iff the engine or a hook calls it, (2) blast radius is `|AST ∪ LSP|` on canonical symbol identity, (3) every gate returns a 4-state `GateStatus`, (4) worker tool arrays are byte-stable per wave, (5) waves are append-only with $O(1)$ context, (6) third-party MCP surfaces are version-pinned and runtime-hash-pinned. Register ADR-004 in `tests/test_adr_contracts.py`.
* **Definition of Done (DoD):** ADR-004 contains all six rules and required headings, and `tests/test_adr_contracts.py` verifies its presence and contract sections.
* **Validation Method:** `docker run --rm yani-test pytest tests/test_adr_contracts.py -v`

### - [x] Task 3: Inventory & Migrate All `yani-safety.toml` Consumers (C6)

* **Target File:** `docs/adrs/ADR-004-consumer-inventory.md`, `install.sh`, `skills/yani-skill/scripts/hook_bridge.py`, `tests/test_install_and_policy.py`
* **Location:** New inventory doc; TOML regex blocks in `install.sh`; policy loader helpers in `hook_bridge.py`; compatibility tests in `tests/test_install_and_policy.py`
* **Required Action:** Audit every reference to `yani-safety.toml` across the repository and document each reader, key, and parser method in `docs/adrs/ADR-004-consumer-inventory.md`. Update `install.sh` regexes and `hook_bridge.py` policy loaders to read v2 nested tables (`[gate_policy.gates.*]`, `[mcp_servers.*]`) while preserving required legacy aliases.
* **Definition of Done (DoD):** 100% of readers are documented and parse v2 policy tables without raising or silently falling back on missing keys.
* **Validation Method:** `docker run --rm yani-test sh -c "pytest tests/test_install_and_policy.py -v && bash install.sh --gemini-skill-only --dry-run"`

### - [x] Task 4: Upgrade `policies/yani-safety.toml` to Schema v2.0 (C3, C4, C6)

* **Target File:** `policies/yani-safety.toml`
* **Location:** Full file replacement preserving legacy aliases verified in Task 3
* **Required Action:** Set `schema_version = "2.0"` and populate `[blast_radius]` (`max_union_symbols = 20`, `merge_strategy = "union"`, `canonical_identity = "repo_relpath::qualified_name"`, `diagnostics_hop_depth = 1`, `escalate_transitive_on_export_change = true`), `[span_budgets]` (`warmup_ms = 60000`, `query_ms = 5000`, `diagnostics_sweep_ms = 30000`, `cli_gate_ms = 45000`), `[gate_policy]` (`scan_exclude_dirs = [".yani", ".git"]`, `gitleaks` with `mode = "git"` & `redact = true`, `semgrep` with `config = "policies/semgrep-rules.yml"` & `metrics = "off"`, `trivy` with `skip_db_update = true`, `socket_preinstall` with `min_supply_chain_score = 0.65` & `block_on_missing_credentials = false`, `ast_grep_policy`), `[mcp_security]` (`pin_server_env = true`, `hash_lockfile = ".mcp.hashes.json"`), `[mcp_servers.*]` with verified names (`codegraph_explore/node/impact/callers/callees/status`; `definition/references/hover/diagnostics`; `resolve-library-id/get-library-docs`; `read_wiki_structure/read_wiki_contents/ask_question` + `allow_private_repo_queries = false`), `[plane_t]` (`lite_script_stdout_max_chars = 1200`, `targeted_test_selection = true`, `worker_code_context_max_tokens = 8000`, `task_input_ceiling_tokens = 48000`, `anthropic_interactive_cache_ttl = "1h"`, `gemini_explicit_cache_min_tokens = 4096`), and `[fastmcp_server]`.
* **Definition of Done (DoD):** File parses via `tomllib.loads()`, contains zero guessed/deprecated names (`find_symbol`, `query-docs`, `protect`), and every gate declares `fail_mode` and missing-tool rules.
* **Validation Method:** `docker run --rm yani-test pytest tests/test_install_and_policy.py -v`

### - [x] Task 5: Normalize Surface-Shaping Env Across All Three Host Configs (C2)

* **Target File:** `.mcp.json`, `claude-plugin/.mcp.json`, `gemini-extension.json`, `scripts/build_claude_bundle.py`
* **Location:** `mcpServers.codegraph.env` blocks in all three configs; parity assertion in `build_claude_bundle.py`
* **Required Action:** Configure identical `CODEGRAPH_MCP_TOOLS="explore,node,impact,callers,callees,status"`, `CODEGRAPH_NO_DAEMON="1"`, and `DO_NOT_TRACK="1"` across `.mcp.json`, `claude-plugin/.mcp.json`, and `gemini-extension.json`, and pass `--no-telemetry` to `codegraph serve --mcp`. Extend `scripts/build_claude_bundle.py --check` to fail non-zero if `codegraph.env` diverges across the three host configs.
* **Definition of Done (DoD):** All three host configs declare identical `codegraph.env` blocks, and `build_claude_bundle.py --check` fails deterministically on any single-key divergence.
* **Validation Method:** `docker run --rm yani-test python3 scripts/build_claude_bundle.py --check`

### - [x] Task 6: Implement `McpPolicyGuard`, `ToolEnvelope` & Core Unit Tests

* **Target File:** `yani_engine/core/mcp_policy.py`, `tests/test_mcp_circuit.py`
* **Location:** New module `mcp_policy.py`; append envelope/hashing unit tests to existing `tests/test_mcp_circuit.py`
* **Required Action:** Implement `GateStatus`, `FailMode`, and `SpanBudgetClass` StrEnums; frozen Pydantic `McpServerPolicy` and `ToolEnvelope`; `RuntimeSchemaPinError`; and `compute_tool_schema_hash(tools, env)` (canonical SHA-256 over sorted tools + sorted env dict). In `McpPolicyGuard.verify_and_filter_tools()`: verify lockfile hash, compare `_session[server]` unconditionally on every call, raise `RuntimeSchemaPinError` if any whitelisted tool is absent on a `fail_closed` server, and return alphabetically sorted allowed tools. In `bound_output()`: compute the truncation marker length *first*, derive 65%/35% head/tail from `max(limit - len(marker), 0)`, and offload raw text to `.yani/evidence/`. Add unit tests covering envelope bounds (200-char and 4096-char artifact paths, 10 MB payload) and env-aware hashing to `tests/test_mcp_circuit.py`.
* **Definition of Done (DoD):** `emitted_chars <= max_output_chars` holds unconditionally, `ruff` passes cleanly, and the new envelope/hash unit tests pass offline.
* **Validation Method:** `docker run --rm --network=none yani-test sh -c "ruff check yani_engine/core/mcp_policy.py && pytest tests/test_mcp_circuit.py -k 'envelope or hash' -v"`

### - [x] Task 7: Add Hash-Pinning Script & Fixture-Backed Provisional Lockfile

* **Target File:** `scripts/pin_mcp_hashes.py`, `tests/fixtures/mcp_tools_list.json`, `.mcp.hashes.json`
* **Location:** New script, recorded `tools/list` fixture, and provisional root lockfile
* **Required Action:** Implement `scripts/pin_mcp_hashes.py` supporting: (1) live stdio snapshot mode (`--local-only` skipping remote HTTP servers like `deepwiki` for air-gapped runs); (2) `--fixtures <path>` offline mode hashing recorded `tools/list` snapshots paired with each host config's env; and (3) `--check` drift verification. Key lockfile entries as `"<profile>:<server>"` (`root`, `claude-plugin`, `gemini-extension`). Record verified fixtures in `tests/fixtures/mcp_tools_list.json` and generate the provisional `.mcp.hashes.json` so runtime pinning is active from Phase 0.
* **Definition of Done (DoD):** `.mcp.hashes.json` contains entries for all `(profile, server)` local pairs, re-running `--fixtures` produces byte-identical output, and `--check` exits 0 offline.
* **Validation Method:** `docker run --rm --network=none yani-test sh -c "python3 scripts/pin_mcp_hashes.py --fixtures tests/fixtures/mcp_tools_list.json && python3 scripts/pin_mcp_hashes.py --fixtures tests/fixtures/mcp_tools_list.json --check"`

### - [x] Task 8: Wire `McpPolicyGuard` into `McpManager` with Span-Budget Classes

* **Target File:** `yani_engine/core/mcp_manager.py`
* **Location:** Server connection/discovery path and tool-call wrapper adjacent to `PersistentCircuitBreaker`
* **Required Action:** Inject `McpPolicyGuard` into `McpManager`; invoke `verify_and_filter_tools()` on every connect and `tools/list` notification; invoke `authorize_call()` before every tool dispatch; bind execution timeouts to the server's `SpanBudgetClass` (`warmup`, `query`, `diagnostics_sweep`); route all outputs through `bound_output()`. Return `ToolEnvelope(status="unavailable")` for `fail_open` servers without aborting waves; trip `PersistentCircuitBreaker` for `fail_closed` servers.
* **Definition of Done (DoD):** Zero unguarded MCP call sites remain in `mcp_manager.py`, timeouts resolve per span class, and existing SRE/circuit tests pass.
* **Validation Method:** `docker run --rm --network=none yani-test pytest tests/test_mcp_circuit.py tests/test_sre_hardening.py -v`

### - [x] Task 9: Extend `tests/test_mcp_circuit.py` with Full Policy & Live-Surface Regression Suite

* **Target File:** `tests/test_mcp_circuit.py`
* **Location:** Append regression test cases to existing `tests/test_mcp_circuit.py`
* **Required Action:** Using `tests/fixtures/mcp_tools_list.json`, add tests asserting: real CodeGraph (`codegraph_explore`..`codegraph_status`) and Context7 (`resolve-library-id`, `get-library-docs`) whitelist acceptance; guessed-name rejection; lockfile hash mismatch trip; unconditional mid-session `listChanged` trip; hard block of `mcp_language_server.edit_file` and `rename_symbol`; absent-whitelisted-tool trip on `fail_closed` servers; and `fail_open` vs `fail_closed` circuit behavior.
* **Definition of Done (DoD):** All regression cases pass deterministically under `--network=none` with zero skipped assertions.
* **Validation Method:** `docker run --rm --network=none yani-test pytest tests/test_mcp_circuit.py -v`

---

# Phase 1: Container Toolchain & Plane-C Dual-Mode Deterministic Gates

### (A) Architecture Diagnosis

Phase 1 installs the offline deterministic toolchain into `Dockerfile` / `Dockerfile.test` and builds the pre-LLM **Plane C** security gate runner shared byte-identically between `yani_engine/commands/audit_handler.py` and keyless `skills/yani-skill/scripts/{diff_audit,verify_evidence,hook_bridge}.py`. Mirroring the verified `_journal_core.py` ↔ `skills/yani-skill/scripts/journal.py` parity architecture, `yani_engine/core/_gate_core.py` uses 100% Python stdlib, executes `gitleaks`, `semgrep`, and `trivy` deterministically, resolves the 4-state `GateStatus` policy, and emits a structurally bounded JSON digest (≤1,200 chars / ~400 tokens) while offloading full reports to `.yani/evidence/`.

### (B) Risks and Errors (Bugs/Blockers)

* **C1 — Unguarded `tomllib` in parity module:** Host Python <3.11 crashes keyless lite scripts instead of returning a fail-closed gate verdict.
* **C3 — Scan scope explodes over `.yani/`:** Running `gitleaks dir .` or `trivy fs .` at repo root traverses `.yani/shadow_*` worktrees, rollbacks, and `.yani/evidence/`, producing $N\times$ duplicate findings and self-detecting prior artifacts.
* **C4 — Credential-less Socket deadlock:** Setting `block_on_missing_tool = true` when keyless hosts have no Socket API token blocks every package install unless missing credentials map separately to `skipped_policy`.
* **C5 — Missing offline binaries in test image:** Running `semgrep`, `trivy`, or `npx --no-install` before baking pinned CLIs, Trivy vuln DBs, and pinned global npm packages into both `Dockerfile` and `Dockerfile.test` breaks `--network=none` validation.
* **Plaintext secret leakage:** Invoking `gitleaks` without `--redact` writes raw credentials to `.yani/evidence/`, which agents can read via `artifact_ref`; `gitleaks protect`/`detect` were also deprecated in v8.19 in favor of `git`/`dir`.
* **Air-gap failures & telemetry egress:** `semgrep --config auto` queries the Registry and sends metrics; `trivy fs` attempts a live DB download unless `--skip-db-update --skip-java-db-update` is passed against pre-baked DBs.
* **Uncaught subprocess exceptions & invalid JSON slicing:** Uncaught `TimeoutExpired`/`OSError` crashes audits instead of returning `failed`, and slicing `json.dumps(...)[:1200]` emits invalid JSON.

### (C) Execution Action Plan

### - [x] Task 10: Bake Offline Toolchain, Pinned npm Servers & `difftastic` into Both Images (C5)

* **Target File:** `Dockerfile`, `Dockerfile.test`, `yani_engine/core/review_ui.py`, `.mcp.hashes.json`
* **Location:** Tool install layers in `Dockerfile` and `Dockerfile.test`; diff renderer in `review_ui.py`; refreshed local hashes in `.mcp.hashes.json`
* **Required Action:** Install pinned versions of `gitleaks` (≥v8.21), `semgrep`, `trivy` (plus `trivy image --download-db-only` and `trivy image --download-java-db-only`), and `difftastic` (`difft`) into both `Dockerfile` and `Dockerfile.test`. Globally install exact pinned `@upstash/context7-mcp` and `@colbymchenry/codegraph` (`npm i -g`) in both images so container runs invoke pinned binaries offline without `npx` downloads. Wire `difft --color=always` into `review_ui.py` with clean fallback to unified diff when `difft` is absent. Refresh `.mcp.hashes.json` for local stdio servers via `scripts/pin_mcp_hashes.py --local-only`.
* **Definition of Done (DoD):** `--network=none` container resolves `gitleaks`, `semgrep`, `trivy`, `difft`, `codegraph`, and `context7-mcp`, Trivy DB cache is populated, and `test_diff_gate_ui.py` passes.
* **Validation Method:** `docker build -f Dockerfile.test -t yani-test . && docker run --rm --network=none yani-test sh -c "command -v gitleaks && command -v semgrep && command -v trivy && command -v difft && command -v codegraph && pytest tests/test_diff_gate_ui.py -v"`

### - [x] Task 11: Vendor Pinned Offline SAST Ruleset

* **Target File:** `policies/semgrep-rules.yml`
* **Location:** New file
* **Required Action:** Vendor a pinned baseline SAST ruleset (Python and JS/TS security patterns) with a header comment recording upstream pack name, version, and retrieval date. Ensure zero registry references and zero `--config auto` dependencies.
* **Definition of Done (DoD):** `semgrep scan --metrics=off --config policies/semgrep-rules.yml` completes with exit 0/1 under `--network=none` with zero outbound network calls.
* **Validation Method:** `docker run --rm --network=none yani-test semgrep scan --metrics=off --config policies/semgrep-rules.yml --json --quiet yani_engine/core/mcp_policy.py`

### - [x] Task 12: Implement Stdlib `_gate_core.py` Harness & Harness Unit Tests (C1, C3)

* **Target File:** `yani_engine/core/_gate_core.py`, `tests/test_diff_audit.py`
* **Location:** New module `_gate_core.py`; append harness unit tests to existing `tests/test_diff_audit.py`
* **Required Action:** Implement `_gate_core.py` using stdlib only: (1) guarded `try: import tomllib / except ModuleNotFoundError:` returning a fail-closed loader emitting `note="python>=3.11 required"`; (2) `MAX_STDOUT_CHARS = 1200`; (3) `_run_cli()` catching `subprocess.TimeoutExpired` and `OSError` into fail-closed tuples; (4) generic `_run_gate()` resolving `skipped_missing_tool` `blocking` from policy and injecting `scan_exclude_dirs`; (5) `format_bounded_digest()` using a structural shrink ladder `((3, True, True), (1, True, False), (0, True, False), (0, False, False))` plus minimal valid-JSON fallback. Append unit tests (`shrink`, `timeout`, `import_guard`) to `tests/test_diff_audit.py`.
* **Definition of Done (DoD):** Zero third-party imports; valid JSON ≤1,200 chars at 500 synthetic findings; timeouts/bad JSON/missing `tomllib` all yield fail-closed `blocking=True` verdicts.
* **Validation Method:** `docker run --rm --network=none yani-test pytest tests/test_diff_audit.py -k "shrink or timeout or import_guard" -v`

### - [x] Task 13: Implement Offline Scanner Runners & Scanner Unit Tests (C3)

* **Target File:** `yani_engine/core/_gate_core.py`, `tests/test_diff_audit.py`
* **Location:** `run_gitleaks()`, `run_semgrep()`, `run_trivy()` in `_gate_core.py`; append scanner tests to existing `tests/test_diff_audit.py`
* **Required Action:** Implement: (1) `run_gitleaks()` using `gitleaks git --staged --no-banner --redact --report-format json --report-path /dev/stdout` (or `dir .` per policy) honoring `.yani`/`.git` exclusions; (2) `run_semgrep()` using `semgrep scan --metrics=off --json --quiet --config policies/semgrep-rules.yml` scoped to changed files; (3) `run_trivy()` using `trivy fs --scanners vuln,misconfig --format json --quiet --skip-db-update --skip-java-db-update --skip-dirs .yani,.git .`. Append tests (`redact`, `exclude`, `offline`) to `tests/test_diff_audit.py` verifying redacted artifacts and identical finding counts with `.yani/shadow_*` worktrees present.
* **Definition of Done (DoD):** All three runners succeed under `--network=none`, gitleaks artifacts contain zero plaintext secrets, and `.yani/` worktrees do not inflate finding counts.
* **Validation Method:** `docker run --rm --network=none yani-test pytest tests/test_diff_audit.py -k "redact or exclude or offline" -v`

### - [x] Task 14: Sync Parity Copy & Extend `tests/test_parity_gate.py`

* **Target File:** `skills/yani-skill/scripts/_gate_core.py`, `tests/test_parity_gate.py`
* **Location:** New parity copy; extend existing `tests/test_parity_gate.py`
* **Required Action:** Copy `yani_engine/core/_gate_core.py` byte-identically to `skills/yani-skill/scripts/_gate_core.py`. Extend `tests/test_parity_gate.py` to assert SHA-256 byte equality between both `_gate_core.py` copies (mirroring `_journal_core.py`) and AST-verify that `_gate_core.py` imports exclusively Python standard library modules.
* **Definition of Done (DoD):** SHA-256 digests match identically, AST scan confirms stdlib-only imports, and a 1-byte mutation fails `test_parity_gate.py`.
* **Validation Method:** `docker run --rm --network=none yani-test pytest tests/test_parity_gate.py -v`

### - [x] Task 15: Wire Plane-C Gates into Engine Audit & Lite Skill Scripts

* **Target File:** `yani_engine/commands/audit_handler.py`, `skills/yani-skill/scripts/diff_audit.py`, `skills/yani-skill/scripts/verify_evidence.py`
* **Location:** Pre-Diff-Gate audit sequence in `audit_handler.py`; `main()` entrypoints in `diff_audit.py` and `verify_evidence.py`
* **Required Action:** Invoke `run_gitleaks()`, `run_semgrep()`, and `run_trivy()` in both engine and lite paths; block Diff-Gate and return `exit 2` whenever `any(r.blocking for r in results)` is true; emit only `format_bounded_digest(results)` to stdout/worker context; persist full outputs under `.yani/evidence/`.
* **Definition of Done (DoD):** Engine audit and lite `diff_audit.py` emit structurally identical JSON verdicts on the same fixture repo and deterministically block Diff-Gate on any blocking gate result.
* **Validation Method:** `docker run --rm --network=none yani-test pytest tests/test_diff_audit.py tests/test_lite_scripts.py tests/test_command_handlers.py -v`

### - [x] Task 16: Add Credential-Aware Socket Pre-Install Gate to `hook_bridge.py` (C4)

* **Target File:** `skills/yani-skill/scripts/hook_bridge.py`, `hooks/hooks.json`, `tests/test_hook_bridge.py`
* **Location:** `PreToolUse`/`BeforeTool` bash interceptor in `hook_bridge.py`; matcher in `hooks/hooks.json`; append tests to existing `tests/test_hook_bridge.py`
* **Required Action:** Intercept `pip install`, `uv add`, `npm install`, and `pnpm add`; extract package specs; query Socket CLI/API. Distinguish missing binary (`block_on_missing_tool`) from missing API credentials (`block_on_missing_credentials = false` → emit non-blocking `skipped_policy` entry). Deny shell execution with a ≤1,200-char JSON block reason if any package scores `< 0.65` or if an install command is unparseable when credentials are present. Extend `tests/test_hook_bridge.py` with clean, slopsquat, missing-CLI (block vs warn), and credential-less keyless host cases.
* **Definition of Done (DoD):** Low-score packages block pre-shell, keyless hosts without a Socket token record `skipped_policy` without deadlocking, and all new hook tests pass.
* **Validation Method:** `docker run --rm --network=none yani-test pytest tests/test_hook_bridge.py -v`

### - [x] Task 17: Complete Gate-Matrix Tests & Rebuild `claude-plugin/` Bundle

* **Target File:** `tests/test_diff_audit.py`, `claude-plugin/` (via `scripts/build_claude_bundle.py`)
* **Location:** Append full matrix assertions to existing `tests/test_diff_audit.py`; bundle rebuild
* **Required Action:** Extend `tests/test_diff_audit.py` to test the full 4-state `GateStatus` matrix (`passed`, `failed`, `skipped_missing_tool`, `skipped_policy`) × `block_on_missing_tool = true|false`. Run `python3 scripts/build_claude_bundle.py` so `claude-plugin/` syncs `_gate_core.py`, `hook_bridge.py`, `diff_audit.py`, and `verify_evidence.py`.
* **Definition of Done (DoD):** Full matrix and parity suites pass under `--network=none` and `build_claude_bundle.py --check` exits 0.
* **Validation Method:** `docker run --rm --network=none yani-test sh -c "pytest tests/test_parity_gate.py tests/test_diff_audit.py tests/test_hook_bridge.py -v && python3 scripts/build_claude_bundle.py --check"`

---

# Phase 2: Plane-B Cross-Paradigm AST+LSP Consensus & Scoped Diagnostics

### (A) Architecture Diagnosis

Phase 2 upgrades `yani_engine/core/planner.py` from AST-only blast-radius estimation to cross-paradigm AST+LSP consensus and upgrades `yani_engine/core/task_executor.py` to catch cross-file breakage deterministically before pytest runs. Both `codegraph` (tree-sitter AST) and `mcp-language-server` (BSD-3 Go binary, read-only 4-tool whitelist) execute on **Plane B** behind `McpPolicyGuard` and `PersistentCircuitBreaker`. A canonical `SymbolRef` (`repo_relpath::qualified_name`) resolves LSP `(file, line)` locations against the base AST index before computing the conservative union `|AST ∪ LSP|`, and the resulting 1-hop dependent graph scopes post-edit per-file LSP diagnostics.

### (B) Risks and Errors (Bugs/Blockers)

* **Type-incoherent union:** `codegraph_impact` returns symbol names whereas `mcp_language_server.references` returns file/line locations; unioning raw outputs double-counts symbols and trips the 20-symbol cap prematurely.
* **Base-index vs worktree line drift:** Resolving post-edit LSP locations against a pre-edit AST index maps lines to wrong symbols; consensus must run pre-edit on the base revision.
* **Multi-worktree CodeGraph writer contention:** CodeGraph permits one live MCP writer per project; spawning daemons in $N$ worktrees causes redundant re-indexing and lock contention.
* **LSP cold-start timeout collision:** Pyright/basedpyright startup exceeds the 5s `query_ms` ceiling; warmup (`60s`) and diagnostics sweeps (`30s`) require separate span budget classes.
* **Diagnostic storm on hub modules:** Sweeping transitive dependents unconditionally on edits to `core/types.py` stalls every wave; sweeps must stay 1-hop unless an exported signature changes.
* **Silent fail-open on LSP breaker trip:** Degrading to AST-only when the LSP circuit breaker trips converts a fail-closed gate into fail-open; AST-only is permitted strictly when the `lsp` profile is disabled by policy.
* **Hidden write primitives:** `mcp-language-server` ships `edit_file` and `rename_symbol`, which must stay hard-blocked by `McpPolicyGuard`.

### (C) Execution Action Plan

### - [x] Task 18: Bake `mcp-language-server` + Language Server & Author `profiles/lsp.mcp.json`

* **Target File:** `Dockerfile`, `Dockerfile.test`, `profiles/lsp.mcp.json`
* **Location:** Binary installation layer in both Dockerfiles; new `profiles/lsp.mcp.json`
* **Required Action:** Install pinned `mcp-language-server` (Go binary, BSD-3-Clause) and pinned `basedpyright-langserver` (or `pyright-langserver`) into both `Dockerfile` and `Dockerfile.test`. Create `profiles/lsp.mcp.json` launching `mcp-language-server --workspace <WORKTREE_PATH> --lsp basedpyright-langserver -- --stdio`, bound to the 4-tool read-only whitelist (`definition`, `references`, `hover`, `diagnostics`).
* **Definition of Done (DoD):** Both binaries resolve on `PATH` inside `yani-test`, `profiles/lsp.mcp.json` validates against `McpPolicyGuard`, and `edit_file`/`rename_symbol` raise `PermissionError`. *(Engine runtime LSP connector parity finalized in T36–T40.)*
* **Validation Method:** `docker build -f Dockerfile.test -t yani-test . && docker run --rm --network=none yani-test sh -c "command -v mcp-language-server && (command -v basedpyright-langserver || command -v pyright-langserver)"`

### - [x] Task 19: Implement Canonical `SymbolRef` & Union Consensus in `planner.py`

* **Target File:** `yani_engine/core/planner.py`, `yani_engine/core/telemetry.py`, `tests/test_graph_and_schema_integrity.py`, `tests/test_telemetry.py`
* **Location:** Blast-radius computation in `planner.py`; metric registration in `telemetry.py`; append consensus assertions to existing test files
* **Required Action:** Define `SymbolRef(path: str, qualname: str)` with `.key() -> f"{path}::{qualname}"` and `ConsensusBlastRadius`. Query `codegraph_impact` (against the single base-repo daemon via `projectPath`) and `mcp_language_server.references`; resolve each LSP `(file, line)` location to its enclosing `SymbolRef` on the base revision; compute `union = ast_syms | lsp_syms`; increment OTel counter `yani.consensus_disagreement_total` by `len(ast_syms ^ lsp_syms)`; set `blocked = len(union) > max_union_symbols`. Allow AST-only degradation strictly when the `lsp` profile is policy-disabled; fail closed on runtime LSP breaker trips. Add unit tests for deduplication, `>20` blocking, disagreement counting, and fail-closed LSP failure.
* **Definition of Done (DoD):** Identical AST/LSP symbols collapse to one canonical key, union `> 20` blocks, disagreement metric increments, and runtime LSP failure fails closed.
* **Validation Method:** `docker run --rm --network=none yani-test pytest tests/test_graph_and_schema_integrity.py tests/test_telemetry.py -v`

### - [x] Task 20: Add Warmup Span in `start` & Worktree Env Injection in `sandbox.py`

* **Target File:** `yani_engine/commands/handlers.py`, `yani_engine/core/sandbox.py`, `tests/test_sandbox_worktree_resilience.py`
* **Location:** `start` handler in `handlers.py`; worktree subprocess env builder in `sandbox.py`; worktree env tests in `test_sandbox_worktree_resilience.py`
* **Required Action:** Execute CodeGraph index + LSP warmup under `SpanBudgetClass.WARMUP` (`60000ms`) during `start` so subsequent queries meet the `5000ms` budget. Inject `CODEGRAPH_NO_DAEMON="1"` and `DO_NOT_TRACK="1"` into isolated worktree subprocesses and pass the active worktree path to `mcp-language-server --workspace`.
* **Definition of Done (DoD):** Post-warmup queries complete within `5000ms` on fixture repos and parallel worktrees never spawn duplicate CodeGraph daemons. *(Engine runtime parity finalized in T36–T40.)*
* **Validation Method:** `docker run --rm --network=none yani-test pytest tests/test_sandbox_worktree_resilience.py tests/test_split_brain_sandbox.py -v`

### - [x] Task 21: Implement Scoped Post-Edit Diagnostics Sweep & Unit Tests

* **Target File:** `yani_engine/core/task_executor.py`, `tests/test_sandbox_worktree_resilience.py`
* **Location:** Post-patch verification hook before test execution in `task_executor.py`; append `diagnostics` test cases to existing `tests/test_sandbox_worktree_resilience.py`
* **Required Action:** After applying a patch: (1) compare pre/post exported AST signatures to compute `export_changed: bool`; (2) build `diag_scope = edited_files | direct_dependent_files`, expanding to transitive dependents *only* when `export_changed` is true; (3) call `mcp_language_server.diagnostics` per file under `SpanBudgetClass.DIAGNOSTICS_SWEEP` (`30000ms`, fail-closed on timeout); (4) bounce errors back to the worker as a `file:line:code:message` digest ≤1,600 chars before invoking pytest. Add `test_diagnostics_*` cases verifying 1-hop breakage detection, transitive escalation on signature change, and fail-closed timeout behavior.
* **Definition of Done (DoD):** Cross-file type/import errors in 1-hop dependents are caught before pytest runs, transitive sweep fires only on export changes, and timeout fails closed.
* **Validation Method:** `docker run --rm --network=none yani-test pytest tests/test_sandbox_worktree_resilience.py -k diagnostics -v`

---

# Phase 3: Plane-T Long-Session Token/Cache Engine, Targeted Tests & Mechanical Waves

### (A) Architecture Diagnosis

Phase 3 operationalizes **Plane T** across `core/prompt_builder.py`, `core/llm_provider.py`, `scripts/context_assembler.py`, `core/orchestrator.py`, `core/task_executor.py`, `core/executor.py`, and `core/telemetry.py`. Rather than carrying $O(N^2)$ transcripts across multi-hour sessions, each wave boots an **$O(1)$ fresh worker** on a byte-stable prompt-cache prefix, receives radius-scoped progressive disclosure, executes only CodeGraph-selected affected tests (`git diff --name-only HEAD | codegraph affected --stdin`), compresses CLI output to failures only, and dispatches `mechanical_rewrite` waves via `ast-grep-py` at zero LLM generation token cost.

### (B) Risks and Errors (Bugs/Blockers)

* **Prompt-cache prefix invalidation:** Swapping or reordering tool definitions between phases or evicting mid-wave messages invalidates Anthropic/Gemini prefix caches and triggers repeated cache-write charges.
* **Diff-Gate TTL expiry:** Human review pauses >5 minutes expire default ephemeral caches; interactive Brain sessions require `1h` TTL while wave workers remain short-lived.
* **Staged-change blind spot in targeted tests:** Running plain `git diff --name-only` omits staged changes created by the staging flow, silently emptying affected-test selection; must diff against `HEAD`.
* **Full-suite token flood:** Dumping verbose passing pytest output into worker context after every single-file edit wastes thousands of tokens per loop.
* **Over-ceiling retry bloat:** Retrying a task exceeding `task_input_ceiling_tokens` (48k) with an expanded context degrades reasoning; ceiling breaches must fail closed and split the wave.
* **Mechanical over-reach:** Routing semantic logic or concurrency fixes into `ast-grep` produces invalid transforms; `mechanical_rewrite` waves must remain explicitly typed and still pass Diff-Gate + diagnostics.

### (C) Execution Action Plan

### - [x] Task 22: Enforce Cache-Safe Static Prefix & Provider Caching Metadata

* **Target File:** `yani_engine/core/prompt_builder.py`, `yani_engine/core/llm_provider.py`, `tests/test_anthropic_provider.py`, `tests/test_token_bleed.py`
* **Location:** Prompt assembly in `prompt_builder.py`; payload construction in `llm_provider.py`; prefix/TTL assertions in existing test files
* **Required Action:** Enforce strict static-to-volatile ordering in `prompt_builder.py`: `[sorted tool schemas] → [SYSTEM_INSTRUCTIONS.md + policy summary + skills/caveman rules] → [repo skeleton] → [wave task + delta hunks + volatile timestamps]`. Forbid tool-array mutation and mid-wave history eviction (enforce phase restrictions inside `McpPolicyGuard.authorize_call()`). In `llm_provider.py`, attach `1h` cache TTL for interactive Brain sessions only and gate explicit Gemini context caches behind `>= 4096` tokens. Add unit tests verifying byte-identical prefix hashes across turns and Brain vs worker TTL headers.
* **Definition of Done (DoD):** Consecutive in-wave turns produce byte-identical tool+system prefix hashes, Brain requests carry `1h` TTL, and worker requests stay default.
* **Validation Method:** `docker run --rm --network=none yani-test pytest tests/test_anthropic_provider.py tests/test_token_bleed.py -v`

### - [x] Task 23: Upgrade `context_assembler.py` to Radius-Scoped Progressive Disclosure

* **Target File:** `scripts/context_assembler.py`, `tests/test_mapping.py`, `tests/test_token_bleed.py`
* **Location:** Assembly pipeline in `scripts/context_assembler.py`; budget assertions in existing tests
* **Required Action:** Accept `ConsensusBlastRadius` and assemble code context in three distance-ranked tiers: Tier 0 (edited targets) = full symbol body; Tier 1 (1-hop callers/callees via CodeGraph AST) = signatures + docstrings only; Tier 2 (2-hop) = symbol names + repo-relative paths only. Enforce `worker_code_context_max_tokens = 8000` and feed only delta hunks + diagnostics digest on post-edit re-reads without whole-file re-injection.
* **Definition of Done (DoD):** Assembled worker context stays ≤8,000 tokens on large-repo fixtures, omits out-of-radius bodies, and post-edit re-reads contain zero whole-file dumps.
* **Validation Method:** `docker run --rm --network=none yani-test pytest tests/test_mapping.py tests/test_token_bleed.py -v`

### - [x] Task 24: Implement $O(1)$ Fresh Wave Workers & Fail-Closed Ceiling Split

* **Target File:** `yani_engine/core/orchestrator.py`, `tests/test_waves.py`
* **Location:** Wave execution loop in `orchestrator.py`; append worker-reset and ceiling-split tests to existing `tests/test_waves.py`
* **Required Action:** Boot every wave with a clean worker context (`[static cached prefix] + [radius-scoped skeleton] + [memory.md & _journal_core.py wave delta]`), running compaction strictly at wave boundaries via `core/archiver.py`. If projected wave input exceeds `task_input_ceiling_tokens = 48000`, fail closed and trigger planner wave decomposition instead of retrying with a larger prompt.
* **Definition of Done (DoD):** Worker transcript length resets cleanly per wave and over-ceiling tasks produce a decomposed wave plan rather than a larger retry.
* **Validation Method:** `docker run --rm --network=none yani-test pytest tests/test_waves.py -v`

### - [x] Task 25: Add Targeted Test Selection & Failure-Only Output Compression

* **Target File:** `yani_engine/core/task_executor.py`, `tests/test_execute_bash_cleanup.py`, `tests/test_token_bleed.py`
* **Location:** Sandbox test runner and stdout capture in `task_executor.py`; compression assertions in existing tests
* **Required Action:** Run `git diff --name-only HEAD | codegraph affected --stdin --quiet` to select affected test files (capturing both staged and unstaged edits), falling back to targeted module tests when empty/unavailable. Compress `pytest`/`ruff` stdout deterministically to `PASS: <N> passed in <T>s` or failing test names + minimal assertion tracebacks, offloading full stdout to `.yani/evidence/`.
* **Definition of Done (DoD):** Staged edits trigger affected-test selection, passing test runs emit ≤120 chars to worker context, and full logs are retrievable via `.yani/evidence/`.
* **Validation Method:** `docker run --rm --network=none yani-test pytest tests/test_execute_bash_cleanup.py tests/test_token_bleed.py -v`

### - [x] Task 26: Emit Token/Cache Telemetry & Surface Per-Wave Metrics in Report

* **Target File:** `yani_engine/core/telemetry.py`, `skills/report/INSTRUCTIONS.md`, `tests/test_telemetry.py`
* **Location:** Metric collectors in `telemetry.py`; report template in `skills/report/INSTRUCTIONS.md`; telemetry assertions in `tests/test_telemetry.py`
* **Required Action:** Register `yani.tokens.{input,output,cache_read,cache_write,schema_per_turn}` and `yani.cache.hit_ratio = cache_read / max(input + cache_read, 1)` in `telemetry.py`, and add per-wave token and cache-hit reporting columns to `skills/report/INSTRUCTIONS.md`.
* **Definition of Done (DoD):** All 6 metrics record per wave and `test_telemetry.py` verifies `cache.hit_ratio` calculation and zero-division safety.
* **Validation Method:** `docker run --rm --network=none yani-test pytest tests/test_telemetry.py -v`

### - [x] Task 27: Add `mechanical_rewrite` Wave Type via `ast-grep-py`

* **Target File:** `pyproject.toml`, `requirements.txt`, `yani_engine/core/types.py`, `yani_engine/core/executor.py`, `yani_engine/core/_gate_core.py`, `skills/yani-skill/scripts/_gate_core.py`, `tests/test_refactoring.py`
* **Location:** Dependencies; Wave model in `types.py`; wave dispatcher in `executor.py`; `ast_grep_policy` runner in `_gate_core.py` (synced to parity copy)
* **Required Action:** Add pinned MIT-licensed `ast-grep-py` to `pyproject.toml` and `requirements.txt`. Add `wave_type: Literal["semantic_llm", "mechanical_rewrite"] = "semantic_llm"` to the Wave model in `types.py`. In `executor.py`, dispatch `mechanical_rewrite` waves to an `ast-grep-py` (`SgRoot`) pattern/rewrite runner executing inside the worktree with **0 LLM generation tokens**, then pass diffs through Diff-Gate and diagnostics. Add optional `shutil.which("sg")` policy-rule checking (`ast_grep_policy`) to `_gate_core.py` and re-sync `skills/yani-skill/scripts/_gate_core.py`.
* **Definition of Done (DoD):** Mechanical wave transforms target AST patterns across multiple files with zero LLM calls, triggers Diff-Gate, passes `check_deps_parity.py`, and keeps `_gate_core.py` parity SHA identical.
* **Validation Method:** `docker build -f Dockerfile.test -t yani-test . && docker run --rm --network=none yani-test sh -c "python3 scripts/check_deps_parity.py && pytest tests/test_refactoring.py tests/test_waves.py tests/test_parity_gate.py -v"`

---

# Phase 4: Zero-Trust MCP Supply Chain, Pinned Profiles & CI Verification

### (A) Architecture Diagnosis

Phase 4 eliminates floating `npx -y` host execution across `.mcp.json`, `claude-plugin/.mcp.json`, `gemini-extension.json`, `profiles/*.mcp.json`, and `.github/workflows/ci.yml`. Local servers are version-pinned, pre-baked into container images, and locked in `.mcp.hashes.json` per `(profile, server)` pair; heavy domain servers move into composable opt-in profiles; CI runs both schema-hash verification and `mcp-scan` poisoning checks; and the headless Linux Docker MCP Gateway (`~/.docker/cli-plugins/docker-mcp`) provides container isolation for engine hosts while keeping `claude-plugin/` Docker-free and keyless.

### (B) Risks and Errors (Bugs/Blockers)

* **Hash churn from floating versions:** Unpinned `npx -y` / `@latest` fires hash checks on every upstream release, causing maintainers to disable supply-chain gates.
* **Mechanism conflation:** `mcp-scan` outputs security/poisoning findings rather than raw `tools/list` schemas; schema hash checks must hash `tools/list` directly via `compute_tool_schema_hash(tools, env)`, while `mcp-scan` runs as a separate security check.
* **Remote HTTP vs air-gapped verification:** Remote `deepwiki` (`fail_open` HTTP) cannot be queried under `--network=none`; offline `--check-hashes` must scope strictly via `--local-only`, with remote verification running in online CI or at runtime connect.
* **GitHub MCP `--read-only` trap & schema bloat:** `GITHUB_READ_ONLY` env var silently fails unless exact truthy strings are passed, and loading all toolsets consumes ~15% of a 200k window; `profiles/ci.mcp.json` must use the `--read-only` CLI flag and `--toolsets=repos,pull_requests,actions`.
* **Playwright a11y token bleed:** Unbounded accessibility snapshots can exceed 100k tokens; `profiles/web.mcp.json` must pair `defer_loading: true` with 1,600-char envelopes and `.yani/evidence/` offloading.
* **Breaking keyless `claude-plugin`:** Adding Docker Gateway to `claude-plugin/.mcp.json` imposes Docker on zero-Docker lite users.

### (C) Execution Action Plan

### - [x] Task 28: Pin All Host Configs & Author Composable `profiles/*.mcp.json` (C2)

* **Target File:** `.mcp.json`, `claude-plugin/.mcp.json`, `gemini-extension.json`, `profiles/{security,ci,web,observability,enterprise,data}.mcp.json`
* **Location:** `mcpServers` blocks in all three host configs; six new profile files
* **Required Action:** Replace all `-y`/`@latest` specs with exact pinned semvers (invoking pre-baked binaries directly in container configs and `--package=@pkg@PINNED` on host configs), preserve the unified `codegraph.env` block from Task 5, and add zero-auth remote `deepwiki` (`https://mcp.deepwiki.com/mcp`). Create opt-in profiles: `ci` (Dockerized `github-mcp-server` with `--read-only` CLI flag, `--toolsets=repos,pull_requests,actions`, `defer_loading: true`), `web` (containerized `playwright-mcp`, `defer_loading: true`), `security` (`socket`, `trivy-mcp`), `observability` (`mcp-grafana`), `enterprise` (`sonarqube-mcp-server`), and `data` (`--readonly` DB MCP). Keep `claude-plugin/.mcp.json` Docker-free and keyless.
* **Definition of Done (DoD):** Zero `-y`/`@latest` strings across all host configs and profiles, `ci` uses the `--read-only` CLI flag, and `claude-plugin/.mcp.json` has zero Docker references. *(Engine runtime pinned connector parity finalized in T36–T40.)*
* **Validation Method:** `docker run --rm --network=none yani-test sh -c "python3 scripts/build_claude_bundle.py --check && pytest tests/test_mcp_circuit.py tests/test_repo_hygiene_and_docs.py -v"`

### - [x] Task 29: Implement `verify_mcp_hashes.py` & Regenerate Lockfile

* **Target File:** `scripts/verify_mcp_hashes.py`, `.mcp.hashes.json`
* **Location:** New verification script; updated lockfile
* **Required Action:** Implement `scripts/verify_mcp_hashes.py` with: (1) `--check-pins` rejecting `-y`, `@latest`, or unpinned specs across `.mcp.json`, `claude-plugin/.mcp.json`, `gemini-extension.json`, and `profiles/*.mcp.json`; and (2) `--check-hashes` (supporting `--local-only` for air-gapped stdio verification vs full online CI) re-computing `compute_tool_schema_hash(tools, env)` against `.mcp.hashes.json` without parsing `mcp-scan` output as a schema source. Regenerate `.mcp.hashes.json` via `scripts/pin_mcp_hashes.py --local-only` inside `yani-test`.
* **Definition of Done (DoD):** Script exits non-zero on unpinned specs or any schema hash drift, and `--check-pins` + `--check-hashes --local-only` pass under `--network=none`.
* **Validation Method:** `docker run --rm --network=none yani-test sh -c "python3 scripts/verify_mcp_hashes.py --check-pins .mcp.json claude-plugin/.mcp.json gemini-extension.json profiles/*.mcp.json && python3 scripts/verify_mcp_hashes.py --check-hashes --local-only"`

### - [x] Task 30: Add CI Supply-Chain Job & Measured Schema Budget Gate

* **Target File:** `.github/workflows/ci.yml`, `policies/yani-safety.toml`, `tests/test_token_bleed.py`
* **Location:** New `mcp-supply-chain` job in `.github/workflows/ci.yml`; measured cap in `policies/yani-safety.toml`; assertions in existing `tests/test_token_bleed.py`
* **Required Action:** Add `mcp-supply-chain` to `.github/workflows/ci.yml` running: (1) `verify_mcp_hashes.py --check-pins` and `--check-hashes`; and (2) pinned `mcp-scan` poisoning scan (as an independent security step after verifying its CLI flags). In `tests/test_token_bleed.py`, measure actual default-profile tool-schema tokens, record `default_profile_schema_max_tokens = ceil(measured * 1.1)` in `policies/yani-safety.toml`, and assert default schema tokens ≤ cap, lite script stdout ≤ 1,200 chars, deterministic tool sort stability, and golden-scenario p95 token drift ≤ 10%.
* **Definition of Done (DoD):** CI fails closed on unpinned specs, hash drift, poisoning flags, measured schema overflow, or oversized lite stdout.
* **Validation Method:** `docker run --rm --network=none yani-test pytest tests/test_token_bleed.py tests/test_mcp_policy.py -v`

### - [x] Task 31: Add Headless Docker MCP Gateway Profile & Update Architecture Docs

* **Target File:** `profiles/gateway.mcp.json`, `docs/02-configuration.md`, `docs/05-architecture.md`
* **Location:** New `profiles/gateway.mcp.json`; MCP isolation section in `docs/02-configuration.md`; Four-Plane topology section in existing `docs/05-architecture.md`
* **Required Action:** Add `profiles/gateway.mcp.json` routing local servers through `docker mcp gateway run` with CPU/memory caps. Document headless Linux installation (`~/.docker/cli-plugins/docker-mcp` without Docker Desktop) in `docs/02-configuration.md`, and extend `docs/05-architecture.md` with the Four-Plane architecture and the explicit Docker-free guarantee for `claude-plugin/`.
* **Definition of Done (DoD):** Gateway profile and docs specify headless Linux install, container resource limits, and plugin Docker exclusion, and doc hygiene/frontmatter tests pass.
* **Validation Method:** `docker run --rm --network=none yani-test pytest tests/test_repo_hygiene_and_docs.py tests/test_frontmatter_lint.py -v`

---

# Phase 5: `yani-mcp` FastMCP Read/Verify Facade & Authz-Hardened Gated Execute

### (A) Architecture Diagnosis

Phase 5 exposes `yani_engine/mcp_server.py` (FastMCP) on top of the modules hardened in Phases 0–4 (`core/planner.py`, `skills/yani-skill/scripts/validate_plan.py`, `core/_gate_core.py`, `core/_journal_core.py`, `core/locks.py`, `core/sandbox.py`). Four read/verify tools are exposed by default (`yani_blast_radius`, `yani_validate_plan`, `yani_diff_audit`, `yani_journal_status`), with a fifth opt-in tool (`yani_gated_execute`) executing mutations server-side through sandbox + Plane-C gates + diagnostics + Diff-Gate. Hooks (`hooks/hooks.json`) remain the mandatory enforcement layer on hosts controlled by `yani`, while `yani-mcp` makes containment queryable and safely rentable to external MCP hosts.

### (B) Risks and Errors (Bugs/Blockers)

* **RCE via `yani_gated_execute`:** Exposing server-side execution without workspace allowlisting, bearer authn, and per-client quotas creates a remote code execution surface.
* **Network exposure & symlink escape:** Binding `0.0.0.0` or validating `workspace_path` without `Path.resolve()` permits traversal outside allowlisted roots via symlinks or `..`.
* **Unix socket permission race:** Calling `chmod 0600` *after* `bind()` leaves a brief window where the socket is world-accessible; `os.umask(0o077)` must run *before* bind.
* **Cross-workspace journal/lock contention:** Sharing one journal or lock across multiple registered workspaces corrupts checkpoints and causes split-brain resumes.
* **Facade host toolchain gap:** Running `yani_diff_audit` on a host lacking Plane-C CLIs returns `skipped_missing_tool` and blocks every audit unless routed through the sandbox image or validated at startup.
* **Client context bloat:** Returning unbounded responses from facade tools defeats Plane T inside client hosts.

### (C) Execution Action Plan

### - [x] Task 32: Implement Transport Guard, `AuthzMiddleware` & Transport/Authz Tests

* **Target File:** `yani_engine/mcp_server.py`, `pyproject.toml`, `requirements.txt`, `tests/test_mcp_server.py`
* **Location:** New `mcp_server.py` startup & middleware; pinned `fastmcp` in dependency files; new `tests/test_mcp_server.py` (`test_transport_*`, `test_authz_*`)
* **Required Action:** Add pinned `fastmcp` to `pyproject.toml` and `requirements.txt`. Implement startup validation refusing (`sys.exit(1)`) any bind other than a Unix domain socket (`~/.yani/mcp.sock`) or `127.0.0.1`; call `os.umask(0o077)` *before* socket bind and assert mode `0600`. Implement `AuthzMiddleware`: `Path(workspace).resolve()` strict containment in `workspace_allowlist`; constant-time `hmac.compare_digest` bearer authn; sliding-window RPM (`30`) and hourly token (`250000`) quotas; per-workspace locks (`core/locks.py`) and `<resolved_workspace>/.yani/journal.jsonl` isolation. Create `tests/test_mcp_server.py` with `test_transport_*` (`0.0.0.0` refusal, `0600` mode) and `test_authz_*` (symlink/`..` rejection, bad token, RPM/token quota exhaustion) tests.
* **Definition of Done (DoD):** `0.0.0.0` aborts startup, socket mode is `0600` with no race window, traversal/quota/authz tests pass, and `check_deps_parity.py` succeeds.
* **Validation Method:** `docker build -f Dockerfile.test -t yani-test . && docker run --rm --network=none yani-test sh -c "python3 scripts/check_deps_parity.py && pytest tests/test_mcp_server.py -k 'transport or authz' -v"`

### - [x] Task 33: Register Facade Tools, Sandbox-Routed Audit, CLI Entrypoint & Tool Tests

* **Target File:** `yani_engine/mcp_server.py`, `yani_engine/cli/main.py`, `tests/test_mcp_server.py`
* **Location:** Tool registrations in `mcp_server.py`; `serve-mcp` subcommand in `cli/main.py`; append `test_tools_*` cases to `tests/test_mcp_server.py`
* **Required Action:** Register the 4 default read-only tools: `yani_blast_radius` (≤800 chars), `yani_validate_plan`, `yani_diff_audit` (≤1,200 chars via `format_bounded_digest()`, executing Plane-C gates inside the sandbox image or failing fast at startup if required host CLIs are missing), and `yani_journal_status`. Register `yani_gated_execute` strictly when `fastmcp_server.expose_gated_execute = true`, routing mutations through `core/sandbox.py`, Plane-C gates, Phase 2 diagnostics, and server-side Diff-Gate. Add `yani serve-mcp` to `yani_engine/cli/main.py`. Add `test_tools_*` tests verifying 4-tool default vs 5-tool opt-in count, total schema ≤1,200 tokens, startup toolchain check, and output caps.
* **Definition of Done (DoD):** Default exposes exactly 4 tools, opt-in exposes 5, total facade schema ≤1,200 tokens, and toolchain-less hosts fail fast at startup.
* **Validation Method:** `docker run --rm --network=none yani-test pytest tests/test_mcp_server.py -k tools -v`

### - [x] Task 34: Complete Concurrency, Isolation & Gated-Execute Security Suite

* **Target File:** `tests/test_mcp_server.py`
* **Location:** Append concurrency and end-to-end security tests to `tests/test_mcp_server.py`
* **Required Action:** Add tests asserting: (1) concurrent requests against two allowlisted workspaces write isolated `<workspace>/.yani/journal.jsonl` files with zero lock/state cross-contamination; (2) `yani_gated_execute` is uncallable when `expose_gated_execute = false`; (3) `yani_gated_execute` blocks and leaves workspace clean when any Plane-C gate fails; (4) every facade tool caps emitted payloads to ≤1,200 chars.
* **Definition of Done (DoD):** All security, isolation, and payload-cap assertions pass under `--network=none` with zero skipped cases.
* **Validation Method:** `docker run --rm --network=none yani-test pytest tests/test_mcp_server.py -v`

### - [x] Task 35: Finalize Documentation, Release Parity & Full-Suite Gate

* **Target File:** `README.md`, `ROADMAP.md`, `claude-plugin/` (via `scripts/build_claude_bundle.py`)
* **Location:** Architecture/feature tables in `README.md` and `ROADMAP.md`; bundle sync
* **Required Action:** Document the Four-Plane topology, 4-state `GateStatus` policy, Plane-T token/cache budgets, and `yani-mcp` authz model in `README.md`; mark delivered Phase 2/3 items in `ROADMAP.md`; rebuild `claude-plugin/` via `scripts/build_claude_bundle.py` and execute the complete container verification gate.
* **Definition of Done (DoD):** Full repository pytest suite passes inside `Dockerfile.test`, `ruff check .` is clean, `check_deps_parity.py` passes, and `build_claude_bundle.py --check` exits 0.
* **Validation Method:** `docker build -f Dockerfile.test -t yani-test . && docker run --rm --network=none yani-test sh -c "python3 scripts/check_deps_parity.py && python3 scripts/build_claude_bundle.py --check && ruff check . && pytest -v"`

---

# Phase 5 Remediation & Release Hardening (`T36–T51`)

Engine-runtime Plane-B parity, fail-closed circuit/pin enforcement, static CI supply-chain scanning, `.gitleaks.toml` / `_gate_core.py` `.yani` scoping, lockfile synchronization (`uv.lock`), session-scoped quota tests, QA micro-task closures (`M-01`..`M-05`), and v1.0.1 bundle verification (completed via `R-01`..`R-06` and `M-01`..`M-05` before merge to `main`):

- **Engine Plane-B & Breakers (T36–T41):** `connect_mcp` delegates `codegraph` + `mcp_language_server` to `connect_plane_b_sessions` with pinned `context7@4.9.7`, enforces per-call `PersistentCircuitBreaker` checks and unified `fail_closed` timeouts in both `invoke_mcp_tool` and `mcp_wrapper`, pins `WavePlanner._get_file_impact`, locks `lsp:mcp_language_server` in `.mcp.hashes.json` without `require_lockfile_pin=False` or bare-server hash fallbacks.
- **Plane-C & CI Hygiene (T42–T45, T60 Deviation Note):** `.gitleaks.toml` and `_gate_core.py` exclude `.yani`/`.git` before evidence offload (3-way parity synced). **T43/R-04 deviation (recorded in [ADR-004](../adrs/ADR-004-four-plane-mcp-and-token-budgets.md)):** CI intentionally uses the static zero-execution `scripts/verify_mcp_hashes.py --scan-poisoning` walker **instead of** third-party `mcp-scan` / `snyk-agent-scan --dangerously-run-mcp-servers` to eliminate unvetted server execution, avoid extra external scanner dependencies, and keep offline determinism with fail-closed non-zero exit. CI also installs live LSP pin deps (`mcp-language-server@v0.1.1`, `basedpyright==1.40.2`) and runs `uv lock --check`; `docs/02-configuration.md` and `README.md` document the `stdio` (`tools/list` local trusted) vs HTTP (`on_request` gated) authz boundary.
- **DOC-01 README & ADR Reconciliation (`T52–T61`):** Reconciled `README.md` with the v1.0.1 runtime (`339` tests, `|AST ∪ LSP|` consensus on `SymbolRef`, pinned/which MCP + per-call circuit breakers, all 11 `telemetry.py` metrics, Supply-Chain & Plane-C pillars, `yani serve-mcp` quickstart, architecture graph, `v1.0.1` badge, ADR-004 & Accepted Risks links) and codified the `--scan-poisoning` deviation contract in `ADR-004` + `tests/test_adr_contracts.py`.
- **Release & Offline Container Gate (T46–T47):** Synchronized 5-manifest version SSOT (`1.0.1`), `uv.lock`, `ROADMAP.md`, `claude-plugin/` bundle, and rebuilt offline `Dockerfile.test` gate (`uv lock --check --offline`, parity, bundle, frontmatter, pins, poisoning, plugin validate, `ruff check .`, `pytest -v`).
- **QA Audit Micro-Tasks (T48–T51):**
  - **T48 (`M-01`):** `WavePlanner.compute_consensus_blast_radius` (`yani_engine/core/planner.py`) raises `DependencyGraphError` fail-closed when `codegraph` is policy-enabled and absent, or sets explicit `ast_degraded=True` flag when policy-disabled.
  - **T49 (`M-02`, downgraded to regression assertion):** Confirmed `sandbox.py` `execute_bash` already wraps `shutil.copytree` inside `asyncio.to_thread(...)`; locked with `test_execute_bash_ephemeral_copytree_does_not_block_async_event_loop` (`tests/test_sandbox_worktree_resilience.py`).
  - **T50 (`M-03`):** Unified `gitleaks_mode="dir"` across `_default_sandbox_audit`, `yani_diff_audit`, and `yani_gated_execute` (`yani_engine/mcp_server.py`) with verdict-parity coverage.
  - **T51 (`M-04`):** Guarded `McpPolicyGuard.bound_output` (`yani_engine/core/mcp_policy.py`) sub-marker budget limits (`limit < len(marker)`) using a bounded JSON fallback ladder (`{"truncated":true}`, `{"t":1}`, `{}`, `""`) without slicing `artifact_ref`.

### Accepted Risks (Documented Under T46)

- **`estimate_tokens` Heuristic Approximation (`yani_engine/core/mcp_authz.py`):** Uses deterministic `max(1, (len(text) + 3) // 4)` character-ratio accounting (`0` for empty strings) rather than invoking a model-specific tokenizer, preserving offline zero-dependency predictability for schema budgets and hourly token quotas.
- **Narrow Symlink TOCTOU Window (`yani_engine/mcp_server.py` / `mcp_authz.py`):** `resolve_allowed_workspace` and `_resolve_contained_path` validate resolved path containment prior to file open/write; a sub-millisecond local symlink race within an already allowlisted trusted workspace is accepted within the local-facade threat model while subprocess/container execution stays sandbox-isolated.
- **Ephemeral Command-Mutation Discard Semantics (`yani_engine/core/sandbox.py` / `mcp_server.py`):** In `yani_gated_execute`, explicit `target_file` mutations apply atomically with rollback support against the workspace while optional `execute_bash` verification commands run inside an ephemeral `.yani/ephemeral_<hex>` copy (`--network=none`) whose command side-effects are intentionally discarded rather than back-propagated.
