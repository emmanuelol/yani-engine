import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from yani_engine.core.agent_loop import AgentRunner
from yani_engine.core.config import AppConfig, reset_provider_cache
from yani_engine.core.llm_provider import (
    DYNAMIC_MEMORY_MARKER,
    AnthropicProvider,
    _convert_tool_to_anthropic_schema,
)
from yani_engine.core.orchestrator import BudgetManager, LLMOrchestrator
from yani_engine.core.state import register_task_batch, write_file_with_review


def test_anthropic_provider_initializes_with_max_retries_zero():
    with patch("anthropic.AsyncAnthropic") as mock_cls:
        AnthropicProvider(api_key="sk-ant-test")
        mock_cls.assert_called_once_with(api_key="sk-ant-test", max_retries=0, timeout=120.0)


def test_anthropic_tool_schema_conversion_skips_kwargs_and_types_list_dict():
    schema_write = _convert_tool_to_anthropic_schema(write_file_with_review)
    assert schema_write["name"] == "write_file_with_review"
    assert "kwargs" not in schema_write["input_schema"]["properties"]
    assert "kwargs" not in schema_write["input_schema"]["required"]

    schema_batch = _convert_tool_to_anthropic_schema(register_task_batch)
    tasks_prop = schema_batch["input_schema"]["properties"]["tasks"]
    assert tasks_prop["type"] == "array"
    assert tasks_prop["items"] == {"type": "object"}


@pytest.mark.asyncio
async def test_prompt_builder_static_prefix_contiguous_and_cached():
    orch = LLMOrchestrator()

    async def fake_read(path, **kwargs):
        if "SYSTEM_INSTRUCTIONS.md" in path:
            return "STATIC_CORE_RULES"
        if "INSTRUCTIONS.md" in path:
            return "STATIC_CMD_INSTRUCTIONS"
        if "knowledge/index.md" in path:
            return "DYNAMIC_KNOWLEDGE"
        return "STATIC_LIB_CONTENT"

    orch.local_tools[0] = fake_read
    orch.prompt_builder._get_sliced_memory = AsyncMock(return_value="DYNAMIC_MEMORY")

    sys_inst = await orch.prompt_builder._get_system_instructions(command="iterate", task_id=None)
    idx_core = sys_inst.index("STATIC_CORE_RULES")
    idx_cmd = sys_inst.index("STATIC_CMD_INSTRUCTIONS")
    idx_know = sys_inst.index("# DURABLE SEMANTIC MEMORY (Knowledge Vault)")
    idx_mem = sys_inst.index("# CURRENT STATE (Working Memory)")
    assert idx_core < idx_cmd < idx_know < idx_mem

    with patch("anthropic.AsyncAnthropic"):
        provider = AnthropicProvider(api_key="sk-ant-test")
        session = await provider.create_chat_session(
            model_name="claude-sonnet-4-5",
            tools=[write_file_with_review],
            system_instruction=sys_inst,
        )
    assert len(session["system"]) == 2
    assert session["system"][0]["cache_control"] == {"type": "ephemeral"}
    assert "STATIC_CMD_INSTRUCTIONS" in session["system"][0]["text"]
    assert "DYNAMIC_MEMORY" not in session["system"][0]["text"]
    assert "cache_control" not in session["system"][1]
    assert "DYNAMIC_MEMORY" in session["system"][1]["text"]


@pytest.mark.asyncio
async def test_anthropic_send_message_packs_tool_results_and_preserves_thinking():
    fake_client = MagicMock()
    fake_raw = SimpleNamespace(
        content=[
            SimpleNamespace(type="thinking", thinking="plan step", signature="sig_abc"),
            SimpleNamespace(type="tool_use", id="toolu_1", name="read_file", input={"path": "a.py"}),
        ],
        stop_reason="tool_use",
        usage=SimpleNamespace(
            input_tokens=100,
            cache_creation_input_tokens=50,
            cache_read_input_tokens=200,
            output_tokens=40,
        ),
    )
    fake_client.messages.create = AsyncMock(return_value=fake_raw)

    with patch("anthropic.AsyncAnthropic", return_value=fake_client):
        provider = AnthropicProvider(api_key="sk-ant-test")
        session = await provider.create_chat_session("claude-sonnet-4-5", [], system_instruction="sys")

        resp1 = await provider.send_message(session, "initial prompt")
        calls = provider.parse_tool_calls(resp1)
        assert calls == [{"id": "toolu_1", "name": "read_file", "args": {"path": "a.py"}}]
        assert session["_history"][1]["role"] == "assistant"
        assert session["_history"][1]["content"][0] == {
            "type": "thinking",
            "thinking": "plan step",
            "signature": "sig_abc",
        }

        # Send multiple tool_result parts -> must pack into ONE user message
        p1 = provider.format_tool_response("read_file", "ok", call_id="toolu_1")
        p2 = provider.format_tool_error("execute_bash", "boom", call_id="toolu_2")
        await provider.send_message(session, [p1, p2])
        assert session["_history"][2]["role"] == "user"
        assert isinstance(session["_history"][2]["content"], list)
        assert len(session["_history"][2]["content"]) == 2
        assert session["_history"][2]["content"][1]["is_error"] is True


@pytest.mark.asyncio
async def test_anthropic_prune_history_cuts_strictly_on_assistant_boundary():
    with patch("anthropic.AsyncAnthropic"):
        provider = AnthropicProvider(api_key="sk-ant-test")
        session = await provider.create_chat_session("claude-sonnet-4-5", [])

    # Build 8-turn alternating history: U0, A1, U2, A3, U4, A5, U6, A7
    history = [{"role": "user", "content": "initial task"}]
    for i in range(1, 5):
        history.append(
            {
                "role": "assistant",
                "content": [
                    {"type": "thinking", "thinking": f"t{i}", "signature": f"sig_{i}"},
                    {"type": "tool_use", "id": f"toolu_{i}", "name": "read_file", "input": {"path": f"f{i}.py"}},
                ],
            }
        )
        if i < 4:
            history.append(
                {
                    "role": "user",
                    "content": [{"type": "tool_result", "tool_use_id": f"toolu_{i}", "content": f"res{i}"}],
                }
            )
    session["_history"] = history
    assert len(session["_history"]) == 8

    _, pruned = await provider.prune_history(session, max_turns=6)
    assert pruned is True
    new_hist = session["_history"]
    # Must start with history[0] (user), followed by assistant (NEVER consecutive user!)
    assert new_hist[0] == history[0]
    assert new_hist[1]["role"] == "assistant"
    # Verify strict role alternation across entire pruned history
    for prev, curr in zip(new_hist, new_hist[1:]):
        assert prev["role"] != curr["role"], f"Broken alternation: {prev['role']} -> {curr['role']}"
    # Thinking + signature preserved on cut assistant turn
    assert new_hist[1]["content"][0]["type"] == "thinking"
    assert new_hist[1]["content"][0]["signature"] == "sig_2"
    # tool_result paired with preceding tool_use
    assert new_hist[2]["content"][0]["tool_use_id"] == new_hist[1]["content"][1]["id"]


@pytest.mark.asyncio
async def test_agent_loop_backoff_529_overloaded_and_anthropic_token_accounting():
    mock_orch = MagicMock()
    mock_orch.model = "claude-sonnet-4-5"
    mock_orch.budget_manager = BudgetManager("")
    runner = AgentRunner(mock_orch)

    err_529 = RuntimeError("Error code: 529 - overloaded_error")
    err_529.status_code = 529
    err_529.response = SimpleNamespace(headers={"retry-after": "0.1"})

    ok_resp = SimpleNamespace(
        text="done",
        usage=SimpleNamespace(
            input_tokens=100,
            cache_creation_input_tokens=25,
            cache_read_input_tokens=75,
            output_tokens=50,
        ),
    )

    provider = MagicMock()
    provider.send_message = AsyncMock(side_effect=[err_529, ok_resp])

    with patch("asyncio.sleep", new_callable=AsyncMock) as mock_sleep:
        res = await runner._send_message_with_backoff({}, "hi", provider)
        assert res is ok_resp
        assert provider.send_message.await_count == 2
        mock_sleep.assert_awaited_once()
        # retry-after 0.1 + jitter [1, 3] => between 1.1 and 3.1 (much smaller than base_delay=15)
        slept = mock_sleep.call_args[0][0]
        assert 1.0 <= slept <= 3.5

    runner._record_tokens(ok_resp, "hi")
    assert mock_orch.budget_manager.estimated_tokens == 250  # 100 + 25 + 75 + 50


def test_config_provider_precedence_over_agy_and_claude_defaults(monkeypatch):
    reset_provider_cache()
    fake_agy = MagicMock()
    monkeypatch.setitem(sys.modules, "agy", fake_agy)
    monkeypatch.delenv("YANI_PROVIDER", raising=False)

    with patch("anthropic.AsyncAnthropic"), patch("yani_engine.core.config._is_local_alive", return_value=False):
        cfg = AppConfig(provider="anthropic", anthropic_api_key="sk-ant-test")
        provs = cfg.providers
        assert isinstance(provs["cloud"], AnthropicProvider)
        assert cfg.model_fast == "claude-haiku-4-5"
        assert cfg.model_heavy == "claude-sonnet-4-5"
        assert cfg.model is None
        assert cfg.model_overridden is False
    reset_provider_cache()


@pytest.mark.asyncio
async def test_all_four_create_chat_session_callers_pass_system_instruction(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    from yani_engine.commands.audit_handler import handle_audit
    from yani_engine.commands.llm_handlers import handle_iterate, handle_start
    from yani_engine.core.task_executor import TaskExecutor

    # Common mock orchestrator
    def _make_orch():
        orch = LLMOrchestrator()
        orch.sandbox_mode = "native"
        orch.model = "claude-sonnet-4-5"
        orch.prompt_builder._get_system_instructions = AsyncMock(return_value="SYS_INST_TOKEN")
        orch.provider = MagicMock()
        orch.provider.create_chat_session = AsyncMock(return_value={"s": 1})
        orch.providers = {"cloud": orch.provider}
        orch.agent_runner._run_with_tools = AsyncMock(return_value=SimpleNamespace(text="ok", usage_metadata=None))
        return orch

    # 1. handle_start
    o1 = _make_orch()
    await handle_start(o1, ["build feature"])
    assert o1.provider.create_chat_session.await_args.kwargs["system_instruction"] == "SYS_INST_TOKEN"

    # 2. handle_iterate
    o2 = _make_orch()
    await handle_iterate(o2, ["Add comprehensive validation for user accounts"])
    assert o2.provider.create_chat_session.await_args.kwargs["system_instruction"] == "SYS_INST_TOKEN"

    # 3. TaskExecutor.execute_task (remove start's memory.md so sandbox_mode stays native)
    if (tmp_path / "memory.md").exists():
        (tmp_path / "memory.md").unlink()
    o3 = _make_orch()
    await TaskExecutor(o3).execute_task("T-001", "Implement thing")
    assert o3.provider.create_chat_session.await_args.kwargs["system_instruction"] == "SYS_INST_TOKEN"

    # 4. handle_audit
    (tmp_path / "memory.md").write_text(
        "# Memory\n\n## Task Registry\n"
        "| Task ID | Title | Type | Status | Owner | Depends On | Assigned Session | Checkpoint |\n"
        "|---|---|---|---|---|---|---|---|\n"
        "| T-001 | Demo | change | awaiting-review | w1 | none | S-1 | none |\n\n"
        "## Task Details\n### T-001: Demo\n- **Outputs**: none\n- **Success Criteria**: pass\n",
        encoding="utf-8",
    )
    o4 = _make_orch()
    monkeypatch.setattr(
        "yani_engine.commands.audit_handler.run_pre_diff_plane_c_gate",
        lambda *_a, **_kw: (False, '{"ok":true}'),
    )
    await handle_audit(o4, [])
    assert o4.provider.create_chat_session.await_args.kwargs["system_instruction"] == "SYS_INST_TOKEN"


@pytest.mark.asyncio
async def test_anthropic_send_message_guards_empty_assistant_blocks():
    fake_client = MagicMock()
    fake_raw = SimpleNamespace(
        content=[],
        stop_reason="end_turn",
        usage=SimpleNamespace(input_tokens=10, cache_creation_input_tokens=0, cache_read_input_tokens=0, output_tokens=0),
    )
    fake_client.messages.create = AsyncMock(return_value=fake_raw)

    with patch("anthropic.AsyncAnthropic", return_value=fake_client):
        provider = AnthropicProvider(api_key="sk-ant-test")
        session = await provider.create_chat_session("claude-sonnet-4-5", [])
        await provider.send_message(session, "ping")

    assert len(session["_history"]) == 2
    assert session["_history"][1]["role"] == "assistant"
    assert len(session["_history"][1]["content"]) >= 1


@pytest.mark.asyncio
async def test_anthropic_max_tokens_configurable_and_gemini_aclose(monkeypatch):
    from yani_engine.core.llm_provider import GeminiProvider

    with patch("anthropic.AsyncAnthropic"):
        p_explicit = AnthropicProvider(api_key="sk-ant-test", max_tokens=16384)
        s_explicit = await p_explicit.create_chat_session("claude-sonnet-4-5", [])
        assert s_explicit["max_tokens"] == 16384

        monkeypatch.setenv("YANI_MAX_TOKENS", "12000")
        p_env = AnthropicProvider(api_key="sk-ant-test")
        s_env = await p_env.create_chat_session("claude-sonnet-4-5", [])
        assert s_env["max_tokens"] == 12000

    fake_genai_client = MagicMock()
    fake_genai_client.aio.aclose = AsyncMock()
    with patch("yani_engine.core.llm_provider.genai.Client", return_value=fake_genai_client):
        gp = GeminiProvider(api_key="gem-test")
        await gp.aclose()
        fake_genai_client.aio.aclose.assert_awaited_once()


@pytest.mark.asyncio
async def test_prompt_builder_cache_safe_prefix_ordering_and_turn_hash_stability():
    from yani_engine.core.prompt_builder import PromptBuilder

    orch = LLMOrchestrator()

    async def fake_read(path, **kwargs):
        if "SYSTEM_INSTRUCTIONS.md" in path:
            return "STATIC_CORE_RULES"
        if "INSTRUCTIONS.md" in path:
            return "STATIC_CMD_INSTRUCTIONS"
        if "yani-safety.toml" in path:
            return "schema_version = '2.0'"
        if "knowledge/index.md" in path:
            return "DYNAMIC_KNOWLEDGE"
        return "STATIC_LIB_CONTENT"

    orch.local_tools[0] = fake_read
    pb = PromptBuilder(orch)

    def tool_b():
        """Tool B."""

    def tool_a():
        """Tool A."""

    turn1 = pb.build_cache_safe_prefix(
        tools=[tool_b, tool_a],
        system_rules="STATIC_CORE_RULES",
        policy_summary="POLICY_SUMMARY",
        skill_rules="CAVEMAN_RULES",
        repo_skeleton="REPO_SKELETON",
        wave_task="TASK_1",
        delta_hunks="HUNK_1",
        volatile_timestamp="2026-12-08T10:00:00Z",
    )
    turn2 = pb.build_cache_safe_prefix(
        tools=[tool_a, tool_b],
        system_rules="STATIC_CORE_RULES",
        policy_summary="POLICY_SUMMARY",
        skill_rules="CAVEMAN_RULES",
        repo_skeleton="REPO_SKELETON",
        wave_task="TASK_1",
        delta_hunks="HUNK_2_CHANGED",
        volatile_timestamp="2026-12-08T10:05:00Z",
    )

    assert turn1["prefix_hash"] == turn2["prefix_hash"]
    assert [t.__name__ for t in turn1["sorted_tools"]] == ["tool_a", "tool_b"]
    text = turn1["full_prompt"]
    assert (
        text.index("tool_a")
        < text.index("STATIC_CORE_RULES")
        < text.index("POLICY_SUMMARY")
        < text.index("CAVEMAN_RULES")
        < text.index("REPO_SKELETON")
        < text.index("TASK_1")
        < text.index("HUNK_1")
        < text.index("2026-12-08T10:00:00Z")
    )


@pytest.mark.asyncio
async def test_anthropic_brain_vs_worker_ttl_and_mid_wave_eviction_guard():
    with patch("anthropic.AsyncAnthropic"):
        provider = AnthropicProvider(api_key="sk-ant-test")
        brain_session = await provider.create_chat_session(
            model_name="claude-sonnet-4-5",
            tools=[],
            system_instruction="STATIC_PREFIX" + DYNAMIC_MEMORY_MARKER + "MEM",
            session_role="brain",
        )
        worker_session = await provider.create_chat_session(
            model_name="claude-sonnet-4-5",
            tools=[],
            system_instruction="STATIC_PREFIX" + DYNAMIC_MEMORY_MARKER + "MEM",
            session_role="worker",
            allow_history_eviction=False,
        )

    assert brain_session["system"][0]["cache_control"] == {"type": "ephemeral", "ttl": "1h"}
    assert worker_session["system"][0]["cache_control"] == {"type": "ephemeral"}
    assert worker_session["allow_history_eviction"] is False

    # Populate 6 turns and verify worker forbids mid-wave history eviction
    worker_session["_history"] = [
        {"role": "user" if i % 2 == 0 else "assistant", "content": f"m{i}"}
        for i in range(6)
    ]
    _, pruned = await provider.prune_history(worker_session, max_turns=2)
    assert pruned is False
    assert len(worker_session["_history"]) == 6


@pytest.mark.asyncio
async def test_gemini_explicit_cache_gated_behind_min_tokens():
    from yani_engine.core.llm_provider import GeminiProvider

    fake_client = MagicMock()
    fake_client.aio.chats.create = AsyncMock(side_effect=lambda **kw: SimpleNamespace(**kw))

    with patch("yani_engine.core.llm_provider.genai.Client", return_value=fake_client):
        gp = GeminiProvider(api_key="gem-test")
        small_sess = await gp.create_chat_session(
            model_name="gemini-3.6-flash",
            tools=[],
            system_instruction="short prompt",
            allow_history_eviction=False,
        )
        large_sess = await gp.create_chat_session(
            model_name="gemini-3.6-flash",
            tools=[],
            system_instruction="A" * 20000,  # ~5000 tokens >= 4096
        )

    assert small_sess._yani_explicit_cache_eligible is False
    assert large_sess._yani_explicit_cache_eligible is True
    small_sess._history = [{"role": "user", "content": "a"}, {"role": "model", "content": "b"}, {"role": "user", "content": "c"}]
    _, pruned = await gp.prune_history(small_sess, max_turns=1)
    assert pruned is False


def test_mcp_policy_guard_phase_restrictions_and_tool_array_freeze():
    from yani_engine.core.mcp_policy import (
        McpPolicyGuard,
        McpServerPolicy,
        RuntimeSchemaPinError,
    )

    guard = McpPolicyGuard(
        policies={
            "codegraph": McpServerPolicy(
                server="codegraph",
                allowed_tools=("codegraph_explore", "codegraph_impact"),
            ),
            "mcp_language_server": McpServerPolicy(
                server="mcp_language_server",
                allowed_tools=("definition", "references", "hover", "diagnostics"),
                blocked_tools=("edit_file", "rename_symbol"),
            ),
        },
        require_lockfile_pin=False,
    )

    # Read-only diagnostics_sweep phase forbids non-diagnostics / mutating operations
    guard.authorize_call("mcp_language_server", "diagnostics", {"filePath": "a.py"}, phase="diagnostics_sweep")
    with pytest.raises(PermissionError, match="phase"):
        guard.authorize_call("codegraph", "codegraph_impact", {}, phase="diagnostics_sweep")

    # Tool-array mutation guard
    h = guard.freeze_tool_array("wave-1", [{"name": "b"}, {"name": "a"}])
    assert guard.verify_tool_array_immutable("wave-1", [{"name": "a"}, {"name": "b"}]) == h
    with pytest.raises(RuntimeSchemaPinError, match="Tool array"):
        guard.verify_tool_array_immutable("wave-1", [{"name": "a"}, {"name": "c"}])


@pytest.mark.asyncio
async def test_brain_handlers_pass_session_role_brain(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    from yani_engine.commands.audit_handler import handle_audit
    from yani_engine.commands.llm_handlers import handle_iterate, handle_start

    def _make_orch():
        orch = LLMOrchestrator()
        orch.sandbox_mode = "native"
        orch.model = "claude-sonnet-4-5"
        orch.prompt_builder._get_system_instructions = AsyncMock(return_value="SYS")
        orch.provider = MagicMock()
        orch.provider.create_chat_session = AsyncMock(return_value={"s": 1})
        orch.providers = {"cloud": orch.provider}
        orch.agent_runner._run_with_tools = AsyncMock(return_value=SimpleNamespace(text="ok", usage_metadata=None))
        return orch

    o1 = _make_orch()
    await handle_start(o1, ["build"])
    assert o1.provider.create_chat_session.await_args.kwargs.get("session_role") == "brain"

    o2 = _make_orch()
    await handle_iterate(o2, ["Add comprehensive validation for user accounts"])
    assert o2.provider.create_chat_session.await_args.kwargs.get("session_role") == "brain"

    (tmp_path / "memory.md").write_text(
        "# Memory\n\n## Task Registry\n"
        "| Task ID | Title | Type | Status | Owner | Depends On | Assigned Session | Checkpoint |\n"
        "|---|---|---|---|---|---|---|---|\n"
        "| T-001 | Demo | change | awaiting-review | w1 | none | S-1 | none |\n\n"
        "## Task Details\n### T-001: Demo\n- **Outputs**: none\n- **Success Criteria**: pass\n",
        encoding="utf-8",
    )
    o3 = _make_orch()
    monkeypatch.setattr(
        "yani_engine.commands.audit_handler.run_pre_diff_plane_c_gate",
        lambda *_a, **_kw: (False, '{"ok":true}'),
    )
    await handle_audit(o3, [])
    assert o3.provider.create_chat_session.await_args.kwargs.get("session_role") == "brain"


@pytest.mark.asyncio
async def test_gemini_provider_sorts_tools_and_gates_explicit_cache_api():
    from yani_engine.core.llm_provider import GeminiProvider

    def tool_z():
        """Z."""

    def tool_a():
        """A."""

    captured_cfgs: list[dict] = []
    fake_client = MagicMock()
    fake_client.aio.caches.create = AsyncMock(return_value=SimpleNamespace(name="cachedContents/c-123"))

    async def _fake_create(*, model, config, **_kw):
        captured_cfgs.append(dict(config))
        return SimpleNamespace(**config)

    fake_client.aio.chats.create = AsyncMock(side_effect=_fake_create)

    with patch("yani_engine.core.llm_provider.genai.Client", return_value=fake_client):
        gp = GeminiProvider(api_key="gem-test")
        small_sess = await gp.create_chat_session(
            model_name="gemini-3.6-flash",
            tools=[tool_z, tool_a],
            system_instruction="short",
        )
        assert [t.__name__ for t in small_sess._yani_tools] == ["tool_a", "tool_z"]
        assert [t.__name__ for t in captured_cfgs[0]["tools"]] == ["tool_a", "tool_z"]
        fake_client.aio.caches.create.assert_not_awaited()
        assert "cached_content" not in captured_cfgs[0]

        large_sess = await gp.create_chat_session(
            model_name="gemini-3.6-flash",
            tools=[tool_z, tool_a],
            system_instruction="A" * 20000,
        )
        fake_client.aio.caches.create.assert_awaited_once()
        assert captured_cfgs[1].get("cached_content") == "cachedContents/c-123"
        assert large_sess._yani_explicit_cache_eligible is True


@pytest.mark.asyncio
async def test_task_executor_passes_worker_role_and_no_eviction(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    from yani_engine.core.llm_provider import AnthropicProvider
    from yani_engine.core.task_executor import TaskExecutor

    orch = LLMOrchestrator()
    orch.sandbox_mode = "native"
    orch.model = "claude-sonnet-4-5"
    orch.active_wave_id = "wave-7"
    orch.prompt_builder._get_system_instructions = AsyncMock(return_value="SYS")

    with patch("anthropic.AsyncAnthropic"):
        real_provider = AnthropicProvider(api_key="sk-ant-test")
    spy_create = AsyncMock(wraps=real_provider.create_chat_session)
    real_provider.create_chat_session = spy_create
    orch.provider = real_provider
    orch.providers = {"cloud": real_provider}
    orch.agent_runner._run_with_tools = AsyncMock(return_value=SimpleNamespace(text="ok", usage_metadata=None))

    await TaskExecutor(orch).execute_task("T-001", "Worker test")
    kw = spy_create.await_args.kwargs
    assert kw["session_role"] == "worker"
    assert kw["allow_history_eviction"] is False
    sess = await spy_create.return_value if hasattr(spy_create.return_value, "__await__") else None
    del sess
    # Check session created by spy_create
    created_sess = orch.agent_runner._run_with_tools.await_args.args[0]
    assert created_sess["allow_history_eviction"] is False
    assert created_sess["_yani_wave_id"] == "wave-7"


@pytest.mark.asyncio
async def test_build_fresh_wave_context_avoids_schema_double_count(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    orch = LLMOrchestrator()
    orch.prompt_builder._get_system_instructions = AsyncMock(return_value="SYS_ONLY")
    ctx = await orch.build_fresh_wave_context(
        wave_index=1,
        tasks=[{"id": "T-1", "title": "Demo"}],
        radius_skeleton="SKEL",
    )
    assert "# TOOL SCHEMAS (SORTED)" not in ctx["prompt"]
    assert "SYS_ONLY" in ctx["prompt"]
