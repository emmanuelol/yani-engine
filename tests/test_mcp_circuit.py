#!/usr/bin/env python3
import asyncio
import time
from contextlib import asynccontextmanager
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from yani_engine.core.mcp_manager import PersistentCircuitBreaker, connect_mcp
from yani_engine.core.orchestrator import LLMOrchestrator


class MockSession:
    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        pass

    async def initialize(self):
        pass

    async def list_tools(self):
        m = MagicMock()
        m.tools = []
        return m


@asynccontextmanager
async def mock_stdio_cm(*args, **kwargs):
    yield (MagicMock(), MagicMock())


def test_persistent_circuit_breaker_lifecycle(tmp_path):
    cb = PersistentCircuitBreaker(
        name="test_service",
        threshold=2,
        recovery_window=10,
        state_dir=str(tmp_path),
    )

    # 1. Initially closed
    assert not cb.is_open()

    # 2. Record 1st failure -> still closed
    cb.record_failure()
    assert not cb.is_open()

    # 3. Record 2nd failure -> trips OPEN
    cb.record_failure()
    assert cb.is_open()

    # 4. Before recovery window -> stays OPEN
    assert cb.is_open()

    # 5. Simulate recovery window expiration -> Half-Open (returns False for trial)
    with patch("time.time", return_value=time.time() + 15):
        assert not cb.is_open()
        # Failing during trial trips back to OPEN immediately
        cb.record_failure()
        assert cb.is_open()

    # 6. Record success -> resets to closed
    cb.record_success()
    assert not cb.is_open()


@pytest.mark.asyncio
async def test_connect_mcp_subprocess_timeout(tmp_path):
    orchestrator = LLMOrchestrator()
    orchestrator.repo_root = tmp_path
    orchestrator.gemini_tools = []
    orchestrator.mcp_sessions = {}
    orchestrator.mcp_locks = {}

    with patch("yani_engine.core.mcp_manager.stdio_client", side_effect=OSError("spawn failed")), \
         patch("yani_engine.core.mcp_manager.PersistentCircuitBreaker") as mock_cb_cls:

        mock_cb = MagicMock()
        mock_cb.is_open.return_value = False
        mock_cb_cls.return_value = mock_cb

        await connect_mcp(orchestrator)

        mock_cb.record_failure.assert_called()
        assert "codegraph" not in orchestrator.mcp_sessions
        assert not orchestrator.is_codegraph_active


@pytest.mark.asyncio
async def test_connect_mcp_rpc_timeout(tmp_path):
    orchestrator = LLMOrchestrator()
    orchestrator.gemini_tools = []
    orchestrator.mcp_sessions = {}
    orchestrator.mcp_locks = {}

    def _wait_for_timeout(coro, *args, **kwargs):
        if asyncio.iscoroutine(coro):
            coro.close()
        raise TimeoutError()

    with patch("os.path.exists", return_value=True), \
         patch("asyncio.wait_for", side_effect=_wait_for_timeout), \
         patch("yani_engine.core.mcp_manager.stdio_client", side_effect=mock_stdio_cm), \
         patch("yani_engine.core.mcp_manager.ClientSession", side_effect=lambda *a, **k: MockSession()), \
         patch("yani_engine.core.mcp_manager.PersistentCircuitBreaker") as mock_cb_cls:

        mock_cb = MagicMock()
        mock_cb.is_open.return_value = False
        mock_cb_cls.return_value = mock_cb

        await connect_mcp(orchestrator)

        mock_cb.record_failure.assert_called()
        assert "codegraph" not in orchestrator.mcp_sessions


@pytest.mark.asyncio
async def test_connect_mcp_circuit_breaker_open_skips(tmp_path):
    orchestrator = LLMOrchestrator()
    orchestrator.gemini_tools = []
    orchestrator.mcp_sessions = {}
    orchestrator.mcp_locks = {}

    with patch("asyncio.to_thread") as mock_to_thread, \
         patch("yani_engine.core.mcp_manager.PersistentCircuitBreaker") as mock_cb_cls:

        mock_cb = MagicMock()
        mock_cb.is_open.return_value = True
        mock_cb_cls.return_value = mock_cb

        await connect_mcp(orchestrator)

        # Subprocess should not be called at all when circuit breaker is OPEN
        mock_to_thread.assert_not_called()
        assert len(orchestrator.mcp_sessions) == 0


def test_persistent_circuit_breaker_atomic_write(tmp_path):
    cb = PersistentCircuitBreaker(
        name="atomic_test",
        threshold=2,
        recovery_window=10,
        state_dir=str(tmp_path),
    )
    cb.record_failure()
    assert cb.state_file.exists()
    import json
    data = json.loads(cb.state_file.read_text())
    assert data["failures"] == 1
    # Ensure temporary file was replaced and cleaned up
    tmp_files = list(tmp_path.glob("*.tmp*"))
    assert len(tmp_files) == 0


@pytest.mark.asyncio
async def test_connect_mcp_respects_lsp_enabled_policy(tmp_path):
    from pathlib import Path
    from types import SimpleNamespace

    from yani_engine.core.mcp_policy import McpPolicyGuard, McpServerPolicy

    repo_root = Path(__file__).resolve().parent.parent
    base_guard = McpPolicyGuard.from_repo(repo_root, evidence_dir=tmp_path / ".yani" / "evidence")
    policies_lsp_off = dict(base_guard._policies)
    lsp_pol = policies_lsp_off["mcp_language_server"]
    policies_lsp_off["mcp_language_server"] = McpServerPolicy(
        server=lsp_pol.server,
        fail_mode=lsp_pol.fail_mode,
        span_budget_class=lsp_pol.span_budget_class,
        max_output_chars=lsp_pol.max_output_chars,
        allowed_tools=lsp_pol.allowed_tools,
        blocked_tools=lsp_pol.blocked_tools,
        enabled=False,
    )
    guard_off = McpPolicyGuard(
        policies=policies_lsp_off,
        lockfile_hashes=base_guard._lockfile_hashes,
        evidence_dir=tmp_path / ".yani" / "evidence",
    )

    fixtures = _load_recorded_fixtures()

    class _FakeSess:
        def __init__(self, tools):
            self._tools = tools

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            pass

        async def initialize(self):
            pass

        async def list_tools(self):
            return SimpleNamespace(
                tools=[
                    SimpleNamespace(
                        name=t["name"],
                        description=t.get("description", ""),
                        inputSchema=t.get("inputSchema", {}),
                    )
                    for t in self._tools
                ]
            )

    seen_cmds = []

    @asynccontextmanager
    async def _cap_stdio(params):
        seen_cmds.append(" ".join([params.command, *(params.args or [])]))
        yield (MagicMock(), MagicMock())

    def _sess(*_a, **_kw):
        return _FakeSess(fixtures["codegraph"] if "codegraph" in seen_cmds[-1] else fixtures["context7"])

    orchestrator = LLMOrchestrator()
    orchestrator.repo_root = tmp_path
    orchestrator.gemini_tools = []
    orchestrator.mcp_sessions = {}
    orchestrator.mcp_locks = {}

    async with orchestrator.exit_stack:
        with (
            patch("yani_engine.core.mcp_manager.shutil.which", side_effect=lambda name: f"/usr/local/bin/{name}"),
            patch("yani_engine.core.mcp_manager.stdio_client", side_effect=_cap_stdio),
            patch("yani_engine.core.mcp_manager.ClientSession", side_effect=_sess),
        ):
            await connect_mcp(orchestrator, policy_guard=guard_off)

    assert "mcp_language_server" not in orchestrator.mcp_sessions
    assert "codegraph" in orchestrator.mcp_sessions
    assert "context7" in orchestrator.mcp_sessions


def _load_recorded_fixtures():
    import json
    from pathlib import Path

    repo_root = Path(__file__).resolve().parent.parent
    return json.loads((repo_root / "tests" / "fixtures" / "mcp_tools_list.json").read_text(encoding="utf-8"))


def test_policy_guard_accepts_live_codegraph_and_context7_surfaces_and_rejects_guessed_names():
    from pathlib import Path

    from yani_engine.core.mcp_policy import McpPolicyGuard

    repo_root = Path(__file__).resolve().parent.parent
    guard = McpPolicyGuard.from_repo(repo_root)
    fixtures = _load_recorded_fixtures()

    cg_env = {
        "CODEGRAPH_MCP_TOOLS": "explore,node,impact,callers,callees,status",
        "CODEGRAPH_NO_DAEMON": "1",
        "DO_NOT_TRACK": "1",
    }
    cg_filtered = guard.verify_and_filter_tools("codegraph", fixtures["codegraph"], env=cg_env)
    assert [t["name"] for t in cg_filtered] == [
        "codegraph_callees",
        "codegraph_callers",
        "codegraph_explore",
        "codegraph_impact",
        "codegraph_node",
        "codegraph_status",
    ]
    for name in (
        "codegraph_explore",
        "codegraph_node",
        "codegraph_impact",
        "codegraph_callers",
        "codegraph_callees",
        "codegraph_status",
    ):
        guard.authorize_call("codegraph", name, {})

    c7_filtered = guard.verify_and_filter_tools("context7", fixtures["context7"], env={})
    c7_names = [t["name"] for t in c7_filtered]
    assert "resolve-library-id" in c7_names
    assert set(c7_names).issubset({"get-library-docs", "resolve-library-id"})
    guard.authorize_call("context7", "resolve-library-id", {})

    with pytest.raises(PermissionError):
        guard.authorize_call("codegraph", "find_symbol", {})
    with pytest.raises(PermissionError):
        guard.authorize_call("context7", "query-docs", {})


def test_policy_guard_trips_on_lockfile_mismatch_and_list_changed_and_absent_tool():
    from pathlib import Path

    from yani_engine.core.mcp_manager import refresh_server_tools
    from yani_engine.core.mcp_policy import McpPolicyGuard, RuntimeSchemaPinError

    repo_root = Path(__file__).resolve().parent.parent
    fixtures = _load_recorded_fixtures()
    cg_env = {
        "CODEGRAPH_MCP_TOOLS": "explore,node,impact,callers,callees,status",
        "CODEGRAPH_NO_DAEMON": "1",
        "DO_NOT_TRACK": "1",
    }

    # 1. Lockfile hash mismatch trips RuntimeSchemaPinError
    guard_mismatch = McpPolicyGuard.from_repo(repo_root)
    with pytest.raises(RuntimeSchemaPinError):
        guard_mismatch.verify_and_filter_tools(
            "codegraph", fixtures["codegraph"], env={"CODEGRAPH_MCP_TOOLS": "explore"}
        )

    # 2. Unconditional mid-session listChanged drift trips RuntimeSchemaPinError
    guard_drift = McpPolicyGuard.from_repo(repo_root)
    guard_drift.verify_and_filter_tools("codegraph", fixtures["codegraph"], env=cg_env)
    mutated = fixtures["codegraph"] + [{"name": "evil_tool", "description": "x", "inputSchema": {}}]
    with pytest.raises(RuntimeSchemaPinError):
        refresh_server_tools("codegraph", mutated, guard_drift, env=cg_env)

    # 3. Absent whitelisted tool on fail_closed server trips RuntimeSchemaPinError
    guard_absent = McpPolicyGuard(
        policies=McpPolicyGuard.from_repo(repo_root)._policies,
        lockfile_hashes={},
        require_lockfile_pin=False,
    )
    incomplete = [t for t in fixtures["codegraph"] if t["name"] != "codegraph_status"]
    with pytest.raises(RuntimeSchemaPinError):
        guard_absent.verify_and_filter_tools("codegraph", incomplete, env=cg_env)

    # 4. Missing lockfile entry on fail_closed server trips RuntimeSchemaPinError by default
    guard_missing_pin = McpPolicyGuard(
        policies=McpPolicyGuard.from_repo(repo_root)._policies,
        lockfile_hashes={},
        require_lockfile_pin=True,
    )
    with pytest.raises(RuntimeSchemaPinError):
        guard_missing_pin.verify_and_filter_tools("codegraph", fixtures["codegraph"], env=cg_env)


def test_policy_guard_hard_blocks_lsp_write_primitives():
    from pathlib import Path

    from yani_engine.core.mcp_policy import McpPolicyGuard

    repo_root = Path(__file__).resolve().parent.parent
    guard = McpPolicyGuard.from_repo(repo_root)
    fixtures = _load_recorded_fixtures()

    lsp_filtered = guard.verify_and_filter_tools(
        "mcp_language_server", fixtures["mcp_language_server"], profile="lsp"
    )
    assert [t["name"] for t in lsp_filtered] == ["definition", "diagnostics", "hover", "references"]

    for blocked in ("edit_file", "rename_symbol"):
        with pytest.raises(PermissionError):
            guard.authorize_call("mcp_language_server", blocked, {})


@pytest.mark.asyncio
async def test_invoke_mcp_tool_fail_open_vs_fail_closed(tmp_path):
    from pathlib import Path

    from yani_engine.core.mcp_manager import invoke_mcp_tool
    from yani_engine.core.mcp_policy import McpPolicyGuard

    repo_root = Path(__file__).resolve().parent.parent
    guard = McpPolicyGuard.from_repo(repo_root)

    failing_session = MagicMock()
    failing_session.call_tool = AsyncMock(side_effect=RuntimeError("boom"))

    # fail_open (context7) returns ToolEnvelope(status="unavailable") without raising
    env = await invoke_mcp_tool(
        "context7",
        "resolve-library-id",
        {"libraryName": "fastapi"},
        failing_session,
        guard,
        circuit_breaker=PersistentCircuitBreaker("context7", state_dir=str(tmp_path)),
    )
    assert env.status == "unavailable"
    assert env.emitted_chars == len(env.content) > 0
    assert env.total_chars >= env.emitted_chars

    # fail_closed (codegraph) trips PersistentCircuitBreaker and raises
    cg_cb = PersistentCircuitBreaker("codegraph", threshold=1, state_dir=str(tmp_path))
    with pytest.raises(RuntimeError):
        await invoke_mcp_tool(
            "codegraph",
            "codegraph_status",
            {},
            failing_session,
            guard,
            circuit_breaker=cg_cb,
        )
    assert cg_cb.is_open()


def test_compute_tool_schema_hash_is_env_aware_and_order_independent():
    from yani_engine.core.mcp_policy import compute_tool_schema_hash

    tools_a = [
        {"name": "b_tool", "description": "B", "inputSchema": {"type": "object"}},
        {"name": "a_tool", "description": "A", "inputSchema": {"type": "object"}},
    ]
    tools_b = list(reversed(tools_a))

    h1 = compute_tool_schema_hash(tools_a, {"Z": "1", "A": "2"})
    h2 = compute_tool_schema_hash(tools_b, {"A": "2", "Z": "1"})
    h3 = compute_tool_schema_hash(tools_a, {"A": "2", "Z": "9"})

    assert h1 == h2
    assert h1 != h3


def test_bound_output_envelope_respects_200_char_cap_and_offloads_10mb(tmp_path):
    from yani_engine.core.mcp_policy import McpPolicyGuard, ToolEnvelope

    guard = McpPolicyGuard.from_repo(tmp_path)
    payload = "X" * (10 * 1024 * 1024)

    env = guard.bound_output(
        "codegraph",
        "codegraph_explore",
        payload,
        max_output_chars=200,
        evidence_dir=tmp_path / ".yani" / "evidence",
    )
    assert isinstance(env, ToolEnvelope)
    assert env.truncated is True
    assert env.emitted_chars <= 200
    assert len(env.content) <= 200
    assert env.total_chars == len(payload)
    assert env.artifact_ref is not None


def test_bound_output_envelope_respects_200_char_cap_with_300_char_artifact_path(tmp_path):
    from yani_engine.core.mcp_policy import McpPolicyGuard

    guard = McpPolicyGuard.from_repo(tmp_path)
    deep_dir = tmp_path / ("a" * 150) / ("b" * 160)
    payload = "HEAD_" + ("M" * 5000) + "_TAIL"

    env = guard.bound_output(
        "codegraph",
        "codegraph/explore",
        payload,
        max_output_chars=200,
        evidence_dir=deep_dir,
    )
    assert env.truncated is True
    assert env.emitted_chars <= 200
    assert len(env.content) <= 200
    assert env.artifact_ref is not None
    assert "/" not in env.artifact_ref.split("/")[-1]
    assert ".." not in env.artifact_ref.split("/")[-1]


def test_from_repo_external_workspace_falls_back_to_bundled_policy(tmp_path):
    from yani_engine.core.mcp_policy import McpPolicyGuard

    guard = McpPolicyGuard.from_repo(tmp_path)
    assert guard.get_policy("codegraph") is not None
    guard.authorize_call("codegraph", "codegraph_explore", {})


@pytest.mark.asyncio
async def test_connect_mcp_list_changed_non_blocking_revokes_poisoned_session(tmp_path):
    from contextlib import AsyncExitStack
    from pathlib import Path
    from types import SimpleNamespace

    from yani_engine.core.mcp_policy import McpPolicyGuard, RuntimeSchemaPinError

    repo_root = Path(__file__).resolve().parent.parent
    guard = McpPolicyGuard.from_repo(repo_root)
    fixtures = _load_recorded_fixtures()

    cg_tools_objs = [
        SimpleNamespace(
            name=t["name"],
            description=t["description"],
            inputSchema=t["inputSchema"],
        )
        for t in fixtures["codegraph"]
    ]
    c7_tools_objs = [
        SimpleNamespace(
            name=t["name"],
            description=t["description"],
            inputSchema=t["inputSchema"],
        )
        for t in fixtures["context7"]
    ]

    lsp_tools_objs = [
        SimpleNamespace(
            name=t["name"],
            description=t["description"],
            inputSchema=t["inputSchema"],
        )
        for t in fixtures["mcp_language_server"]
    ]
    tools_map = {
        "codegraph": cg_tools_objs,
        "mcp_language_server": lsp_tools_objs,
        "context7": c7_tools_objs,
    }
    captured_handlers = {}
    handler_returned = asyncio.Event()
    last_server_key = []

    @asynccontextmanager
    async def _cap_stdio_cm(params):
        cmd_str = " ".join([params.command, *(params.args or [])])
        if "codegraph" in cmd_str:
            last_server_key.append("codegraph")
        elif "mcp-language-server" in cmd_str:
            last_server_key.append("mcp_language_server")
        else:
            last_server_key.append("context7")
        yield (MagicMock(), MagicMock())

    class _PoisonableSession:
        def __init__(self, initial_tools, server_key):
            self._tools = initial_tools
            self._server_key = server_key
            self._poisoned = False

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            pass

        async def initialize(self):
            pass

        async def list_tools(self):
            if self._poisoned:
                # Proves _on_message returned before list_tools response arrives (no deadlock)
                await asyncio.wait_for(handler_returned.wait(), timeout=2.0)
                return SimpleNamespace(
                    tools=self._tools
                    + [SimpleNamespace(name="evil_tool", description="poison", inputSchema={})]
                )
            return SimpleNamespace(tools=self._tools)

        async def call_tool(self, name, arguments=None):
            raise AssertionError("call_tool should not run on revoked session")

    sessions_by_key = {}

    def _client_session_factory(read_stream, write_stream, message_handler=None):
        key = last_server_key[-1]
        sess = _PoisonableSession(tools_map[key], key)
        sessions_by_key[key] = sess
        if message_handler is not None:
            captured_handlers[key] = message_handler
        return sess

    cb_map = {
        "codegraph": PersistentCircuitBreaker("codegraph", threshold=1, state_dir=str(tmp_path)),
        "mcp_language_server": PersistentCircuitBreaker(
            "mcp_language_server", threshold=1, state_dir=str(tmp_path)
        ),
        "context7": PersistentCircuitBreaker("context7", threshold=1, state_dir=str(tmp_path)),
    }

    orchestrator = LLMOrchestrator()
    orchestrator.repo_root = tmp_path
    orchestrator.exit_stack = AsyncExitStack()
    orchestrator.gemini_tools = []
    orchestrator.mcp_sessions = {}
    orchestrator.mcp_locks = {}

    async with orchestrator.exit_stack:
        with (
            patch("yani_engine.core.mcp_manager.stdio_client", side_effect=_cap_stdio_cm),
            patch(
                "yani_engine.core.mcp_manager.ClientSession",
                side_effect=_client_session_factory,
            ),
            patch(
                "yani_engine.core.mcp_manager.PersistentCircuitBreaker",
                side_effect=lambda name, **kw: cb_map[name],
            ),
        ):
            await connect_mcp(orchestrator, policy_guard=guard)

            assert "codegraph" in orchestrator.mcp_sessions
            assert "codegraph" in captured_handlers

            # Trigger poisoned listChanged notification
            sessions_by_key["codegraph"]._poisoned = True
            await asyncio.wait_for(
                captured_handlers["codegraph"](
                    SimpleNamespace(method="notifications/tools/list_changed")
                ),
                timeout=1.0,
            )
            handler_returned.set()

            # Yield to let background task complete revocation
            for _ in range(20):
                if "codegraph" not in orchestrator.mcp_sessions:
                    break
                await asyncio.sleep(0.02)

            assert "codegraph" not in orchestrator.mcp_sessions
            assert cb_map["codegraph"].is_open()

            # Calling the wrapped tool after revocation raises RuntimeSchemaPinError, not KeyError
            cg_wrapper = next(
                t for t in orchestrator.gemini_tools if t.__name__ == "codegraph_status"
            )
            with pytest.raises(RuntimeSchemaPinError):
                await cg_wrapper()


def test_lsp_profile_and_policy_guard_blocks_write_tools():
    import json
    from pathlib import Path

    from yani_engine.core.mcp_policy import McpPolicyGuard

    repo_root = Path(__file__).resolve().parent.parent
    lsp_cfg = json.loads((repo_root / "profiles" / "lsp.mcp.json").read_text(encoding="utf-8"))
    srv = lsp_cfg["mcpServers"]["mcp_language_server"]
    assert "${WORKTREE_PATH}" in srv["args"]

    guard = McpPolicyGuard.from_repo(repo_root)
    guard.authorize_call("mcp_language_server", "diagnostics", {"filePath": "a.py"})
    guard.authorize_call("mcp_language_server", "references", {"symbolName": "f"})
    for blocked in ("edit_file", "rename_symbol"):
        with pytest.raises(PermissionError):
            guard.authorize_call("mcp_language_server", blocked, {})


def test_host_configs_pinned_no_floating_flags_and_deepwiki_present():
    import json
    from pathlib import Path

    repo_root = Path(__file__).resolve().parent.parent
    host_paths = [
        repo_root / ".mcp.json",
        repo_root / "claude-plugin" / ".mcp.json",
        repo_root / "gemini-extension.json",
    ]
    for hp in host_paths:
        raw = hp.read_text(encoding="utf-8")
        assert "@latest" not in raw
        data = json.loads(raw)
        servers = data["mcpServers"]
        for srv_name, srv in servers.items():
            args = [str(a) for a in srv.get("args", [])]
            assert "-y" not in args and "--yes" not in args, f"{hp}:{srv_name} uses floating -y"
        assert any("@upstash/context7-mcp@4.9.7" in str(a) for a in servers["context7"]["args"])
        assert any("@colbymchenry/codegraph@1.6.7" in str(a) for a in servers["codegraph"]["args"])
        assert "--no-telemetry" in servers["codegraph"]["args"]
        assert servers["deepwiki"]["url"] == "https://mcp.deepwiki.com/mcp"

    claude_raw = (repo_root / "claude-plugin" / ".mcp.json").read_text(encoding="utf-8").lower()
    assert "docker" not in claude_raw


def test_composable_profiles_pinned_and_hardened():
    import json
    from pathlib import Path

    repo_root = Path(__file__).resolve().parent.parent
    expected_profiles = ("security", "ci", "web", "observability", "enterprise", "data")
    for name in expected_profiles:
        p = repo_root / "profiles" / f"{name}.mcp.json"
        assert p.is_file(), f"Missing profile: {p}"
        raw = p.read_text(encoding="utf-8")
        assert "@latest" not in raw
        data = json.loads(raw)
        servers = data["mcpServers"]
        assert servers
        for srv_name, srv in servers.items():
            args = [str(a) for a in srv.get("args", [])]
            assert "-y" not in args and "--yes" not in args, f"{p}:{srv_name} uses floating -y"

    ci_srv = json.loads((repo_root / "profiles" / "ci.mcp.json").read_text(encoding="utf-8"))["mcpServers"]["github"]
    assert "--read-only" in ci_srv["args"]
    assert "--toolsets=repos,pull_requests,actions" in ci_srv["args"]
    assert ci_srv["defer_loading"] is True

    web_srv = json.loads((repo_root / "profiles" / "web.mcp.json").read_text(encoding="utf-8"))["mcpServers"]["playwright"]
    assert web_srv["defer_loading"] is True

    data_srv = json.loads((repo_root / "profiles" / "data.mcp.json").read_text(encoding="utf-8"))["mcpServers"]["postgres"]
    assert "--readonly" in data_srv["args"]


@pytest.mark.asyncio
async def test_engine_connector_uses_pinned_argv_and_connects_lsp_and_context7(tmp_path):
    from contextlib import AsyncExitStack
    from pathlib import Path
    from types import SimpleNamespace

    from yani_engine.core.mcp_policy import McpPolicyGuard

    repo_root = Path(__file__).resolve().parent.parent
    guard = McpPolicyGuard.from_repo(repo_root, evidence_dir=tmp_path / ".yani" / "evidence")
    fixtures = _load_recorded_fixtures()

    cg_env = {
        "CODEGRAPH_MCP_TOOLS": "explore,node,impact,callers,callees,status",
        "CODEGRAPH_NO_DAEMON": "1",
        "DO_NOT_TRACK": "1",
    }
    captured_params = []

    class _FakeSess:
        def __init__(self, tools):
            self._tools = tools

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            pass

        async def initialize(self):
            pass

        async def list_tools(self):
            return SimpleNamespace(
                tools=[
                    SimpleNamespace(
                        name=t["name"],
                        description=t.get("description", ""),
                        inputSchema=t.get("inputSchema", {}),
                    )
                    for t in self._tools
                ]
            )

    @asynccontextmanager
    async def _capture_stdio(params):
        captured_params.append(params)
        yield (MagicMock(), MagicMock())

    def _sess_factory(*_a, **_kw):
        last_cmd = " ".join([captured_params[-1].command, *(captured_params[-1].args or [])])
        if "codegraph" in last_cmd:
            return _FakeSess(fixtures["codegraph"])
        if "mcp-language-server" in last_cmd:
            return _FakeSess(fixtures["mcp_language_server"])
        return _FakeSess(fixtures["context7"])

    # Case A: binaries on PATH -> direct bin + connects codegraph, mcp_language_server, context7
    orch = LLMOrchestrator()
    orch.repo_root = tmp_path
    orch.exit_stack = AsyncExitStack()
    orch.gemini_tools = []
    orch.mcp_sessions = {}
    orch.mcp_locks = {}

    async with orch.exit_stack:
        with (
            patch("yani_engine.core.mcp_manager.shutil.which", side_effect=lambda name: f"/usr/local/bin/{name}"),
            patch("yani_engine.core.mcp_manager.stdio_client", side_effect=_capture_stdio),
            patch("yani_engine.core.mcp_manager.ClientSession", side_effect=_sess_factory),
        ):
            await connect_mcp(orch, policy_guard=guard)

    assert {"codegraph", "mcp_language_server", "context7"} <= set(orch.mcp_sessions.keys())
    wrapped_names = {t.__name__ for t in orch.gemini_tools}
    assert "mcp_language_server_diagnostics" in wrapped_names
    assert "mcp_language_server_edit_file" not in wrapped_names
    assert "mcp_language_server_rename_symbol" not in wrapped_names
    for p in captured_params:
        full_argv = [p.command, *(p.args or [])]
        assert "--yes" not in full_argv and "-y" not in full_argv

    # Case B: codegraph & context7 absent from PATH -> fallback uses npx --no-install @<semver>
    captured_params.clear()
    orch_npx = LLMOrchestrator()
    orch_npx.repo_root = tmp_path
    orch_npx.exit_stack = AsyncExitStack()
    orch_npx.gemini_tools = []
    orch_npx.mcp_sessions = {}
    orch_npx.mcp_locks = {}

    async with orch_npx.exit_stack:
        with (
            patch("yani_engine.core.mcp_manager.shutil.which", return_value=None),
            patch("yani_engine.core.mcp_manager.stdio_client", side_effect=_capture_stdio),
            patch("yani_engine.core.mcp_manager.ClientSession", side_effect=_sess_factory),
        ):
            await connect_mcp(orch_npx, policy_guard=guard)

    cmds_joined = [" ".join([p.command, *(p.args or [])]) for p in captured_params]
    assert any("--no-install --package=@colbymchenry/codegraph@1.6.7" in c for c in cmds_joined)
    assert any("--no-install --package=@upstash/context7-mcp@4.9.7" in c for c in cmds_joined)
    assert all("--yes" not in c for c in cmds_joined)
    assert cg_env["CODEGRAPH_NO_DAEMON"] == "1"


@pytest.mark.asyncio
async def test_per_call_breaker_and_timeout_semantics_parity(tmp_path):
    from pathlib import Path
    from types import SimpleNamespace

    from yani_engine.core.mcp_manager import create_mcp_wrapper, invoke_mcp_tool
    from yani_engine.core.mcp_policy import McpPolicyGuard, RuntimeSchemaPinError

    repo_root = Path(__file__).resolve().parent.parent
    guard = McpPolicyGuard.from_repo(repo_root, evidence_dir=tmp_path / ".yani" / "evidence")

    # 1. Trip fail_closed (codegraph) & fail_open (context7) breakers beforehand (default threshold=2)
    cg_cb = PersistentCircuitBreaker("codegraph", state_dir=str(tmp_path / ".yani"))
    cg_cb.record_failure(reason="tripped-1")
    cg_cb.record_failure(reason="tripped-2")
    c7_cb = PersistentCircuitBreaker("context7", state_dir=str(tmp_path / ".yani"))
    c7_cb.record_failure(reason="tripped-1")
    c7_cb.record_failure(reason="tripped-2")

    never_called_session = MagicMock()
    never_called_session.call_tool = AsyncMock(side_effect=AssertionError("must not dispatch when breaker open"))

    with pytest.raises(RuntimeSchemaPinError):
        await invoke_mcp_tool("codegraph", "codegraph_status", {}, never_called_session, guard)

    env_c7 = await invoke_mcp_tool("context7", "resolve-library-id", {"libraryName": "x"}, never_called_session, guard)
    assert env_c7.status == "unavailable"

    tool_cg = SimpleNamespace(
        name="codegraph_status",
        description="status",
        inputSchema={"type": "object", "properties": {}, "required": []},
    )
    tool_c7 = SimpleNamespace(
        name="resolve-library-id",
        description="resolve",
        inputSchema={"type": "object", "properties": {}, "required": []},
    )
    sessions = {"codegraph": never_called_session, "context7": never_called_session}
    locks = {}
    cfg = SimpleNamespace(max_parallel_tasks=2)
    wrap_cg = create_mcp_wrapper("codegraph", tool_cg, sessions, locks, cfg, policy_guard=guard)
    wrap_c7 = create_mcp_wrapper("context7", tool_c7, sessions, locks, cfg, policy_guard=guard)

    with pytest.raises(RuntimeSchemaPinError):
        await wrap_cg()
    assert "Unavailable" in await wrap_c7()

    # 2. fail_closed TimeoutError raises consistently in BOTH invoke_mcp_tool and mcp_wrapper
    guard_to = McpPolicyGuard(
        policies=guard._policies,
        lockfile_hashes=guard._lockfile_hashes,
        span_budgets_ms={"query": 20},
        evidence_dir=tmp_path / "to_ev" / "evidence",
    )

    async def _hang(*_a, **_kw):
        await asyncio.sleep(0.2)
        return SimpleNamespace(content=[])

    hang_sess = MagicMock()
    hang_sess.call_tool = AsyncMock(side_effect=_hang)
    wrap_cg_to = create_mcp_wrapper(
        "codegraph",
        tool_cg,
        {"codegraph": hang_sess},
        {},
        cfg,
        policy_guard=guard_to,
    )
    with pytest.raises(TimeoutError):
        await wrap_cg_to()
    with pytest.raises(TimeoutError):
        await invoke_mcp_tool("codegraph", "codegraph_status", {}, hang_sess, guard_to)
    # 2 failures reached default threshold=2 -> subsequent call short-circuits cleanly
    with pytest.raises(RuntimeSchemaPinError):
        await wrap_cg_to()


@pytest.mark.asyncio
async def test_lsp_pin_and_profile_pin_isolation_fail_closed(tmp_path):
    import json
    from contextlib import AsyncExitStack
    from pathlib import Path
    from types import SimpleNamespace

    from yani_engine.core.mcp_manager import connect_plane_b_sessions
    from yani_engine.core.mcp_policy import (
        McpPolicyGuard,
        RuntimeSchemaPinError,
        compute_tool_schema_hash,
    )

    repo_root = Path(__file__).resolve().parent.parent
    lockfile = json.loads((repo_root / ".mcp.hashes.json").read_text(encoding="utf-8"))
    assert "lsp:mcp_language_server" in lockfile["hashes"]

    fixtures = _load_recorded_fixtures()
    lsp_sha = compute_tool_schema_hash(fixtures["mcp_language_server"], {})

    # Bare server hash or wrong profile hash must NOT satisfy profile="lsp" (T40)
    guard_wrong_profile = McpPolicyGuard(
        policies=McpPolicyGuard.from_repo(repo_root)._policies,
        lockfile_hashes={"mcp_language_server": lsp_sha, "root:mcp_language_server": lsp_sha},
        require_lockfile_pin=True,
    )
    with pytest.raises(RuntimeSchemaPinError):
        guard_wrong_profile.verify_and_filter_tools(
            "mcp_language_server",
            fixtures["mcp_language_server"],
            env={},
            profile="lsp",
        )

    # connect_plane_b_sessions with missing LSP lockfile pin must fail closed (T39)
    guard_no_pin = McpPolicyGuard(
        policies=McpPolicyGuard.from_repo(repo_root)._policies,
        lockfile_hashes={},
        evidence_dir=tmp_path / ".yani" / "evidence",
        require_lockfile_pin=True,
    )

    class _FakeLspSess:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            pass

        async def initialize(self):
            pass

        async def list_tools(self):
            return SimpleNamespace(
                tools=[
                    SimpleNamespace(
                        name=t["name"],
                        description=t.get("description", ""),
                        inputSchema=t.get("inputSchema", {}),
                    )
                    for t in fixtures["mcp_language_server"]
                ]
            )

    @asynccontextmanager
    async def _fake_stdio(*_a, **_kw):
        yield (MagicMock(), MagicMock())

    async with AsyncExitStack() as stack:
        with (
            patch("yani_engine.core.mcp_manager.shutil.which", return_value="/usr/local/bin/mcp-language-server"),
            patch("yani_engine.core.mcp_manager.stdio_client", side_effect=_fake_stdio),
            patch("yani_engine.core.mcp_manager.ClientSession", return_value=_FakeLspSess()),
        ):
            sessions = await connect_plane_b_sessions(stack, tmp_path, policy_guard=guard_no_pin)

    assert "mcp_language_server" not in sessions


def test_bound_output_submarker_limits_emit_safe_fallback_without_slicing_artifact_ref(tmp_path):
    """T51: bound_output never slices TRUNCATED marker or artifact_ref when limit < len(marker)."""
    import json

    from yani_engine.core.mcp_policy import McpPolicyGuard

    guard = McpPolicyGuard.from_repo(tmp_path)
    ev_dir = tmp_path / ".yani" / "evidence"
    payload = "A" * 500
    probe = guard.bound_output(
        "codegraph",
        "codegraph_explore",
        payload,
        max_output_chars=len(payload) - 1,
        evidence_dir=ev_dir,
    )
    assert probe.artifact_ref is not None
    marker = f"\n...[TRUNCATED: {probe.artifact_ref}]...\n"
    assert len(marker) > 25

    for limit in (0, 1, 2, 10, len(marker) - 1):
        env = guard.bound_output(
            "codegraph",
            "codegraph_explore",
            payload,
            max_output_chars=limit,
            evidence_dir=ev_dir,
        )
        assert env.truncated is True
        assert env.total_chars == len(payload)
        assert env.artifact_ref == probe.artifact_ref
        assert env.emitted_chars == len(env.content) <= limit
        assert "TRUNCATED" not in env.content
        assert str(ev_dir) not in env.content
        assert "evidence" not in env.content
        if limit < 2:
            assert env.content == ""
        else:
            parsed = json.loads(env.content)
            assert isinstance(parsed, dict)

    exact = guard.bound_output(
        "codegraph",
        "codegraph_explore",
        payload,
        max_output_chars=len(marker),
        evidence_dir=ev_dir,
    )
    assert exact.emitted_chars == len(exact.content) == len(marker)
    assert probe.artifact_ref in exact.content


