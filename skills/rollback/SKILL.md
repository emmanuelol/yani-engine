---
name: rollback
description: Roll back yani-engine task changes to restore files from pre-task rollback snapshots (per-task, full, or session-boundary).
---

# rollback — yani-engine Snapshot Rollback

Resolve `<skill_dir>` as the directory containing this `SKILL.md`.

## Mode 1: Python Orchestrator Proxy (Preferred when installed)

Detect the `yani-engine` entrypoint in order and execute it with the user's raw arguments:
1. If `command -v yani >/dev/null 2>&1`: run `yani rollback <args>`
2. Else if `./run_yani.sh` exists in workspace: run `bash ./run_yani.sh rollback <args>`
3. Else if `"$HOME/.gemini/config/plugins/yani-engine/run_yani.sh"` exists: run `bash "$HOME/.gemini/config/plugins/yani-engine/run_yani.sh" rollback <args>`

Wait for completion and relay output verbatim.

## Mode 2: Native Host Fallback (`<skill_dir>/INSTRUCTIONS.md`)

If neither `yani` nor `run_yani.sh` is available in this environment:
1. Read `<skill_dir>/INSTRUCTIONS.md` and inspect `.yani/rollbacks/` and `memory.md`.
2. Confirm scope with the user before restoring snapshots and resetting task statuses to `pending`.
