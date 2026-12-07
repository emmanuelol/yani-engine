#!/usr/bin/env python3
"""Stdlib-only multi-host hook bridge for Gemini CLI and Claude Code.

Enforces plan.json file-scope gates, recon-only shell guards before plan.json
exists, and end-of-turn working-tree audits without external dependencies.
"""

from __future__ import annotations

import argparse
import datetime
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

try:
    import tomllib
except ModuleNotFoundError:  # pragma: no cover - Python 3.10 fallback
    tomllib = None

_SCRIPTS_DIR = Path(__file__).resolve().parent
_PLUGIN_ROOT = _SCRIPTS_DIR.parent.parent.parent
_ALLOWED_REL_SCRIPT_PREFIXES = (
    "skills/yani-skill/scripts/",
    "skills/generate-demo/scripts/",
    "scripts/",
)
_EXECUTABLE_SCRIPT_SUFFIXES = {".py", ".sh", ".bash", ".zsh", ".js", ".ts", ".rb", ".pl", ".ps1"}
if str(_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS_DIR))
try:
    import journal  # type: ignore
except Exception:  # pragma: no cover - defensive fallback
    journal = None

WRITE_TOOLS = {
    "write_file",
    "replace",
    "edit_file",
    "Write",
    "Edit",
    "MultiEdit",
    "NotebookEdit",
}
SHELL_TOOLS = {"run_shell_command", "Bash", "execute_bash"}

FORBIDDEN_COMPOUND_TOKENS = (
    "\n",
    "\r",
    ";",
    "&&",
    "||",
    "|",
    ">>",
    ">",
    "<",
    "&",
    "$(",
    "`",
    "<(",
    ">(",
)

SAFE_RECON_GIT_SUBCOMMANDS = {
    "status",
    "diff",
    "log",
    "show",
    "rev-parse",
    "ls-files",
    "blame",
    "grep",
    "shortlog",
}
SAFE_RECON_BINS = {
    "ls",
    "pwd",
    "cat",
    "head",
    "tail",
    "wc",
    "stat",
    "file",
    "which",
    "rg",
    "grep",
    "tree",
    "jq",
}
SAFE_RECON_SCRIPTS = {
    "cochange.py",
    "verify_evidence.py",
    "validate_plan.py",
    "diff_audit.py",
    "validate_tape.py",
    "check_deps_parity.py",
    "save_plan.py",
    "resume_session.py",
}
FIND_MUTATING_FLAGS = {
    "-delete",
    "-exec",
    "-execdir",
    "-ok",
    "-okdir",
    "-fprint",
    "-fprintf",
}
GIT_BRANCH_MUTATING_FLAGS = {
    "-d",
    "-D",
    "-m",
    "-M",
    "-c",
    "-C",
    "--delete",
    "--move",
    "--copy",
}


def _resolve_enforcement(cwd: Path) -> str:
    env_val = os.environ.get("YANI_ENFORCEMENT", "").strip().lower()
    if env_val in {"block", "warn", "off"}:
        return env_val

    cfg_path = cwd / ".yani" / "config.toml"
    if cfg_path.is_file():
        if tomllib is None:
            print(
                f"[hook_bridge] tomllib unavailable (Python <3.11); skipping {cfg_path}",
                file=sys.stderr,
            )
            return "block"
        try:
            data = tomllib.loads(cfg_path.read_text(encoding="utf-8"))
            raw = data.get("enforcement")
            if not raw and isinstance(data.get("yani"), dict):
                raw = data["yani"].get("enforcement")
            if isinstance(raw, str):
                val = raw.strip().lower()
                if val in {"block", "warn", "off"}:
                    return val
        except Exception as exc:
            print(f"[hook_bridge] failed reading {cfg_path}: {exc}", file=sys.stderr)

    return "block"


def load_safety_policy(repo_root: Path) -> dict[str, Any]:
    """Load policies/yani-safety.toml (v1 or v2) with guarded tomllib (fail-closed)."""
    policy_path = repo_root / "policies" / "yani-safety.toml"
    if not policy_path.is_file():
        return {}
    if tomllib is None:
        print(
            f"[hook_bridge] tomllib unavailable (Python <3.11); cannot parse {policy_path}",
            file=sys.stderr,
        )
        return {
            "schema_version": "0.0",
            "fail_closed": True,
            "error": "python>=3.11 required",
            "gate_policy": {},
            "mcp_servers": {},
            "mcp_security": {},
            "span_budgets": {},
            "plane_t": {},
            "blast_radius": {},
            "rule": [],
        }
    data = tomllib.loads(policy_path.read_text(encoding="utf-8"))
    return {
        "schema_version": str(data.get("schema_version", "1.0")),
        "fail_closed": False,
        "gate_policy": dict(data.get("gate_policy", {})),
        "mcp_servers": dict(data.get("mcp_servers", {})),
        "mcp_security": dict(data.get("mcp_security", {})),
        "span_budgets": dict(data.get("span_budgets", {})),
        "plane_t": dict(data.get("plane_t", {})),
        "blast_radius": dict(data.get("blast_radius", {})),
        "rule": list(data.get("rule", [])),
    }


def _allow(host: str, reason: str | None = None, extra: dict[str, Any] | None = None) -> int:
    if host == "gemini":
        out: dict[str, Any] = {"decision": "allow"}
        if reason:
            out["reason"] = reason
        if extra:
            out.update(extra)
        print(json.dumps(out, ensure_ascii=False))
        return 0
    if extra:
        print(json.dumps(extra, ensure_ascii=False))
    return 0


def _deny_or_warn(host: str, enforcement: str, reason: str) -> int:
    if enforcement == "off":
        return _allow(host)
    if enforcement == "warn":
        warn_msg = f"[WARN] {reason}"
        print(warn_msg, file=sys.stderr)
        if host == "gemini":
            print(json.dumps({"decision": "allow", "reason": warn_msg}, ensure_ascii=False))
        return 0
    if host == "gemini":
        print(json.dumps({"decision": "deny", "reason": reason}, ensure_ascii=False))
        return 0
    print(reason, file=sys.stderr)
    return 2


def _is_yani_project(cwd: Path) -> bool:
    return any((cwd / m).exists() for m in (".yani", "memory.md", "plan.json"))


def _journal_record(
    cwd: Path,
    event: str,
    data: dict[str, Any],
    *,
    critical: bool = False,
    session_id: str | None = None,
) -> None:
    """Best-effort journal append; never raises or alters gate decisions."""
    if journal is None or not _is_yani_project(cwd):
        return
    try:
        sid = (
            session_id
            or os.environ.get("YANI_SESSION_ID", "").strip()
            or f"S-hook-{cwd.name or 'ws'}"
        )
        journal.append_event(cwd, sid, event, data, critical=critical, nonblocking=True)
    except BlockingIOError:
        print("[hook_bridge:journal] lock contended; skipping best-effort write", file=sys.stderr)
    except Exception as exc:
        print(f"[hook_bridge:journal] best-effort write failed: {exc}", file=sys.stderr)


def _is_bootstrap_path(rel_posix: str) -> bool:
    norm = rel_posix
    while norm.startswith("./"):
        norm = norm[2:]
    if norm in {"plan.json", "memory.md", "memory.md.lock"}:
        return True
    if norm.startswith(".yani/") or norm.startswith("knowledge/"):
        if Path(norm).suffix.lower() in _EXECUTABLE_SCRIPT_SUFFIXES:
            return False
        return True
    return False


def _normalize_rel_path(cwd: Path, raw_path: str) -> str | None:
    if not raw_path or not isinstance(raw_path, str):
        return None
    p = Path(raw_path)
    resolved = p.resolve() if p.is_absolute() else (cwd / p).resolve()
    try:
        return resolved.relative_to(cwd).as_posix()
    except ValueError:
        return None


def _load_plan_allowed_files(cwd: Path) -> tuple[bool, set[str], str | None]:
    plan_path = cwd / "plan.json"
    if not plan_path.is_file():
        return False, set(), "plan.json missing"
    try:
        plan = json.loads(plan_path.read_text(encoding="utf-8"))
    except Exception as exc:
        return False, set(), f"invalid JSON: {exc}"

    if not isinstance(plan, dict):
        return False, set(), "root must be JSON object"
    tasks = plan.get("tasks")
    if not isinstance(tasks, list) or len(tasks) < 1:
        return False, set(), "'tasks' must be non-empty list"

    allowed: set[str] = set()
    for task in tasks:
        if not isinstance(task, dict):
            return False, set(), "each task must be object"
        ft = task.get("files_touched")
        if not isinstance(ft, list):
            continue
        for entry in ft:
            if isinstance(entry, str) and entry.strip():
                rel = _normalize_rel_path(cwd, entry.strip())
                if rel:
                    allowed.add(rel)
    return True, allowed, None


def _is_destructive_command(cmd: str) -> bool:
    patterns = (
        r"(^|\s)(sudo\s+)?rm\s+(-[a-zA-Z]*r[a-zA-Z]*f|-[a-zA-Z]*f[a-zA-Z]*r)\s+/(\s|$)",
        r"(^|\s)git\s+push\s+.*(--force|-f)(\s|$)",
        r"(^|\s)git\s+reset\s+--hard(\s|$)",
    )
    return any(re.search(pat, cmd) for pat in patterns)


def _strip_env_and_rtk(tokens: list[str]) -> list[str]:
    idx = 0
    while idx < len(tokens) and re.match(r"^[A-Za-z_][A-Za-z0-9_]*=.*", tokens[idx]):
        idx += 1
    rem = tokens[idx:]
    if rem and rem[0] == "rtk":
        rem = rem[1:]
    return rem


def _is_orchestrator_proxy_cmd(tokens: list[str]) -> bool:
    if not tokens:
        return False
    head = Path(tokens[0]).name
    if head in {"yani", "yani-engine", "run_yani.sh"}:
        return True
    if head in {"bash", "sh"} and len(tokens) >= 2 and Path(tokens[1]).name == "run_yani.sh":
        return True
    return False


def _is_trusted_recon_script(script_arg: str) -> bool:
    p = Path(script_arg)
    if p.name not in SAFE_RECON_SCRIPTS:
        return False
    try:
        resolved = p.resolve()
        for trusted_root in (_SCRIPTS_DIR.parent.parent.resolve(), (_PLUGIN_ROOT / "scripts").resolve()):
            if resolved.is_relative_to(trusted_root):
                return True
    except OSError:
        pass
    if not p.is_absolute() and ".." not in p.parts:
        norm = p.as_posix()
        while norm.startswith("./"):
            norm = norm[2:]
        return any(
            norm.startswith(prefix) and norm == f"{prefix}{p.name}"
            for prefix in _ALLOWED_REL_SCRIPT_PREFIXES
        )
    return False


def _is_safe_recon_command(tokens: list[str]) -> bool:
    if not tokens:
        return True

    head = Path(tokens[0]).name

    if head in SAFE_RECON_BINS:
        return True

    if head == "find":
        return not any(tok in FIND_MUTATING_FLAGS for tok in tokens[1:])

    if head == "git":
        rest = tokens[1:]
        i = 0
        while i < len(rest) and rest[i].startswith("-"):
            if rest[i] in {"-c", "--config-env"} or rest[i].startswith(("-c", "--config-env=")):
                return False
            if rest[i] in {"-C", "--git-dir", "--work-tree"}:
                i += 2
            else:
                i += 1
        if i >= len(rest):
            return True
        sub = rest[i]
        sub_args = rest[i + 1 :]
        if any(a == "--output" or a.startswith("--output=") for a in sub_args):
            return False
        if sub in SAFE_RECON_GIT_SUBCOMMANDS:
            return True
        if sub == "branch":
            if any(a in GIT_BRANCH_MUTATING_FLAGS for a in sub_args):
                return False
            positional = [a for a in sub_args if not a.startswith("-")]
            return len(positional) == 0
        return False

    if head == "pytest":
        return True

    if head == "ruff":
        return (
            len(tokens) >= 2
            and tokens[1] == "check"
            and "--fix" not in tokens
            and "--unsafe-fixes" not in tokens
        )

    if head == "gemini":
        return len(tokens) >= 2 and tokens[1] == "extensions"

    if head == "claude":
        return len(tokens) >= 2 and tokens[1] == "plugin"

    if head == "uv":
        if len(tokens) >= 3 and tokens[1] == "run":
            return _is_safe_recon_command(tokens[2:])
        return len(tokens) == 2 and tokens[1] == "--version"

    if head in {"python", "python3"} or head.startswith("python3."):
        rest = tokens[1:]
        if not rest:
            return False
        if rest == ["--version"] or rest == ["-V"]:
            return True
        if "-c" in rest:
            return False
        if rest[0] == "-m":
            return len(rest) >= 2 and rest[1] == "pytest"
        script_arg = next((a for a in rest if not a.startswith("-")), None)
        if script_arg and _is_trusted_recon_script(script_arg):
            return True
        return False

    return False


def _git_dirty_files(cwd: Path) -> set[str] | None:
    check = subprocess.run(
        ["git", "-C", str(cwd), "rev-parse", "--is-inside-work-tree"],
        capture_output=True,
        text=True,
        timeout=8,
    )
    if check.returncode != 0:
        return None

    changed: set[str] = set()
    st = subprocess.run(
        ["git", "-c", "core.quotepath=false", "-C", str(cwd), "status", "--porcelain", "-uall"],
        capture_output=True,
        text=True,
        timeout=8,
    )
    if st.returncode == 0:
        for line in st.stdout.splitlines():
            if len(line) < 4:
                continue
            path_part = line[3:].strip()
            if " -> " in path_part:
                old_p, new_p = path_part.split(" -> ", 1)
                for p in (old_p.strip().strip('"'), new_p.strip().strip('"')):
                    if p:
                        changed.add(p)
            else:
                p = path_part.strip('"')
                if p:
                    changed.add(p)

    diff = subprocess.run(
        ["git", "-c", "core.quotepath=false", "-C", str(cwd), "diff", "--name-only", "HEAD"],
        capture_output=True,
        text=True,
        timeout=8,
    )
    if diff.returncode == 0:
        for line in diff.stdout.splitlines():
            p = line.strip()
            if p:
                changed.add(p)

    return changed


def _handle_session_start(host: str, cwd: Path) -> int:
    markers = [m for m in ("plan.json", "memory.md", ".yani") if (cwd / m).exists()]
    if not markers:
        return _allow(host)
    msg = f"yani-engine harness active in {cwd.name} (markers: {', '.join(markers)})."
    if journal is not None:
        msg = journal.build_session_start_context(cwd, msg)

    _journal_record(cwd, "session_start", {"host": host, "markers": markers}, critical=False)
    extra: dict[str, Any] = {
        "hookSpecificOutput": {
            "hookEventName": "SessionStart",
            "additionalContext": msg,
        }
    }
    if host == "gemini":
        extra["systemMessage"] = msg
    return _allow(host, extra=extra)


def _bounded_gate_json(payload: dict[str, Any], max_chars: int = 1200) -> str:
    """Serialize valid JSON strictly <= max_chars without mid-string slicing."""
    rendered = json.dumps(payload, separators=(",", ":"), ensure_ascii=False)
    if len(rendered) <= max_chars:
        return rendered
    slim = dict(payload)
    if "reason" in slim and isinstance(slim["reason"], str):
        slim["reason"] = slim["reason"][:160]
    rendered = json.dumps(slim, separators=(",", ":"), ensure_ascii=False)
    if len(rendered) <= max_chars:
        return rendered
    return json.dumps(
        {"gate": payload.get("gate", "socket_preinstall"), "status": payload.get("status", "failed")},
        separators=(",", ":"),
    )


def _normalize_pkg_name(ecosystem: str, spec: str) -> str:
    """Strip version specifiers and PEP 508 extras while preserving npm @scope/name."""
    if ecosystem == "npm" and spec.startswith("@"):
        at_idx = spec.find("@", 1)
        return spec[:at_idx] if at_idx != -1 else spec
    base = re.split(r"[=<>!~@]", spec, maxsplit=1)[0] or spec
    return base.split("[", 1)[0] or base


def _extract_install_packages(cmd: str) -> tuple[str | None, list[str], bool]:
    """Return (ecosystem, package_specs, parse_ok) if cmd is a package install command."""
    try:
        tokens = _strip_env_and_rtk(shlex.split(cmd))
    except ValueError:
        if any(kw in cmd for kw in ("pip install", "uv add", "uv pip install", "npm install", "npm i ", "pnpm add")):
            return "unknown", [], False
        return None, [], True

    if len(tokens) < 2:
        return None, [], True

    head = (tokens[0], tokens[1])
    ecosystem: str | None = None
    rest = tokens[2:]
    if head in {("pip", "install"), ("pip3", "install"), ("uv", "add")}:
        ecosystem = "pypi"
    elif len(tokens) >= 3 and tokens[:3] == ["uv", "pip", "install"]:
        ecosystem = "pypi"
        rest = tokens[3:]
    elif head in {("npm", "install"), ("npm", "i"), ("pnpm", "add")}:
        ecosystem = "npm"
    elif len(tokens) >= 4 and tokens[0].startswith("python") and tokens[1:4] == ["-m", "pip", "install"]:
        ecosystem = "pypi"
        rest = tokens[4:]

    if ecosystem is None:
        return None, [], True

    pkgs: list[str] = []
    has_manifest_or_editable = False
    skip_next = False
    for tok in rest:
        if skip_next:
            skip_next = False
            continue
        if tok in {"-r", "--requirement", "-c", "--constraint", "-e", "--editable"}:
            has_manifest_or_editable = True
            skip_next = True
            continue
        if tok == "--index-url":
            skip_next = True
            continue
        if tok.startswith("-"):
            continue
        pkgs.append(tok)

    # Bare `npm install` / `pnpm add` or explicit `-r`/`-e` manifest installs are valid without direct pkg specs
    is_valid = len(pkgs) > 0 or has_manifest_or_editable or (ecosystem == "npm" and len(rest) == 0)
    return ecosystem, pkgs, is_valid


def check_socket_preinstall(
    cwd: Path,
    cmd: str,
    *,
    score_fn: Any = None,
) -> tuple[bool, str, str]:
    """Credential-aware Socket supply-chain pre-install gate (C4)."""
    ecosystem, pkgs, parse_ok = _extract_install_packages(cmd)
    if ecosystem is None:
        return False, "not_install", ""

    policy = load_safety_policy(cwd)
    if policy.get("fail_closed"):
        msg = _bounded_gate_json(
            {"gate": "socket_preinstall", "status": "failed", "reason": policy.get("error", "python>=3.11 required")}
        )
        return True, "failed", msg

    sock_cfg = policy.get("gate_policy", {}).get("gates", {}).get("socket_preinstall", {})
    if sock_cfg.get("enabled") is False:
        return False, "skipped_policy", ""

    min_score = float(sock_cfg.get("min_supply_chain_score", 0.65))
    block_missing_creds = bool(sock_cfg.get("block_on_missing_credentials", False))
    block_missing_tool = bool(sock_cfg.get("block_on_missing_tool", False))

    has_creds = bool(
        os.environ.get("SOCKET_SECURITY_API_KEY") or os.environ.get("SOCKET_API_KEY")
    )
    if score_fn is None and not has_creds:
        if block_missing_creds:
            msg = _bounded_gate_json(
                {"gate": "socket_preinstall", "status": "failed", "reason": "missing Socket API credentials"}
            )
            return True, "failed", msg
        return False, "skipped_policy", "socket_preinstall skipped_policy: missing credentials"

    if score_fn is None and shutil.which("socket") is None:
        if block_missing_tool:
            msg = _bounded_gate_json(
                {"gate": "socket_preinstall", "status": "skipped_missing_tool", "reason": "socket CLI missing"}
            )
            return True, "skipped_missing_tool", msg
        return False, "skipped_missing_tool", "socket_preinstall skipped_missing_tool: socket CLI missing"

    if not parse_ok:
        msg = _bounded_gate_json(
            {"gate": "socket_preinstall", "status": "failed", "reason": "unparseable package install command"}
        )
        return True, "failed", msg

    if not pkgs:
        return False, "passed", ""

    for pkg in pkgs:
        clean_pkg = _normalize_pkg_name(ecosystem, pkg)
        if score_fn is not None:
            score = float(score_fn(ecosystem, clean_pkg))
        else:
            try:
                proc = subprocess.run(
                    ["socket", "package", "score", ecosystem, clean_pkg, "--json"],
                    cwd=str(cwd),
                    capture_output=True,
                    text=True,
                    timeout=8,
                    check=False,
                )
                if proc.returncode != 0:
                    msg = _bounded_gate_json(
                        {
                            "gate": "socket_preinstall",
                            "status": "failed",
                            "reason": f"socket CLI exited {proc.returncode}: {proc.stderr.strip()[:120]}",
                        }
                    )
                    return True, "failed", msg
                data = json.loads(proc.stdout) if proc.stdout.strip() else {}
                score = float(data.get("score", 0.0))
            except (OSError, subprocess.SubprocessError, ValueError, TypeError) as exc:
                msg = _bounded_gate_json(
                    {"gate": "socket_preinstall", "status": "failed", "reason": f"socket query failed: {exc}"}
                )
                return True, "failed", msg

        if score < min_score:
            msg = _bounded_gate_json(
                {
                    "gate": "socket_preinstall",
                    "status": "failed",
                    "blocking": True,
                    "package": clean_pkg,
                    "score": score,
                    "min_score": min_score,
                }
            )
            return True, "failed", msg

    return False, "passed", ""


def _handle_pre_edit(host: str, enforcement: str, cwd: Path, payload: dict[str, Any]) -> int:
    tool_name = str(payload.get("tool_name") or "")
    tool_input = payload.get("tool_input")
    if not isinstance(tool_input, dict):
        tool_input = {}

    def _deny(reason: str) -> int:
        _journal_record(
            cwd,
            "hook_decision",
            {"host": host, "event": "pre_edit", "tool": tool_name, "decision": "deny", "reason": reason},
            critical=(enforcement == "block"),
        )
        return _deny_or_warn(host, enforcement, reason)

    def _ok(reason: str | None = None) -> int:
        _journal_record(
            cwd,
            "hook_decision",
            {"host": host, "event": "pre_edit", "tool": tool_name, "decision": "allow", "reason": reason},
            critical=False,
        )
        return _allow(host, reason=reason)

    if tool_name in WRITE_TOOLS:
        raw_path = (
            tool_input.get("file_path")
            or tool_input.get("notebook_path")
            or tool_input.get("path")
            or tool_input.get("target_file")
            or ""
        )
        rel = _normalize_rel_path(cwd, str(raw_path))
        if rel is None:
            return _deny(f"Blocked write outside workspace: '{raw_path}'")
        if _is_bootstrap_path(rel):
            return _ok(f"bootstrap allow: {rel}")

        if not (cwd / "plan.json").is_file():
            return _deny(f"Blocked write to '{rel}': plan.json missing")

        ok, allowed_files, err = _load_plan_allowed_files(cwd)
        if not ok:
            return _deny(f"Blocked write to '{rel}': invalid plan.json ({err})")
        if rel not in allowed_files:
            return _deny(f"Blocked write to '{rel}': not in plan.json tasks[*].files_touched")
        return _ok(f"allowed by plan.json: {rel}")

    if tool_name in SHELL_TOOLS:
        cmd = str(tool_input.get("command") or "").strip()
        if not cmd:
            return _ok()
        if _is_destructive_command(cmd):
            return _deny(f"Blocked destructive shell command: '{cmd}'")

        sock_blocked, sock_status, sock_msg = check_socket_preinstall(cwd, cmd)
        if sock_blocked:
            return _deny(sock_msg)
        if sock_status in {"skipped_policy", "skipped_missing_tool"} and sock_msg:
            _journal_record(
                cwd,
                "hook_decision",
                {"host": host, "event": "socket_preinstall", "status": sock_status, "note": sock_msg},
                critical=False,
            )

        has_compound = any(tok in cmd for tok in FORBIDDEN_COMPOUND_TOKENS)
        if not has_compound:
            try:
                raw_tokens = _strip_env_and_rtk(shlex.split(cmd))
                if _is_orchestrator_proxy_cmd(raw_tokens):
                    return _ok("orchestrator proxy allow")
            except ValueError:
                pass

        if (cwd / "plan.json").is_file():
            ok, _, err = _load_plan_allowed_files(cwd)
            if not ok:
                return _deny(f"Blocked shell command: invalid plan.json ({err})")
            return _ok()

        if has_compound:
            return _deny("Blocked shell command without plan.json: compound operator or redirection forbidden")
        try:
            tokens = _strip_env_and_rtk(shlex.split(cmd))
        except ValueError as exc:
            return _deny(f"Blocked shell command without plan.json: malformed quoting ({exc})")

        if _is_safe_recon_command(tokens):
            return _ok("recon shell allow")

        head = tokens[0] if tokens else cmd
        return _deny(f"Blocked shell command '{head}' before plan.json exists")

    return _ok()


def _handle_post_edit(host: str, cwd: Path) -> int:
    violations: list[str] = []
    if (cwd / "plan.json").is_file():
        ok, allowed_files, _ = _load_plan_allowed_files(cwd)
        dirty = _git_dirty_files(cwd)
        if ok and dirty is not None:
            violations = sorted(f for f in dirty if not _is_bootstrap_path(f) and f not in allowed_files)
            if violations:
                print(
                    f"[hook_bridge:post_edit] files outside plan.json: {', '.join(violations)}",
                    file=sys.stderr,
                )
    _journal_record(
        cwd,
        "hook_decision",
        {"host": host, "event": "post_edit", "decision": "allow", "violations": violations},
        critical=False,
    )
    return _allow(host)


def _handle_post_turn(host: str, enforcement: str, cwd: Path, payload: dict[str, Any]) -> int:
    def _ok(reason: str | None = None) -> int:
        _journal_record(
            cwd,
            "hook_decision",
            {"host": host, "event": "post_turn", "decision": "allow", "reason": reason},
            critical=False,
        )
        return _allow(host, reason=reason)

    def _deny(reason: str) -> int:
        _journal_record(
            cwd,
            "hook_decision",
            {"host": host, "event": "post_turn", "decision": "deny", "reason": reason},
            critical=(enforcement == "block"),
        )
        return _deny_or_warn(host, enforcement, reason)

    if payload.get("stop_hook_active"):
        return _ok("stop_hook_active guard")

    dirty = _git_dirty_files(cwd)
    if dirty is None:
        return _ok()

    non_bootstrap = {f for f in dirty if not _is_bootstrap_path(f)}
    if not non_bootstrap:
        return _ok("clean or bootstrap-only changes")

    if (cwd / "plan.json").is_file():
        ok, allowed_files, err = _load_plan_allowed_files(cwd)
        if not ok:
            return _deny(f"Blocked turn: invalid plan.json ({err})")
        violations = sorted(non_bootstrap - allowed_files)
        if violations:
            return _deny(
                f"Blocked turn: files modified outside plan.json tasks[*].files_touched: {', '.join(violations)}"
            )
        return _ok("working tree matches plan.json")

    if (cwd / "memory.md").is_file():
        return _ok("yani-engine memory.md session")

    return _deny(
        f"Blocked turn: uncommitted/untracked files without plan.json: {', '.join(sorted(non_bootstrap))}"
    )


def _handle_pre_compact(host: str, cwd: Path) -> int:
    markers = [m for m in ("plan.json", "memory.md", ".yani") if (cwd / m).exists()]
    if markers:
        snapshot: dict[str, Any] = {
            "timestamp": datetime.datetime.now(datetime.timezone.utc).isoformat(),
            "markers": markers,
        }
        if (cwd / "plan.json").is_file():
            ok, allowed_files, _ = _load_plan_allowed_files(cwd)
            snapshot["plan_valid"] = ok
            snapshot["files_touched"] = sorted(allowed_files)
        tmp_path: Path | None = None
        try:
            out_dir = cwd / ".yani"
            out_dir.mkdir(parents=True, exist_ok=True)
            dest = out_dir / "last_compact_snapshot.json"
            with tempfile.NamedTemporaryFile(
                mode="w",
                encoding="utf-8",
                dir=out_dir,
                prefix=".last_compact_snapshot.",
                suffix=".tmp",
                delete=False,
            ) as tmp_file:
                tmp_path = Path(tmp_file.name)
                tmp_file.write(json.dumps(snapshot, indent=2))
            os.replace(tmp_path, dest)
            print("[hook_bridge:pre_compact] saved state snapshot", file=sys.stderr)
            _journal_record(cwd, "checkpoint", snapshot, critical=True)
        except Exception as exc:
            if tmp_path is not None and tmp_path.exists():
                try:
                    tmp_path.unlink()
                except OSError:
                    pass
            print(f"[hook_bridge:pre_compact] snapshot write failed: {exc}", file=sys.stderr)
    return _allow(host)


def main() -> int:
    parser = argparse.ArgumentParser(description="yani-engine multi-host hook bridge")
    parser.add_argument("--host", choices=["gemini", "claude"], required=True)
    parser.add_argument(
        "--event",
        choices=["session_start", "pre_edit", "post_edit", "post_turn", "pre_compact"],
        required=True,
    )
    args = parser.parse_args()

    raw_stdin = sys.stdin.read()
    payload: dict[str, Any] = {}
    if raw_stdin.strip():
        try:
            parsed = json.loads(raw_stdin)
            if isinstance(parsed, dict):
                payload = parsed
        except json.JSONDecodeError as exc:
            print(f"[hook_bridge] malformed stdin JSON: {exc}", file=sys.stderr)

    cwd_raw = payload.get("cwd") or os.getcwd()
    cwd = Path(str(cwd_raw)).resolve()
    enforcement = _resolve_enforcement(cwd)

    if enforcement == "off":
        return _allow(args.host)
    if not _is_yani_project(cwd):
        return _allow(args.host, reason="non-yani workspace: enforcement skipped")

    handlers = {
        "session_start": lambda: _handle_session_start(args.host, cwd),
        "pre_edit": lambda: _handle_pre_edit(args.host, enforcement, cwd, payload),
        "post_edit": lambda: _handle_post_edit(args.host, cwd),
        "post_turn": lambda: _handle_post_turn(args.host, enforcement, cwd, payload),
        "pre_compact": lambda: _handle_pre_compact(args.host, cwd),
    }
    try:
        return handlers[args.event]()
    except Exception as exc:
        import traceback

        traceback.print_exc(file=sys.stderr)
        if enforcement == "block":
            return _deny_or_warn(args.host, enforcement, f"hook_bridge internal error: {exc}")
        if enforcement == "warn":
            print(f"[WARN] hook_bridge internal error: {exc}", file=sys.stderr)
        return _allow(args.host)


if __name__ == "__main__":
    sys.exit(main())
