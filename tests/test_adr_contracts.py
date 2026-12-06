"""Contract verification tests for ADR-001, ADR-002, and ADR-003."""

from __future__ import annotations

from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
ADR_001 = REPO_ROOT / "docs" / "adrs" / "ADR-001-memory-md-over-sqlite.md"
ADR_002 = REPO_ROOT / "docs" / "adrs" / "ADR-002-multi-host-contracts.md"
ADR_003 = REPO_ROOT / "docs" / "adrs" / "ADR-003-durable-session-journal.md"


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


def test_adr_002_amended_for_bounded_journal_writes():
    assert ADR_002.is_file()
    text = ADR_002.read_text(encoding="utf-8")

    assert ".yani/journal/" in text
    assert "_is_yani_project" in text
    assert "best-effort" in text.lower()
    assert "ADR-003" in text
    assert "systemMessage" in text
