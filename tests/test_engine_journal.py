"""Tests for AsyncSessionJournal, telemetry sink, config retention, and archiver rotation."""

from __future__ import annotations

import errno
import json
import os
import stat
import subprocess
import sys
import time
from pathlib import Path
from unittest.mock import patch

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
RESUME_SESSION = REPO_ROOT / "skills" / "yani-skill" / "scripts" / "resume_session.py"
SCRIPTS_DIR = REPO_ROOT / "skills" / "yani-skill" / "scripts"


def test_config_journal_defaults():
    from yani_engine.core.config import AppConfig

    cfg = AppConfig()
    assert cfg.journal_enabled is True
    assert cfg.journal_max_blob_mb == 50
    assert cfg.journal_retention_days == 30


@pytest.mark.asyncio
async def test_async_session_journal_parity_and_enospc_resilience(tmp_path):
    from yani_engine.core.journal import AsyncSessionJournal

    j = AsyncSessionJournal(tmp_path)
    ev = await j.append_event(
        "S-eng-1",
        "task_started",
        {"task_id": "T-01", "phase": "execute", "secret": "AIzaSyFakeKey12345678901234567890"},  # gitleaks:allow
        critical=True,
    )
    assert ev is not None
    assert ev["seq"] == 1
    assert "AIzaSyFakeKey" not in json.dumps(ev)

    await j.update_index(
        lambda idx: idx["sessions"].setdefault("S-eng-1", {}).update(
            {
                "session_id": "S-eng-1",
                "status": "paused",
                "host": "engine",
                "mode": "autonomous",
                "last_task": "T-01",
                "last_phase": "execute",
                "next_scope": "Continue T-01",
            }
        )
    )

    # Read from lite resume_session.py to prove cross-plane parity
    res = subprocess.run(
        [sys.executable, str(RESUME_SESSION), "--cwd", str(tmp_path), "--session-id", "S-eng-1"],
        capture_output=True,
        text=True,
    )
    assert res.returncode == 0, res.stdout + res.stderr
    out = json.loads(res.stdout)
    assert out["ok"] is True
    assert out["session_id"] == "S-eng-1"
    assert out["next_scope"] == "Continue T-01"

    # Write from lite journal.py and read from AsyncSessionJournal
    if str(SCRIPTS_DIR) not in sys.path:
        sys.path.insert(0, str(SCRIPTS_DIR))
    import journal as lite_journal  # type: ignore

    lite_journal.append_event(tmp_path, "S-eng-1", "pause", {"next_scope": "From lite"}, critical=True)
    events = await j.read_events("S-eng-1")
    assert len(events) == 2
    assert events[-1]["event"] == "pause"

    # ENOSPC / OSError must NEVER crash the engine
    with patch("yani_engine.core._journal_core.os.write", side_effect=OSError(errno.ENOSPC, "No space left on device")):
        res_err = await j.append_event("S-eng-1", "llm_turn", {"tokens": 10}, critical=True)
        assert res_err is None

    jdir = tmp_path / ".yani" / "journal"
    assert stat.S_IMODE(jdir.stat().st_mode) == 0o700


@pytest.mark.asyncio
async def test_telemetry_journal_sink_mirrors_events(tmp_path):
    from yani_engine.core.journal import AsyncSessionJournal
    from yani_engine.core.telemetry import (
        bind_journal_session,
        get_logger,
        init_telemetry,
        shutdown_telemetry,
    )

    init_telemetry(enable_telemetry=False, log_format="json")
    j = AsyncSessionJournal(tmp_path)
    bind_journal_session(j, "S-tel-1")
    try:
        log = get_logger("test-sink")
        log.info("telemetry_probe", task_id="T-09", detail="ok")
        # Give background thread/task a brief moment to flush if async, or verify sync/queued flush
        await j.flush()
    finally:
        bind_journal_session(None, None)
        shutdown_telemetry()

    events = await j.read_events("S-tel-1")
    assert any(e["event"] == "telemetry" and e["data"].get("event") == "telemetry_probe" for e in events)


@pytest.mark.asyncio
async def test_archiver_rotates_stale_journal_sessions_and_enforces_lru(tmp_path):
    from yani_engine.core.archiver import archive_stale_journal_sessions
    from yani_engine.core.journal import AsyncSessionJournal

    j = AsyncSessionJournal(tmp_path, max_blob_mb=0)  # We'll pass explicit max_blob_bytes in helper
    await j.append_event("S-old", "completed", {"ok": True}, critical=True)
    await j.update_index(
        lambda idx: idx["sessions"].setdefault("S-old", {}).update(
            {"session_id": "S-old", "status": "completed", "last_ts": "2020-01-01T00:00:00+00:00"}
        )
    )
    old_jsonl = tmp_path / ".yani" / "journal" / "S-old.jsonl"
    old_time = time.time() - (40 * 86400)
    os.utime(old_jsonl, (old_time, old_time))

    await archive_stale_journal_sessions(tmp_path, retention_days=30, max_blob_bytes=1024)
    assert not old_jsonl.exists()
    assert (tmp_path / ".yani" / "journal" / "archive" / "S-old.jsonl").is_file()


@pytest.mark.asyncio
async def test_telemetry_contextvar_isolation_and_archiver_without_memory_md(tmp_path):
    import asyncio

    from yani_engine.core.archiver import archive_stale_sessions
    from yani_engine.core.journal import AsyncSessionJournal
    from yani_engine.core.telemetry import (
        bind_journal_session,
        get_logger,
        init_telemetry,
        shutdown_telemetry,
    )

    init_telemetry(enable_telemetry=False, log_format="json")
    j = AsyncSessionJournal(tmp_path)

    async def _worker(sid: str, marker: str):
        bind_journal_session(j, sid)
        get_logger("ctx-test").info("worker_ping", marker=marker)
        await asyncio.sleep(0.01)
        bind_journal_session(None, None)

    await asyncio.gather(_worker("S-ctx-a", "A"), _worker("S-ctx-b", "B"))
    await j.flush()
    shutdown_telemetry()

    ev_a = await j.read_events("S-ctx-a")
    ev_b = await j.read_events("S-ctx-b")
    assert len(ev_a) == 1 and ev_a[0]["data"]["marker"] == "A"
    assert len(ev_b) == 1 and ev_b[0]["data"]["marker"] == "B"

    # Archiver must still rotate stale journal sessions even without memory.md
    orig = os.getcwd()
    os.chdir(tmp_path)
    try:
        await j.append_event("S-nomem", "completed", {"ok": True}, critical=True)
        await j.update_index(lambda idx: idx["sessions"].setdefault("S-nomem", {"session_id": "S-nomem", "status": "completed"}))
        old_jsonl = tmp_path / ".yani" / "journal" / "S-nomem.jsonl"
        old_time = time.time() - (40 * 86400)
        os.utime(old_jsonl, (old_time, old_time))
        await archive_stale_sessions()
        assert not old_jsonl.exists()
        assert (tmp_path / ".yani" / "journal" / "archive" / "S-nomem.jsonl").is_file()
    finally:
        os.chdir(orig)


def test_config_journal_heartbeat_default_900_and_cli_force(monkeypatch):
    from unittest.mock import AsyncMock, MagicMock, patch

    from yani_engine.cli import main as cli_main
    from yani_engine.core.config import AppConfig

    cfg = AppConfig()
    assert cfg.journal_heartbeat_seconds == 900
    assert cfg.force_resume is False

    mock_orch = MagicMock()
    mock_orch.run = AsyncMock()
    monkeypatch.setattr(cli_main.config, "force_resume", False)
    monkeypatch.setattr("sys.argv", ["yani", "resume", "--force"])
    with patch("yani_engine.cli.main.LLMOrchestrator", return_value=mock_orch):
        cli_main.main()
    assert cli_main.config.force_resume is True
    mock_orch.run.assert_awaited_once_with("resume", ["--force"])
