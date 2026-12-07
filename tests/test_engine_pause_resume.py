"""Tests for engine journal wiring, pause command, signal shutdown, and idempotent resume."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from yani_engine.core.journal import AsyncSessionJournal
from yani_engine.core.state import TaskRegistryState, _invalidate_task_cache


@pytest.fixture(autouse=True)
def _reset_cache():
    _invalidate_task_cache()
    yield
    _invalidate_task_cache()


def _init_git_repo(repo: Path) -> None:
    subprocess.run(["git", "init", "-b", "dev"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "test@yani.local"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "yani-test"], cwd=repo, check=True, capture_output=True)
    (repo / "README.md").write_text("# test\n", encoding="utf-8")
    subprocess.run(["git", "add", "README.md"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=repo, check=True, capture_output=True)


@pytest.mark.asyncio
async def test_pause_command_and_cli_choices(tmp_path):
    from yani_engine.core.orchestrator import LLMOrchestrator

    orig = os.getcwd()
    os.chdir(tmp_path)
    try:
        _init_git_repo(tmp_path)
        (tmp_path / "memory.md").write_text(
            "## Task Registry\n| Task ID | Title | Type | Status | Owner | Depends On | Assigned Session | Checkpoint |\n|---|---|---|---|---|---|---|---|\n",
            encoding="utf-8",
        )
        with patch.dict(os.environ, {"GEMINI_API_KEY": "fake_key"}), \
             patch("yani_engine.core.mcp_manager.connect_mcp", new_callable=AsyncMock):
            orch = LLMOrchestrator(plugin_dir=".")
            await orch.run("pause", ["--next-scope", "Resume T-002 tomorrow"])

        j = AsyncSessionJournal(tmp_path)
        idx = await j.read_index()
        assert idx["sessions"], "Expected paused session in journal index"
        sid, entry = next(iter(idx["sessions"].items()))
        assert entry["status"] == "paused"
        assert entry["next_scope"] == "Resume T-002 tomorrow"
        events = await j.read_events(sid)
        assert any(e["event"] == "pause" for e in events)
        assert any(e["event"] == "handoff" for e in events)
    finally:
        os.chdir(orig)


@pytest.mark.asyncio
async def test_agent_loop_and_task_executor_emit_journal_events(tmp_path):
    from google.genai.types import Part
    from yani_engine.core.llm_provider import AbstractLLMProvider
    from yani_engine.core.orchestrator import LLMOrchestrator
    from yani_engine.core.task_executor import TaskExecutor

    class ToolOnceProvider(AbstractLLMProvider):
        def __init__(self) -> None:
            self.calls = 0

        async def create_chat_session(self, model_name: str, tools: list, system_instruction: str | None = None):
            return {"session": True}

        async def send_message(self, session, payload):
            self.calls += 1

            class Resp:
                def __init__(self, idx: int) -> None:
                    self.text = "done" if idx > 1 else ""
                    self.function_calls = []

            return Resp(self.calls)

        def parse_tool_calls(self, response):
            if self.calls == 1:
                return [{"id": "c1", "name": "read_file", "args": {"path": "README.md"}}]
            return []

        def format_tool_response(self, tool_name: str, result: str, call_id: str | None = None):
            return Part.from_function_response(name=tool_name, response={"result": result})

        def format_tool_error(self, tool_name: str, error: str, call_id: str | None = None):
            return Part.from_function_response(name=tool_name, response={"error": error})

        async def prune_history(self, session, max_turns: int):
            return session, False

    orig = os.getcwd()
    os.chdir(tmp_path)
    try:
        _init_git_repo(tmp_path)
        (tmp_path / "lib").mkdir()
        (tmp_path / "lib" / "checkpoint-protocol.md").write_text("# cp\n", encoding="utf-8")
        (tmp_path / "memory.md").write_text(
            """# Memory

## Config
- sandbox_mode: native

## Session Log
| Session ID | Start Time | End Time | Tasks Claimed | Outcome |
|---|---|---|---|---|

## Task Registry
| Task ID | Title | Type | Status | Owner | Depends On | Assigned Session | Checkpoint |
|---|---|---|---|---|---|---|---|
| T-001 | Read readme | change | pending | — | none | none | none |

## Task Details
### T-001: Read readme
- **Status**: pending
- **Estimated Effort**: small
""",
            encoding="utf-8",
        )
        with patch.dict(os.environ, {"GEMINI_API_KEY": "fake_key"}):
            orch = LLMOrchestrator(plugin_dir=".")
            prov = ToolOnceProvider()
            orch.provider = prov
            orch.providers = {"cloud": prov}
            await TaskExecutor(orch).execute_task("T-001", "Read readme")

        j = AsyncSessionJournal(tmp_path)
        idx = await j.read_index()
        assert idx["sessions"]
        sid = next(iter(idx["sessions"]))
        events = await j.read_events(sid)
        etypes = [e["event"] for e in events]
        assert "task_started" in etypes
        assert "llm_turn" in etypes
        assert "tool_call" in etypes
        assert "checkpoint" in etypes
        assert "task_completed" in etypes
        assert etypes.count("task_started") == 1
        assert etypes.count("task_completed") == 1
    finally:
        os.chdir(orig)


@pytest.mark.asyncio
async def test_resume_handler_reconciles_journal_and_is_idempotent(tmp_path):
    from yani_engine.commands.resume_handler import handle_resume

    orig = os.getcwd()
    os.chdir(tmp_path)
    try:
        _init_git_repo(tmp_path)
        (tmp_path / "memory.md").write_text(
            """# Memory

## Task Registry
| Task ID | Title | Type | Status | Owner | Depends On | Assigned Session | Checkpoint |
|---|---|---|---|---|---|---|---|
| T-001 | Interrupted Task | change | in_progress | S-crash | none | S-crash | none |

## Task Details
### T-001: Interrupted Task
- **Status**: in_progress
- **Owner**: S-crash
""",
            encoding="utf-8",
        )
        j = AsyncSessionJournal(tmp_path)
        await j.append_event("S-crash", "task_started", {"task_id": "T-001", "git_head": "deadbeef", "branch": "other"}, critical=True)
        await j.append_event("S-crash", "handoff", {"next_scope": "Reconcile T-001"}, critical=True)
        await j.update_index(
            lambda idx: idx["sessions"].setdefault("S-crash", {}).update(
                {"session_id": "S-crash", "status": "interrupted", "git_head": "deadbeef", "branch": "other", "next_scope": "Reconcile T-001"}
            )
        )

        mock_orch = MagicMock()
        mock_orch.journal = j
        with patch("yani_engine.core.config.config.verbose", False):
            # Fail-closed on git_drift without --force
            assert await handle_resume(mock_orch, []) is None
            res1 = await handle_resume(mock_orch, ["--force"])
            assert res1 == "execute"
            # Double resume must be idempotent (no tasks duplicated, second call sees no interrupted tasks)
            res2 = await handle_resume(mock_orch, ["--force"])
            assert res2 is None

        tasks = await TaskRegistryState().load_tasks()
        assert list(tasks.keys()) == ["T-001"]
        assert tasks["T-001"]["status"] == "pending"
    finally:
        os.chdir(orig)


def test_cli_help_includes_pause():
    repo_root = Path(__file__).resolve().parent.parent
    env = os.environ.copy()
    existing_pp = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = f"{repo_root}{os.pathsep}{existing_pp}" if existing_pp else str(repo_root)
    res = subprocess.run(
        [sys.executable, "-m", "yani_engine.cli.main", "--help"],
        cwd=str(repo_root),
        env=env,
        capture_output=True,
        text=True,
    )
    assert res.returncode == 0
    assert "pause" in res.stdout


@pytest.mark.asyncio
async def test_parallel_task_executors_isolate_sessions_and_signal_shutdown_reason(tmp_path):
    import asyncio
    from yani_engine.core.llm_provider import AbstractLLMProvider
    from yani_engine.core.orchestrator import LLMOrchestrator
    from yani_engine.core.task_executor import TaskExecutor

    class FastProvider(AbstractLLMProvider):
        async def create_chat_session(self, model_name: str, tools: list, system_instruction: str | None = None):
            return {"session": True}

        async def send_message(self, session, payload):
            await asyncio.sleep(0.02)

            class Resp:
                text = "ok"
                function_calls = []

            return Resp()

        def parse_tool_calls(self, response):
            return []

        def format_tool_response(self, tool_name: str, result: str, call_id: str | None = None):
            return {}

        def format_tool_error(self, tool_name: str, error: str, call_id: str | None = None):
            return {}

        async def prune_history(self, session, max_turns: int):
            return session, False

    orig = os.getcwd()
    os.chdir(tmp_path)
    try:
        _init_git_repo(tmp_path)
        (tmp_path / "lib").mkdir()
        (tmp_path / "lib" / "checkpoint-protocol.md").write_text("# cp\n", encoding="utf-8")
        (tmp_path / "memory.md").write_text(
            """# Memory

## Config
- sandbox_mode: native

## Session Log
| Session ID | Start Time | End Time | Tasks Claimed | Outcome |
|---|---|---|---|---|

## Task Registry
| Task ID | Title | Type | Status | Owner | Depends On | Assigned Session | Checkpoint |
|---|---|---|---|---|---|---|---|
| T-001 | Task 1 | change | pending | — | none | none | none |
| T-002 | Task 2 | change | pending | — | none | none | none |

## Task Details
### T-001: Task 1
- **Status**: pending
- **Estimated Effort**: small

### T-002: Task 2
- **Status**: pending
- **Estimated Effort**: small
""",
            encoding="utf-8",
        )
        with patch.dict(os.environ, {"GEMINI_API_KEY": "fake_key"}):
            orch = LLMOrchestrator(plugin_dir=".")
            prov = FastProvider()
            orch.provider = prov
            orch.providers = {"cloud": prov}
            await asyncio.gather(
                TaskExecutor(orch).execute_task("T-001", "Task 1"),
                TaskExecutor(orch).execute_task("T-002", "Task 2"),
            )

            j = AsyncSessionJournal(tmp_path)
            idx = await j.read_index()
            assert len(idx["sessions"]) == 2
            for sid, entry in idx["sessions"].items():
                assert entry["status"] == "completed"
                evs = await j.read_events(sid)
                task_ids = {e["data"].get("task_id") for e in evs if e.get("data", {}).get("task_id")}
                assert len(task_ids) == 1

            # Signal shutdown reason must not report budget exhaustion
            await orch._graceful_shutdown(reason="signal:SIGTERM")
            idx2 = await j.read_index()
            found_sig = False
            for sid in idx2["sessions"]:
                for e in await j.read_events(sid):
                    if e.get("data", {}).get("outcome") == "interrupted-signal:SIGTERM":
                        found_sig = True
            assert found_sig
    finally:
        os.chdir(orig)


def test_env_example_includes_journal_and_max_tokens():
    env_text = (Path(__file__).resolve().parent.parent / ".env.example").read_text(encoding="utf-8")
    for key in ("ANTHROPIC_MAX_TOKENS", "JOURNAL_ENABLED", "JOURNAL_MAX_BLOB_MB", "JOURNAL_RETENTION_DAYS"):
        assert key in env_text


@pytest.mark.asyncio
async def test_orchestrator_double_signal_and_cancelled_error_cleanup(tmp_path):
    import asyncio
    import signal
    from yani_engine.core.orchestrator import LLMOrchestrator

    orig = os.getcwd()
    os.chdir(tmp_path)
    try:
        _init_git_repo(tmp_path)
        (tmp_path / "memory.md").write_text(
            "## Task Registry\n| Task ID | Title | Type | Status | Owner | Depends On | Assigned Session | Checkpoint |\n|---|---|---|---|---|---|---|---|\n",
            encoding="utf-8",
        )
        registered_handlers = {}
        removed_signals = []
        loop = asyncio.get_running_loop()

        def fake_add_signal_handler(sig, cb):
            registered_handlers[sig] = cb

        def fake_remove_signal_handler(sig):
            removed_signals.append(sig)

        started = asyncio.Event()
        never_finish = asyncio.Event()

        async def slow_execute(_self, _args):
            started.set()
            await never_finish.wait()

        with patch.dict(os.environ, {"GEMINI_API_KEY": "fake_key"}), \
             patch("yani_engine.core.mcp_manager.connect_mcp", new_callable=AsyncMock), \
             patch("yani_engine.core.sandbox._teardown_warm_sandbox", new_callable=AsyncMock) as mock_teardown, \
             patch("yani_engine.core.archiver.archive_stale_sessions", new_callable=AsyncMock), \
             patch("yani_engine.core.executor.WaveExecutor.execute_pending_waves", slow_execute), \
             patch.object(loop, "add_signal_handler", side_effect=fake_add_signal_handler), \
             patch.object(loop, "remove_signal_handler", side_effect=fake_remove_signal_handler):
            orch = LLMOrchestrator(plugin_dir=".")
            orch.exit_stack.aclose = AsyncMock()
            run_task = asyncio.create_task(orch.run("execute", []))
            await started.wait()

            # Fire SIGTERM and SIGINT back-to-back
            registered_handlers[signal.SIGTERM]()
            registered_handlers[signal.SIGINT]()

            await asyncio.wait_for(run_task, timeout=5.0)

        assert signal.SIGTERM in removed_signals
        assert signal.SIGINT in removed_signals
        assert mock_teardown.await_count >= 1
        orch.exit_stack.aclose.assert_awaited_once()
        # Verify _graceful_shutdown executed only once despite double signal
        j = AsyncSessionJournal(tmp_path)
        idx = await j.read_index()
        handoffs = [
            e for sid in idx["sessions"] for e in await j.read_events(sid) if e["event"] == "handoff"
        ]
        assert len(handoffs) == 1
        assert orch._signal_tasks == set()
    finally:
        os.chdir(orig)


@pytest.mark.asyncio
async def test_backoff_emits_heartbeat_journal_event(tmp_path):
    from types import SimpleNamespace
    from yani_engine.core.agent_loop import AgentRunner
    from yani_engine.core.journal import AsyncSessionJournal

    journal = AsyncSessionJournal(tmp_path)
    orch = SimpleNamespace(journal=journal, active_session_id="S-hb", model="test-model")
    runner = AgentRunner(orch)  # type: ignore[arg-type]

    calls = 0

    class FakeProvider:
        async def send_message(self, _chat, _payload):
            nonlocal calls
            calls += 1
            if calls == 1:
                err = RuntimeError("429 RESOURCE_EXHAUSTED")
                err.status_code = 429  # type: ignore[attr-defined]
                raise err
            return SimpleNamespace(text="ok", usage=None, stop_reason="end_turn")

    with patch("yani_engine.core.agent_loop.asyncio.sleep", new_callable=AsyncMock):
        res = await runner._send_message_with_backoff(
            None,
            "hello",
            FakeProvider(),
            task_id="T-hb",
            session_id="S-hb",
        )
    assert res.text == "ok"
    await journal.flush()
    events = await journal.read_events("S-hb")
    heartbeats = [e for e in events if e["event"] == "heartbeat"]
    assert len(heartbeats) == 1
    assert heartbeats[0]["data"]["task_id"] == "T-hb"
    assert heartbeats[0]["data"]["attempt"] == 1


@pytest.mark.asyncio
async def test_telemetry_bind_journal_session_does_not_duplicate_domain_events(tmp_path):
    from types import SimpleNamespace
    from yani_engine.core.agent_loop import AgentRunner
    from yani_engine.core.journal import AsyncSessionJournal
    from yani_engine.core.telemetry import bind_journal_session, get_logger

    journal = AsyncSessionJournal(tmp_path)
    bind_journal_session(journal, "S-nodup")
    try:
        log = get_logger("test_nodup")
        log.info("task_started", task_id="T-1")
        log.info("llm_turn", task_id="T-1")
        log.info("tool_call", tool="read_file")
        log.info("task_completed", task_id="T-1")

        orch = SimpleNamespace(journal=journal, active_session_id="S-nodup", model="test-model")
        runner = AgentRunner(orch)  # type: ignore[arg-type]
        runner._record_llm_turn(
            SimpleNamespace(usage=None, stop_reason="end_turn"),
            SimpleNamespace(),
            "T-1",
            session_id="S-nodup",
        )
        await journal.flush()
        events = await journal.read_events("S-nodup")
        llm_turns = [e for e in events if e["event"] == "llm_turn"]
        assert len(llm_turns) == 1
        assert not [e for e in events if e["event"] in ("task_started", "tool_call", "task_completed")]
    finally:
        bind_journal_session(None, None)


@pytest.mark.asyncio
async def test_async_heartbeat_advances_staleness_clock(tmp_path):
    import socket
    from datetime import datetime, timedelta, timezone

    host = socket.gethostname()
    j = AsyncSessionJournal(tmp_path)
    await j.append_event("S-hb-int", "session_start", {"pid": os.getpid(), "hostname": host}, critical=True)
    stale_ts = (datetime.now(timezone.utc) - timedelta(seconds=1000)).isoformat()
    await j.update_index(
        lambda idx: idx["sessions"]["S-hb-int"].update(
            {"last_ts": stale_ts, "status": "active", "pid": os.getpid(), "hostname": host}
        )
    )
    stale_entry = (await j.read_index())["sessions"]["S-hb-int"]
    assert j.detect_session_status(stale_entry) == "interrupted"

    j.enqueue_event("S-hb-int", "heartbeat", {"attempt": 1})
    await j.flush()
    entry = (await j.read_index())["sessions"]["S-hb-int"]
    assert j.detect_session_status(entry) == "active"
