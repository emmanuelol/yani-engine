import os
import pytest
from yani_engine.core.planner import WavePlanner


@pytest.mark.asyncio
async def test_wave_planner_pending_waves(tmp_path):
    original_cwd = os.getcwd()
    os.chdir(tmp_path)
    try:
        with open("memory.md", "w", encoding="utf-8") as f:
            f.write("# Memory\n\n## Task Registry\n| Task ID | Title | Type | Status | Depends On |\n|---|---|---|---|---|\n")
        planner = WavePlanner(start_at_index=2)
        waves = await planner.get_pending_waves()
        assert isinstance(waves, list)
    finally:
        os.chdir(original_cwd)


@pytest.mark.asyncio
async def test_fresh_wave_worker_context_resets_o1_and_compacts_at_boundary(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "memory.md").write_text(
        "# Memory\n\n## Task Registry\n| Task ID | Title | Type | Status | Depends On |\n|---|---|---|---|---|\n"
        "| T-001 | Wave 1 | change | pending | none |\n",
        encoding="utf-8",
    )
    from yani_engine.core.orchestrator import LLMOrchestrator

    orch = LLMOrchestrator()
    ctx1 = await orch.build_fresh_wave_context(
        wave_index=1,
        tasks=[{"id": "T-001", "title": "Wave 1", "outputs": []}],
        radius_skeleton="SKELETON_1",
        wave_delta="DELTA_1",
    )
    ctx2 = await orch.build_fresh_wave_context(
        wave_index=2,
        tasks=[{"id": "T-002", "title": "Wave 2", "outputs": []}],
        radius_skeleton="SKELETON_2",
        wave_delta="DELTA_2",
    )

    assert ctx1["worker_history"] == []
    assert ctx2["worker_history"] == []
    assert "DELTA_1" not in ctx2["prompt"]
    assert "SKELETON_2" in ctx2["prompt"]
    assert "DELTA_2" in ctx2["prompt"]

    compacted = await orch.compact_at_wave_boundary(wave_index=1)
    assert compacted["wave_index"] == 1
    assert compacted["boundary"] == "wave_end"


@pytest.mark.asyncio
async def test_over_ceiling_wave_fails_closed_and_decomposes(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    from yani_engine.core.orchestrator import LLMOrchestrator, WaveInputCeilingError
    from yani_engine.core.planner import WavePlanner

    orch = LLMOrchestrator()
    # 5 tasks each ~12k tokens => total ~60k > 48k ceiling
    big_tasks = [
        {"id": f"T-{i:03d}", "title": f"Task {i}", "estimated_tokens": 12000, "outputs": [f"f{i}.py"]}
        for i in range(1, 6)
    ]

    with pytest.raises(WaveInputCeilingError):
        orch.enforce_wave_input_ceiling(projected_tokens=60000, ceiling_tokens=48000)

    planner = WavePlanner()
    sub_waves = planner.decompose_over_ceiling_wave(big_tasks, ceiling_tokens=48000)
    assert len(sub_waves) >= 2
    assert sum(len(w) for w in sub_waves) == len(big_tasks)
    for sw in sub_waves:
        assert sum(t["estimated_tokens"] for t in sw) <= 48000


@pytest.mark.asyncio
async def test_wave_executor_dispatches_mechanical_and_splits_over_ceiling(tmp_path, monkeypatch):
    from unittest.mock import AsyncMock, MagicMock, patch
    from yani_engine.core.executor import WaveExecutor
    from yani_engine.core.orchestrator import LLMOrchestrator, WaveInputCeilingError

    monkeypatch.chdir(tmp_path)
    (tmp_path / "memory.md").write_text("# Memory\n", encoding="utf-8")
    (tmp_path / "target.py").write_text("x = old_fn(1, 2)\n", encoding="utf-8")

    orch = LLMOrchestrator()
    orch._graceful_shutdown = AsyncMock()
    orch.compact_at_wave_boundary = AsyncMock()
    orch.build_fresh_wave_context = AsyncMock(
        side_effect=[WaveInputCeilingError("over ceiling"), {"prompt": "ok", "worker_history": []}, {"prompt": "ok", "worker_history": []}]
    )

    mech_wave = [
        {
            "id": "T-001",
            "title": "Mechanical",
            "wave_type": "mechanical_rewrite",
            "pattern": "old_fn($$$A)",
            "rewrite": "new_fn($$$A)",
            "files": ["target.py"],
        }
    ]
    semantic_wave = [
        {"id": "T-002", "title": "A", "estimated_tokens": 30000, "outputs": ["a.py"]},
        {"id": "T-003", "title": "B", "estimated_tokens": 30000, "outputs": ["b.py"]},
    ]

    executor = WaveExecutor(orch)
    executor._run_wave = AsyncMock()

    with patch("yani_engine.core.planner.WavePlanner.get_pending_waves", new_callable=AsyncMock, side_effect=[[mech_wave], [semantic_wave], []]), \
         patch("yani_engine.core.state.OrphanRecoveryScanner.run", new_callable=AsyncMock):
        await executor.execute_pending_waves([])

    assert (tmp_path / "target.py").read_text(encoding="utf-8") == "x = new_fn(1, 2)\n"
    # Semantic wave hit WaveInputCeilingError -> decomposed into 2 sub-waves, NOT graceful shutdown!
    orch._graceful_shutdown.assert_not_awaited()
    assert executor._run_wave.await_count == 2

