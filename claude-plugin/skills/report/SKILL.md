---
name: report
description: Generate the yani-engine improvement report summarizing before/after deltas, CodeGraph blast radius, and completed task evidence.
---

# report — yani-engine Improvement Report

Resolve `<skill_dir>` as the directory containing this `SKILL.md`.

## Mode 1: Python Orchestrator Proxy (Preferred when installed)

Detect the `yani-engine` entrypoint in order and execute it with the user's raw arguments:
1. If `command -v yani >/dev/null 2>&1`: run `yani report <args>`
2. Else if `./run_yani.sh` exists in workspace: run `bash ./run_yani.sh report <args>`
3. Else if `"$HOME/.gemini/config/plugins/yani-engine/run_yani.sh"` exists: run `bash "$HOME/.gemini/config/plugins/yani-engine/run_yani.sh" report <args>`

Wait for completion and relay output verbatim.

## Mode 2: Native Host Fallback (`<skill_dir>/INSTRUCTIONS.md`)

If neither `yani` nor `run_yani.sh` is available in this environment:
1. Read `<skill_dir>/INSTRUCTIONS.md` and inspect `memory.md` plus `git diff --stat`.
2. Generate the structured delta report with verifiable file paths and test outcomes.
