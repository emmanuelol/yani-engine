---
name: resume
description: Resume an interrupted yani-engine session from its last checkpoint after budget exhaustion, interruption, or host restart.
---

# resume — yani-engine Session Recovery

Resolve `<skill_dir>` as the directory containing this `SKILL.md`.

## Mode 1: Python Orchestrator Proxy (Preferred when installed)

Detect the `yani-engine` entrypoint in order and execute it with the user's raw arguments:
1. If `command -v yani >/dev/null 2>&1`: run `yani resume <args>`
2. Else if `./run_yani.sh` exists in workspace: run `bash ./run_yani.sh resume <args>`
3. Else if `"$HOME/.gemini/config/plugins/yani-engine/run_yani.sh"` exists: run `bash "$HOME/.gemini/config/plugins/yani-engine/run_yani.sh" resume <args>`

Wait for completion and relay output verbatim.

## Mode 2: Native Host Fallback (`<skill_dir>/INSTRUCTIONS.md`)

If neither `yani` nor `run_yani.sh` is available in this environment:
1. Read `<skill_dir>/INSTRUCTIONS.md`, inspect `memory.md` (`in_progress` / `interrupted` rows and `Session Handoff Summary`), and ask the user whether to resume (`R`) or defer (`S`) interrupted tasks.
2. Preserve `memory.md` `Config` invariants during recovery.
