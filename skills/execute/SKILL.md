---
name: execute
description: Execute approved pending tasks from the yani-engine Task Registry in dependency waves with sandbox isolation and diff-gate review.
---

# execute — yani-engine Wave Execution

Resolve `<skill_dir>` as the directory containing this `SKILL.md`.

## Mode 1: Python Orchestrator Proxy (Preferred when installed)

Detect the `yani-engine` entrypoint in order and execute it with the user's raw arguments:
1. If `command -v yani >/dev/null 2>&1`: run `yani execute <args>`
2. Else if `./run_yani.sh` exists in workspace: run `bash ./run_yani.sh execute <args>`
3. Else if `"$HOME/.gemini/config/plugins/yani-engine/run_yani.sh"` exists: run `bash "$HOME/.gemini/config/plugins/yani-engine/run_yani.sh" execute <args>`

Wait for completion and relay output verbatim.

## Mode 2: Native Host Fallback (`<skill_dir>/INSTRUCTIONS.md`)

If neither `yani` nor `run_yani.sh` is available in this environment:
1. Read `<skill_dir>/INSTRUCTIONS.md` and execute pending tasks in topological dependency order using the host's native tools.
2. Check CodeGraph blast radius (`<= 20` symbols; explicit `rg` fallback if offline), run tests, and update `memory.md` status cleanly while preserving `Config` invariants.
3. Pause for human review before any commit.
