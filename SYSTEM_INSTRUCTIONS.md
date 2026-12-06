# yani-engine Core Rules

## Project Marker Gating

Apply `yani-engine` / `yani-skill` harness state invariants (`memory.md`, `plan.json`, `lib/checkpoint-protocol.md`) **only** when the active workspace contains project markers (`memory.md`, `plan.json`, or `.yani/`) or when the user explicitly invokes a `yani-engine` / `yani-skill` command or skill. When loaded globally in an unrelated repository without markers or explicit activation, remain passive and do not assume or fabricate missing harness files.

## Core Execution Rules

1. **Python Execution Policy**: All Python work in `yani-engine` sessions MUST use `uv` and project-local `.venv/` virtual environments. Avoid global package installations.
2. **RTK Preference**: Whenever `rtk` (Rust Token Killer) is available in `PATH`, prefer `rtk` for repetitive git/test/shell commands to minimize token consumption. Never filter or alter raw JSON evidence from verification scripts.
3. **Atomic Operations**: Follow `lib/checkpoint-protocol.md` (orchestrator mode) or `plan.json` non-overlapping `files_touched` (skill mode) for all file changes.
4. **CodeGraph Integrity**: When CodeGraph MCP is active, run `codegraph_impact` before writing files and halt if impact > 20 symbols. If CodeGraph is offline, explicitly state the fallback and use `rg`/`grep`.
5. **Memory Integrity**: When rewriting `memory.md`, the `Config` section is an Absolute Invariant. Variables such as `budget_limit` and `budget_threshold_pct` must NEVER be compressed, abbreviated, or removed. The file must always pass strict validation.
6. **No Dependency Chasing**: Do not attempt to fix failing tests by endlessly installing missing packages (`uv pip install`). If a test fails due to environment issues, document it, fix logic if possible, and conclude rather than entering an infinite validation loop.
