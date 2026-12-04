---
name: iterate
description: Iterate on an active yani-engine session by evaluating new requirements, checking CodeGraph blast radius, and registering an atomic batch of up to 5 tasks.
---

# iterate — yani-engine Plan Iteration

Resolve `<skill_dir>` as the directory containing this `SKILL.md`.

## Mode 1: Python Orchestrator Proxy (Preferred when installed)

Detect the `yani-engine` entrypoint in order and execute it with the user's raw prompt/arguments:
1. If `command -v yani >/dev/null 2>&1`: run `yani iterate "<user_prompt>"`
2. Else if `./run_yani.sh` exists in workspace: run `bash ./run_yani.sh iterate "<user_prompt>"`
3. Else if `"$HOME/.gemini/config/plugins/yani-engine/run_yani.sh"` exists: run `bash "$HOME/.gemini/config/plugins/yani-engine/run_yani.sh" iterate "<user_prompt>"`

Wait for completion and relay output verbatim.

## Mode 2: Native Host Fallback (`<skill_dir>/INSTRUCTIONS.md`)

If neither `yani` nor `run_yani.sh` is available in this environment:
1. Read `<skill_dir>/INSTRUCTIONS.md` and execute the iteration protocol natively using the host's file, shell, and MCP tools.
2. Respect the 5-task atomic batch limit and `memory.md` `Config` invariants.
3. Propose the updated task plan and wait for human approval before execution.
