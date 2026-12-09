"""Tests for scripts/generate_repository_export.py (--lite-audit, --paths, --output, .toml)."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
EXPORT_SCRIPT = REPO_ROOT / "scripts" / "generate_repository_export.py"


def test_lite_audit_export_includes_expected_files_and_excludes_binaries(tmp_path):
    out_file = tmp_path / "lite_audit.txt"
    res = subprocess.run(
        [
            sys.executable,
            str(EXPORT_SCRIPT),
            "--lite-audit",
            "--output",
            str(out_file),
        ],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
    )
    assert res.returncode == 0, res.stdout + res.stderr
    assert out_file.is_file()
    text = out_file.read_text(encoding="utf-8")

    expected_markers = [
        "### FILE: skills/yani-skill/SKILL.md",
        "### FILE: skills/yani-skill/scripts/hook_bridge.py",
        "### FILE: skills/yani-skill/scripts/journal.py",
        "### FILE: skills/yani-skill/scripts/resume_session.py",
        "### FILE: skills/yani-skill/scripts/save_plan.py",
        "### FILE: skills/yani-skill/scripts/diff_audit.py",
        "### FILE: skills/yani-skill/scripts/validate_plan.py",
        "### FILE: skills/yani-skill/scripts/cochange.py",
        "### FILE: skills/yani-skill/scripts/verify_evidence.py",
        "### FILE: hooks/hooks.json",
        "### FILE: claude-plugin/hooks/hooks.json",
        "### FILE: commands/start.json",
        "### FILE: docs/adrs/ADR-002-multi-host-contracts.md",
        "### FILE: docs/adrs/ADR-003-durable-session-journal.md",
        "### FILE: scripts/build_claude_bundle.py",
        "### FILE: tests/test_hook_bridge.py",
        "### FILE: tests/test_journal_stdlib.py",
        "### FILE: tests/test_journal_resilience.py",
        "### FILE: tests/test_lite_session_helpers.py",
        "### FILE: tests/test_lite_scripts.py",
        "### FILE: tests/test_diff_audit.py",
        "### FILE: tests/test_adr_contracts.py",
        "### FILE: tests/test_parity_gate.py",
        "### FILE: tests/test_repo_hygiene_and_docs.py",
    ]
    for marker in expected_markers:
        assert marker in text, f"Missing marker: {marker}"

    file_headers = [line for line in text.splitlines() if line.startswith("### FILE: ")]
    assert len(file_headers) >= len(expected_markers)
    assert not any(h.endswith((".gif", ".pyc", ".png", ".jpg")) for h in file_headers)
    assert "yani-engine-demo.gif" not in text


def test_custom_paths_export_supports_toml_and_skips_binaries(tmp_path):
    (tmp_path / "policies").mkdir()
    (tmp_path / "policies" / "safety.toml").write_text("mode = 'block'\n", encoding="utf-8")
    (tmp_path / "assets").mkdir()
    (tmp_path / "assets" / "demo.gif").write_bytes(b"GIF89a\x00\x00")
    out_file = tmp_path / "custom.txt"

    res = subprocess.run(
        [
            sys.executable,
            str(EXPORT_SCRIPT),
            "--paths",
            "policies",
            "assets",
            "--output",
            str(out_file),
        ],
        cwd=tmp_path,
        capture_output=True,
        text=True,
    )
    assert res.returncode == 0, res.stdout + res.stderr
    text = out_file.read_text(encoding="utf-8")
    assert "### FILE: policies/safety.toml" in text
    assert "mode = 'block'" in text
    assert "demo.gif" not in text
