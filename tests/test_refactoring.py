import asyncio
import os
import pytest
from yani_engine.core.state import TaskRegistryState, update_task_registry_row
from yani_engine.core.orchestrator import LLMOrchestrator, BudgetExhaustedException
from yani_engine.core.llm_provider import AbstractLLMProvider
from google.genai.types import Part

class MockLLMProvider(AbstractLLMProvider):
    def __init__(self):
        self.session_created = False
        self.messages_sent = []
        
    async def create_chat_session(self, model_name: str, tools: list, system_instruction: str | None = None) -> any:
        self.session_created = True
        self.last_system_instruction = system_instruction
        return {"mock_session": True}
        
    async def send_message(self, session: any, payload: str | list) -> any:
        self.messages_sent.append(payload)
        class MockResponse:
            def __init__(self):
                self.text = "Executed mock tools"
                self.function_calls = []
        return MockResponse()
        
    def parse_tool_calls(self, response: any) -> list:
        return []
        
    def format_tool_response(self, tool_name: str, result: str, call_id: str = None) -> any:
        return Part.from_function_response(name=tool_name, response={"result": result})
        
    def format_tool_error(self, tool_name: str, error: str, call_id: str = None) -> any:
        return Part.from_function_response(name=tool_name, response={"error": error})

    async def prune_history(self, session: any, max_turns: int) -> tuple[any, bool]:
        return session, False

from yani_engine.core.state import TaskRegistryState, update_task_registry_row, flush_task_registry

@pytest.mark.asyncio
async def test_update_task_registry_concurrency(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    state = TaskRegistryState()
    
    # 1. Setup mock memory.md with tasks
    with open("memory.md", "w") as f:
        f.write("## Task Registry\n")
        f.write("| Task ID | Title | Type | Status | Owner | Deps | Session | Checkpoint |\n")
        f.write("|---------|-------|------|--------|-------|------|---------|------------|\n")
        for i in range(10):
            f.write(f"| T-{i:03d} | Test {i} | test | pending | — | none | session1 | none |\n")
            
    # 2. Spawn 10 concurrent async tasks
    async def update_task(task_id: str):
        await update_task_registry_row(task_id, "completed", f"worker-{task_id}")
        
    tasks = [update_task(f"T-{i:03d}") for i in range(10)]
    await asyncio.gather(*tasks)
    await flush_task_registry()
    
    # 3. Read memory.md and assert all 10 state changes exist
    updated_tasks = state._load_tasks_unlocked()
    for i in range(10):
        t_id = f"T-{i:03d}"
        assert t_id in updated_tasks
        assert updated_tasks[t_id]["status"] == "completed"
        assert updated_tasks[t_id]["owner"] == f"worker-{t_id}"
        
@pytest.mark.asyncio
async def test_mock_llm_provider(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    with open("memory.md", "w", encoding="utf-8") as f:
        f.write("## Task Registry\n| Task ID | Title | Type | Status | Owner | Deps | Session | Checkpoint |\n|---|---|---|---|---|---|---|---|\n| T-001 | Mock Task | test | pending | — | none | session1 | none |\n")
    from yani_engine.core.task_executor import TaskExecutor
    provider = MockLLMProvider()
    orchestrator = LLMOrchestrator()
    orchestrator.sandbox_mode = "native"
    orchestrator.provider = provider
    orchestrator.providers = {"cloud": provider}
    
    # Run the task executor with mock provider
    await TaskExecutor(orchestrator).execute_task("T-001", "Mock Task")
    
    assert provider.session_created is True
    assert len(provider.messages_sent) > 0

@pytest.mark.asyncio
async def test_wave_planner(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    from yani_engine.core.planner import WavePlanner
    
    with open("memory.md", "w") as f:
        f.write("## Task Registry\n")
        f.write("| Task ID | Title | Type | Status | Owner | Deps | Session | Checkpoint |\n")
        f.write("|---------|-------|------|--------|-------|------|---------|------------|\n")
        for i in range(1, 10):
            f.write(f"| T-{i:03d} | Test {i} | test | pending | — | none | session1 | none |\n")
            
    planner = WavePlanner(start_at_index=7)
    waves = await planner.get_pending_waves()
    
    # Extract all task IDs from waves
    all_task_ids = [t['id'] for wave in waves for t in wave]
    
    assert "T-001" not in all_task_ids
    assert "T-006" not in all_task_ids
    assert "T-007" in all_task_ids
    assert "T-009" in all_task_ids


def test_wave_model_supports_mechanical_rewrite_type():
    from yani_engine.core.types import Wave

    default_wave = Wave(tasks=[{"id": "T-1"}])
    assert default_wave.wave_type == "semantic_llm"
    mech_wave = Wave(
        tasks=[{"id": "T-2"}],
        wave_type="mechanical_rewrite",
        pattern="old_fn($X)",
        rewrite="new_fn($X)",
    )
    assert mech_wave.wave_type == "mechanical_rewrite"


@pytest.mark.asyncio
async def test_mechanical_rewrite_wave_transforms_ast_with_zero_llm_calls(tmp_path, monkeypatch):
    from unittest.mock import AsyncMock, MagicMock, patch
    from yani_engine.core.executor import WaveExecutor

    monkeypatch.chdir(tmp_path)
    (tmp_path / "a.py").write_text("res = old_call(1, 2)\n", encoding="utf-8")
    (tmp_path / "b.py").write_text("out = old_call(x, y)\n", encoding="utf-8")

    orch = LLMOrchestrator()
    orch.provider = MagicMock()
    orch.provider.send_message = AsyncMock()
    orch.providers = {"cloud": orch.provider}

    with patch("yani_engine.core.executor.batch_diff_review", new_callable=AsyncMock) as mock_diff_gate:
        summary = await WaveExecutor(orch).execute_mechanical_rewrite_wave(
            pattern="old_call($A, $B)",
            rewrite="new_call($A, $B)",
            files=["a.py", "b.py"],
            worktree_path=tmp_path,
            language="python",
        )

    assert summary["llm_tokens"] == 0
    assert summary["modified_files"] == ["a.py", "b.py"]
    assert (tmp_path / "a.py").read_text(encoding="utf-8") == "res = new_call(1, 2)\n"
    assert (tmp_path / "b.py").read_text(encoding="utf-8") == "out = new_call(x, y)\n"
    orch.provider.send_message.assert_not_awaited()
    mock_diff_gate.assert_awaited_once()


def test_gate_core_ast_grep_policy_runner_handles_missing_sg(tmp_path, monkeypatch):
    from yani_engine.core._gate_core import run_ast_grep_policy

    monkeypatch.setattr("yani_engine.core._gate_core.shutil.which", lambda _name: None)
    res = run_ast_grep_policy(tmp_path)
    assert res.gate == "ast_grep_policy"
    assert res.status == "skipped_missing_tool"
    assert res.blocking is False
