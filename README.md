# 🐩 yani-engine

**The Production-Grade Safety Harness for Autonomous AI Coding Agents.**

[![Tests](https://img.shields.io/badge/tests-203%20passed-success.svg)](tests/)
[![Python](https://img.shields.io/badge/python-%3E%3D3.11-blue.svg)](pyproject.toml)
[![Sandbox](https://img.shields.io/badge/sandbox-Zero--Trust%20Docker-orange.svg)](Dockerfile)
[![Observability](https://img.shields.io/badge/telemetry-OpenTelemetry%20%7C%20OTLP-purple.svg)](yani_engine/core/telemetry.py)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)

---

## 🎯 The 5-Second Hook: Deterministic Containment

Autonomous AI coding agents fail not from lack of capability, but from lack of **containment**. When an unconstrained LLM attempts a wide refactor, it risks cascading regressions, silent token bleed, and untracked filesystem mutations.

**`yani-engine` wraps non-deterministic LLMs in deterministic, enterprise-grade guardrails:**

![yani-engine Hero Demo](assets/yani-engine-demo.gif)

> **In the demo above:** `yani-engine` intercepts a wide refactor, queries CodeGraph to measure the symbol call tree, detects an unsafe blast radius (42 symbols > 20 limit), activates a **Fail-Closed** block, autonomously decomposes the mutation into atomic waves, and pauses for human Diff-Gate authorization.

---

## ⚡ Enterprise Containment vs Unbounded Agents

| Risk Vector | Unbounded Agent Frameworks | `yani-engine` Deterministic Harness |
| :--- | :--- | :--- |
| **Blast Radius** | Unchecked multi-file edits risk cascading repo breakage | **Hard AST Limit ( $\le 20$ symbols)** via CodeGraph reference trees |
| **Execution Safety** | Executes code directly on host machine | **Zero-Trust Docker Sandbox** isolated in ephemeral Git worktrees |
| **Review & Rollback** | Commits directly or leaves dirty working trees | **Interactive Diff-Gate** with shadow copies & 1-click rollback |
| **Process Resilience** | Hanging external tools deadlock agent loops | **Stateful Circuit Breakers** with fail-closed timeouts (5s) |
| **Token Consumption** | Giant error dumps cause runaway token bleed | **Pydantic Bouncers** capping error envelopes to $\le 1600$ chars |
| **State Integrity** | Fragile string regex clobbers task state | **AST DOM Manipulation (`markdown-it-py`)** with `MultiLoopAsyncLock` |

---

## 🚀 60-Second Quickstart

`yani-engine` runs **Standalone via CLI** or natively across **3 AI coding hosts**: **Antigravity (`agy`)**, **Gemini CLI**, and **Claude Code** (via isolated Ruta B bundle).

### 1. Standalone CLI (Gemini, Anthropic Claude, or Local Ollama/vLLM)

```bash
# Clone & install in isolated virtual environment
git clone https://github.com/emmanuelol/yani-engine.git
cd yani-engine
uv venv .venv && source .venv/bin/activate
uv pip install -e .

# Build the Zero-Trust Sandbox Base Image
docker build -t yani-base:latest .

# Configure API Key (Gemini OR Anthropic)
export GEMINI_API_KEY="your-gemini-api-key"
# Or use Anthropic Claude:
export YANI_PROVIDER="anthropic"
export ANTHROPIC_API_KEY="your-anthropic-api-key"

# Run your first safe refactor
yani start "Refactor auth middleware to validate JWT expiry"
yani execute
```

### 2. Multi-Host Installer (`agy`, Gemini CLI, Claude Code, Docker Test)

```bash
# Antigravity (agy) global plugin (default)
./install.sh --agy

# Gemini CLI Extension (manifests, hooks, policies, skills, agnes subagent)
./install.sh --gemini-extension

# Gemini CLI portable skills only (no global hooks/MCPs)
./install.sh --gemini-skill-only

# Claude Code isolated Ruta B plugin bundle (zero symlinks)
./install.sh --claude-plugin

# Full containerized test & multi-host validation suite (Dockerfile.test)
./install.sh --docker-test
```

### 3. Claude Code Plugin (Keyless — No Python Engine or API Key Required)

The isolated `claude-plugin/` bundle intentionally omits the Python engine. Without `yani` in `PATH`, proxy skills automatically fall back to their native `<skill_dir>/INSTRUCTIONS.md`, and Claude Code's own session auth/subscription drives execution under deterministic `hook_bridge.py` containment (`YANI_ENFORCEMENT=block|warn|off`, scoped to workspaces with `.yani/`, `memory.md`, or `plan.json` markers). **No `ANTHROPIC_API_KEY` is required.**

```text
/plugin marketplace add emmanuelol/yani-engine
/plugin install yani-engine@yani-engine-marketplace
```

---

## 🛡️ Core Safety & Containment Pillars

### 1. AST Blast-Radius Analysis (CodeGraph)
```mermaid
flowchart LR
    A["Target File / Symbol"] -->|"Query AST Bounds"| B["CodeGraph Indexer"]
    B -->|"Build Call Graph"| C{"Calculate Blast Radius"}
    C -->|"Affected Symbols <= 20"| D["✅ Approve Staged Mutation"]
    C -->|"Affected Symbols > 20"| E["❌ Hard Block: Blast Radius Exceeded"]
    C -->|"Timeout / Failure"| F["🚫 Fail-Closed: Operation Blocked"]
```
* Queries Abstract Syntax Tree call graphs before touching code.
* **20-Symbol Cap**: If a proposed change cascades to $>20$ external symbols, the mutation is blocked and forced into atomic wave decomposition.
* **Fail-Closed Ceiling**: If graph indexing times out (5-second hard ceiling), mutations are rejected.

### 2. Zero-Trust Sandbox (Git Worktree Isolation)
* Sub-agents execute testing and bash operations inside isolated Docker containers (`yani-base:latest`).
* Mounted to ephemeral Git Worktrees (`.yani/shadow_{worker_id}`) leveraging Git's internal object store for instantaneous zero-disk-bloat provisioning.

### 3. Interactive Diff-Gate & Instant Rollback
* Changes are staged to `.tmp` files while originals are snapshotted in `.yani/rollbacks/{task_id}/`.
* Visual before/after diff presented via VS Code or terminal-native `rich` UI.
* Rejecting a change immediately restores the pristine original without side effects.

### 4. Stateful MCP Circuit Breakers
* External subprocesses (`npx` codegraph, context7) are protected by a stateful `PersistentCircuitBreaker`.
* Fast-fails after 3 consecutive errors to prevent event loop starvation; probes in `HALF-OPEN` state for automatic recovery.

### 5. Pydantic Tool Bouncers & Token Guardrails
* State mutations (`update_task_registry_row`, `register_task_batch`) validate payloads against strict Pydantic schemas before acquiring memory mutexes.
* Malformed LLM error dumps are strictly capped at $\le 1600$ characters with a `[TRUNCATED]` warning, eliminating token-bleed death spirals.

---

## ⚖️ Strategic Architectural Tradeoffs

Senior engineering leadership is defined by conscious tradeoffs:

* **[ADR-001: Markdown AST DOM (`memory.md`) Over SQLite](docs/adrs/ADR-001-memory-md-over-sqlite.md)**: We deliberately chose a Markdown AST DOM (`markdown-it-py`) over an embedded SQLite database. This guarantees human-readability, git-trackability of all agent decisions, and zero external DB dependencies, while mitigating concurrency risks via `MultiLoopAsyncLock` and atomic disk flushes.
* **[ADR-002: Multi-Host Extension & Hook Contracts (Ruta B)](docs/adrs/ADR-002-multi-host-contracts.md)**: Empirically validated 3-host topology (`agy` + Gemini CLI + Claude Code) using an isolated real-copy `claude-plugin/` bundle (zero symlinks) built and checked deterministically via `scripts/build_claude_bundle.py`, with a stdlib-only `hook_bridge.py` enforcing `plan.json` and diff gates.
* **[ADR-003: Durable Session Journal & Cross-Host Resume](docs/adrs/ADR-003-durable-session-journal.md)**: Shared, crash-safe local execution journal in `.yani/journal/` (`schema_version: 1`, cooperative `.lock`, selective `fsync`, secret redaction, `0o700`/`0o600` permissions, 50 MB LRU blob cap) supporting cross-host pause/resume (`yani pause` / `yani resume` and `/yani-skill` `save_plan.py` / `resume_session.py`) while preserving `memory.md` as Task Registry SSOT.
* **Vendor Tiering (Brain vs Hands)**: Heavy architectural refactors (`large` effort) route to cloud models (Gemini Pro or Anthropic Claude Sonnet via `YANI_PROVIDER=anthropic`), while small tasks route to fast/local models (Gemini Flash, Claude Haiku, or Ollama/vLLM) to conserve budget.
* **[ROADMAP.md](ROADMAP.md)**: Detailed phase milestones spanning local containment, enterprise OTel visualizers, and distributed multi-agent mesh.

---

## 💡 Dual Execution Modes

| Feature | `yani-engine` (Full Enterprise Harness) | `yani-skill` (Lite Fast-Path) |
| :--- | :--- | :--- |
| **Execution** | Autonomous multi-agent background waves | Single-turn, interactive developer pairing |
| **Sandbox** | Zero-trust Docker container (`yani-base:latest`) | Native workspace branch (`yani/T-XX`) |
| **State** | Persistent `memory.md` DOM state & checkpoints | Transient branch isolation & `plan.json` |
| **Safety Gate** | CodeGraph AST impact + Diff-Gate | Historical git co-change + Diff-Audit |
| **Command** | `/yani-engine start`, `/yani-engine execute` | `/yani-skill implement "..."` |
| **Best For** | Massive repo refactors & background tasks | Daily feature development & quick bug fixes |

---

## 🏗️ System Architecture & Concurrency

```mermaid
graph TD
    CLI["yani_engine/cli/main.py"] -->|"Hydrates Config"| CFG["yani_engine/core/config.py"]
    CLI -->|"Dispatches"| ORC["yani_engine/core/orchestrator.py"]
    
    ORC -->|"Distributed Spans"| TEL["yani_engine/core/telemetry.py"]
    ORC -->|"Command Handlers"| CMD["yani_engine/commands/"]
    ORC -->|"Wave & Task Execution"| EXE["yani_engine/core/executor.py"]
    
    EXE -->|"Agent Loop & Backoff"| AGT["yani_engine/core/agent_loop.py"]
    EXE -->|"Git Worktree Sandbox"| SB["yani_engine/core/sandbox.py"]
    
    ORC -->|"Multi-Loop Async Mutex"| LCK["yani_engine/core/locks.py"]
    ORC -->|"Pydantic Bouncer & AST DOM"| ST["yani_engine/core/state.py"]
    ORC -->|"Semantic Wave Planning"| PL["yani_engine/core/planner.py"]
    
    ORC -->|"Resilient Circuit Breaker"| MCP["CodeGraph & Context7"]
    ORC -->|"Provider Interface"| LLM["yani_engine/core/llm_provider.py"]
    
    LLM --> Gemini["GeminiProvider"]
    LLM --> Anthropic["AnthropicProvider"]
    LLM --> Local["LocalProvider (Ollama/vLLM)"]
    LLM --> Agy["AntigravityProvider"]
```

```mermaid
sequenceDiagram
    autonumber
    participant Worker as "Parallel Worker"
    participant Orchestrator as "LLMOrchestrator"
    participant MultiLoopLock as "MultiLoopAsyncLock"
    participant State as "state.py (_TASK_CACHE)"
    participant FileLock as "_FILE_LOCK (ThreadPool)"
    participant Memory as "memory.md"

    Worker->>Orchestrator: execute_task(T-001)
    Orchestrator->>MultiLoopLock: async with _MEMORY_MUTEX
    MultiLoopLock-->>Orchestrator: Loop-Safe Lock Acquired
    Orchestrator->>State: update_task_registry_row("in_progress")
    State-->>Orchestrator: Cached in RAM
    Orchestrator->>Worker: Dispatch LLM Tool Loop
    Worker->>Orchestrator: Task Execution Finished
    Orchestrator->>State: flush_task_registry()
    State->>FileLock: asyncio.to_thread(_FILE_LOCK)
    FileLock->>Memory: Atomic os.replace(tmp, "memory.md")
    FileLock-->>State: Disk Flush Complete
```

---

## 📊 OpenTelemetry & Observability

* **Distributed Spans (`@trace_async_step` & `trace_span`)**: Structured spans for CLI commands (`command.execute`), parallel waves (`wave.execute`), individual worker tasks (`wave.worker_task`), and MCP tool executions (`mcp.call_tool`).
* **Real-Time Metrics**:
  * `yani_engine_llm_tokens_total`: Prompt, completion, and cached tokens per model.
  * `yani_engine_llm_latency_seconds`: Vendor round-trip latency histogram.
  * `yani_engine_mcp_tool_duration_seconds`: MCP tool execution latency.
  * `yani_engine_circuit_breaker_events_total`: Metric tracking trips and resets.
* **OTLP / Structlog Export**: Export directly to Jaeger, Grafana Tempo, or Honeycomb via `--otlp-endpoint`.

---

## 🔄 Command Summary

* **/yani-engine start**: Ingests requirements, evaluates AST blast radius, and maps an atomic task plan.
* **/yani-engine execute**: Dispatches tasks in parallel waves through the Docker sandbox.
* **/yani-engine iterate**: Refines existing plans based on new user requirements.
* **/yani-engine audit**: Autonomous QA Harness loop testing completed tasks and generating fix tasks.
* **/yani-engine generate-demo**: Deterministic VHS + Docker demo generation for documentation.
* **/yani-engine resume**: Recovers interrupted or paused sessions from disk checkpoints and reconciles `.yani/journal/` with `memory.md` and live `git` drift (fail-closed on `git_drift` unless confirmed interactively or overridden with `--force`).
* **/yani-engine pause**: Pauses the active engine session (`yani pause --next-scope "..."`) and writes a durable handoff to `.yani/journal/`.
* **/yani-engine rollback**: Restores working tree from `.yani/rollbacks/` checkpoints.
* **/yani-engine report**: Summarizes CodeGraph impact, token usage, and completed waves.
* **/yani-engine update-docs**: Synchronizes repository documentation with codebase state.
* **/yani-engine status**: Displays task registry state and CodeGraph health.
* **/yani-engine serve-mcp (`yani serve-mcp`)**: Starts the `yani-mcp` FastMCP read/verify facade without requiring LLM API keys.
* **/yani-skill**: Lite Mode fast-path planner using historical git co-change and diff audits.

---

## 🧭 Four-Plane Governance, `GateStatus`, Plane-T & `yani-mcp`

Per [ADR-004](docs/adrs/ADR-004-four-plane-mcp-and-token-budgets.md), all execution is partitioned into four orthogonal planes governed by [policies/yani-safety.toml](policies/yani-safety.toml):

| Plane | Scope | Key Controls & Budgets |
| :--- | :--- | :--- |
| **Plane A** | Repo Knowledge & Docs | `context7`, `deepwiki` (`fail_open`, `allow_private_repo_queries = false`), pinned profiles + `.mcp.hashes.json` |
| **Plane B** | AST + LSP Consensus | `codegraph` + `mcp_language_server` (read-only 4-tool whitelist), `SymbolRef` union `<= 20` symbols, 1-hop/export-escalated diagnostics (`30000ms`) |
| **Plane C** | Deterministic Gates | Stdlib `_gate_core.py` (`gitleaks`, `semgrep`, `trivy`, `ast_grep_policy`), 4-state `GateStatus` (`passed`, `failed`, `skipped_missing_tool`, `skipped_policy`), bounded digest `<= 1200` chars |
| **Plane T** | Token & Cache Engine | Static byte-stable prefix, `1h` Brain cache TTL, `4096` Gemini min cache tokens, `8000` worker context max, `48000` wave input ceiling, `1200` lite stdout max, $O(1)$ fresh wave workers & `ast-grep-py` `mechanical_rewrite` |

### `yani-mcp` FastMCP Facade & `AuthzMiddleware`
* **Transport Guard**: Refuses (`sys.exit(1)`) any bind other than `stdio`, Unix domain socket (`~/.yani/mcp.sock`, `os.umask` before bind with `0600` mode), or `127.0.0.1`.
* **`AuthzMiddleware`**: Constant-time `hmac.compare_digest` bearer authentication, `Path.resolve()` strict containment in `workspace_allowlist`, sliding-window `30` RPM and `250000` hourly token quotas keyed by `<token_hash>:<mcp-session-id>` (or `<token_hash>` on `stdio`), per-workspace `MultiLoopAsyncLock`, and isolated `<resolved_workspace>/.yani/journal.jsonl` audit logs. Over local trusted `stdio`, `tools/list` is unauthenticated by design while `on_call_tool` enforces authz/containment; over HTTP/Unix transports, `on_request` gates all MCP methods.
* **Facade Surface**: Exposes 4 read/verify tools by default (`yani_blast_radius` `<= 800` chars, `yani_validate_plan`, `yani_diff_audit` `<= 1200` chars, `yani_journal_status`); `yani_gated_execute` is registered strictly when `fastmcp_server.expose_gated_execute = true` and rolls back mutations cleanly if any Plane-C gate or diagnostics sweep fails.

---

## 🧪 Verification & Test Suite

Run the full automated test suite (203 unit, integration, and chaos tests):

```bash
pytest tests/ -q
```

Documentation: [Installation](docs/01-installation.md) · [Configuration](docs/02-configuration.md) · [Use Guide](docs/03-use-guide.md) · [Workflow](docs/04-workflow.md) · [Architecture](docs/05-architecture.md) · [CONTRIBUTING.md](CONTRIBUTING.md)

---

## 👥 Authors

Created and maintained by:
* **Emmanuel** ([@emmanuelol](https://github.com/emmanuelol))
* **Carlos** ([@carlosaol](https://github.com/carlosaol))

---

## 📄 License

Licensed under the **[MIT License](LICENSE)**. Includes complete liability insulation for enterprise and open-source adoption.
