---
name: status
description: Display the current yani-engine Task Registry, session summary, budget consumption, and CodeGraph health.
---

# status — yani-engine Session Status

Resolve `<skill_dir>` as the directory containing this `SKILL.md`.

## Mode 1: Python Orchestrator Proxy (Preferred when installed)

Detect the `yani-engine` entrypoint in order and execute it:
1. If `command -v yani >/dev/null 2>&1`: run `yani status <args>`
2. Else if `./run_yani.sh` exists in workspace: run `bash ./run_yani.sh status <args>`
3. Else if `"$HOME/.gemini/config/plugins/yani-engine/run_yani.sh"` exists: run `bash "$HOME/.gemini/config/plugins/yani-engine/run_yani.sh" status <args>`

Wait for completion and relay output verbatim.

## Mode 2: Native Host Fallback (`<skill_dir>/INSTRUCTIONS.md`)

If neither `yani` nor `run_yani.sh` is available in this environment:
1. Read `<skill_dir>/INSTRUCTIONS.md` and inspect `memory.md` (and `plan.json` if present) using native read tools.
2. Report Task Registry counts, active/blocked tasks, budget config, and CodeGraph availability without mutating workspace files.
