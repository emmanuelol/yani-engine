import os
import pytest

from yani_engine.core.state import register_task_batch, TaskRegistryState
from yani_engine.core.planner import WavePlanner
from yani_engine.core.orchestrator import DependencyGraphError


@pytest.mark.asyncio
async def test_duplicate_task_id_batch_rejection(tmp_path):
    original_cwd = os.getcwd()
    os.chdir(tmp_path)
    try:
        content = """# Memory

## Task Registry
| Task ID | Title | Type | Status | Owner | Depends On | Assigned Session | Checkpoint |
|---|---|---|---|---|---|---|---|
| T-001 | Base Task | change | pending | — | none | — | none |

## Task Details
### T-001: Base Task
- **Status**: pending
"""
        with open("memory.md", "w", encoding="utf-8") as f:
            f.write(content)

        # 1. Attempt to register batch with ID that already exists
        batch_existing = [{"id": "T-001", "title": "Duplicate ID Task", "deps": "none"}]
        res = await register_task_batch(batch_existing)
        assert "Duplicate task ID T-001 already exists" in res

        # 2. Attempt to register batch with duplicate IDs within the same batch
        batch_internal_dup = [
            {"id": "T-002", "title": "First T-002", "deps": "none"},
            {"id": "T-002", "title": "Second T-002", "deps": "none"},
        ]
        res2 = await register_task_batch(batch_internal_dup)
        assert "Duplicate task ID T-002 in incoming batch" in res2

        # 3. Attempt to register batch with non-existent dependency
        batch_missing_dep = [
            {"id": "T-003", "title": "Task with missing dep", "deps": "T-999"}
        ]
        res3 = await register_task_batch(batch_missing_dep)
        assert "Dependency T-999 does not exist" in res3
    finally:
        os.chdir(original_cwd)


@pytest.mark.asyncio
async def test_cyclic_dependency_deadlock_detection(tmp_path):
    original_cwd = os.getcwd()
    os.chdir(tmp_path)
    try:
        # Create a direct cycle: T-001 depends on T-002, T-002 depends on T-001
        content = """# Memory

## Task Registry
| Task ID | Title | Type | Status | Owner | Depends On | Assigned Session | Checkpoint |
|---|---|---|---|---|---|---|---|
| T-001 | Cyclic Task 1 | change | pending | — | T-002 | — | none |
| T-002 | Cyclic Task 2 | change | pending | — | T-001 | — | none |

## Task Details
### T-001: Cyclic Task 1
- **Status**: pending
- **Depends On**: T-002

### T-002: Cyclic Task 2
- **Status**: pending
- **Depends On**: T-001
"""
        with open("memory.md", "w", encoding="utf-8") as f:
            f.write(content)

        planner = WavePlanner()
        with pytest.raises(DependencyGraphError, match="Dependency cycle or unresolvable dependencies detected"):
            await planner.get_pending_waves()
    finally:
        os.chdir(original_cwd)


@pytest.mark.asyncio
async def test_pydantic_tool_bouncers_rejection(tmp_path):
    """Verify that Pydantic validation bouncers catch malformed arguments before mutating state."""
    from yani_engine.core.state import update_task_registry_row

    # 1. Invalid Task ID pattern in update_task_registry_row
    res_id = await update_task_registry_row("Task-1", "completed")
    assert "State mutation rejected: Invalid arguments" in res_id
    assert "string_pattern_mismatch" in res_id or "pattern" in res_id

    # 2. Invalid Status enum in update_task_registry_row
    res_status = await update_task_registry_row("T-001", "finished")
    assert "State mutation rejected: Invalid arguments" in res_status
    assert "literal_error" in res_status or "input_value" in res_status

    # 3. Non-list payload in register_task_batch
    res_batch_type = await register_task_batch("invalid_payload_string")
    assert "State mutation rejected: Invalid arguments" in res_batch_type

    # 4. Missing required title or empty batch in register_task_batch
    res_batch_empty = await register_task_batch([])
    assert "State mutation rejected: Invalid arguments" in res_batch_empty

    res_batch_missing_title = await register_task_batch([{"deps": "none"}])
    assert "State mutation rejected: Invalid arguments" in res_batch_missing_title
    assert "missing" in res_batch_missing_title


@pytest.mark.asyncio
async def test_consensus_blast_radius_dedup_blocking_and_fail_closed(tmp_path):
    import json
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from yani_engine.core.planner import SymbolRef, WavePlanner
    from yani_engine.core.types import DependencyGraphError

    src = tmp_path / "app" / "svc.py"
    src.parent.mkdir(parents=True)
    src.write_text(
        "class Service:\n"
        "    def run(self):\n"
        "        return 1\n",
        encoding="utf-8",
    )

    cg_sess = AsyncMock()
    cg_sess.call_tool.return_value = SimpleNamespace(
        content=[
            SimpleNamespace(
                text=json.dumps(
                    [
                        {"path": "app/svc.py", "qualname": "Service.run"},
                        {"path": "app/extra.py", "qualname": "helper"},
                    ]
                )
            )
        ]
    )
    lsp_sess = AsyncMock()
    lsp_sess.call_tool.return_value = SimpleNamespace(
        content=[
            SimpleNamespace(
                text=json.dumps(
                    [
                        {"path": "app/svc.py", "line": 3},  # resolves to Service.run -> dedups!
                        {"path": "app/lsp_only.py", "line": 1},
                    ]
                )
            )
        ]
    )

    planner = WavePlanner(mcp_sessions={"codegraph": cg_sess, "mcp_language_server": lsp_sess})
    radius = await planner.compute_consensus_blast_radius(
        "Service.run", "app/svc.py", line=2, repo_root=tmp_path
    )
    assert SymbolRef("app/svc.py", "Service.run") in radius.union_symbols
    assert len(radius.union_symbols) == 3  # 2 AST + 2 LSP with 1 shared -> 3
    assert radius.disagreement_count == 2  # {extra} ^ {lsp_only}
    assert radius.blocked is False

    # > 20 symbols triggers blocked=True
    many = [{"path": f"m_{i}.py", "qualname": "fn"} for i in range(21)]
    cg_sess.call_tool.return_value = SimpleNamespace(
        content=[SimpleNamespace(text=json.dumps(many))]
    )
    radius_big = await planner.compute_consensus_blast_radius(
        "Service.run", "app/svc.py", line=2, max_union_symbols=20, repo_root=tmp_path
    )
    assert radius_big.blocked is True

    # Policy-disabled LSP allows AST-only degradation
    planner_no_lsp = WavePlanner(mcp_sessions={"codegraph": cg_sess})
    radius_deg = await planner_no_lsp.compute_consensus_blast_radius(
        "Service.run", "app/svc.py", lsp_enabled=False, repo_root=tmp_path
    )
    assert radius_deg.degraded_ast_only is True

    # Runtime LSP missing/failure when lsp_enabled=True fails closed
    with pytest.raises(DependencyGraphError):
        await planner_no_lsp.compute_consensus_blast_radius(
            "Service.run", "app/svc.py", lsp_enabled=True, repo_root=tmp_path
        )


def test_symbol_ref_normalizes_dot_slash_and_dedups():
    from yani_engine.core.planner import SymbolRef

    a = SymbolRef("./app/svc.py", "Service.run")
    b = SymbolRef("app/svc.py", "Service.run")
    assert a == b
    assert len({a, b}) == 1
    assert a.key() == "app/svc.py::Service.run"


@pytest.mark.asyncio
async def test_plain_text_lsp_fallback_and_fail_closed(tmp_path):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from yani_engine.core.planner import SymbolRef, WavePlanner
    from yani_engine.core.types import DependencyGraphError

    (tmp_path / "app").mkdir()
    (tmp_path / "app" / "svc.py").write_text(
        "def helper():\n    return 1\n",
        encoding="utf-8",
    )

    lsp_sess = AsyncMock()
    lsp_sess.call_tool.return_value = SimpleNamespace(
        content=[SimpleNamespace(text="./app/svc.py:2:5 reference to helper")]
    )
    planner = WavePlanner(mcp_sessions={"mcp_language_server": lsp_sess})
    radius = await planner.compute_consensus_blast_radius(
        "helper", "app/svc.py", line=1, repo_root=tmp_path
    )
    assert SymbolRef("app/svc.py", "helper") in radius.lsp_symbols

    # Unparseable non-JSON text fails closed
    lsp_sess.call_tool.return_value = SimpleNamespace(
        content=[SimpleNamespace(text="ERROR: workspace index corrupted")]
    )
    with pytest.raises(DependencyGraphError):
        await planner.compute_consensus_blast_radius(
            "helper", "app/svc.py", line=1, repo_root=tmp_path
        )


@pytest.mark.asyncio
async def test_diagnostics_sweep_enforces_guard_budget_and_non_json_fail_closed():
    from types import SimpleNamespace
    from unittest.mock import AsyncMock, MagicMock

    from yani_engine.core.mcp_policy import McpPolicyGuard
    from yani_engine.core.task_executor import run_scoped_diagnostics_sweep

    guard = MagicMock(spec=McpPolicyGuard)
    guard._span_budgets_ms = {"diagnostics_sweep": 30000}
    lsp_sess = AsyncMock()
    lsp_sess.call_tool.return_value = SimpleNamespace(
        content=[SimpleNamespace(text="unparseable raw diagnostic line")]
    )
    orch = SimpleNamespace(
        mcp_sessions={"mcp_language_server": lsp_sess},
        mcp_policy_guard=guard,
    )
    has_err, digest = await run_scoped_diagnostics_sweep(
        orch,
        edited_files={"a.py"},
        direct_dependents=set(),
        transitive_dependents=set(),
        pre_sources={"a.py": "def f(): pass"},
        post_sources={"a.py": "def f(): pass"},
        lsp_enabled=True,
    )
    guard.authorize_call.assert_called_once_with(
        "mcp_language_server", "diagnostics", {"filePath": "a.py"}
    )
    assert has_err is True
    assert "LSP_RAW" in digest


@pytest.mark.asyncio
async def test_large_ast_payload_not_fail_open_on_bound_output_and_clean_no_refs(tmp_path):
    import json
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from yani_engine.core.mcp_policy import McpPolicyGuard
    from yani_engine.core.planner import WavePlanner

    # > 8000 chars JSON payload would be truncated by bound_output if parsed post-bounding
    many = [{"path": f"pkg/mod_{i:03d}_extra_long_module_name.py", "qualname": "fn"} for i in range(180)]
    raw_json = json.dumps(many)
    assert len(raw_json) > 8000

    cg_sess = AsyncMock()
    cg_sess.call_tool.return_value = SimpleNamespace(content=[SimpleNamespace(text=raw_json)])
    lsp_sess = AsyncMock()
    lsp_sess.call_tool.return_value = SimpleNamespace(
        content=[SimpleNamespace(text="No references found.")]
    )

    guard = McpPolicyGuard.from_repo(tmp_path)
    planner = WavePlanner(mcp_sessions={"codegraph": cg_sess, "mcp_language_server": lsp_sess})
    radius = await planner.compute_consensus_blast_radius(
        "fn", "pkg/mod_000.py", max_union_symbols=20, repo_root=tmp_path, policy_guard=guard
    )
    assert len(radius.ast_symbols) == 180
    assert radius.blocked is True
    assert radius.lsp_symbols == frozenset()


@pytest.mark.asyncio
async def test_wave_planner_enforces_consensus_blocked_and_policy_lsp_enabled(tmp_path, monkeypatch):
    import json
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from yani_engine.core.planner import WavePlanner
    from yani_engine.core.types import DependencyGraphError

    monkeypatch.chdir(tmp_path)
    (tmp_path / "memory.md").write_text(
        "# Memory\n\n## Task Registry\n"
        "| Task ID | Title | Type | Status | Owner | Depends On | Assigned Session | Checkpoint |\n"
        "|---|---|---|---|---|---|---|---|\n"
        "| T-001 | A | change | pending | w1 | none | S-1 | none |\n\n"
        "## Task Details\n"
        "### T-001: A\n"
        "- **Outputs**: a.py\n",
        encoding="utf-8",
    )

    # Policy lsp_enabled=True with missing LSP session must fail closed in get_pending_waves
    planner_missing_lsp = WavePlanner(mcp_sessions={}, lsp_enabled=True)
    with pytest.raises(DependencyGraphError, match="LSP"):
        await planner_missing_lsp.get_pending_waves()

    # > 20 impacted symbols triggers consensus.blocked -> DependencyGraphError in get_pending_waves
    many = [{"path": f"m_{i}.py", "qualname": "fn"} for i in range(25)]
    cg_sess = AsyncMock()
    cg_sess.call_tool.return_value = SimpleNamespace(content=[SimpleNamespace(text=json.dumps(many))])
    lsp_sess = AsyncMock()
    lsp_sess.call_tool.return_value = SimpleNamespace(content=[SimpleNamespace(text="[]")])
    planner_blocked = WavePlanner(
        mcp_sessions={"codegraph": cg_sess, "mcp_language_server": lsp_sess},
        lsp_enabled=True,
    )
    with pytest.raises(DependencyGraphError, match="Blast radius blocked"):
        await planner_blocked.get_pending_waves()



