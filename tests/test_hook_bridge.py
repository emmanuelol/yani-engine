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
    (tmp_path / ".yani").mkdir()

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
        ("cat < /etc/passwd", False),
        ("ls &", False),
        ("python3 -c 'open(\"x\",\"w\").write(\"1\")'", False),
        ("touch src/a.py", False),
    ],
)
def test_hook_bridge_pre_edit_shell_without_plan(tmp_path, cmd, should_allow):
    _init_git_repo(tmp_path)
    (tmp_path / ".yani").mkdir()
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
    (tmp_path / ".yani").mkdir()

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
    (tmp_path / ".yani").mkdir(exist_ok=True)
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


# ---------------------------------------------------------------------------
# H1, H2, H6: Non-yani gating, fail-closed crash/timeout, atomic pre_compact
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("host", ["gemini", "claude"])
def test_hook_bridge_non_yani_workspace_allows_without_markers(tmp_path, host):
    _init_git_repo(tmp_path)
    (tmp_path / "dirty.py").write_text("x = 1\n", encoding="utf-8")

    r_write = _run_hook(
        host,
        "pre_edit",
        {"cwd": str(tmp_path), "tool_name": "Write", "tool_input": {"file_path": "src/a.py"}},
    )
    assert r_write.returncode == 0
    if host == "gemini":
        body = json.loads(r_write.stdout)
        assert body["decision"] == "allow"
        assert "non-yani" in body.get("reason", "")

    r_bash = _run_hook(
        host,
        "pre_edit",
        {"cwd": str(tmp_path), "tool_name": "Bash", "tool_input": {"command": "touch src/a.py"}},
    )
    assert r_bash.returncode == 0
    if host == "gemini":
        assert json.loads(r_bash.stdout)["decision"] == "allow"

    r_turn = _run_hook(host, "post_turn", {"cwd": str(tmp_path), "stop_hook_active": False})
    assert r_turn.returncode == 0
    if host == "gemini":
        assert json.loads(r_turn.stdout)["decision"] == "allow"


@pytest.mark.parametrize("host", ["gemini", "claude"])
def test_hook_bridge_fail_closed_on_internal_crash_and_timeout(tmp_path, host, monkeypatch):
    import importlib.util
    import io

    _init_git_repo(tmp_path)
    (tmp_path / ".yani").mkdir()

    spec = importlib.util.spec_from_file_location("hook_bridge_mod", HOOK_BRIDGE)
    mod = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(mod)

    # 1. Internal crash under block -> fail-closed (deny / exit 2)
    def boom(*_args, **_kwargs):
        raise RuntimeError("boom_test")

    monkeypatch.setattr(mod, "_handle_post_turn", boom)
    monkeypatch.setattr(sys, "argv", ["hook_bridge.py", "--host", host, "--event", "post_turn"])
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps({"cwd": str(tmp_path)})))
    stdout_buf = io.StringIO()
    stderr_buf = io.StringIO()
    monkeypatch.setattr(sys, "stdout", stdout_buf)
    monkeypatch.setattr(sys, "stderr", stderr_buf)

    rc = mod.main()
    if host == "gemini":
        assert rc == 0
        body = json.loads(stdout_buf.getvalue())
        assert body["decision"] == "deny"
        assert "hook_bridge internal error" in body["reason"]
    else:
        assert rc == 2
        assert "hook_bridge internal error" in stderr_buf.getvalue()

    # 2. TimeoutExpired in _git_dirty_files -> propagates to wrapper -> fail-closed
    def fake_run(*_args, **kwargs):
        assert kwargs.get("timeout") == 8
        raise subprocess.TimeoutExpired(cmd="git", timeout=8)

    monkeypatch.setattr(mod.subprocess, "run", fake_run)
    monkeypatch.setattr(sys, "argv", ["hook_bridge.py", "--host", host, "--event", "post_edit"])
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps({"cwd": str(tmp_path)})))
    (tmp_path / "plan.json").write_text(
        json.dumps({"tasks": [{"id": "T-01", "files_touched": ["a.py"], "verification": {"command": "pytest"}}]}),
        encoding="utf-8",
    )
    stdout_buf2 = io.StringIO()
    stderr_buf2 = io.StringIO()
    monkeypatch.setattr(sys, "stdout", stdout_buf2)
    monkeypatch.setattr(sys, "stderr", stderr_buf2)

    rc2 = mod.main()
    if host == "gemini":
        assert rc2 == 0
        assert json.loads(stdout_buf2.getvalue())["decision"] == "deny"
    else:
        assert rc2 == 2


def test_hook_bridge_malformed_stdin_and_concurrent_pre_compact(tmp_path):
    from concurrent.futures import ThreadPoolExecutor

    _init_git_repo(tmp_path)
    (tmp_path / ".yani").mkdir()

    # Malformed stdin JSON should not crash
    res_bad = subprocess.run(
        [sys.executable, str(HOOK_BRIDGE), "--host", "gemini", "--event", "session_start"],
        input="{bad-json",
        text=True,
        capture_output=True,
    )
    assert res_bad.returncode == 0
    assert json.loads(res_bad.stdout)["decision"] == "allow"
    assert "malformed stdin JSON" in res_bad.stderr

    # Concurrent pre_compact writes must produce valid JSON with no leftover .tmp files
    (tmp_path / "plan.json").write_text(
        json.dumps({"tasks": [{"id": "T-01", "files_touched": ["a.py"], "verification": {"command": "pytest"}}]}),
        encoding="utf-8",
    )

    def _run_compact(_i: int) -> subprocess.CompletedProcess:
        return _run_hook("claude", "pre_compact", {"cwd": str(tmp_path)})

    with ThreadPoolExecutor(max_workers=6) as pool:
        results = list(pool.map(_run_compact, range(12)))

    assert all(r.returncode == 0 for r in results)
    snap = tmp_path / ".yani" / "last_compact_snapshot.json"
    assert snap.is_file()
    data = json.loads(snap.read_text(encoding="utf-8"))
    assert data["plan_valid"] is True
    assert data["files_touched"] == ["a.py"]
    leftovers = list((tmp_path / ".yani").glob("*.tmp*"))
    assert leftovers == []


def test_hook_bridge_warn_logs_on_crash_and_tomllib_none_fallback(tmp_path, monkeypatch):
    import importlib.util
    import io

    _init_git_repo(tmp_path)
    (tmp_path / ".yani").mkdir()
    (tmp_path / ".yani" / "config.toml").write_text('enforcement = "warn"\n', encoding="utf-8")

    spec = importlib.util.spec_from_file_location("hook_bridge_mod_f3", HOOK_BRIDGE)
    mod = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(mod)

    # 1. warn mode logs [WARN] to stderr on internal crash and returns allow
    def boom(*_args, **_kwargs):
        raise RuntimeError("warn_boom")

    monkeypatch.setenv("YANI_ENFORCEMENT", "warn")
    monkeypatch.setattr(mod, "_handle_post_turn", boom)
    monkeypatch.setattr(sys, "argv", ["hook_bridge.py", "--host", "gemini", "--event", "post_turn"])
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps({"cwd": str(tmp_path)})))
    stdout_buf = io.StringIO()
    stderr_buf = io.StringIO()
    monkeypatch.setattr(sys, "stdout", stdout_buf)
    monkeypatch.setattr(sys, "stderr", stderr_buf)

    rc = mod.main()
    assert rc == 0
    assert json.loads(stdout_buf.getvalue())["decision"] == "allow"
    assert "[WARN] hook_bridge internal error: warn_boom" in stderr_buf.getvalue()

    # 2. tomllib=None (Python 3.10 fallback) degrades gracefully to "block" without crashing
    monkeypatch.delenv("YANI_ENFORCEMENT", raising=False)
    monkeypatch.setattr(mod, "tomllib", None)
    stderr_buf2 = io.StringIO()
    monkeypatch.setattr(sys, "stderr", stderr_buf2)
    assert mod._resolve_enforcement(tmp_path) == "block"
    assert "tomllib unavailable" in stderr_buf2.getvalue()


# ---------------------------------------------------------------------------
# ADR-003: Best-effort journaling, non-yani gating, host SessionStart, ENOSPC
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("host", ["gemini", "claude"])
def test_hook_bridge_non_yani_never_creates_journal(tmp_path, host):
    _init_git_repo(tmp_path)
    r_start = _run_hook(host, "session_start", {"cwd": str(tmp_path)})
    assert r_start.returncode == 0
    assert not (tmp_path / ".yani").exists()


@pytest.mark.parametrize("host", ["gemini", "claude"])
def test_hook_bridge_session_start_auto_resume_host_schema(tmp_path, host):
    _init_git_repo(tmp_path, branch="dev")
    (tmp_path / ".yani").mkdir()
    if str(SCRIPTS_DIR) not in sys.path:
        sys.path.insert(0, str(SCRIPTS_DIR))
    import journal  # type: ignore

    journal.append_event(
        tmp_path,
        "S-prev-1",
        "pause",
        {"host": "gemini", "next_scope": "Resume T-06", "git_head": "deadbeef", "branch": "old-branch"},
        critical=True,
    )
    journal.update_index(
        tmp_path,
        lambda idx: idx["sessions"].setdefault("S-prev-1", {}).update(
            {
                "session_id": "S-prev-1",
                "status": "paused",
                "host": "gemini",
                "last_task": "T-05",
                "last_phase": "audit",
                "next_scope": "Resume T-06",
                "git_head": "deadbeef",
                "branch": "old-branch",
            }
        ),
    )

    res = _run_hook(host, "session_start", {"cwd": str(tmp_path)})
    assert res.returncode == 0
    out = json.loads(res.stdout)
    ctx = out["hookSpecificOutput"]["additionalContext"]
    assert "S-prev-1" in ctx
    assert "Resume T-06" in ctx
    assert "git_drift" in ctx.lower() or "drift" in ctx.lower()
    if host == "gemini":
        assert out["decision"] == "allow"
        assert "S-prev-1" in out.get("systemMessage", "")
    else:
        assert "decision" not in out


def test_hook_bridge_journal_records_decisions_and_enospc_preserves_deny(tmp_path, monkeypatch):
    import errno
    import importlib.util
    import io

    _init_git_repo(tmp_path)
    (tmp_path / ".yani").mkdir()

    # Pre-plan allow for save_plan.py and resume_session.py
    for script_name in ("save_plan.py", "resume_session.py"):
        r_script = _run_hook(
            "gemini",
            "pre_edit",
            {
                "cwd": str(tmp_path),
                "tool_name": "run_shell_command",
                "tool_input": {"command": f"python3 skills/yani-skill/scripts/{script_name} --cwd ."},
            },
        )
        assert json.loads(r_script.stdout)["decision"] == "allow"

    # Simulated ENOSPC in journal must NEVER turn a deny into allow
    spec = importlib.util.spec_from_file_location("hook_bridge_mod_enospc", HOOK_BRIDGE)
    mod = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(mod)

    if mod.journal is not None:
        monkeypatch.setattr(
            mod.journal,
            "append_event",
            lambda *_a, **_kw: (_ for _ in ()).throw(OSError(errno.ENOSPC, "No space left on device")),
        )

    monkeypatch.setattr(sys, "argv", ["hook_bridge.py", "--host", "gemini", "--event", "pre_edit"])
    monkeypatch.setattr(
        sys,
        "stdin",
        io.StringIO(json.dumps({"cwd": str(tmp_path), "tool_name": "Write", "tool_input": {"file_path": "src/a.py"}})),
    )
    stdout_buf = io.StringIO()
    stderr_buf = io.StringIO()
    monkeypatch.setattr(sys, "stdout", stdout_buf)
    monkeypatch.setattr(sys, "stderr", stderr_buf)

    rc = mod.main()
    assert rc == 0
    assert json.loads(stdout_buf.getvalue())["decision"] == "deny"


def test_hook_bridge_blocks_pre_plan_containment_escapes(tmp_path):
    _init_git_repo(tmp_path)
    (tmp_path / ".yani").mkdir()

    # 1. Writing executable script inside .yani/ before plan.json must be blocked
    r_write_py = _run_hook(
        "claude",
        "pre_edit",
        {"cwd": str(tmp_path), "tool_name": "Write", "tool_input": {"file_path": ".yani/cochange.py"}},
    )
    assert r_write_py.returncode == 2

    # 2. Running untrusted python3 .yani/cochange.py or /tmp/cochange.py must be blocked
    for cmd in (
        "python3 .yani/cochange.py",
        "python3 /tmp/cochange.py",
        "python3 ../cochange.py",
        "git -c core.pager='touch pwned' diff",
        "git --config-env=FOO=bar status",
        "git diff --output=pwned.txt",
    ):
        r_cmd = _run_hook(
            "claude",
            "pre_edit",
            {"cwd": str(tmp_path), "tool_name": "Bash", "tool_input": {"command": cmd}},
        )
        assert r_cmd.returncode == 2, f"Expected block for {cmd}, got rc={r_cmd.returncode}"

    # 3. Trusted recon script remains allowed
    r_ok = _run_hook(
        "claude",
        "pre_edit",
        {
            "cwd": str(tmp_path),
            "tool_name": "Bash",
            "tool_input": {"command": "python3 skills/yani-skill/scripts/cochange.py README.md"},
        },
    )
    assert r_ok.returncode == 0


def test_hook_bridge_supports_claude_notebook_edit(tmp_path):
    _init_git_repo(tmp_path)
    (tmp_path / "plan.json").write_text(
        json.dumps(
            {
                "tasks": [
                    {
                        "id": "T-01",
                        "files_touched": ["notebooks/analysis.ipynb"],
                        "verification": {"command": "pytest -q"},
                    }
                ]
            }
        ),
        encoding="utf-8",
    )

    r_allow = _run_hook(
        "claude",
        "pre_edit",
        {
            "cwd": str(tmp_path),
            "tool_name": "NotebookEdit",
            "tool_input": {"notebook_path": "notebooks/analysis.ipynb"},
        },
    )
    assert r_allow.returncode == 0

    r_deny = _run_hook(
        "claude",
        "pre_edit",
        {
            "cwd": str(tmp_path),
            "tool_name": "NotebookEdit",
            "tool_input": {"notebook_path": "notebooks/other.ipynb"},
        },
    )
    assert r_deny.returncode == 2


def test_hook_bridge_handles_non_ascii_paths_without_quotepath(tmp_path):
    _init_git_repo(tmp_path)
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "café.py").write_text("x = 1\n", encoding="utf-8")
    (tmp_path / "plan.json").write_text(
        json.dumps(
            {
                "tasks": [
                    {
                        "id": "T-01",
                        "files_touched": ["src/café.py"],
                        "verification": {"command": "pytest -q"},
                    }
                ]
            }
        ),
        encoding="utf-8",
    )

    r_turn = _run_hook("claude", "post_turn", {"cwd": str(tmp_path)})
    assert r_turn.returncode == 0, r_turn.stderr


def test_hook_bridge_contended_lock_returns_promptly_without_blocking(tmp_path):
    import time

    _init_git_repo(tmp_path)
    (tmp_path / ".yani" / "journal").mkdir(parents=True)
    ready_file = tmp_path / ".yani" / "lock_held"
    holder = subprocess.Popen(
        [
            sys.executable,
            "-c",
            (
                "import pathlib, sys, time\n"
                f"sys.path.insert(0, {str(SCRIPTS_DIR)!r})\n"
                "import journal\n"
                f"with journal.journal_lock({str(tmp_path)!r}):\n"
                f"    pathlib.Path({str(ready_file)!r}).write_text('1')\n"
                "    time.sleep(2.5)\n"
            ),
        ]
    )
    try:
        deadline = time.time() + 2.0
        while not ready_file.exists() and time.time() < deadline:
            time.sleep(0.02)
        assert ready_file.exists(), "Child lock holder did not start in time"

        res = subprocess.run(
            [sys.executable, str(HOOK_BRIDGE), "--host", "claude", "--event", "pre_edit"],
            input=json.dumps({"cwd": str(tmp_path), "tool_name": "Write", "tool_input": {"file_path": "src/evil.py"}}),
            text=True,
            capture_output=True,
            timeout=1.0,
        )
        assert res.returncode == 2
        assert "plan.json missing" in res.stderr
    finally:
        holder.terminate()
        holder.wait(timeout=5)


def test_socket_preinstall_gate_clean_slopsquat_missing_cli_and_keyless(tmp_path, monkeypatch):
    sys.path.insert(0, str(SCRIPTS_DIR))
    try:
        import hook_bridge
    finally:
        sys.path.pop(0)

    (tmp_path / "policies").mkdir()
    (tmp_path / "policies" / "yani-safety.toml").write_text(
        """
schema_version = "2.0"

[gate_policy.gates.socket_preinstall]
enabled = true
min_supply_chain_score = 0.65
block_on_missing_credentials = false
block_on_missing_tool = false
""".lstrip(),
        encoding="utf-8",
    )

    # 1. Credential-less keyless host -> skipped_policy without deadlocking
    monkeypatch.delenv("SOCKET_API_KEY", raising=False)
    monkeypatch.delenv("SOCKET_SECURITY_API_KEY", raising=False)
    blocked, status, _ = hook_bridge.check_socket_preinstall(tmp_path, "pip install requests")
    assert blocked is False
    assert status == "skipped_policy"

    # 2. Clean package (score >= 0.65) -> allowed
    blocked_ok, status_ok, _ = hook_bridge.check_socket_preinstall(
        tmp_path, "uv add fastapi>=0.100", score_fn=lambda _eco, _pkg: 0.92
    )
    assert blocked_ok is False
    assert status_ok == "passed"

    # 3. Slopsquat package (score < 0.65) -> blocked <= 1200 chars JSON
    blocked_bad, status_bad, msg_bad = hook_bridge.check_socket_preinstall(
        tmp_path, "npm install reqeusts-evil", score_fn=lambda _eco, _pkg: 0.21
    )
    assert blocked_bad is True
    assert status_bad == "failed"
    assert len(msg_bad) <= 1200
    assert json.loads(msg_bad)["package"] == "reqeusts-evil"

    # 4. Missing CLI with credentials present: warn vs block
    monkeypatch.setenv("SOCKET_API_KEY", "dummy-token")
    monkeypatch.setattr(hook_bridge.shutil, "which", lambda _b: None)
    b_warn, s_warn, _ = hook_bridge.check_socket_preinstall(tmp_path, "pnpm add lodash")
    assert b_warn is False
    assert s_warn == "skipped_missing_tool"

    (tmp_path / "policies" / "yani-safety.toml").write_text(
        """
schema_version = "2.0"

[gate_policy.gates.socket_preinstall]
enabled = true
min_supply_chain_score = 0.65
block_on_missing_credentials = false
block_on_missing_tool = true
""".lstrip(),
        encoding="utf-8",
    )
    b_blk, s_blk, _ = hook_bridge.check_socket_preinstall(tmp_path, "pnpm add lodash")
    assert b_blk is True
    assert s_blk == "skipped_missing_tool"

    # 5. Unparseable install command when credentials + CLI are present -> blocked
    monkeypatch.setattr(hook_bridge.shutil, "which", lambda _b: "/usr/bin/socket")
    b_unp, s_unp, _ = hook_bridge.check_socket_preinstall(tmp_path, "pip install 'unclosed")
    assert b_unp is True
    assert s_unp == "failed"

    # 6. Scoped npm, PEP 508 extras, uv pip install, -r requirements.txt, and bare npm install
    seen_pkgs = []

    def _rec_score(eco, pkg):
        seen_pkgs.append((eco, pkg))
        return 0.9

    b_scoped, s_scoped, _ = hook_bridge.check_socket_preinstall(
        tmp_path, "npm install @upstash/context7-mcp@4.9.7", score_fn=_rec_score
    )
    assert b_scoped is False and s_scoped == "passed"
    assert ("npm", "@upstash/context7-mcp") in seen_pkgs

    b_ext, s_ext, _ = hook_bridge.check_socket_preinstall(
        tmp_path, "uv pip install fastapi[standard]>=0.110", score_fn=_rec_score
    )
    assert b_ext is False and s_ext == "passed"
    assert ("pypi", "fastapi") in seen_pkgs

    b_req, s_req, _ = hook_bridge.check_socket_preinstall(
        tmp_path, "pip install -r requirements.txt", score_fn=_rec_score
    )
    assert b_req is False and s_req == "passed"

    b_bare, s_bare, _ = hook_bridge.check_socket_preinstall(
        tmp_path, "npm install", score_fn=_rec_score
    )
    assert b_bare is False and s_bare == "passed"
