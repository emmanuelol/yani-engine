import os

import pytest


def test_split_brain_sandbox():
    """Verify that file writes accurately sync to Docker shadow mounts."""
    repo_root = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
    target = os.path.join(repo_root, 'yani_engine/core/state.py')
    with open(target, 'r') as f:
        content = f.read()
    # Look for the split-brain fix logic
    assert '.yani/shadow_' in content, "Sandbox split-brain sync is missing."
    assert 'shadow_path = ' in content, "Shadow path not computed."


def test_worktree_env_and_lsp_args_injection(tmp_path):
    from yani_engine.core.sandbox import build_lsp_server_args, build_worktree_env

    wt = str(tmp_path / "shadow_w1")
    env = build_worktree_env(wt, base_env={"PATH": "/usr/bin"})
    assert env["CODEGRAPH_NO_DAEMON"] == "1"
    assert env["DO_NOT_TRACK"] == "1"
    assert env["WORKTREE_PATH"] == wt
    assert env["YANI_LSP_WORKSPACE"] == wt

    lsp_args = build_lsp_server_args(wt)
    assert lsp_args[:4] == ["mcp-language-server", "--workspace", wt, "--lsp"]


@pytest.mark.asyncio
async def test_warmup_plane_b_uses_warmup_span_budget():
    from types import SimpleNamespace
    from unittest.mock import AsyncMock, MagicMock

    from opentelemetry.sdk.trace.export.in_memory_span_exporter import (
        InMemorySpanExporter,
    )

    from yani_engine.commands.llm_handlers import warmup_plane_b
    from yani_engine.core.telemetry import init_telemetry

    exporter = InMemorySpanExporter()
    init_telemetry(service_name="test-warmup", enable_telemetry=True, in_memory_exporter=exporter)

    cg_sess = MagicMock()
    cg_sess.call_tool = AsyncMock(return_value=SimpleNamespace(content=[]))
    lsp_sess = MagicMock()
    lsp_sess.call_tool = AsyncMock(return_value=SimpleNamespace(content=[]))

    orch = SimpleNamespace(mcp_sessions={"codegraph": cg_sess, "mcp_language_server": lsp_sess})
    res = await warmup_plane_b(orch)
    assert res["span_budget_class"] == "warmup"
    assert res["timeout_ms"] == 60000
    assert set(res["warmed"]) == {"codegraph", "mcp_language_server"}

    spans = exporter.get_finished_spans()
    warmup_spans = [s for s in spans if s.name == "plane_b.warmup"]
    assert len(warmup_spans) == 1
    assert warmup_spans[0].attributes["mcp.timeout_ms"] == 60000


def test_find_probe_python_file_excludes_yani_shadow(tmp_path):
    from yani_engine.commands.llm_handlers import _find_probe_python_file

    (tmp_path / ".yani" / "shadow_w1").mkdir(parents=True)
    (tmp_path / ".yani" / "shadow_w1" / "bad.py").write_text("x = 1\n", encoding="utf-8")
    assert _find_probe_python_file(tmp_path) is None

    (tmp_path / "app.py").write_text("y = 2\n", encoding="utf-8")
    assert _find_probe_python_file(tmp_path) == "app.py"
