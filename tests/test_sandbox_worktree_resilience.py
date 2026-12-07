import os
import shutil
import subprocess
import pytest
from unittest.mock import patch, MagicMock
from yani_engine.core.sandbox import _ensure_warm_sandbox, _cleanup_all_sandboxes
from yani_engine.core.state import register_task_batch, update_task_registry_row


@pytest.mark.asyncio
async def test_pydantic_error_truncation_exact_message():
    """Verify that oversized invalid arguments produce a concise truncated error under 1600 chars."""
    huge_task = [
        {
            "id": "INVALID_" + ("A" * 30000),
            "title": "Title",
            "task_type": "change",
        }
    ]
    res = await register_task_batch(huge_task)
    assert "State mutation rejected: Invalid arguments" in res
    assert "[TRUNCATED: Payload too large. Ensure descriptions are concise.]" in res
    assert len(res) <= 1600


@pytest.mark.asyncio
@patch("subprocess.run")
async def test_worktree_branch_cleanup_on_manual_yani_deletion(mock_run, tmp_path):
    """Verify that _ensure_warm_sandbox prunes worktrees and deletes the branch unconditionally."""
    original_cwd = os.getcwd()
    os.chdir(tmp_path)

    try:
        # Configure mock return values
        def fake_run(cmd, *args, **kwargs):
            res = MagicMock()
            res.returncode = 0
            if "rev-parse" in cmd:
                res.stdout = "true"
            elif "docker" in cmd and "ps" in cmd:
                res.stdout = ""
            elif "docker" in cmd and "inspect" in cmd:
                res.stdout = "true"
            else:
                res.stdout = ""
            return res

        mock_run.side_effect = fake_run

        active_id = "test-worker-resilience"
        success = await _ensure_warm_sandbox(worker_id=active_id)
        assert success is True

        # Verify git worktree prune was invoked before or during setup
        prune_calls = [
            c for c in mock_run.call_args_list if c[0][0][:3] == ["git", "worktree", "prune"]
        ]
        assert len(prune_calls) >= 1

        # Verify branch deletion was invoked unconditionally
        branch_del_calls = [
            c for c in mock_run.call_args_list
            if c[0][0][:4] == ["git", "branch", "-D", f"yani-worker-{active_id}"]
        ]
        assert len(branch_del_calls) >= 1
    finally:
        os.chdir(original_cwd)


@pytest.mark.asyncio
async def test_diagnostics_1hop_breakage_detected_and_bounded():
    import json
    from types import SimpleNamespace
    from unittest.mock import AsyncMock, MagicMock

    from yani_engine.core.task_executor import run_scoped_diagnostics_sweep

    called_files = []

    async def _fake_call_tool(tool_name, arguments=None):
        fp = arguments["filePath"]
        called_files.append(fp)
        if fp == "dep_1hop.py":
            diags = [
                {
                    "file": "dep_1hop.py",
                    "line": 12,
                    "code": "reportArgumentType",
                    "message": "Expected 2 args " + ("X" * 200),
                }
                for _ in range(15)
            ]
            return SimpleNamespace(content=[SimpleNamespace(text=json.dumps(diags))])
        return SimpleNamespace(content=[SimpleNamespace(text="[]")])

    lsp_sess = MagicMock()
    lsp_sess.call_tool = AsyncMock(side_effect=_fake_call_tool)
    orch = SimpleNamespace(mcp_sessions={"mcp_language_server": lsp_sess})

    has_err, digest = await run_scoped_diagnostics_sweep(
        orch,
        edited_files={"edited.py"},
        direct_dependents={"dep_1hop.py"},
        transitive_dependents={"dep_2hop.py"},
        pre_sources={"edited.py": "def fn(a):\n    return a + 1\n"},
        post_sources={"edited.py": "def fn(a):\n    return a + 2\n"},
    )
    assert has_err is True
    assert len(digest) <= 1600
    assert "dep_1hop.py:12:reportArgumentType:" in digest
    assert called_files == ["dep_1hop.py", "edited.py"]
    assert "dep_2hop.py" not in called_files


@pytest.mark.asyncio
async def test_diagnostics_transitive_escalation_only_on_export_change():
    from types import SimpleNamespace
    from unittest.mock import AsyncMock, MagicMock

    from yani_engine.core.task_executor import run_scoped_diagnostics_sweep

    called_files = []

    async def _fake_call_tool(tool_name, arguments=None):
        called_files.append(arguments["filePath"])
        return SimpleNamespace(content=[SimpleNamespace(text="[]")])

    lsp_sess = MagicMock()
    lsp_sess.call_tool = AsyncMock(side_effect=_fake_call_tool)
    orch = SimpleNamespace(mcp_sessions={"mcp_language_server": lsp_sess})

    has_err, _ = await run_scoped_diagnostics_sweep(
        orch,
        edited_files={"edited.py"},
        direct_dependents={"dep_1hop.py"},
        transitive_dependents={"dep_2hop.py"},
        pre_sources={"edited.py": "def fn(a):\n    return a\n"},
        post_sources={"edited.py": "def fn(a, b):\n    return a + b\n"},
    )
    assert has_err is False
    assert called_files == ["dep_1hop.py", "dep_2hop.py", "edited.py"]


@pytest.mark.asyncio
async def test_diagnostics_timeout_fails_closed():
    import asyncio
    from types import SimpleNamespace
    from unittest.mock import AsyncMock, MagicMock

    from yani_engine.core.task_executor import run_scoped_diagnostics_sweep

    async def _slow_diag(*_a, **_kw):
        await asyncio.sleep(0.2)
        return SimpleNamespace(content=[])

    lsp_sess = MagicMock()
    lsp_sess.call_tool = AsyncMock(side_effect=_slow_diag)
    guard = MagicMock()
    guard.timeout_ms_for.return_value = 20  # 20ms
    orch = SimpleNamespace(mcp_sessions={"mcp_language_server": lsp_sess}, mcp_policy_guard=guard)

    with pytest.raises(RuntimeError, match="timed out"):
        await run_scoped_diagnostics_sweep(
            orch,
            edited_files={"edited.py"},
            direct_dependents=set(),
            transitive_dependents=set(),
            pre_sources={"edited.py": "x = 1\n"},
            post_sources={"edited.py": "x = 2\n"},
        )


@pytest.mark.asyncio
async def test_diagnostics_clean_text_and_exclude_yani_shadow_and_relative_imports(tmp_path):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock, MagicMock

    from yani_engine.core.task_executor import (
        _compute_import_dependents,
        run_scoped_diagnostics_sweep,
    )

    # Clean plain-text response must not raise LSP_RAW
    lsp_sess = MagicMock()
    lsp_sess.call_tool = AsyncMock(
        return_value=SimpleNamespace(content=[SimpleNamespace(text="No diagnostics found.")])
    )
    orch = SimpleNamespace(mcp_sessions={"mcp_language_server": lsp_sess})
    has_err, digest = await run_scoped_diagnostics_sweep(
        orch,
        edited_files={"a.py"},
        direct_dependents=set(),
        transitive_dependents=set(),
        pre_sources={"a.py": "x = 1\n"},
        post_sources={"a.py": "x = 1\n"},
    )
    assert has_err is False
    assert digest == ""

    # .yani/shadow_* must be excluded and relative imports resolved
    (tmp_path / "pkg").mkdir()
    (tmp_path / "pkg" / "__init__.py").write_text("", encoding="utf-8")
    (tmp_path / "pkg" / "utils.py").write_text("def helper():\n    return 1\n", encoding="utf-8")
    (tmp_path / "pkg" / "caller.py").write_text("from . import utils\n", encoding="utf-8")
    (tmp_path / ".yani" / "shadow_w1" / "pkg").mkdir(parents=True)
    (tmp_path / ".yani" / "shadow_w1" / "pkg" / "shadow_caller.py").write_text(
        "from pkg import utils\n", encoding="utf-8"
    )

    direct, transitive = _compute_import_dependents({"pkg/utils.py"}, tmp_path)
    assert "pkg/caller.py" in direct
    assert all(not p.startswith(".yani/") for p in direct | transitive)
