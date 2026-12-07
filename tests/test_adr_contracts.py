"""Contract verification tests for ADR-001, ADR-002, and ADR-003."""

from __future__ import annotations

import hashlib
import json
import tomllib
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
ADR_001 = REPO_ROOT / "docs" / "adrs" / "ADR-001-memory-md-over-sqlite.md"
ADR_002 = REPO_ROOT / "docs" / "adrs" / "ADR-002-multi-host-contracts.md"
ADR_003 = REPO_ROOT / "docs" / "adrs" / "ADR-003-durable-session-journal.md"
PASSIVE_SKILLS_WITHOUT_COMMANDS = {"caveman", "obsidian-markdown"}


def test_adr_003_exists_and_freezes_durable_contracts():
    assert ADR_003.is_file(), "ADR-003-durable-session-journal.md must exist"
    text = ADR_003.read_text(encoding="utf-8")

    # 1. Schema version and storage layout
    assert "schema_version" in text
    assert "index.json" in text
    assert ".jsonl" in text
    assert "blobs/" in text
    assert ".yani/journal/.lock" in text

    # 2. Locking & durability policy
    assert "fcntl.flock" in text
    assert "msvcrt" in text
    assert "fsync" in text
    assert "O_APPEND" in text or "append" in text.lower()
    # Must explicitly forbid RAM buffering across ephemeral hook processes
    assert "ephemeral" in text.lower() or "efímero" in text.lower()

    # 3. Authority & reconciliation with ADR-001
    assert "ADR-001" in text
    assert "memory.md" in text
    assert "SSOT" in text

    # 4. Liveness, security, retention
    assert "pid" in text.lower()
    assert "hostname" in text.lower()
    assert "0o700" in text
    assert "0o600" in text
    assert "0o644" in text
    assert "_journal_core.py" in text
    assert "recovered_truncated_bytes" in text
    assert "50 MB" in text or "50MB" in text
    assert "archive/" in text
    assert "900" in text
    assert "referenced_blobs" in text
    assert "S-hook-" in text


def test_adr_002_amended_for_bounded_journal_writes():
    assert ADR_002.is_file()
    text = ADR_002.read_text(encoding="utf-8")

    assert ".yani/journal/" in text
    assert "_is_yani_project" in text
    assert "best-effort" in text.lower()
    assert "ADR-003" in text
    assert "systemMessage" in text
    assert "caveman" in text and "obsidian-markdown" in text
    assert "claude-plugin/.claude-plugin/plugin.json" in text


def test_skills_to_commands_parity():
    skill_names = {p.name for p in (REPO_ROOT / "skills").iterdir() if p.is_dir()}
    expected_commands = skill_names - PASSIVE_SKILLS_WITHOUT_COMMANDS

    for name in sorted(expected_commands):
        cmd_file = REPO_ROOT / "commands" / f"{name}.json"
        assert cmd_file.is_file(), f"Missing command manifest: {cmd_file}"
        data = json.loads(cmd_file.read_text(encoding="utf-8"))
        assert data.get("name") == name
        assert isinstance(data.get("description"), str) and data["description"].strip()
        assert data.get("execute")

    for passive in sorted(PASSIVE_SKILLS_WITHOUT_COMMANDS):
        assert not (REPO_ROOT / "commands" / f"{passive}.json").exists()


def test_three_way_journal_sha256_parity():
    paths = [
        REPO_ROOT / "yani_engine" / "core" / "_journal_core.py",
        REPO_ROOT / "skills" / "yani-skill" / "scripts" / "journal.py",
        REPO_ROOT / "claude-plugin" / "skills" / "yani-skill" / "scripts" / "journal.py",
    ]
    hashes = {p: hashlib.sha256(p.read_bytes()).hexdigest() for p in paths}
    assert len(set(hashes.values())) == 1, f"Three-way journal SHA-256 mismatch: {hashes}"
    assert "sha-256" in ADR_003.read_text(encoding="utf-8").lower()


def test_five_manifest_version_ssot_and_ownership():
    pyproject = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    ssot_version = pyproject["project"]["version"]

    root_plugin = json.loads((REPO_ROOT / "plugin.json").read_text(encoding="utf-8"))
    gemini_ext = json.loads((REPO_ROOT / "gemini-extension.json").read_text(encoding="utf-8"))
    marketplace = json.loads((REPO_ROOT / ".claude-plugin" / "marketplace.json").read_text(encoding="utf-8"))
    claude_plugin = json.loads((REPO_ROOT / "claude-plugin" / ".claude-plugin" / "plugin.json").read_text(encoding="utf-8"))

    assert root_plugin["version"] == ssot_version
    assert gemini_ext["version"] == ssot_version
    assert marketplace["plugins"][0]["version"] == ssot_version
    assert claude_plugin["version"] == ssot_version
