#!/usr/bin/env python3
"""Validate YAML frontmatter across skills/*/SKILL.md and agents/*.md."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
STANDALONE_SKILLS_WITHOUT_INSTRUCTIONS = {"yani-skill", "generate-demo"}


def _extract_frontmatter(path: Path) -> str | None:
    text = path.read_text(encoding="utf-8")
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        return None
    for idx in range(1, len(lines)):
        if lines[idx].strip() == "---":
            return "\n".join(lines[1:idx])
    return None


def lint_files(paths: list[Path]) -> list[str]:
    errors: list[str] = []
    for path in paths:
        raw = _extract_frontmatter(path)
        if raw is None:
            errors.append(f"{path}: missing or unclosed YAML frontmatter")
            continue
        try:
            data = yaml.safe_load(raw)
        except yaml.YAMLError as exc:
            errors.append(f"{path}: invalid YAML frontmatter ({exc})")
            continue
        if not isinstance(data, dict):
            errors.append(f"{path}: frontmatter must be a YAML mapping")
            continue
        for key in ("name", "description"):
            val = data.get(key)
            if not isinstance(val, str) or not val.strip():
                errors.append(f"{path}: missing non-empty '{key}' in frontmatter")
        if path.name == "SKILL.md":
            if isinstance(data.get("name"), str):
                skill_name = data["name"].strip()
                if skill_name and skill_name != path.parent.name:
                    errors.append(
                        f"{path}: frontmatter 'name' ({skill_name!r}) must match directory ({path.parent.name!r})"
                    )
            if path.parent.name not in STANDALONE_SKILLS_WITHOUT_INSTRUCTIONS:
                if not (path.parent / "INSTRUCTIONS.md").is_file():
                    errors.append(
                        f"{path}: missing INSTRUCTIONS.md for non-exempt skill '{path.parent.name}'"
                    )
    return errors


def main() -> int:
    if len(sys.argv) > 1:
        targets = [Path(p) for p in sys.argv[1:]]
    else:
        targets = sorted(
            list((ROOT / "skills").glob("*/SKILL.md"))
            + list((ROOT / "agents").glob("*.md"))
            + list((ROOT / "claude-plugin" / "skills").glob("*/SKILL.md"))
            + list((ROOT / "claude-plugin" / "agents").glob("*.md"))
        )

    errors = lint_files(targets)
    print(json.dumps({"ok": len(errors) == 0, "checked": len(targets), "errors": errors}))
    return 0 if not errors else 1


if __name__ == "__main__":
    sys.exit(main())
