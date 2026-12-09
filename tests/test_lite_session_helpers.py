"""Tests for stdlib-only lite helpers save_plan.py and resume_session.py."""

from __future__ import annotations

import json
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = REPO_ROOT / "skills" / "yani-skill" / "scripts"
SAVE_PLAN = SCRIPTS_DIR / "save_plan.py"
RESUME_SESSION = SCRIPTS_DIR / "resume_session.py"


def _init_git_repo(repo: Path, branch: str = "dev") -> str:
    subprocess.run(["git", "init", "-b", branch], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "test@yani.local"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "yani-test"], cwd=repo, check=True, capture_output=True)
    (repo / "README.md").write_text("# test\n", encoding="utf-8")
    subprocess.run(["git", "add", "README.md"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=repo, check=True, capture_output=True)
    return subprocess.run(["git", "rev-parse", "HEAD"], cwd=repo, check=True, capture_output=True, text=True).stdout.strip()


@pytest.mark.parametrize("bad_plan", [{}, [], {"tasks": []}])
def test_save_plan_rejects_invalid_and_does_not_write(tmp_path, bad_plan):
    _init_git_repo(tmp_path)
    res = subprocess.run(
        [sys.executable, str(SAVE_PLAN), "--cwd", str(tmp_path)],
        input=json.dumps(bad_plan),
        text=True,
        capture_output=True,
    )
    assert res.returncode == 1
    out = json.loads(res.stdout)
    assert out["ok"] is False
    assert not (tmp_path / "plan.json").exists()


def test_save_plan_pause_git_drift_and_resume_reconciliation(tmp_path):
    head1 = _init_git_repo(tmp_path, branch="dev")

    valid_plan = {
        "tasks": [
            {
                "id": "T-01",
                "description": "Implement feature",
                "files_touched": ["src/app.py"],
                "verification": {"command": "pytest -q"},
            }
        ]
    }
    res_save = subprocess.run(
        [sys.executable, str(SAVE_PLAN), "--cwd", str(tmp_path), "--session-id", "S-lite-1", "--host", "gemini"],
        input=json.dumps(valid_plan),
        text=True,
        capture_output=True,
    )
    assert res_save.returncode == 0, res_save.stdout + res_save.stderr
    save_out = json.loads(res_save.stdout)
    assert save_out["ok"] is True
    assert (tmp_path / "plan.json").is_file()
    assert (tmp_path / ".yani" / "journal" / "plan.json").is_file()
    import stat
    assert stat.S_IMODE((tmp_path / "plan.json").stat().st_mode) == 0o644
    assert stat.S_IMODE((tmp_path / ".yani" / "journal" / "plan.json").stat().st_mode) == 0o600

    # Touch planned file + rogue file, then pause
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "app.py").write_text("x = 1\n", encoding="utf-8")
    (tmp_path / "rogue.py").write_text("y = 2\n", encoding="utf-8")

    res_pause = subprocess.run(
        [
            sys.executable,
            str(RESUME_SESSION),
            "--cwd",
            str(tmp_path),
            "--session-id",
            "S-lite-1",
            "--pause",
            "--next-scope",
            "Finish T-01 tests",
        ],
        capture_output=True,
        text=True,
    )
    assert res_pause.returncode == 0, res_pause.stdout + res_pause.stderr
    pause_out = json.loads(res_pause.stdout)
    assert pause_out["ok"] is True
    assert pause_out["status"] == "paused"

    # Simulate next-day git drift (new branch + new commit)
    subprocess.run(["git", "checkout", "-b", "feature/next-day"], cwd=tmp_path, check=True, capture_output=True)
    (tmp_path / "README.md").write_text("# updated\n", encoding="utf-8")
    subprocess.run(["git", "add", "README.md"], cwd=tmp_path, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "next day"], cwd=tmp_path, check=True, capture_output=True)
    head2 = subprocess.run(["git", "rev-parse", "HEAD"], cwd=tmp_path, check=True, capture_output=True, text=True).stdout.strip()
    assert head1 != head2

    # Corrupt index.json to 0 bytes to verify rebuild fallback during resume
    (tmp_path / ".yani" / "journal" / "index.json").write_bytes(b"")

    # Without --force, git_drift must fail closed (action='hold', requires_confirmation=True, exit 2)
    res_hold = subprocess.run(
        [sys.executable, str(RESUME_SESSION), "--cwd", str(tmp_path)],
        capture_output=True,
        text=True,
    )
    assert res_hold.returncode == 2, res_hold.stdout + res_hold.stderr
    r_out = json.loads(res_hold.stdout)
    assert r_out["ok"] is True
    assert r_out["action"] == "hold"
    assert r_out["requires_confirmation"] is True
    assert r_out["session_id"] == "S-lite-1"
    assert r_out["status"] == "paused"
    assert r_out["next_scope"] == "Finish T-01 tests"
    assert r_out["git_drift"]["detected"] is True
    assert r_out["git_drift"]["branch_changed"] is True
    assert r_out["git_drift"]["head_changed"] is True
    assert "src/app.py" in r_out["dirty_in_plan"]
    assert "rogue.py" in r_out["dirty_outside_plan"]

    # Markdown output mode also holds at exit 2 with --force guidance
    res_md = subprocess.run(
        [sys.executable, str(RESUME_SESSION), "--cwd", str(tmp_path), "--format", "md"],
        capture_output=True,
        text=True,
    )
    assert res_md.returncode == 2
    assert "S-lite-1" in res_md.stdout
    assert "Finish T-01 tests" in res_md.stdout
    assert "HOLD" in res_md.stdout and "--force" in res_md.stdout

    # Explicit --force unlocks resume (exit 0, action='resume', requires_confirmation=False)
    res_force = subprocess.run(
        [sys.executable, str(RESUME_SESSION), "--cwd", str(tmp_path), "--force"],
        capture_output=True,
        text=True,
    )
    assert res_force.returncode == 0, res_force.stdout + res_force.stderr
    f_out = json.loads(res_force.stdout)
    assert f_out["ok"] is True
    assert f_out["action"] == "resume"
    assert f_out["requires_confirmation"] is False


def test_resume_session_missing_journal_returns_error(tmp_path):
    _init_git_repo(tmp_path)
    res = subprocess.run(
        [sys.executable, str(RESUME_SESSION), "--cwd", str(tmp_path)],
        capture_output=True,
        text=True,
    )
    assert res.returncode == 1
    out = json.loads(res.stdout)
    assert out["ok"] is False
    assert "No journal sessions found" in out["error"]


def test_resume_session_survives_truncated_jsonl_and_leftover_tmp(tmp_path):
    _init_git_repo(tmp_path)
    valid_plan = {
        "tasks": [
            {
                "id": "T-01",
                "description": "Task",
                "files_touched": ["app.py"],
                "verification": {"command": "pytest -q"},
            }
        ]
    }
    res_save = subprocess.run(
        [sys.executable, str(SAVE_PLAN), "--cwd", str(tmp_path), "--session-id", "S-chaos-1"],
        input=json.dumps(valid_plan),
        text=True,
        capture_output=True,
    )
    assert res_save.returncode == 0

    jdir = tmp_path / ".yani" / "journal"
    # Leftover partial .tmp file from an interrupted atomic write
    (jdir / "index.json.tmp.99999").write_text("{partial", encoding="utf-8")
    # Truncated trailing JSONL line
    jsonl_path = jdir / "S-chaos-1.jsonl"
    with jsonl_path.open("a", encoding="utf-8") as fh:
        fh.write('{"schema_version": 1, "seq": 99, "event": "allow"')  # no newline / unclosed

    res_resume = subprocess.run(
        [sys.executable, str(RESUME_SESSION), "--cwd", str(tmp_path)],
        capture_output=True,
        text=True,
    )
    assert res_resume.returncode == 0, res_resume.stdout + res_resume.stderr
    out = json.loads(res_resume.stdout)
    assert out["ok"] is True
    assert out["session_id"] == "S-chaos-1"


def test_save_plan_concurrent_writes_preserve_valid_journal(tmp_path):
    _init_git_repo(tmp_path)
    plan = {
        "tasks": [
            {
                "id": "T-01",
                "description": "Concurrent test",
                "files_touched": ["x.py"],
                "verification": {"command": "pytest -q"},
            }
        ]
    }

    def _run_save(idx: int) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, str(SAVE_PLAN), "--cwd", str(tmp_path), "--session-id", f"S-conc-{idx}"],
            input=json.dumps(plan),
            text=True,
            capture_output=True,
        )

    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(_run_save, range(4)))

    for r in results:
        assert r.returncode == 0, r.stdout + r.stderr
        assert json.loads(r.stdout)["ok"] is True

    idx_data = json.loads((tmp_path / ".yani" / "journal" / "index.json").read_text(encoding="utf-8"))
    for i in range(4):
        assert f"S-conc-{i}" in idx_data["sessions"]


def test_save_plan_enforces_journal_permissions_last_seq_and_dot_slash_overlap(tmp_path):
    import stat

    _init_git_repo(tmp_path)
    overlap_plan = {
        "tasks": [
            {"id": "T-01", "files_touched": ["src/a.py"], "verification": {"command": "pytest -q"}},
            {"id": "T-02", "files_touched": ["./src/a.py"], "verification": {"command": "pytest -q"}},
        ]
    }
    r_ov = subprocess.run(
        [sys.executable, str(SAVE_PLAN), "--cwd", str(tmp_path)],
        input=json.dumps(overlap_plan),
        text=True,
        capture_output=True,
    )
    assert r_ov.returncode == 1
    assert any("Solapamiento" in e for e in json.loads(r_ov.stdout)["errors"])

    valid_plan = {
        "tasks": [
            {"id": "T-01", "files_touched": ["src/a.py"], "verification": {"command": "pytest -q"}}
        ]
    }
    for _ in range(2):
        r_ok = subprocess.run(
            [sys.executable, str(SAVE_PLAN), "--cwd", str(tmp_path), "--session-id", "S-seq-1"],
            input=json.dumps(valid_plan),
            text=True,
            capture_output=True,
        )
        assert r_ok.returncode == 0, r_ok.stdout + r_ok.stderr

    assert stat.S_IMODE((tmp_path / ".yani" / "journal").stat().st_mode) == 0o700
    assert stat.S_IMODE((tmp_path / ".yani" / "journal" / "plan.json").stat().st_mode) == 0o600
    idx_data = json.loads((tmp_path / ".yani" / "journal" / "index.json").read_text(encoding="utf-8"))
    assert idx_data["sessions"]["S-seq-1"]["last_seq"] == 2


def test_resume_session_reconciles_memory_md_and_normalizes_dot_slash(tmp_path):
    _init_git_repo(tmp_path)
    plan = {
        "tasks": [
            {"id": "T-01", "files_touched": ["./src/app.py"], "verification": {"command": "pytest -q"}}
        ]
    }
    r_save = subprocess.run(
        [sys.executable, str(SAVE_PLAN), "--cwd", str(tmp_path), "--session-id", "S-mem-1"],
        input=json.dumps(plan),
        text=True,
        capture_output=True,
    )
    assert r_save.returncode == 0

    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "app.py").write_text("x = 1\n", encoding="utf-8")
    (tmp_path / "memory.md").write_text(
        "## Task Registry\n"
        "| Task ID | Title | Type | Status | Owner | Depends On | Session | Checkpoint |\n"
        "|---|---|---|---|---|---|---|---|\n"
        "| T-001 | Build API | change | in_progress | — | none | S-mem-1 | none |\n",
        encoding="utf-8",
    )

    r_res = subprocess.run(
        [sys.executable, str(RESUME_SESSION), "--cwd", str(tmp_path), "--session-id", "S-mem-1"],
        capture_output=True,
        text=True,
    )
    assert r_res.returncode == 0, r_res.stdout + r_res.stderr
    out = json.loads(r_res.stdout)
    assert "src/app.py" in out["dirty_in_plan"]
    assert "plan.json" not in out["dirty_outside_plan"]
    assert "memory.md" not in out["dirty_outside_plan"]
    assert out["memory_summary"]["present"] is True
    assert out["memory_summary"]["counts"]["in_progress"] == 1
    assert "T-001" in out["memory_summary"]["active_tasks"]
