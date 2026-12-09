"""Chaos, cross-plane parity, and resilience tests for ADR-003 Durable Session Journal."""

from __future__ import annotations

import errno
import importlib.util
import io
import json
import os
import stat
import subprocess
import sys
import time
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from yani_engine.commands.resume_handler import handle_resume
from yani_engine.core.journal import AsyncSessionJournal
from yani_engine.core.state import TaskRegistryState, _invalidate_task_cache

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = REPO_ROOT / "skills" / "yani-skill" / "scripts"
SAVE_PLAN = SCRIPTS_DIR / "save_plan.py"
RESUME_SESSION = SCRIPTS_DIR / "resume_session.py"
HOOK_BRIDGE = SCRIPTS_DIR / "hook_bridge.py"


def _init_git_repo(repo: Path, branch: str = "dev") -> None:
    subprocess.run(["git", "init", "-b", branch], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "test@yani.local"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "yani-test"], cwd=repo, check=True, capture_output=True)
    (repo / "README.md").write_text("# test\n", encoding="utf-8")
    subprocess.run(["git", "add", "README.md"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=repo, check=True, capture_output=True)


def _mixed_worker(args: tuple[str, str, int]) -> int:
    root_str, sid, idx = args
    if idx % 2 == 0:
        sys.path.insert(0, str(SCRIPTS_DIR))
        import journal as lite_journal  # type: ignore

        ev = lite_journal.append_event(Path(root_str), sid, "hook_decision", {"worker": idx, "plane": "lite"}, critical=False)
        return ev["seq"]
    j = AsyncSessionJournal(root_str)
    ev = j.append_event_sync(sid, "llm_turn", {"worker": idx, "plane": "engine"}, critical=False)
    assert ev is not None
    return ev["seq"]


def test_chaos_midline_truncation_and_zero_byte_index_rebuild(tmp_path):
    sys.path.insert(0, str(SCRIPTS_DIR))
    import journal as lite_journal  # type: ignore

    lite_journal.append_event(tmp_path, "S-chaos-1", "plan_created", {"plan_hash": "h1"}, critical=True)
    jsonl_path = tmp_path / ".yani" / "journal" / "S-chaos-1.jsonl"
    with open(jsonl_path, "ab") as f:
        f.write(b'{"schema_version":1,"seq":2,"event":"partial_power_loss')

    ev2 = lite_journal.append_event(tmp_path, "S-chaos-1", "pause", {"next_scope": "Recover"}, critical=True)
    assert ev2["seq"] == 2
    for line in jsonl_path.read_text(encoding="utf-8").splitlines():
        json.loads(line)

    (tmp_path / ".yani" / "journal" / "index.json").write_bytes(b"")
    rebuilt = lite_journal.rebuild_index(tmp_path)
    assert rebuilt["sessions"]["S-chaos-1"]["status"] == "paused"
    assert rebuilt["sessions"]["S-chaos-1"]["next_scope"] == "Recover"


def test_chaos_16_mixed_engine_and_lite_workers(tmp_path):
    with ProcessPoolExecutor(max_workers=16) as pool:
        seqs = list(pool.map(_mixed_worker, [(str(tmp_path), "S-mix", i) for i in range(16)]))

    assert sorted(seqs) == list(range(1, 17))
    sys.path.insert(0, str(SCRIPTS_DIR))
    import journal as lite_journal  # type: ignore

    events = lite_journal.read_events(tmp_path, "S-mix")
    assert [e["seq"] for e in events] == list(range(1, 17))


def test_cross_host_gemini_to_claude_continuity_with_git_drift(tmp_path):
    _init_git_repo(tmp_path, branch="dev")
    plan = {"tasks": [{"id": "T-01", "files_touched": ["app.py"], "verification": {"command": "pytest"}}]}
    r_save = subprocess.run(
        [sys.executable, str(SAVE_PLAN), "--cwd", str(tmp_path), "--session-id", "S-cross", "--host", "gemini"],
        input=json.dumps(plan),
        text=True,
        capture_output=True,
    )
    assert r_save.returncode == 0

    (tmp_path / "app.py").write_text("x = 1\n", encoding="utf-8")
    r_pause = subprocess.run(
        [
            sys.executable,
            str(RESUME_SESSION),
            "--cwd",
            str(tmp_path),
            "--session-id",
            "S-cross",
            "--pause",
            "--next-scope",
            "Verify on Claude",
            "--host",
            "gemini",
        ],
        capture_output=True,
        text=True,
    )
    assert r_pause.returncode == 0

    subprocess.run(["git", "checkout", "-b", "claude-cont"], cwd=tmp_path, check=True, capture_output=True)
    (tmp_path / "README.md").write_text("# drift\n", encoding="utf-8")
    subprocess.run(["git", "add", "README.md"], cwd=tmp_path, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "drift"], cwd=tmp_path, check=True, capture_output=True)

    r_hook = subprocess.run(
        [sys.executable, str(HOOK_BRIDGE), "--host", "claude", "--event", "session_start"],
        input=json.dumps({"cwd": str(tmp_path)}),
        text=True,
        capture_output=True,
    )
    assert r_hook.returncode == 0
    hook_out = json.loads(r_hook.stdout)
    assert "decision" not in hook_out
    ctx = hook_out["hookSpecificOutput"]["additionalContext"]
    assert "S-cross" in ctx
    assert "Verify on Claude" in ctx
    assert "git_drift" in ctx

    r_res = subprocess.run(
        [sys.executable, str(RESUME_SESSION), "--cwd", str(tmp_path), "--session-id", "S-cross"],
        capture_output=True,
        text=True,
    )
    assert r_res.returncode == 2
    res_json = json.loads(r_res.stdout)
    assert res_json["action"] == "hold"
    assert res_json["requires_confirmation"] is True
    assert res_json["git_drift"]["detected"] is True
    assert "app.py" in res_json["dirty_in_plan"]

    r_force = subprocess.run(
        [sys.executable, str(RESUME_SESSION), "--cwd", str(tmp_path), "--session-id", "S-cross", "--force"],
        capture_output=True,
        text=True,
    )
    assert r_force.returncode == 0
    assert json.loads(r_force.stdout)["action"] == "resume"


@pytest.mark.asyncio
async def test_resume_handler_double_invocation_idempotency(tmp_path):
    _invalidate_task_cache()
    orig = os.getcwd()
    os.chdir(tmp_path)
    try:
        _init_git_repo(tmp_path)
        (tmp_path / "memory.md").write_text(
            """# Memory

## Task Registry
| Task ID | Title | Type | Status | Owner | Depends On | Assigned Session | Checkpoint |
|---|---|---|---|---|---|---|---|
| T-001 | Work | change | in_progress | S-1 | none | S-1 | none |

## Task Details
### T-001: Work
- **Status**: in_progress
""",
            encoding="utf-8",
        )
        j = AsyncSessionJournal(tmp_path)
        await j.append_event("S-1", "task_started", {"task_id": "T-001"}, critical=True)
        await j.update_index(lambda idx: idx["sessions"].setdefault("S-1", {"session_id": "S-1", "status": "interrupted"}))
        (tmp_path / ".yani" / "journal").mkdir(parents=True, exist_ok=True)
        orch = MagicMock()
        orch.journal = j
        with patch("yani_engine.core.config.config.verbose", False):
            assert await handle_resume(orch, []) == "execute"
            assert await handle_resume(orch, []) is None
        tasks = await TaskRegistryState().load_tasks()
        assert list(tasks.keys()) == ["T-001"]
        assert tasks["T-001"]["status"] == "pending"
    finally:
        _invalidate_task_cache()
        os.chdir(orig)


def test_security_redaction_permissions_lru_and_hook_enospc(tmp_path, monkeypatch):
    sys.path.insert(0, str(SCRIPTS_DIR))
    import journal as lite_journal  # type: ignore

    ev = lite_journal.append_event(
        tmp_path,
        "S-sec",
        "tool_call",
        {
            "key": "AIzaSyDummyTestKey12345678901234567890",  # gitleaks:allow
            "ant": "sk-ant-api03-testkey12345678901234567890",  # gitleaks:allow
            "auth": "Bearer supersecrettoken12345",  # gitleaks:allow
        },
        critical=True,
    )
    assert "AIzaSyDummy" not in json.dumps(ev)
    assert "sk-ant-api03" not in json.dumps(ev)
    assert "supersecrettoken12345" not in json.dumps(ev)

    jdir = tmp_path / ".yani" / "journal"
    assert stat.S_IMODE(jdir.stat().st_mode) == 0o700
    assert stat.S_IMODE((jdir / "S-sec.jsonl").stat().st_mode) == 0o600

    b1 = lite_journal.write_blob(tmp_path, {"d": "1" * 700}, max_blob_bytes=1000)
    time.sleep(0.02)
    b2 = lite_journal.write_blob(tmp_path, {"d": "2" * 700}, max_blob_bytes=1000)
    assert not (jdir / "blobs" / f"{b1}.json").exists()
    assert (jdir / "blobs" / f"{b2}.json").is_file()

    # ENOSPC in hook_bridge must not degrade deny
    spec = importlib.util.spec_from_file_location("hb_enospc_resilience", HOOK_BRIDGE)
    mod = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(mod)
    if mod.journal is not None:
        monkeypatch.setattr(
            mod.journal,
            "append_event",
            lambda *_a, **_kw: (_ for _ in ()).throw(OSError(errno.ENOSPC, "No space left")),
        )
    monkeypatch.setattr(sys, "argv", ["hook_bridge.py", "--host", "claude", "--event", "pre_edit"])
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps({"cwd": str(tmp_path), "tool_name": "Write", "tool_input": {"file_path": "evil.py"}})))
    monkeypatch.setattr(sys, "stdout", io.StringIO())
    monkeypatch.setattr(sys, "stderr", io.StringIO())
    assert mod.main() == 2


@pytest.mark.asyncio
async def test_resume_handler_blocks_headless_on_git_drift_unless_forced(tmp_path):
    _invalidate_task_cache()
    orig = os.getcwd()
    os.chdir(tmp_path)
    try:
        _init_git_repo(tmp_path)
        (tmp_path / "memory.md").write_text(
            """# Memory

## Task Registry
| Task ID | Title | Type | Status | Owner | Depends On | Assigned Session | Checkpoint |
|---|---|---|---|---|---|---|---|
| T-001 | Drift Work | change | in_progress | S-drift | none | S-drift | none |
""",
            encoding="utf-8",
        )
        j = AsyncSessionJournal(tmp_path)
        await j.append_event("S-drift", "task_started", {"task_id": "T-001", "git_head": "deadbeef", "branch": "other"}, critical=True)
        await j.update_index(
            lambda idx: idx["sessions"].setdefault("S-drift", {}).update(
                {"session_id": "S-drift", "status": "interrupted", "git_head": "deadbeef", "branch": "other"}
            )
        )
        (tmp_path / ".yani" / "journal").mkdir(parents=True, exist_ok=True)
        orch = MagicMock()
        orch.journal = j
        with patch("yani_engine.core.config.config.verbose", False):
            assert await handle_resume(orch, []) is None
            tasks = await TaskRegistryState().load_tasks()
            assert tasks["T-001"]["status"] == "in_progress"
            assert await handle_resume(orch, ["--force"]) == "execute"
    finally:
        _invalidate_task_cache()
        os.chdir(orig)


@pytest.mark.asyncio
async def test_archiver_preserves_interrupted_sessions_and_referenced_blobs(tmp_path):
    from yani_engine.core.archiver import archive_stale_journal_sessions

    j = AsyncSessionJournal(tmp_path)
    ev_ref = await j.append_event("S-int", "pause", {"evidence": "E" * 4096}, critical=True)
    assert ev_ref is not None
    b_ref = ev_ref["blob_sha256"]
    await j.update_index(lambda idx: idx["sessions"].setdefault("S-int", {}).update({"session_id": "S-int", "status": "interrupted"}))

    await j.append_event("S-done", "session_completed", {"ok": True}, critical=True)
    await j.update_index(lambda idx: idx["sessions"].setdefault("S-done", {}).update({"session_id": "S-done", "status": "completed"}))

    sys.path.insert(0, str(SCRIPTS_DIR))
    import journal as lite_journal  # type: ignore

    b_orphan = lite_journal.write_blob(tmp_path, {"orphan": "O" * 1000}, max_blob_bytes=10_000_000)

    jdir = tmp_path / ".yani" / "journal"
    ref_blob = jdir / "blobs" / f"{b_ref}.json"
    orphan_blob = jdir / "blobs" / f"{b_orphan}.json"
    old_t = time.time() - (40 * 86400)
    os.utime(jdir / "S-int.jsonl", (old_t, old_t))
    os.utime(jdir / "S-done.jsonl", (old_t, old_t))
    os.utime(ref_blob, (old_t, old_t))

    await archive_stale_journal_sessions(tmp_path, retention_days=30, max_blob_bytes=ref_blob.stat().st_size)
    assert (jdir / "S-int.jsonl").is_file(), "interrupted sessions must never be archived by retention"
    assert not (jdir / "S-done.jsonl").exists()
    assert (jdir / "archive" / "S-done.jsonl").is_file()
    assert ref_blob.is_file(), "referenced blob in unarchived interrupted session must survive LRU"
    assert not orphan_blob.exists(), "unreferenced blob must be evicted under cap"


@pytest.mark.asyncio
async def test_resume_handler_fails_closed_on_journal_io_error_and_rejects_positional_force(tmp_path):
    from unittest.mock import AsyncMock, MagicMock, patch

    from yani_engine.commands.resume_handler import handle_resume
    from yani_engine.core.state import _invalidate_task_cache

    orig = os.getcwd()
    os.chdir(tmp_path)
    _invalidate_task_cache()
    try:
        (tmp_path / "memory.md").write_text(
            "## Task Registry\n| Task ID | Title | Type | Status | Owner | Depends On | Assigned Session | Checkpoint |\n"
            "|---|---|---|---|---|---|---|---|\n"
            "| T-001 | Build | task | interrupted | claude | - | S-1 | - |\n",
            encoding="utf-8",
        )
        (tmp_path / ".yani" / "journal").mkdir(parents=True, exist_ok=True)
        orch = MagicMock()
        orch.journal = MagicMock()
        orch.journal.read_index = AsyncMock(side_effect=OSError("journal unreadable"))
        with patch("yani_engine.core.config.config.verbose", False), \
             patch("yani_engine.core.config.config.force_resume", False):
            assert await handle_resume(orch, []) is None
            assert await handle_resume(orch, ["--", "--force"]) is None
    finally:
        _invalidate_task_cache()
        os.chdir(orig)


@pytest.mark.asyncio
async def test_archiver_rotates_stale_s_hook_logs(tmp_path):
    from yani_engine.core.archiver import archive_stale_journal_sessions

    jdir = tmp_path / ".yani" / "journal"
    jdir.mkdir(parents=True)
    hook_log = jdir / "S-hook-9999.jsonl"
    hook_log.write_text('{"seq":1,"event":"hook_decision"}\n', encoding="utf-8")
    old_t = time.time() - (40 * 86400)
    os.utime(hook_log, (old_t, old_t))

    await archive_stale_journal_sessions(tmp_path, retention_days=30, max_blob_bytes=1024 * 1024)
    assert not hook_log.exists()
    assert (jdir / "archive" / "S-hook-9999.jsonl").is_file()
