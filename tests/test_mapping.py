import os
from unittest.mock import MagicMock, patch

import pytest

from yani_engine.core.config import config
from yani_engine.core.mcp_manager import create_mcp_wrapper


@pytest.mark.parametrize("raw_tool_name,expected_sanitized_name,input_properties,expected_annotations", [
    (
        "codegraph/impact",
        "codegraph_impact",
        {"query": {"type": "string"}, "limit": {"type": "integer"}},
        {"query": str, "limit": int}
    ),
    (
        "codegraph-search",
        "codegraph_search",
        {"term": {"type": "string"}},
        {"term": str}
    ),
    (
        "context7/search-docs",
        "context7_search_docs",
        {"library": {"type": "string"}, "count": {"type": "integer"}},
        {"library": str, "count": int}
    )
])
@patch.dict(os.environ, {"GEMINI_API_KEY": "dummy_key"})
def test_mcp_wrapper_sanitization(raw_tool_name, expected_sanitized_name, input_properties, expected_annotations):
    server_prefix = raw_tool_name.split("/")[0].split("-")[0]
    mcp_sessions = {server_prefix: MagicMock()}
    mcp_locks = {}
    
    dummy_tool = MagicMock()
    dummy_tool.name = raw_tool_name
    dummy_tool.inputSchema = {"properties": input_properties} if input_properties is not None else {}
    
    wrapper = create_mcp_wrapper(server_prefix, dummy_tool, mcp_sessions, mcp_locks, config)
    assert wrapper.__name__ == expected_sanitized_name, f"Expected {expected_sanitized_name}, got {wrapper.__name__}"
    assert wrapper.__qualname__ == expected_sanitized_name, f"Expected {expected_sanitized_name}, got {wrapper.__qualname__}"
    
    assert hasattr(wrapper, "__annotations__"), "Wrapper is missing __annotations__"
    for param, expected_type in expected_annotations.items():
        assert param in wrapper.__annotations__
        assert wrapper.__annotations__[param] == expected_type


@patch.dict(os.environ, {"GEMINI_API_KEY": "dummy_key"})
def test_mcp_wrapper_supports_mcp2_input_schema():
    import inspect

    class _Mcp2Tool:
        name = "explore"
        description = "Mcp2 tool"
        input_schema = {"properties": {"query": {"type": "string"}}, "required": ["query"]}

        def __getattr__(self, item: str):
            raise AttributeError(item)

    wrapper = create_mcp_wrapper("codegraph", _Mcp2Tool(), {"codegraph": MagicMock()}, {}, config)
    assert wrapper.__annotations__ == {"query": str}
    sig = inspect.signature(wrapper)
    assert sig.parameters["query"].default is inspect.Parameter.empty
    assert wrapper._mcp_input_schema == _Mcp2Tool.input_schema


def test_context_assembler_radius_scoped_progressive_disclosure_and_8k_cap(tmp_path):
    from scripts.context_assembler import assemble_radius_context
    from yani_engine.core.planner import ConsensusBlastRadius, SymbolRef

    # Create a large synthetic repo fixture:
    # target.py (Tier 0), hop1.py (Tier 1), hop2.py (Tier 2), unrelated.py (out of radius)
    (tmp_path / "target.py").write_text(
        'def edited_fn(x: int) -> int:\n    """Target docstring."""\n    return x + 1\n',
        encoding="utf-8",
    )
    (tmp_path / "hop1.py").write_text(
        'import target\n\ndef caller_one(a: str) -> str:\n    """Hop1 docstring."""\n    secret_hop1_body = "SHOULD_NOT_APPEAR_IN_TIER1"\n    return a\n',
        encoding="utf-8",
    )
    (tmp_path / "hop2.py").write_text(
        'import hop1\n\ndef distant_two() -> None:\n    """Hop2 docstring SHOULD_NOT_APPEAR."""\n    hop2_body = "SHOULD_NOT_APPEAR_IN_TIER2"\n',
        encoding="utf-8",
    )
    (tmp_path / "unrelated.py").write_text(
        'def unrelated_fn():\n    return "OUT_OF_RADIUS_BODY"\n',
        encoding="utf-8",
    )
    # Add oversized Tier 1/2 files to stress the 8,000-token cap
    big_funcs = "\n".join(
        f'def big_fn_{i}(arg_{i}: int) -> int:\n    """Doc {i}."""\n    return {i}\n'
        for i in range(600)
    )
    (tmp_path / "big_hop1.py").write_text(big_funcs, encoding="utf-8")

    t0_sym = SymbolRef(path="target.py", qualname="edited_fn")
    t1_sym = SymbolRef(path="hop1.py", qualname="caller_one")
    t1_big = SymbolRef(path="big_hop1.py", qualname="big_fn_0")
    consensus = ConsensusBlastRadius(
        ast_symbols=frozenset({t0_sym, t1_sym}),
        lsp_symbols=frozenset({t1_big}),
        union_symbols=frozenset({t0_sym, t1_sym, t1_big}),
        disagreement_count=1,
        blocked=False,
        dependent_files=("target.py", "hop1.py", "big_hop1.py"),
    )
    graph_data = {
        "files": {
            "target.py": {"type": "python", "imports": [], "functions": [{"name": "edited_fn", "line": 1}], "classes": []},
            "hop1.py": {"type": "python", "imports": ["target"], "functions": [{"name": "caller_one", "line": 3}], "classes": []},
            "big_hop1.py": {"type": "python", "imports": ["target"], "functions": [{"name": "big_fn_0", "line": 1}], "classes": []},
            "hop2.py": {"type": "python", "imports": ["hop1"], "functions": [{"name": "distant_two", "line": 3}], "classes": []},
            "unrelated.py": {"type": "python", "imports": [], "functions": [{"name": "unrelated_fn", "line": 1}], "classes": []},
        }
    }

    res = assemble_radius_context(
        target_files=["target.py"],
        consensus=consensus,
        graph_data=graph_data,
        repo_root=tmp_path,
    )
    text = res["text"]
    assert res["estimated_tokens"] <= 8000
    assert "return x + 1" in text  # Tier 0 full body
    assert "def caller_one(a: str) -> str:" in text  # Tier 1 signature
    assert "Hop1 docstring." in text  # Tier 1 docstring
    assert "SHOULD_NOT_APPEAR_IN_TIER1" not in text  # Tier 1 omits body
    assert "hop2.py::distant_two" in text  # Tier 2 symbol + path only
    assert "SHOULD_NOT_APPEAR_IN_TIER2" not in text
    assert "OUT_OF_RADIUS_BODY" not in text
    assert "unrelated_fn" not in text


def test_context_assembler_post_edit_reread_emits_only_deltas_and_diagnostics(tmp_path):
    from scripts.context_assembler import assemble_radius_context

    (tmp_path / "target.py").write_text(
        'def edited_fn():\n    return "WHOLE_FILE_DUMP_FORBIDDEN"\n',
        encoding="utf-8",
    )
    res = assemble_radius_context(
        target_files=["target.py"],
        repo_root=tmp_path,
        post_edit=True,
        delta_hunks="@@ -1,2 +1,2 @@\n-old()\n+new()",
        diagnostics_digest="target.py:2:E001:undefined name",
    )
    assert res["mode"] == "post_edit_delta"
    assert "+new()" in res["text"]
    assert "target.py:2:E001:undefined name" in res["text"]
    assert "WHOLE_FILE_DUMP_FORBIDDEN" not in res["text"]
    assert res["estimated_tokens"] <= 8000
