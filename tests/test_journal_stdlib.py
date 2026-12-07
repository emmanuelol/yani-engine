"""Unit and concurrency tests for stdlib-only skills/yani-skill/scripts/journal.py."""

from __future__ import annotations

import json
import os
import socket
import stat
import sys
import time
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = REPO_ROOT / "skills" / "yani-skill" / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))


def _worker_append(args: tuple[str, str, int]) -> int:
    root_str, session_id, idx = args
    sys.path.insert(0, str(SCRIPTS_DIR))
    import journal  # type: ignore

    ev = journal.append_event(
        Path(root_str),
        session_id,
        "hook_decision",
        {"worker": idx, "decision": "allow"},
        critical=False,
    )
    journal.update_index(
        Path(root_str),
        lambda idx_data: idx_data["sessions"].setdefault(session_id, {}).update(
            {"status": "active", "last_seq": max(idx_data["sessions"].get(session_id, {}).get("last_seq", 0), ev["seq"])}
        ),
    )
    return ev["seq"]


def test_permissions_and_secret_redaction(tmp_path):
    import journal  # type: ignore

    with journal.journal_lock(tmp_path):
        pass

    jdir = tmp_path / ".yani" / "journal"
    assert stat.S_IMODE(jdir.stat().st_mode) == 0o700
    assert stat.S_IMODE((jdir / ".lock").stat().st_mode) == 0o600

    secret_payload = {
        "msg": "GEMINI_API_KEY=AIzaSyDummyKey12345678901234567890",  # gitleaks:allow
        "auth": "Bearer eyJhbGciOiJIUzI1NiJ9.secret.sig",  # gitleaks:allow
        "ant": "sk-ant-api03-abcdefghijklmnopqrstuvwxyz1234567890",  # gitleaks:allow
        "url": "https://admin:s3cr3tPass@example.com/repo.git",  # gitleaks:allow
        "nested": [{"ANTHROPIC_API_KEY": "sk-ant-999999999999999999"}],  # gitleaks:allow
    }
    ev = journal.append_event(tmp_path, "S-sec", "hook_decision", secret_payload, critical=True)
    raw_jsonl = (jdir / "S-sec.jsonl").read_text(encoding="utf-8")
    assert "AIzaSyDummyKey" not in raw_jsonl
    assert "eyJhbGciOiJIUzI1NiJ9" not in raw_jsonl
    assert "sk-ant-api03" not in raw_jsonl
    assert "s3cr3tPass" not in raw_jsonl
    assert "[REDACTED]" in raw_jsonl
    assert stat.S_IMODE((jdir / "S-sec.jsonl").stat().st_mode) == 0o600
    assert ev["seq"] == 1


def test_midline_truncation_recovery_and_blob_offload(tmp_path):
    import journal  # type: ignore

    journal.append_event(tmp_path, "S-crash", "plan_created", {"ok": True}, critical=True)
    jsonl_path = tmp_path / ".yani" / "journal" / "S-crash.jsonl"

    # Simulate power loss mid-line (no trailing newline)
    with open(jsonl_path, "ab") as f:
        f.write(b'{"schema_version":1,"seq":2,"event":"corrupt_partial')

    # read_events must tolerate truncated tail
    events_before = journal.read_events(tmp_path, "S-crash")
    assert len(events_before) == 1
    assert events_before[0]["seq"] == 1

    # Next append must sanitize tail first so new line is valid JSONL
    large_text = "x" * 5000
    ev2 = journal.append_event(
        tmp_path,
        "S-crash",
        "tool_call",
        {"huge": large_text},
        critical=True,
    )
    assert "blob_sha256" in ev2
    blob_file = tmp_path / ".yani" / "journal" / "blobs" / f"{ev2['blob_sha256']}.json"
    assert blob_file.is_file()
    assert stat.S_IMODE(blob_file.stat().st_mode) == 0o600

    # Verify every line in JSONL is valid JSON and < 4096 bytes
    lines = jsonl_path.read_text(encoding="utf-8").splitlines()
    assert len(lines) >= 2
    for line in lines:
        assert len(line.encode("utf-8")) < 4096
        json.loads(line)

    events_after = journal.read_events(tmp_path, "S-crash")
    assert events_after[-1]["blob_sha256"] == ev2["blob_sha256"]
    assert ev2.get("recovered_truncated_bytes", 0) > 0


def test_rebuild_index_from_zero_byte_index_and_lru_eviction(tmp_path):
    import journal  # type: ignore

    journal.append_event(tmp_path, "S-idx", "plan_created", {"plan_hash": "abc"}, critical=True)
    journal.append_event(tmp_path, "S-idx", "pause", {"next_scope": "T-02"}, critical=True)

    index_path = tmp_path / ".yani" / "journal" / "index.json"
    index_path.write_bytes(b"")  # Corrupt 0-byte index.json

    rebuilt = journal.rebuild_index(tmp_path)
    assert rebuilt["schema_version"] == 1
    assert "S-idx" in rebuilt["sessions"]
    assert rebuilt["sessions"]["S-idx"]["last_seq"] == 2
    assert rebuilt["sessions"]["S-idx"]["status"] == "paused"
    assert rebuilt["sessions"]["S-idx"]["next_scope"] == "T-02"

    # LRU blob eviction
    h1 = journal.write_blob(tmp_path, {"d": "a" * 600}, max_blob_bytes=1000)
    time.sleep(0.02)
    h2 = journal.write_blob(tmp_path, {"d": "b" * 600}, max_blob_bytes=1000)
    blobs_dir = tmp_path / ".yani" / "journal" / "blobs"
    assert not (blobs_dir / f"{h1}.json").exists()
    assert (blobs_dir / f"{h2}.json").is_file()


def test_detect_session_status_pid_and_hostname():
    import journal  # type: ignore

    host = socket.gethostname()
    assert journal.detect_session_status({"status": "paused", "pid": 999999, "hostname": host}) == "paused"
    assert journal.detect_session_status({"status": "active", "pid": os.getpid(), "hostname": host}) == "active"
    assert journal.detect_session_status({"status": "active", "pid": 999999, "hostname": host}) == "interrupted"
    assert journal.detect_session_status({"status": "active", "pid": 999999, "hostname": "other-host"}) == "active"


def test_concurrent_16_processes_no_lost_seq(tmp_path):
    with ProcessPoolExecutor(max_workers=16) as pool:
        seqs = list(pool.map(_worker_append, [(str(tmp_path), "S-conc", i) for i in range(16)]))

    assert sorted(seqs) == list(range(1, 17))
    import journal  # type: ignore

    events = journal.read_events(tmp_path, "S-conc")
    assert [e["seq"] for e in events] == list(range(1, 17))
    idx = journal.read_index(tmp_path)
    assert idx["sessions"]["S-conc"]["last_seq"] == 16


def test_rebuild_index_keeps_session_active_after_task_completed_and_ignores_s_hook(tmp_path):
    import journal  # type: ignore

    journal.append_event(tmp_path, "S-multi-1", "session_start", {"host": "claude", "mode": "engine"})
    journal.append_event(tmp_path, "S-multi-1", "task_started", {"task_id": "T-001"})
    journal.append_event(tmp_path, "S-multi-1", "task_completed", {"task_id": "T-001"})
    journal.append_event(tmp_path, "S-hook-ws", "hook_decision", {"decision": "allow"})

    idx = journal.rebuild_index(tmp_path)
    assert "S-multi-1" in idx["sessions"]
    assert idx["sessions"]["S-multi-1"]["status"] == "active"
    assert "S-hook-ws" not in idx["sessions"]

    # Session-level completion still marks completed
    journal.append_event(tmp_path, "S-multi-1", "session_completed", {})
    idx2 = journal.rebuild_index(tmp_path)
    assert idx2["sessions"]["S-multi-1"]["status"] == "completed"
