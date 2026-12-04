---
name: audit
description: Run the yani-engine QA Harness Loop to statically analyze, test, and audit tasks in awaiting-review state, queueing fix tasks on failure.
---

# audit — yani-engine QA Harness Loop

Resolve `<skill_dir>` as the directory containing this `SKILL.md`.

## Mode 1: Python Orchestrator Proxy (Preferred when installed)

Detect the `yani-engine` entrypoint in order and execute it with the user's raw arguments:
1. If `command -v yani >/dev/null 2>&1`: run `yani audit <args>`
2. Else if `./run_yani.sh` exists in workspace: run `bash ./run_yani.sh audit <args>`
3. Else if `"$HOME/.gemini/config/plugins/yani-engine/run_yani.sh"` exists: run `bash "$HOME/.gemini/config/plugins/yani-engine/run_yani.sh" audit <args>`

Wait for completion and relay output verbatim.

## Mode 2: Native Host Fallback (`<skill_dir>/INSTRUCTIONS.md`)

If neither `yani` nor `run_yani.sh` is available in this environment:
1. Read `<skill_dir>/INSTRUCTIONS.md` and audit each `awaiting-review` task in `memory.md` one by one.
2. Run static analysis (`ruff check`) and targeted `pytest` verification; mark passed tasks `completed` or register a non-cyclic `medium`/`large` fix task on failure.
3. Show raw verification outputs verbatim.
