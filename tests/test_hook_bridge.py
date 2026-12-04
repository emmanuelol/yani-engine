import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = REPO_ROOT / "skills" / "yani-skill" / "scripts"
HOOK_BRIDGE = SCRIPTS_DIR / "hook_bridge.py"
VALIDATE_PLAN = SCRIPTS_DIR / "validate_plan.py"
DIFF_AUDIT = SCRIPTS_DIR / "diff_audit.py"
BUILD_BUNDLE = REPO_ROOT / "scripts" / "build_claude_bundle.py"


def _init_git_repo(repo: Path, branch: str = "dev") -> None:
    subprocess.run(["git", "init", "-b", branch], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "test@yani.local"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "yani-test"], cwd=repo, check=True, capture_output=True)
    (repo / "README.md").write_text("# test\n", encoding="utf-8")
    subprocess.run(["git", "add", "README.md"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=repo, check=True, capture_output=True)


def _run_hook(host: str, event: str, payload: dict, env: dict | None = None) -> subprocess.CompletedProcess:
    run_env = os.environ.copy() if env is None else dict(env)
    return subprocess.run(
        [sys.executable, str(HOOK_BRIDGE), "--host", host, "--event", event],
        input=json.dumps(payload),
        text=True,
        capture_output=True,
        env=run_env,
    )


# ---------------------------------------------------------------------------
# validate_plan.py
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("bad_payload", [{}, [], {"tasks": []}, {"tasks": ["not-a-dict"]}])
def test_validate_plan_rejects_empty_or_malformed(tmp_path, bad_payload):
    plan_file = tmp_path / "plan.json"
    plan_file.write_text(json.dumps(bad_payload), encoding="utf-8")
    res = subprocess.run([sys.executable, str(VALIDATE_PLAN), str(plan_file)], capture_output=True, text=True)
    assert res.returncode == 1
    data = json.loads(res.stdout)
    assert data["valid"] is False
    assert data["errors"]


def test_validate_plan_accepts_valid_and_detects_overlap(tmp_path):
    valid_plan = {
        "tasks": [
            {
                "id": "T-01",
                "files_touched": ["src/a.py"],
                "verification": {"command": "pytest -q"},
            }
        ]
    }
    p1 = tmp_path / "valid.json"
    p1.write_text(json.dumps(valid_plan), encoding="utf-8")
    res = subprocess.run([sys.executable, str(VALIDATE_PLAN), str(p1)], capture_output=True, text=True)
    assert res.returncode == 0
    assert json.loads(res.stdout)["valid"] is True

    overlap_plan = {
        "tasks": [
            {"id": "T-01", "files_touched": ["src/a.py"], "verification": {"command": "pytest"}},
            {"id": "T-02", "files_touched": ["src/a.py"], "verification": {"command": "pytest"}},
        ]
    }
    p2 = tmp_path / "overlap.json"
    p2.write_text(json.dumps(overlap_plan), encoding="utf-8")
    res2 = subprocess.run([sys.executable, str(VALIDATE_PLAN), str(p2)], capture_output=True, text=True)
    assert res2.returncode == 1
    assert any("Solapamiento" in e for e in json.loads(res2.stdout)["errors"])


# ---------------------------------------------------------------------------
# diff_audit.py
# ---------------------------------------------------------------------------


def test_diff_audit_detects_dev_and_supports_base_after_expect(tmp_path):
    _init_git_repo(tmp_path, branch="dev")
    subprocess.run(["git", "checkout", "-b", "yani/T-01"], cwd=tmp_path, check=True, capture_output=True)
    (tmp_path / "a.py").write_text("x = 1\n", encoding="utf-8")
    (tmp_path / "b.py").write_text("y = 2\n", encoding="utf-8")
    subprocess.run(["git", "add", "a.py", "b.py"], cwd=tmp_path, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "feat"], cwd=tmp_path, check=True, capture_output=True)

    # Auto-detects dev
    res = subprocess.run(
        [sys.executable, str(DIFF_AUDIT), "a.py", "b.py", "--expect", "b.py"],
        cwd=tmp_path,
        capture_output=True,
        text=True,
    )
    assert res.returncode == 0
    out = json.loads(res.stdout)
    assert out["valid"] is True
    assert out["base_branch"] == "dev"

    # --base placed AFTER --expect works cleanly
    res2 = subprocess.run(
        [sys.executable, str(DIFF_AUDIT), "a.py", "--expect", "b.py", "--base", "dev"],
        cwd=tmp_path,
        capture_output=True,
        text=True,
    )
    assert res2.returncode == 1
    out2 = json.loads(res2.stdout)
    assert out2["valid"] is False
    assert "b.py" in out2["violations"]


# ---------------------------------------------------------------------------
# hook_bridge.py
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("host", ["gemini", "claude"])
def test_hook_bridge_bootstrap_and_plan_write_gates(tmp_path, host):
    _init_git_repo(tmp_path)

    # 1. Bootstrap allow without plan.json
    r_boot = _run_hook(
        host,
        "pre_edit",
        {"cwd": str(tmp_path), "tool_name": "write_file", "tool_input": {"file_path": "plan.json"}},
    )
    assert r_boot.returncode == 0
    if host == "gemini":
        assert json.loads(r_boot.stdout)["decision"] == "allow"
    else:
        assert r_boot.stdout == ""

    # 2. Write to code without plan.json -> DENY
    r_no_plan = _run_hook(
        host,
        "pre_edit",
        {"cwd": str(tmp_path), "tool_name": "Write", "tool_input": {"file_path": "src/a.py"}},
    )
    if host == "gemini":
        assert r_no_plan.returncode == 0
        body = json.loads(r_no_plan.stdout)
        assert body["decision"] == "deny"
        assert "plan.json missing" in body["reason"]
    else:
        assert r_no_plan.returncode == 2
        assert "plan.json missing" in r_no_plan.stderr

    # 3. Root plan.files_touched alone must NOT bypass tasks[*].files_touched
    (tmp_path / "plan.json").write_text(json.dumps({"files_touched": ["src/a.py"]}), encoding="utf-8")
    r_bad_plan = _run_hook(
        host,
        "pre_edit",
        {"cwd": str(tmp_path), "tool_name": "write_file", "tool_input": {"file_path": "src/a.py"}},
    )
    if host == "gemini":
        assert json.loads(r_bad_plan.stdout)["decision"] == "deny"
    else:
        assert r_bad_plan.returncode == 2

    # 4. Valid plan.json -> inside allowed, outside denied
    (tmp_path / "plan.json").write_text(
        json.dumps({"tasks": [{"id": "T-01", "files_touched": ["src/a.py"], "verification": {"command": "pytest"}}]}),
        encoding="utf-8",
    )
    r_in = _run_hook(
        host,
        "pre_edit",
        {"cwd": str(tmp_path), "tool_name": "write_file", "tool_input": {"file_path": "src/a.py"}},
    )
    assert r_in.returncode == 0
    if host == "gemini":
        assert json.loads(r_in.stdout)["decision"] == "allow"

    r_out = _run_hook(
        host,
        "pre_edit",
        {"cwd": str(tmp_path), "tool_name": "write_file", "tool_input": {"file_path": "src/b.py"}},
    )
    if host == "gemini":
        assert json.loads(r_out.stdout)["decision"] == "deny"
    else:
        assert r_out.returncode == 2


@pytest.mark.parametrize(
    "cmd,should_allow",
    [
        ("git status", True),
        ("rtk git diff --stat", True),
        ("python3 skills/yani-skill/scripts/cochange.py src/a.py", True),
        ("git status && touch pwned.py", False),
        ("echo hacked > src/a.py", False),
        ("ls | cat", False),
        ("echo $(whoami)", False),
        ("echo `id`", False),
        ("git status\ntouch pwn.py", False),
        ("cat <(ls)", False),
        ("python3 -c 'open(\"x\",\"w\").write(\"1\")'", False),
        ("touch src/a.py", False),
    ],
)
def test_hook_bridge_pre_edit_shell_without_plan(tmp_path, cmd, should_allow):
    _init_git_repo(tmp_path)
    res = _run_hook(
        "gemini",
        "pre_edit",
        {"cwd": str(tmp_path), "tool_name": "run_shell_command", "tool_input": {"command": cmd}},
    )
    assert res.returncode == 0
    decision = json.loads(res.stdout)["decision"]
    assert decision == ("allow" if should_allow else "deny"), f"cmd={cmd!r} got {res.stdout}"


@pytest.mark.parametrize("host", ["gemini", "claude"])
def test_hook_bridge_post_turn_guards_and_untracked_audit(tmp_path, host):
    _init_git_repo(tmp_path)

    # 1. stop_hook_active=True -> immediate allow even with dirty untracked file
    (tmp_path / "rogue.py").write_text("x = 1\n", encoding="utf-8")
    r_stop = _run_hook(host, "post_turn", {"cwd": str(tmp_path), "stop_hook_active": True})
    assert r_stop.returncode == 0
    if host == "gemini":
        assert json.loads(r_stop.stdout)["decision"] == "allow"

    # 2. Untracked file outside plan.json -> blocked
    (tmp_path / "plan.json").write_text(
        json.dumps({"tasks": [{"id": "T-01", "files_touched": ["allowed.py"], "verification": {"command": "pytest"}}]}),
        encoding="utf-8",
    )
    r_rogue = _run_hook(host, "post_turn", {"cwd": str(tmp_path), "stop_hook_active": False})
    if host == "gemini":
        assert r_rogue.returncode == 0
        body = json.loads(r_rogue.stdout)
        assert body["decision"] == "deny"
        assert "rogue.py" in body["reason"]
    else:
        assert r_rogue.returncode == 2
        assert "rogue.py" in r_rogue.stderr

    # 3. Bootstrap-only changes (Phase 2 pause) -> allowed
    (tmp_path / "rogue.py").unlink()
    (tmp_path / "memory.md").write_text("# mem\n", encoding="utf-8")
    (tmp_path / ".yani").mkdir()
    (tmp_path / ".yani" / "note.txt").write_text("ok\n", encoding="utf-8")
    r_boot = _run_hook(host, "post_turn", {"cwd": str(tmp_path), "stop_hook_active": False})
    assert r_boot.returncode == 0
    if host == "gemini":
        assert json.loads(r_boot.stdout)["decision"] == "allow"


def test_hook_bridge_enforcement_config_fallback_and_env_override(tmp_path):
    _init_git_repo(tmp_path)
    (tmp_path / ".yani").mkdir()
    (tmp_path / ".yani" / "config.toml").write_text('enforcement = "warn"\n', encoding="utf-8")

    # Sanitized env without YANI_ENFORCEMENT reads .yani/config.toml -> warn
    sanitized_env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin")}
    r_warn = _run_hook(
        "gemini",
        "pre_edit",
        {"cwd": str(tmp_path), "tool_name": "write_file", "tool_input": {"file_path": "src/a.py"}},
        env=sanitized_env,
    )
    assert r_warn.returncode == 0
    body = json.loads(r_warn.stdout)
    assert body["decision"] == "allow"
    assert "[WARN]" in body["reason"]

    # Env YANI_ENFORCEMENT=off overrides config.toml
    off_env = dict(sanitized_env, YANI_ENFORCEMENT="off")
    r_off = _run_hook(
        "gemini",
        "pre_edit",
        {"cwd": str(tmp_path), "tool_name": "write_file", "tool_input": {"file_path": "src/a.py"}},
        env=off_env,
    )
    assert r_off.returncode == 0
    assert json.loads(r_off.stdout) == {"decision": "allow"}


# ---------------------------------------------------------------------------
# Multi-Host Repository Invariants
# ---------------------------------------------------------------------------


def test_multi_host_bundle_and_skill_invariants():
    # 1. Bundle check passes & zero symlinks
    res = subprocess.run([sys.executable, str(BUILD_BUNDLE), "--check"], capture_output=True, text=True)
    assert res.returncode == 0, res.stdout + res.stderr
    assert json.loads(res.stdout)["ok"] is True

    bundle_dir = REPO_ROOT / "claude-plugin"
    for root, dirs, files in os.walk(bundle_dir, followlinks=False):
        for name in dirs + files:
            assert not (Path(root) / name).is_symlink(), f"Symlink found: {root}/{name}"

    # 2. Zero ${extensionPath} in skills/*/SKILL.md
    skill_mds = list((REPO_ROOT / "skills").glob("*/SKILL.md"))
    assert len(skill_mds) == 13
    for smd in skill_mds:
        assert "${extensionPath}" not in smd.read_text(encoding="utf-8"), f"Found ${{extensionPath}} in {smd}"

    # 3. All 11 INSTRUCTIONS.md preserved for PromptBuilder
    inst_mds = list((REPO_ROOT / "skills").glob("*/INSTRUCTIONS.md"))
    assert len(inst_mds) == 11
