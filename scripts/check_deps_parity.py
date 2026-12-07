#!/usr/bin/env python3
"""Verify dependency parity between pyproject.toml (SSOT), requirements.txt, and direct AST imports."""

from __future__ import annotations

import argparse
import ast
import hashlib
import json
import re
import sys
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

IMPORT_TO_DIST = {
    "dotenv": "python-dotenv",
    "google": "google-genai",
    "markdown_it": "markdown-it-py",
    "pydantic_settings": "pydantic-settings",
    "opentelemetry": "opentelemetry-api",
}

IGNORED_IMPORTS = {"yani_engine", "agy"}


def normalize(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def extract_pkg_name(spec: str) -> str:
    spec = spec.split("#", 1)[0].strip()
    if not spec:
        return ""
    m = re.match(r"^([A-Za-z0-9_.-]+)", spec)
    return normalize(m.group(1)) if m else ""


def parse_pyproject(path: Path) -> tuple[set[str], set[str]]:
    data = tomllib.loads(path.read_text(encoding="utf-8"))
    project = data.get("project", {})
    runtime = {extract_pkg_name(s) for s in project.get("dependencies", [])} - {""}
    test = {
        extract_pkg_name(s)
        for s in project.get("optional-dependencies", {}).get("test", [])
    } - {""}
    return runtime, test


def parse_requirements(path: Path) -> set[str]:
    pkgs: set[str] = set()
    for raw in path.read_text(encoding="utf-8").splitlines():
        name = extract_pkg_name(raw)
        if name:
            pkgs.add(name)
    return pkgs


def scan_direct_imports(pkg_dir: Path) -> set[str]:
    stdlib = sys.stdlib_module_names
    found: set[str] = set()
    for py_file in pkg_dir.rglob("*.py"):
        tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    top = alias.name.split(".")[0]
                    if top not in stdlib and top not in IGNORED_IMPORTS:
                        found.add(normalize(IMPORT_TO_DIST.get(top, top)))
            elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
                top = node.module.split(".")[0]
                if top not in stdlib and top not in IGNORED_IMPORTS:
                    found.add(normalize(IMPORT_TO_DIST.get(top, top)))
    return found


def main() -> int:
    parser = argparse.ArgumentParser(description="Verify dependency and three-way journal parity")
    parser.add_argument("--root", type=Path, default=ROOT, help="Repository root override")
    args = parser.parse_args()
    root = args.root.resolve()

    runtime_set, test_set = parse_pyproject(root / "pyproject.toml")
    req_set = parse_requirements(root / "requirements.txt")
    expected_req = runtime_set | test_set

    only_in_req = sorted(req_set - expected_req)
    missing_in_req = sorted(expected_req - req_set)

    pkg_dir = root / "yani_engine"
    direct_imports = scan_direct_imports(pkg_dir) if pkg_dir.is_dir() else set()
    missing_from_pyproject = sorted(direct_imports - runtime_set)

    core_path = root / "yani_engine" / "core" / "_journal_core.py"
    lite_path = root / "skills" / "yani-skill" / "scripts" / "journal.py"
    claude_path = root / "claude-plugin" / "skills" / "yani-skill" / "scripts" / "journal.py"
    three_paths = [core_path, lite_path, claude_path]
    hashes = [
        hashlib.sha256(p.read_bytes()).hexdigest() if p.is_file() else None
        for p in three_paths
    ]
    journal_core_parity = hashes[0] is not None and hashes[0] == hashes[1]
    journal_three_way_sha256_parity = (
        all(h is not None for h in hashes) and len(set(hashes)) == 1
    )

    ok = (
        not (only_in_req or missing_in_req or missing_from_pyproject)
        and journal_core_parity
        and journal_three_way_sha256_parity
    )
    result = {
        "ok": ok,
        "runtime_count": len(runtime_set),
        "test_count": len(test_set),
        "only_in_requirements": only_in_req,
        "missing_in_requirements": missing_in_req,
        "missing_from_pyproject": missing_from_pyproject,
        "journal_core_parity": journal_core_parity,
        "journal_three_way_sha256_parity": journal_three_way_sha256_parity,
        "journal_sha256": hashes[0] if journal_three_way_sha256_parity else None,
    }
    print(json.dumps(result))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
