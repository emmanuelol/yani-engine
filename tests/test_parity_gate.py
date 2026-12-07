"""Fault-injection and CI gate tests for three-way journal parity and claude-plugin bundle."""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
CHECK_DEPS = REPO_ROOT / "scripts" / "check_deps_parity.py"
CI_YML = REPO_ROOT / ".github" / "workflows" / "ci.yml"


def test_check_deps_parity_reports_three_way_journal_sha256():
    res = subprocess.run([sys.executable, str(CHECK_DEPS)], capture_output=True, text=True)
    assert res.returncode == 0, res.stdout + res.stderr
    data = json.loads(res.stdout)
    assert data["ok"] is True
    assert data["journal_core_parity"] is True
    assert data["journal_three_way_sha256_parity"] is True
    assert isinstance(data.get("journal_sha256"), str) and len(data["journal_sha256"]) == 64


def test_three_way_journal_parity_gate_fails_on_comment_drift(tmp_path):
    for rel in (
        "pyproject.toml",
        "requirements.txt",
        "yani_engine/core/_journal_core.py",
        "skills/yani-skill/scripts/journal.py",
        "claude-plugin/skills/yani-skill/scripts/journal.py",
    ):
        src = REPO_ROOT / rel
        dst = tmp_path / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)

    # Mutate only the claude-plugin copy with a harmless comment
    claude_copy = tmp_path / "claude-plugin" / "skills" / "yani-skill" / "scripts" / "journal.py"
    claude_copy.write_text(claude_copy.read_text(encoding="utf-8") + "\n# drift\n", encoding="utf-8")

    res = subprocess.run(
        [sys.executable, str(CHECK_DEPS), "--root", str(tmp_path)],
        capture_output=True,
        text=True,
    )
    assert res.returncode == 1
    data = json.loads(res.stdout)
    assert data["ok"] is False
    assert data["journal_three_way_sha256_parity"] is False


def test_ci_workflow_runs_explicit_parity_gate():
    ci_text = CI_YML.read_text(encoding="utf-8")
    assert "scripts/check_deps_parity.py" in ci_text
    assert "scripts/build_claude_bundle.py --check" in ci_text
    assert "-k parity" in ci_text


def test_gate_core_sha256_parity_and_stdlib_only_ast():
    import ast
    import hashlib

    engine_core = REPO_ROOT / "yani_engine" / "core" / "_gate_core.py"
    lite_core = REPO_ROOT / "skills" / "yani-skill" / "scripts" / "_gate_core.py"
    assert engine_core.is_file() and lite_core.is_file()

    h_engine = hashlib.sha256(engine_core.read_bytes()).hexdigest()
    h_lite = hashlib.sha256(lite_core.read_bytes()).hexdigest()
    assert h_engine == h_lite, f"_gate_core.py SHA-256 mismatch: {h_engine} != {h_lite}"

    tree = ast.parse(engine_core.read_text(encoding="utf-8"))
    imported_roots: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                imported_roots.add(alias.name.split(".")[0])
        elif isinstance(node, ast.ImportFrom):
            assert node.level == 0, f"_gate_core.py must not use relative imports: level={node.level}"
            if node.module:
                imported_roots.add(node.module.split(".")[0])

    non_stdlib = sorted(imported_roots - sys.stdlib_module_names)
    assert not non_stdlib, f"_gate_core.py must use stdlib only, found: {non_stdlib}"
