import asyncio

import pytest
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.trace import StatusCode

from yani_engine.core.telemetry import (
    get_logger,
    init_telemetry,
    record_circuit_breaker_event,
    record_llm_latency,
    record_mcp_duration,
    record_token_metric,
    shutdown_telemetry,
    trace_async_step,
    trace_span,
)


@pytest.fixture(autouse=True)
def cleanup_telemetry():
    yield
    shutdown_telemetry()


@pytest.mark.asyncio
async def test_trace_span_with_in_memory_exporter():
    exporter = InMemorySpanExporter()
    init_telemetry(
        service_name="test-service",
        enable_telemetry=True,
        in_memory_exporter=exporter,
        debug=True,
    )

    async with trace_span("test.operation", {"custom.attr": "value123", "num.attr": 42}) as span:
        assert span.is_recording()
        await asyncio.sleep(0.01)

    spans = exporter.get_finished_spans()
    assert len(spans) == 1
    s = spans[0]
    assert s.name == "test.operation"
    assert s.attributes["custom.attr"] == "value123"
    assert s.attributes["num.attr"] == 42
    assert s.status.status_code == StatusCode.OK


@pytest.mark.asyncio
async def test_trace_span_exception_recording():
    exporter = InMemorySpanExporter()
    init_telemetry(
        service_name="test-service",
        enable_telemetry=True,
        in_memory_exporter=exporter,
    )

    with pytest.raises(ValueError, match="Intentional failure"):
        async with trace_span("failing.operation", {"task.id": "T-999"}):
            raise ValueError("Intentional failure")

    spans = exporter.get_finished_spans()
    assert len(spans) == 1
    s = spans[0]
    assert s.name == "failing.operation"
    assert s.status.status_code == StatusCode.ERROR
    assert len(s.events) >= 1
    assert s.events[0].name == "exception"


@pytest.mark.asyncio
async def test_trace_async_step_decorator():
    exporter = InMemorySpanExporter()
    init_telemetry(
        service_name="test-service",
        enable_telemetry=True,
        in_memory_exporter=exporter,
    )

    @trace_async_step("decorated.step", lambda a, b: {"param.a": a, "param.b": b})
    async def sample_func(a: str, b: int):
        await asyncio.sleep(0.01)
        return f"{a}:{b}"

    res = await sample_func("hello", 123)
    assert res == "hello:123"

    spans = exporter.get_finished_spans()
    assert len(spans) == 1
    assert spans[0].name == "decorated.step"
    assert spans[0].attributes["param.a"] == "hello"
    assert spans[0].attributes["param.b"] == 123


def test_metrics_and_events_do_not_crash_when_disabled():
    init_telemetry(enable_telemetry=False)
    # Should safely no-op without exceptions
    record_token_metric("gemini-3.6-flash", prompt_tokens=100, candidate_tokens=50, total_tokens=150)
    record_llm_latency("gemini-3.6-flash", 1.23, "success")
    record_mcp_duration("codegraph", "search_symbols", 0.45, "success")
    record_circuit_breaker_event("codegraph", "tripped", reason="Subprocess failed")


def test_metrics_and_events_when_enabled():
    init_telemetry(service_name="yani-test", enable_telemetry=True, debug=True)
    record_token_metric("gemini-3.6-flash", prompt_tokens=100, candidate_tokens=50, total_tokens=150)
    record_llm_latency("gemini-3.6-flash", 1.23, "success")
    record_mcp_duration("codegraph", "search_symbols", 0.45, "success")
    record_circuit_breaker_event("codegraph", "tripped", reason="Subprocess failed")
    log = get_logger("test")
    log.info("Test log emitted")


@pytest.mark.asyncio
async def test_mcp_manager_telemetry_integration(tmp_path):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from yani_engine.core.mcp_manager import (
        PersistentCircuitBreaker,
        create_mcp_wrapper,
    )

    exporter = InMemorySpanExporter()
    init_telemetry(service_name="test-mcp", enable_telemetry=True, in_memory_exporter=exporter)

    # 1. Test PersistentCircuitBreaker events
    cb = PersistentCircuitBreaker("test-server", threshold=2, state_dir=str(tmp_path))
    cb.record_failure(reason="Timeout")
    cb.record_failure(reason="Timeout 2")
    assert cb.is_open() is True
    cb.record_success()
    assert cb.is_open() is False

    # 2. Test create_mcp_wrapper span creation
    mock_session = AsyncMock()
    mock_session.call_tool.return_value = SimpleNamespace(
        content=[SimpleNamespace(text="Tool result payload")]
    )
    mock_tool = SimpleNamespace(name="find_references", inputSchema={"properties": {"query": {"type": "string"}}}, description="")
    sessions = {"test_srv": mock_session}
    locks = {}
    cfg = SimpleNamespace(max_parallel_tasks=2)

    from yani_engine.core.mcp_policy import McpPolicyGuard, McpServerPolicy

    guard = McpPolicyGuard(
        policies={"test_srv": McpServerPolicy(server="test_srv", allowed_tools=("find_references",))},
        require_lockfile_pin=False,
    )
    wrapper = create_mcp_wrapper("test_srv", mock_tool, sessions, locks, cfg, policy_guard=guard)
    res = await wrapper(query="TestClass")
    assert res == "Tool result payload"

    spans = exporter.get_finished_spans()
    tool_spans = [s for s in spans if s.name == "mcp.call_tool"]
    assert len(tool_spans) == 1
    assert tool_spans[0].attributes["mcp.server"] == "test_srv"
    assert tool_spans[0].attributes["mcp.tool"] == "find_references"
    assert tool_spans[0].attributes["mcp.status"] == "success"


@pytest.mark.asyncio
async def test_agent_runner_telemetry_integration():
    from types import SimpleNamespace
    from unittest.mock import AsyncMock, MagicMock

    from yani_engine.core.agent_loop import AgentRunner

    exporter = InMemorySpanExporter()
    init_telemetry(service_name="test-agent", enable_telemetry=True, in_memory_exporter=exporter)

    mock_orch = MagicMock()
    mock_orch.model = "gemini-3.6-flash"
    mock_orch.gemini_tools = []
    mock_orch.budget_manager.add_tokens = MagicMock()
    mock_orch.budget_manager.check_and_harvest = MagicMock()

    runner = AgentRunner(mock_orch)

    mock_provider = MagicMock()
    mock_response = SimpleNamespace(
        text="All done",
        usage_metadata=SimpleNamespace(
            prompt_token_count=40,
            candidates_token_count=20,
            total_token_count=60,
        ),
    )
    mock_provider.send_message = AsyncMock(return_value=mock_response)
    mock_provider.parse_tool_calls.return_value = []

    res = await runner._run_with_tools("session_obj", "Hello prompt", mock_provider, task_id="T-100")
    assert res == mock_response

    spans = exporter.get_finished_spans()
    llm_spans = [s for s in spans if s.name == "llm.send_message"]
    assert len(llm_spans) == 1
    assert llm_spans[0].attributes["llm.model"] == "gemini-3.6-flash"
    assert llm_spans[0].attributes["llm.retries"] == 0


def test_consensus_disagreement_counter_increments():
    from yani_engine.core.telemetry import (
        get_consensus_disagreement_total,
        record_consensus_disagreement,
    )

    init_telemetry(service_name="test-consensus", enable_telemetry=True)
    before = get_consensus_disagreement_total()
    after = record_consensus_disagreement(3)
    assert after == before + 3


def test_plane_t_token_and_cache_hit_ratio_metrics_zero_division_safe():
    from yani_engine.core.telemetry import (
        get_wave_token_metrics,
        record_wave_token_metrics,
    )

    init_telemetry(service_name="test-plane-t", enable_telemetry=True)
    zero_snap = record_wave_token_metrics(
        wave_id="wave-0",
        input_tokens=0,
        output_tokens=0,
        cache_read_tokens=0,
        cache_write_tokens=0,
        schema_tokens=0,
    )
    assert zero_snap["hit_ratio"] == 0.0

    snap = record_wave_token_metrics(
        wave_id="wave-1",
        input_tokens=200,
        output_tokens=50,
        cache_read_tokens=800,
        cache_write_tokens=100,
        schema_tokens=300,
    )
    assert snap["input"] == 200
    assert snap["output"] == 50
    assert snap["cache_read"] == 800
    assert snap["cache_write"] == 100
    assert snap["schema_per_turn"] == 300
    assert snap["hit_ratio"] == pytest.approx(0.8)

    all_waves = get_wave_token_metrics()
    assert "wave-1" in all_waves
    assert all_waves["wave-1"]["hit_ratio"] == pytest.approx(0.8)


def test_agent_runner_records_plane_t_cache_metrics():
    from types import SimpleNamespace
    from unittest.mock import MagicMock

    from yani_engine.core.agent_loop import AgentRunner
    from yani_engine.core.orchestrator import BudgetManager
    from yani_engine.core.telemetry import get_wave_token_metrics

    init_telemetry(service_name="test-runner-cache", enable_telemetry=True)
    mock_orch = MagicMock()
    mock_orch.model = "claude-sonnet-4-5"
    mock_orch.budget_manager = BudgetManager("")
    mock_orch.gemini_tools = []
    runner = AgentRunner(mock_orch)

    resp = SimpleNamespace(
        text="ok",
        usage=SimpleNamespace(
            input_tokens=100,
            cache_creation_input_tokens=50,
            cache_read_input_tokens=300,
            output_tokens=40,
        ),
    )
    runner._record_tokens(resp, "hi", wave_id="wave-test", schema_tokens=120)
    metrics_by_wave = get_wave_token_metrics()
    assert metrics_by_wave["wave-test"]["cache_read"] == 300
    assert metrics_by_wave["wave-test"]["cache_write"] == 50
    assert metrics_by_wave["wave-test"]["schema_per_turn"] == 120
    assert metrics_by_wave["wave-test"]["hit_ratio"] == pytest.approx(0.75)


@pytest.mark.asyncio
async def test_agent_runner_run_with_tools_passes_wave_id_and_schema_tokens():
    from types import SimpleNamespace
    from unittest.mock import AsyncMock, MagicMock

    from yani_engine.core.agent_loop import AgentRunner
    from yani_engine.core.telemetry import get_wave_token_metrics

    init_telemetry(service_name="test-run-with-tools-metrics", enable_telemetry=True)
    mock_orch = MagicMock()
    mock_orch.model = "claude-sonnet-4-5"
    mock_orch.gemini_tools = []
    mock_orch.active_wave_id = None
    mock_orch.journal = None
    mock_orch.budget_manager.add_tokens = MagicMock()
    mock_orch.budget_manager.check_and_harvest = MagicMock()

    runner = AgentRunner(mock_orch)
    resp1 = SimpleNamespace(
        text="calling tool",
        usage=SimpleNamespace(input_tokens=50, cache_creation_input_tokens=10, cache_read_input_tokens=100, output_tokens=20),
    )
    resp2 = SimpleNamespace(
        text="done",
        usage=SimpleNamespace(input_tokens=30, cache_creation_input_tokens=0, cache_read_input_tokens=150, output_tokens=15),
    )
    provider = MagicMock()
    provider.send_message = AsyncMock(side_effect=[resp1, resp2])
    provider.parse_tool_calls = MagicMock(side_effect=[[{"id": "c1", "name": "missing_tool", "args": {}}], []])
    provider.format_tool_error = MagicMock(return_value={"type": "tool_result", "content": "err"})
    provider.prune_history = AsyncMock(side_effect=lambda s, _m: (s, False))

    chat_session = {"_yani_wave_id": "wave-42", "tools": [{"name": "read_file", "description": "Read a file"}]}
    await runner._run_with_tools(chat_session, "go", provider, task_id="T-1")

    waves = get_wave_token_metrics()
    assert "wave-42" in waves
    assert "session" not in waves
    assert waves["wave-42"]["input"] == 80
    assert waves["wave-42"]["cache_read"] == 250
    assert waves["wave-42"]["schema_per_turn"] > 0


def test_wave_token_metrics_persist_and_guard_zero_token_histogram(tmp_path):
    from unittest.mock import MagicMock

    from yani_engine.core.telemetry import (
        bind_journal_session,
        get_wave_token_metrics,
        record_wave_token_metrics,
    )

    init_telemetry(service_name="test-persist", enable_telemetry=True)
    mock_journal = MagicMock()
    bind_journal_session(mock_journal, "S-test")
    try:
        record_wave_token_metrics("wave-zero", input_tokens=0, cache_read_tokens=0)
        record_wave_token_metrics("wave-9", input_tokens=100, cache_read_tokens=300, evidence_dir=tmp_path / ".yani" / "evidence")
        assert any(
            call.args[1] == "wave_token_metrics"
            for call in mock_journal.enqueue_event.call_args_list
        )
    finally:
        bind_journal_session(None, None)

    shutdown_telemetry()
    # Cross-process recovery from .yani/evidence/ when in-memory dict was cleared
    recovered = get_wave_token_metrics(evidence_dir=tmp_path / ".yani" / "evidence")
    assert recovered["wave-9"]["cache_read"] == 300
    assert recovered["wave-9"]["hit_ratio"] == pytest.approx(0.75)

