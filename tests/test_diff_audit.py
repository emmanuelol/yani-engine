import json
import subprocess
import sys
from pathlib import Path

import pytest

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


# --- Plane-C _gate_core.py harness, scanner, and 4-state matrix tests ---


def test_gate_core_shrink_ladder_bounds_500_findings_to_1200_chars():
    from yani_engine.core import _gate_core as gc

    synthetic = [
        {"path": f"src/mod_{i}.py", "line": i, "msg": "X" * 80}
        for i in range(500)
    ]
    results = [
        gc.GateResult(
            gate="semgrep",
            status="failed",
            blocking=True,
            findings=synthetic,
            finding_count=500,
            note="500 findings " + ("N" * 200),
            artifact_ref="/tmp/" + ("a" * 200) + ".json",
        ),
        gc.GateResult(gate="gitleaks", status="passed", blocking=False),
        gc.GateResult(gate="trivy", status="passed", blocking=False),
    ]
    out = gc.format_bounded_digest(results)
    assert len(out) <= gc.MAX_STDOUT_CHARS == 1200
    parsed = json.loads(out)
    assert parsed["blocking"] is True
    assert parsed["ok"] is False


def test_gate_core_timeout_and_bad_json_fail_closed(tmp_path, monkeypatch):
    from yani_engine.core import _gate_core as gc

    monkeypatch.setattr(gc.shutil, "which", lambda _b: "/usr/bin/fake")
    monkeypatch.setattr(
        gc.subprocess,
        "run",
        lambda *a, **k: (_ for _ in ()).throw(subprocess.TimeoutExpired(cmd="semgrep", timeout=1.0)),
    )
    res_to = gc.run_semgrep(tmp_path, files=["a.py"])
    assert res_to.status == "failed"
    assert res_to.blocking is True
    assert "timeout" in res_to.note

    class _BadProc:
        returncode = 0
        stdout = "{not-valid-json"
        stderr = ""

    monkeypatch.setattr(gc.subprocess, "run", lambda *a, **k: _BadProc())
    res_json = gc.run_semgrep(tmp_path, files=["a.py"])
    assert res_json.status == "failed"
    assert res_json.blocking is True
    assert "invalid scanner JSON" in res_json.note


def test_gate_core_import_guard_fail_closed_when_tomllib_missing(tmp_path, monkeypatch):
    from yani_engine.core import _gate_core as gc

    monkeypatch.setattr(gc, "tomllib", None)
    res = gc.run_gitleaks(tmp_path)
    assert res.status == "failed"
    assert res.blocking is True
    assert res.note == "python>=3.11 required"


def _install_scanner_fallback_if_missing(monkeypatch, gc, *, fake_secret: str = "") -> None:
    """Use real scanner binaries in yani-test; fall back to realistic CLI JSON on host CI."""
    if all(gc.shutil.which(b) is not None for b in ("gitleaks", "semgrep", "trivy")):
        return

    monkeypatch.setattr(gc.shutil, "which", lambda b: f"/usr/bin/{b}")

    def _fake_run(cmd, **_kwargs):
        class _Proc:
            def __init__(self, rc: int, out: str):
                self.returncode = rc
                self.stdout = out
                self.stderr = ""

        exe = Path(cmd[0]).name
        if exe == "gitleaks":
            findings = [
                {"File": "leak.py", "Secret": fake_secret, "RuleID": "gcp-api-key"},
                {"File": ".yani/shadow_1/dup_leak.py", "Secret": fake_secret, "RuleID": "gcp-api-key"},
            ]
            return _Proc(1, json.dumps(findings))
        if exe == "semgrep":
            results = [
                {"path": "bad.py", "check_id": "yani-python-subprocess-shell-true"},
                {"path": ".yani/shadow_1/bad.py", "check_id": "yani-python-subprocess-shell-true"},
            ]
            return _Proc(1, json.dumps({"results": results}))
        if exe == "trivy":
            return _Proc(0, json.dumps({"Results": []}))
        return _Proc(0, "")

    monkeypatch.setattr(gc.subprocess, "run", _fake_run)


def test_gate_core_gitleaks_redact_and_exclude_offline(tmp_path, monkeypatch):
    from yani_engine.core import _gate_core as gc

    _init_git_repo(tmp_path, branch="dev")
    fake_secret = "AIza" + "SyDummySecretValueForTesting1234567"
    _install_scanner_fallback_if_missing(monkeypatch, gc, fake_secret=fake_secret)
    (tmp_path / "leak.py").write_text(f'KEY = "{fake_secret}"\n', encoding="utf-8")
    subprocess.run(["git", "add", "leak.py"], cwd=tmp_path, check=True, capture_output=True)

    # Also add a shadow worktree inside .yani/ that must be excluded
    shadow = tmp_path / ".yani" / "shadow_1"
    shadow.mkdir(parents=True)
    (shadow / "dup_leak.py").write_text(f'KEY = "{fake_secret}"\n', encoding="utf-8")

    res = gc.run_gitleaks(tmp_path, mode="git")
    assert res.status == "failed"
    assert res.blocking is True
    assert res.finding_count >= 1
    assert res.artifact_ref is not None
    artifact_text = Path(res.artifact_ref).read_text(encoding="utf-8")
    assert fake_secret not in artifact_text


def test_gate_core_semgrep_and_trivy_exclude_and_offline(tmp_path, monkeypatch):
    from yani_engine.core import _gate_core as gc

    _init_git_repo(tmp_path, branch="dev")
    _install_scanner_fallback_if_missing(monkeypatch, gc)
    (tmp_path / "bad.py").write_text("import subprocess\nsubprocess.run('ls', shell=True)\n", encoding="utf-8")
    shadow = tmp_path / ".yani" / "shadow_1"
    shadow.mkdir(parents=True)
    (shadow / "bad.py").write_text("import subprocess\nsubprocess.run('ls', shell=True)\n", encoding="utf-8")

    res_sg = gc.run_semgrep(tmp_path)
    assert res_sg.status == "failed"
    assert res_sg.blocking is True
    assert res_sg.finding_count == 1  # shadow_1 excluded!

    res_tv = gc.run_trivy(tmp_path)
    assert res_tv.status == "passed"
    assert res_tv.blocking is False


def test_gate_core_four_state_matrix_and_missing_tool_policy(tmp_path, monkeypatch):
    from yani_engine.core import _gate_core as gc

    (tmp_path / "policies").mkdir()
    for block_missing in (True, False):
        (tmp_path / "policies" / "yani-safety.toml").write_text(
            f"""
schema_version = "2.0"

[gate_policy]
scan_exclude_dirs = [".yani", ".git"]

[gate_policy.gates.gitleaks]
enabled = true
fail_mode = "fail_closed"
block_on_missing_tool = {str(block_missing).lower()}

[gate_policy.gates.semgrep]
enabled = false
fail_mode = "fail_closed"
block_on_missing_tool = true
""".lstrip(),
            encoding="utf-8",
        )
        monkeypatch.setattr(gc.shutil, "which", lambda _b: None)
        res_missing = gc.run_gitleaks(tmp_path)
        assert res_missing.status == "skipped_missing_tool"
        assert res_missing.blocking is block_missing

        res_disabled = gc.run_semgrep(tmp_path, files=["a.py"])
        assert res_disabled.status == "skipped_policy"
        assert res_disabled.blocking is False


def test_gate_core_gitleaks_dir_mode_excludes_yani_shadow(tmp_path, monkeypatch):
    from yani_engine.core import _gate_core as gc

    _init_git_repo(tmp_path, branch="dev")
    fake_secret = "AIza" + "SyDummySecretValueForTesting1234567"
    _install_scanner_fallback_if_missing(monkeypatch, gc, fake_secret=fake_secret)
    (tmp_path / "leak.py").write_text(f'KEY = "{fake_secret}"\n', encoding="utf-8")
    shadow = tmp_path / ".yani" / "shadow_1"
    shadow.mkdir(parents=True)
    (shadow / "dup_leak.py").write_text(f'KEY = "{fake_secret}"\n', encoding="utf-8")

    res = gc.run_gitleaks(tmp_path, mode="dir")
    assert res.status == "failed"
    assert res.blocking is True
    assert res.finding_count == 1
    assert not str(res.findings[0].get("File", "")).startswith(".yani/")


def test_gate_core_fail_open_policy_does_not_block_on_failed(tmp_path, monkeypatch):
    from yani_engine.core import _gate_core as gc

    _install_scanner_fallback_if_missing(monkeypatch, gc)

    (tmp_path / "policies").mkdir()
    (tmp_path / "policies" / "yani-safety.toml").write_text(
        """
schema_version = "2.0"

[gate_policy]
scan_exclude_dirs = [".yani", ".git"]

[gate_policy.gates.semgrep]
enabled = true
fail_mode = "fail_open"
block_on_missing_tool = false
""".lstrip(),
        encoding="utf-8",
    )
    (tmp_path / "bad.py").write_text("import subprocess\nsubprocess.run('ls', shell=True)\n", encoding="utf-8")
    res = gc.run_semgrep(tmp_path, files=["bad.py"])
    assert res.status == "failed"
    assert res.blocking is False


def test_engine_and_lite_plane_c_gate_structural_parity_and_exit_2(tmp_path):
    from yani_engine.commands.audit_handler import run_pre_diff_plane_c_gate

    _init_git_repo(tmp_path, branch="dev")
    (tmp_path / "bad.py").write_text("import subprocess\nsubprocess.run('ls', shell=True)\n", encoding="utf-8")
    subprocess.run(["git", "add", "bad.py"], cwd=tmp_path, check=True, capture_output=True)

    blocked, engine_digest = run_pre_diff_plane_c_gate(tmp_path, files=["bad.py"])
    assert blocked is True
    engine_json = json.loads(engine_digest)

    res_lite = subprocess.run(
        [sys.executable, str(DIFF_AUDIT), "--plane-c", "bad.py"],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=False,
    )
    assert res_lite.returncode == 2
    lite_json = json.loads(res_lite.stdout)

    assert engine_json["ok"] is False
    assert lite_json["ok"] is False
    assert engine_json["blocking"] == lite_json["blocking"] is True
    assert [g["gate"] for g in engine_json["gates"]] == [g["gate"] for g in lite_json["gates"]]
    assert [g["status"] for g in engine_json["gates"]] == [g["status"] for g in lite_json["gates"]]


@pytest.mark.plane_c_toolchain
def test_gitleaks_dir_exclude_and_redact_yani_evidence_and_allowlist_config(tmp_path):
    from yani_engine.core import _gate_core as gc

    gitleaks_toml = (REPO_ROOT / ".gitleaks.toml").read_text(encoding="utf-8")
    assert r"(^|/)\.yani" in gitleaks_toml
    assert r"(^|/)\.git" in gitleaks_toml

    _init_git_repo(tmp_path, branch="dev")
    (tmp_path / "clean.py").write_text("x = 1\n", encoding="utf-8")
    fake_secret = "AIza" + "SyDummySecretValueForTesting1234567"

    for hidden_rel in (".yani/shadow_1/dup_leak.py", ".yani/evidence/prior.json"):
        hp = tmp_path / hidden_rel
        hp.parent.mkdir(parents=True, exist_ok=True)
        hp.write_text(f'TOKEN = "{fake_secret}"\n', encoding="utf-8")

    # Even with fake secrets inside .yani/shadow_1 and .yani/evidence, dir mode must pass and omit .yani from evidence
    res_clean = gc.run_gitleaks(tmp_path, mode="dir", evidence_dir=tmp_path / ".yani" / "evidence")
    # Host CI lacks Plane-C binaries; authoritative live gitleaks verification runs in Dockerfile.test.
    if gc.shutil.which("gitleaks") is not None:
        assert res_clean.status == "passed"
        assert res_clean.blocking is False
        assert res_clean.finding_count == 0
        assert res_clean.artifact_ref is not None
        ev_text_clean = Path(res_clean.artifact_ref).read_text(encoding="utf-8")
        assert ".yani" not in ev_text_clean
        assert fake_secret not in ev_text_clean

        # With a real secret outside .yani plus .yani secret, offloaded evidence excludes .yani paths and redacts secret
        (tmp_path / "leak.py").write_text(f'KEY = "{fake_secret}"\n', encoding="utf-8")
        res_leak = gc.run_gitleaks(tmp_path, mode="dir", evidence_dir=tmp_path / ".yani" / "evidence")
        assert res_leak.status == "failed"
        assert res_leak.blocking is True
        assert res_leak.finding_count >= 1
        assert all(not str(f.get("File", "")).startswith(".yani") for f in res_leak.findings)
        assert res_leak.artifact_ref is not None
        ev_text_leak = Path(res_leak.artifact_ref).read_text(encoding="utf-8")
        assert ".yani" not in ev_text_leak
        assert fake_secret not in ev_text_leak
    else:
        assert res_clean.status == "skipped_missing_tool"
