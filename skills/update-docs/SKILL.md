---
name: update-docs
description: Detect documentation drift using CodeGraph and git history, rewrite outdated sections to match code, and optionally enrich sparse docs.
---

# update-docs — yani-engine Documentation Sync

Resolve `<skill_dir>` as the directory containing this `SKILL.md`.

## Mode 1: Python Orchestrator Proxy (Preferred when installed)

Detect the `yani-engine` entrypoint in order and execute it with the user's raw arguments:
1. If `command -v yani >/dev/null 2>&1`: run `yani update-docs <args>`
2. Else if `./run_yani.sh` exists in workspace: run `bash ./run_yani.sh update-docs <args>`
3. Else if `"$HOME/.gemini/config/plugins/yani-engine/run_yani.sh"` exists: run `bash "$HOME/.gemini/config/plugins/yani-engine/run_yani.sh" update-docs <args>`

Wait for completion and relay output verbatim.

## Mode 2: Native Host Fallback (`<skill_dir>/INSTRUCTIONS.md`)

If neither `yani` nor `run_yani.sh` is available in this environment:
1. Read `<skill_dir>/INSTRUCTIONS.md` (and `<skill_dir>/reference.md` for drift patterns).
2. Cross-check documented symbols against the live codebase using CodeGraph (or `rg` fallback), propose doc-update tasks or edits, and request human approval before committing.
