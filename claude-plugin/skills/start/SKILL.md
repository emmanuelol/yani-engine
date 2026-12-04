---
name: start
description: Start a new yani-engine improvement session with discovery, CodeGraph impact analysis, memory.md initialization, and atomic task registration.
---

# start — yani-engine Session Bootstrap

Resolve `<skill_dir>` as the directory containing this `SKILL.md`.

## Mode 1: Python Orchestrator Proxy (Preferred when installed)

Detect the `yani-engine` entrypoint in order and execute it with the user's raw prompt/arguments:
1. If `command -v yani >/dev/null 2>&1`: run `yani start "<user_prompt>"`
2. Else if `./run_yani.sh` exists in workspace: run `bash ./run_yani.sh start "<user_prompt>"`
3. Else if `"$HOME/.gemini/config/plugins/yani-engine/run_yani.sh"` exists: run `bash "$HOME/.gemini/config/plugins/yani-engine/run_yani.sh" start "<user_prompt>"`

Wait for completion and relay output verbatim. Do not improvise extra edits.

## Mode 2: Native Host Fallback (`<skill_dir>/INSTRUCTIONS.md`)

If neither `yani` nor `run_yani.sh` is available in this environment:
1. Read `<skill_dir>/INSTRUCTIONS.md` and follow its planning and initialization protocol natively using the host's file, shell, and MCP tools.
2. Preserve `memory.md` `Config` invariants (`budget_limit`, `budget_threshold_pct`).
3. Enforce the human approval latch: register pending tasks and **HALT** without executing them until the user approves.
