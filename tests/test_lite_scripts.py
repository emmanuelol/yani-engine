"""Unit and chaos tests for cochange.py, validate_plan.py, and verify_evidence.py."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = REPO_ROOT / "skills" / "yani-skill" / "scripts"
COCHANGE = SCRIPTS_DIR / "cochange.py"
VALIDATE_PLAN = SCRIPTS_DIR / "validate_plan.py"
VERIFY_EVIDENCE = SCRIPTS_DIR / "verify_evidence.py"


def _init_git(repo: Path) -> str:
    subprocess.run(["git", "init", "-b", "main"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "test@yani.local"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "yani-test"], cwd=repo, check=True, capture_output=True)
    (repo / "README.md").write_text("# init\n", encoding="utf-8")
    subprocess.run(["git", "add", "README.md"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=repo, check=True, capture_output=True)
    return subprocess.run(["git", "rev-parse", "HEAD"], cwd=repo, check=True, capture_output=True, text=True).stdout.strip()


# --- cochange.py ---


def test_cochange_missing_arg_returns_two():
    res = subprocess.run([sys.executable, str(COCHANGE)], capture_output=True, text=True)
    assert res.returncode == 2
    assert "error" in json.loads(res.stdout)


def test_cochange_non_git_dir_fails_gracefully(tmp_path):
    res = subprocess.run([sys.executable, str(COCHANGE), "a.py"], cwd=tmp_path, capture_output=True, text=True)
    assert res.returncode == 1
    assert "error" in json.loads(res.stdout)


def test_cochange_bad_at_revision_fails(tmp_path):
    _init_git(tmp_path)
    res = subprocess.run(
        [sys.executable, str(COCHANGE), "README.md", "--at", "nonexistent-ref"],
        cwd=tmp_path,
        capture_output=True,
        text=True,
    )
    assert res.returncode == 1
    assert "revision desconocida" in json.loads(res.stdout)["error"]


def test_cochange_empty_history_for_untracked_file(tmp_path):
    _init_git(tmp_path)
    res = subprocess.run([sys.executable, str(COCHANGE), "never_committed.py"], cwd=tmp_path, capture_output=True, text=True)
    assert res.returncode == 0
    data = json.loads(res.stdout)
    assert data["commits"] == 0
    assert data["coupled"] == []


def test_cochange_coupling_renamed_and_special_chars(tmp_path):
    _init_git(tmp_path)
    weird_name = "src/a;touch pwn.py"
    (tmp_path / "src").mkdir()
    (tmp_path / weird_name).write_text("x = 1\n", encoding="utf-8")
    (tmp_path / "src" / "b.py").write_text("y = 1\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=tmp_path, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "c1"], cwd=tmp_path, check=True, capture_output=True)

    (tmp_path / weird_name).write_text("x = 2\n", encoding="utf-8")
    subprocess.run(["git", "mv", "src/b.py", "src/b_renamed.py"], cwd=tmp_path, check=True, capture_output=True)
    subprocess.run(["git", "add", weird_name], cwd=tmp_path, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "c2"], cwd=tmp_path, check=True, capture_output=True)

    res = subprocess.run([sys.executable, str(COCHANGE), weird_name, "--min-ratio", "0.5"], cwd=tmp_path, capture_output=True, text=True)
    assert res.returncode == 0
    data = json.loads(res.stdout)
    assert data["commits"] == 2
    coupled_files = {c["file"] for c in data["coupled"]}
    assert "src/b.py" in coupled_files
    assert "src/b_renamed.py" in coupled_files


# --- validate_plan.py ---


def test_validate_plan_missing_arg_and_malformed_json(tmp_path):
    res_no_arg = subprocess.run([sys.executable, str(VALIDATE_PLAN)], capture_output=True, text=True)
    assert res_no_arg.returncode == 1
    assert json.loads(res_no_arg.stdout)["valid"] is False

    bad_file = tmp_path / "plan.json"
    bad_file.write_text("{not valid json", encoding="utf-8")
    res_bad = subprocess.run([sys.executable, str(VALIDATE_PLAN), str(bad_file)], capture_output=True, text=True)
    assert res_bad.returncode == 1
    assert json.loads(res_bad.stdout)["valid"] is False


def test_validate_plan_rejects_invalid_structures_and_overlaps(tmp_path):
    p = tmp_path / "plan.json"
    for payload in ([], {}, {"tasks": []}, {"tasks": ["not-a-dict"]}):
        p.write_text(json.dumps(payload), encoding="utf-8")
        res = subprocess.run([sys.executable, str(VALIDATE_PLAN), str(p)], capture_output=True, text=True)
        assert res.returncode == 1
        assert json.loads(res.stdout)["valid"] is False

    overlap_plan = {
        "tasks": [
            {"id": "T-01", "files_touched": ["a.py"], "verification": {"command": "pytest"}},
            {"id": "T-02", "files_touched": ["a.py"], "verification": {}},
        ]
    }
    p.write_text(json.dumps(overlap_plan), encoding="utf-8")
    res_ov = subprocess.run([sys.executable, str(VALIDATE_PLAN), str(p)], capture_output=True, text=True)
    assert res_ov.returncode == 1
    out = json.loads(res_ov.stdout)
    assert out["valid"] is False
    assert any("Solapamiento" in e for e in out["errors"])
    assert any("comando" in e for e in out["errors"])


def test_validate_plan_accepts_valid_atomic_plan(tmp_path):
    p = tmp_path / "plan.json"
    p.write_text(
        json.dumps(
            {
                "tasks": [
                    {"id": "T-01", "files_touched": ["a.py"], "verification": {"command": "pytest -q"}},
                    {"id": "T-02", "files_touched": ["b.py"], "verification": {"command": "pytest -q"}},
                ]
            }
        ),
        encoding="utf-8",
    )
    res = subprocess.run([sys.executable, str(VALIDATE_PLAN), str(p)], capture_output=True, text=True)
    assert res.returncode == 0
    assert json.loads(res.stdout) == {"valid": True, "errors": []}


# --- verify_evidence.py ---


def test_verify_evidence_missing_arg_and_bad_at(tmp_path):
    res_missing = subprocess.run([sys.executable, str(VERIFY_EVIDENCE)], capture_output=True, text=True)
    assert res_missing.returncode == 1
    assert json.loads(res_missing.stdout)["ok"] is False

    _init_git(tmp_path)
    res_bad = subprocess.run(
        [sys.executable, str(VERIFY_EVIDENCE), "README.md", "--at", "bad-sha"],
        cwd=tmp_path,
        capture_output=True,
        text=True,
    )
    assert res_bad.returncode == 1
    assert json.loads(res_bad.stdout)["ok"] is False


def test_verify_evidence_zero_commits_and_valid_repro(tmp_path):
    sha = _init_git(tmp_path)
    res_empty = subprocess.run(
        [sys.executable, str(VERIFY_EVIDENCE), "absent.py", "--at", sha],
        cwd=tmp_path,
        capture_output=True,
        text=True,
    )
    assert res_empty.returncode == 0
    assert json.loads(res_empty.stdout)["note"] == "sin historial"

    res_ok = subprocess.run(
        [sys.executable, str(VERIFY_EVIDENCE), "README.md", "--at", sha],
        cwd=tmp_path,
        capture_output=True,
        text=True,
    )
    assert res_ok.returncode == 0
    out = json.loads(res_ok.stdout)
    assert out["ok"] is True
    assert out["reproducible"] is True
    assert out["computed_at_head"] == sha


def test_cochange_and_verify_evidence_handle_dangling_flags_and_error_propagation(tmp_path):
    _init_git(tmp_path)
    r_cc = subprocess.run(
        [sys.executable, str(COCHANGE), "README.md", "--at"],
        cwd=tmp_path,
        capture_output=True,
        text=True,
    )
    assert r_cc.returncode == 2
    assert "error" in json.loads(r_cc.stdout)

    r_ve = subprocess.run(
        [sys.executable, str(VERIFY_EVIDENCE), "README.md", "--at"],
        cwd=tmp_path,
        capture_output=True,
        text=True,
    )
    assert r_ve.returncode == 1
    assert json.loads(r_ve.stdout)["ok"] is False

    r_bad_at = subprocess.run(
        [sys.executable, str(VERIFY_EVIDENCE), "README.md", "--at", "bad-sha"],
        cwd=tmp_path,
        capture_output=True,
        text=True,
    )
    assert r_bad_at.returncode == 1
    err_msg = json.loads(r_bad_at.stdout)["error"]
    assert "revision desconocida" in err_msg


def test_validate_plan_detects_dot_slash_overlap(tmp_path):
    p = tmp_path / "plan.json"
    p.write_text(
        json.dumps(
            {
                "tasks": [
                    {"id": "T-01", "files_touched": ["src/a.py"], "verification": {"command": "pytest -q"}},
                    {"id": "T-02", "files_touched": ["./src/a.py"], "verification": {"command": "pytest -q"}},
                ]
            }
        ),
        encoding="utf-8",
    )
    res = subprocess.run([sys.executable, str(VALIDATE_PLAN), str(p)], capture_output=True, text=True)
    assert res.returncode == 1
    assert any("Solapamiento" in e for e in json.loads(res.stdout)["errors"])
