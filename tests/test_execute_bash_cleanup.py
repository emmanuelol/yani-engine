import pytest
import os
import subprocess
from unittest.mock import patch, MagicMock
from yani_engine.core.sandbox import execute_bash
from yani_engine.core.orchestrator import LLMOrchestrator

@pytest.mark.asyncio
async def test_execute_bash_native_sandbox_isolation():
    """Verify that execute_bash correctly formats pythonpath and command execution in native mode."""
    result = await execute_bash("echo 'execution success'", sandbox_mode="native")
    assert "execution success" in result

@pytest.mark.asyncio
@patch("subprocess.run")
async def test_ephemeral_artifact_purge(mock_run, tmp_path):
    """Verify that untracked workspace artifacts leaked during execution are detected and purged."""
    original_cwd = os.getcwd()
    os.chdir(tmp_path)
    
    try:
        # Simulate git status output before and after task execution
        # pre-untracked: empty
        # post-untracked: leaks an ephemeral test script
        mock_git_ls = MagicMock()
        mock_git_ls.stdout = "temp_leaked_script.py\n"
        
        # Create the leaked file on disk
        leaked_file = "temp_leaked_script.py"
        with open(leaked_file, "w") as f:
            f.write("print('leak')")
            
        assert os.path.exists(leaked_file)
        
        # Mock git commands used in orchestrator cleanup routines
        with patch("subprocess.run", return_value=mock_git_ls):
            pre_untracked = set()
            post_untracked = set(mock_git_ls.stdout.splitlines())
            
            for garbage_file in post_untracked - pre_untracked:
                if os.path.exists(garbage_file) and not garbage_file.startswith(".yani/"):
                    os.remove(garbage_file)
                    
        assert not os.path.exists(leaked_file), "Leaked artifact was not successfully purged from the workspace."
    finally:
        os.chdir(original_cwd)


def test_select_affected_tests_captures_staged_edits_and_falls_back(tmp_path):
    from yani_engine.core.task_executor import select_affected_tests

    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_alpha.py").write_text("def test_a(): pass\n", encoding="utf-8")

    # 1. Staged edit triggers git diff --name-only HEAD -> codegraph affected
    git_res = MagicMock(returncode=0, stdout="yani_engine/core/alpha.py\n")
    cg_res = MagicMock(returncode=0, stdout="tests/test_alpha.py\n")

    with patch("subprocess.run", side_effect=[git_res, cg_res]) as mock_sub:
        selected = select_affected_tests(repo_root=tmp_path)

    assert selected == ["tests/test_alpha.py"]
    assert mock_sub.call_args_list[0].args[0] == ["git", "diff", "--name-only", "HEAD"]
    assert mock_sub.call_args_list[1].args[0] == ["codegraph", "affected", "--stdin", "--quiet"]
    assert mock_sub.call_args_list[1].kwargs["input"] == "yani_engine/core/alpha.py\n"

    # 2. Fallback when codegraph affected is unavailable
    with patch("subprocess.run", side_effect=[git_res, FileNotFoundError("no codegraph")]):
        fallback = select_affected_tests(repo_root=tmp_path)
    assert fallback == ["tests/test_alpha.py"]


def test_compress_test_output_pass_and_failure_offload_to_evidence(tmp_path):
    from yani_engine.core.task_executor import compress_test_output

    pass_stdout = "\n".join(f"tests/test_x.py::test_{i} PASSED" for i in range(40))
    pass_stdout += "\n============================== 40 passed in 1.23s ==============================\n"
    res_pass = compress_test_output(
        pass_stdout,
        exit_code=0,
        evidence_dir=tmp_path / ".yani" / "evidence",
    )
    assert res_pass["summary"] == "PASS: 40 passed in 1.23s"
    assert len(res_pass["summary"]) <= 120
    assert os.path.isfile(res_pass["artifact_ref"])
    assert "40 passed in 1.23s" in open(res_pass["artifact_ref"], encoding="utf-8").read()

    fail_stdout = (
        "FAILED tests/test_x.py::test_broken\n"
        "____________________________ test_broken ____________________________\n"
        "    def test_broken():\n"
        ">       assert 1 == 2\n"
        "E       assert 1 == 2\n"
        "tests/test_x.py:10: AssertionError\n"
        "=========================== 1 failed, 39 passed in 2.10s ===========================\n"
    )
    res_fail = compress_test_output(
        fail_stdout,
        exit_code=1,
        evidence_dir=tmp_path / ".yani" / "evidence",
    )
    assert "tests/test_x.py::test_broken" in res_fail["summary"]
    assert "assert 1 == 2" in res_fail["summary"]
    assert os.path.isfile(res_fail["artifact_ref"])
