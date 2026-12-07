import json
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
DIFF_AUDIT = REPO_ROOT / "skills" / "yani-skill" / "scripts" / "diff_audit.py"


def _init_git_repo(repo: Path, branch: str = "dev") -> None:
    subprocess.run(["git", "init", "-b", branch], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "test@yani.local"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "yani-test"], cwd=repo, check=True, capture_output=True)
    (repo / "README.md").write_text("# test\n", encoding="utf-8")
    (repo / "tracked.py").write_text("v = 1\n", encoding="utf-8")
    subprocess.run(["git", "add", "README.md", "tracked.py"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=repo, check=True, capture_output=True)


def test_diff_audit_includes_precommit_working_tree_and_untracked(tmp_path):
    _init_git_repo(tmp_path, branch="dev")
    subprocess.run(["git", "checkout", "-b", "yani/T-01"], cwd=tmp_path, check=True, capture_output=True)

    # Unstaged modification + untracked file (NO commit yet!)
    (tmp_path / "tracked.py").write_text("v = 2\n", encoding="utf-8")
    (tmp_path / "new_file.py").write_text("x = 1\n", encoding="utf-8")

    # Expect coupled new_file.py -> must PASS pre-commit
    res = subprocess.run(
        [sys.executable, str(DIFF_AUDIT), "tracked.py", "new_file.py", "--expect", "new_file.py", "--base", "dev"],
        cwd=tmp_path,
        capture_output=True,
        text=True,
    )
    assert res.returncode == 0, res.stdout + res.stderr
    out = json.loads(res.stdout)
    assert out["valid"] is True
    assert set(out["actual"]) == {"new_file.py", "tracked.py"}

    # Undeclared untracked rogue file -> must FAIL pre-commit (not false-PASS!)
    (tmp_path / "rogue.py").write_text("oops = 1\n", encoding="utf-8")
    res_fail = subprocess.run(
        [sys.executable, str(DIFF_AUDIT), "tracked.py", "new_file.py", "--base", "dev"],
        cwd=tmp_path,
        capture_output=True,
        text=True,
    )
    assert res_fail.returncode == 1
    out_fail = json.loads(res_fail.stdout)
    assert out_fail["valid"] is False
    assert "rogue.py" in out_fail["violations"]


def test_diff_audit_handles_staged_rename_in_working_tree(tmp_path):
    _init_git_repo(tmp_path, branch="dev")
    subprocess.run(["git", "checkout", "-b", "yani/T-02"], cwd=tmp_path, check=True, capture_output=True)

    subprocess.run(["git", "mv", "tracked.py", "renamed.py"], cwd=tmp_path, check=True, capture_output=True)
    res = subprocess.run(
        [sys.executable, str(DIFF_AUDIT), "tracked.py", "renamed.py", "--base", "dev"],
        cwd=tmp_path,
        capture_output=True,
        text=True,
    )
    assert res.returncode == 0, res.stdout + res.stderr
    out = json.loads(res.stdout)
    assert out["valid"] is True
    assert "tracked.py" in out["actual"]
    assert "renamed.py" in out["actual"]


def test_diff_audit_ignores_untracked_bootstrap_artifacts_and_quotepath(tmp_path):
    _init_git_repo(tmp_path, branch="dev")
    subprocess.run(["git", "checkout", "-b", "yani/T-03"], cwd=tmp_path, check=True, capture_output=True)

    (tmp_path / "plan.json").write_text('{"tasks": []}\n', encoding="utf-8")
    (tmp_path / "memory.md").write_text("# Memory\n", encoding="utf-8")
    (tmp_path / ".yani" / "journal").mkdir(parents=True)
    (tmp_path / ".yani" / "journal" / "index.json").write_text("{}\n", encoding="utf-8")
    (tmp_path / "café.py").write_text("x = 1\n", encoding="utf-8")

    res = subprocess.run(
        [sys.executable, str(DIFF_AUDIT), "café.py", "--base", "dev"],
        cwd=tmp_path,
        capture_output=True,
        text=True,
    )
    assert res.returncode == 0, res.stdout + res.stderr
    out = json.loads(res.stdout)
    assert out["valid"] is True
    assert out["actual"] == ["café.py"]
