#!/usr/bin/env python3
"""Cross-host pause & resume helper for yani-skill lite sessions (ADR-003)."""

from __future__ import annotations

import argparse
import datetime
import json
import os
import socket
import subprocess
import sys
import uuid
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import journal  # type: ignore  # noqa: E402


def _norm_rel_path(raw: str) -> str:
    norm = raw.strip().replace("\\", "/")
    while norm.startswith("./"):
        norm = norm[2:]
    return norm


def _is_bootstrap_artifact(path: str) -> bool:
    norm = _norm_rel_path(path)
    return norm in {"plan.json", "memory.md", "memory.md.lock"} or norm.startswith(".yani/")


def _summarize_memory_md(cwd: Path) -> dict[str, Any]:
    mem_path = cwd / "memory.md"
    if not mem_path.is_file():
        return {"present": False, "counts": {}, "active_tasks": []}
    counts: dict[str, int] = {}
    active_tasks: list[str] = []
    try:
        for line in mem_path.read_text(encoding="utf-8", errors="replace").splitlines():
            stripped = line.strip()
            if not stripped.startswith("|") or stripped.startswith("| Task ID") or stripped.startswith("|---"):
                continue
            cells = [c.strip() for c in stripped.strip("|").split("|")]
            if len(cells) >= 4 and cells[0].startswith("T-"):
                status = cells[3].lower()
                counts[status] = counts.get(status, 0) + 1
                if status in ("in_progress", "pending", "interrupted", "awaiting-review"):
                    active_tasks.append(cells[0])
    except OSError:
        return {"present": True, "counts": {}, "active_tasks": []}
    return {"present": True, "counts": counts, "active_tasks": active_tasks}


def _inspect_git(cwd: Path) -> dict[str, Any]:
    head: str | None = None
    branch: str | None = None
    dirty: set[str] = set()
    try:
        r_head = subprocess.run(
            ["git", "-C", str(cwd), "rev-parse", "HEAD"],
            capture_output=True,
            text=True,
            timeout=5,
        )
        if r_head.returncode == 0:
            head = r_head.stdout.strip() or None
        r_br = subprocess.run(
            ["git", "-C", str(cwd), "rev-parse", "--abbrev-ref", "HEAD"],
            capture_output=True,
            text=True,
            timeout=5,
        )
        if r_br.returncode == 0:
            branch = r_br.stdout.strip() or None
        r_st = subprocess.run(
            ["git", "-c", "core.quotepath=false", "-C", str(cwd), "status", "--porcelain", "-uall"],
            capture_output=True,
            text=True,
            timeout=5,
        )
        if r_st.returncode == 0:
            for line in r_st.stdout.splitlines():
                if len(line) < 4:
                    continue
                path_part = line[3:].strip()
                if " -> " in path_part:
                    for p in path_part.split(" -> ", 1):
                        cleaned = p.strip().strip('"')
                        if cleaned:
                            dirty.add(cleaned)
                else:
                    cleaned = path_part.strip('"')
                    if cleaned:
                        dirty.add(cleaned)
    except Exception:
        pass
    return {"git_head": head, "branch": branch, "dirty_files": sorted(dirty)}


def _load_plan_files(cwd: Path) -> set[str]:
    for candidate in (cwd / "plan.json", journal.journal_dir(cwd) / "plan.json"):
        if candidate.is_file():
            try:
                data = json.loads(candidate.read_text(encoding="utf-8"))
                files: set[str] = set()
                for t in data.get("tasks", []):
                    if isinstance(t, dict) and isinstance(t.get("files_touched"), list):
                        for f in t["files_touched"]:
                            if isinstance(f, str) and f.strip():
                                files.add(_norm_rel_path(f))
                return files
            except Exception:
                pass
    return set()


def _select_session(sessions: dict[str, Any], explicit_sid: str | None) -> tuple[str | None, dict[str, Any]]:
    if explicit_sid and explicit_sid in sessions:
        return explicit_sid, sessions[explicit_sid]
    if explicit_sid:
        return explicit_sid, {}
    if not sessions:
        return None, {}

    # Prefer paused/interrupted, then most recent last_ts
    def _sort_key(item: tuple[str, dict[str, Any]]) -> tuple[int, str]:
        _sid, entry = item
        eff = journal.detect_session_status(entry)
        priority = 2 if eff in ("paused", "interrupted") else (1 if eff == "active" else 0)
        return (priority, str(entry.get("last_ts") or ""))

    sid, entry = max(sessions.items(), key=_sort_key)
    return sid, entry


def _handle_pause(cwd: Path, sid: str | None, next_scope: str, host: str) -> dict[str, Any]:
    idx = journal.read_index(cwd)
    target_sid, existing = _select_session(idx.get("sessions", {}), sid)
    if not target_sid:
        target_sid = f"S-lite-{datetime.datetime.now(datetime.timezone.utc).strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:6]}"
        existing = {}

    git_state = _inspect_git(cwd)
    now_iso = datetime.datetime.now(datetime.timezone.utc).isoformat()
    payload = {
        "host": host if host != "unknown" else (existing.get("host") or "unknown"),
        "mode": existing.get("mode") or "lite",
        "pid": os.getpid(),
        "hostname": socket.gethostname(),
        "next_scope": next_scope,
        "git_head": git_state["git_head"],
        "branch": git_state["branch"],
        "dirty_files": git_state["dirty_files"],
        "phase": existing.get("last_phase") or "paused",
    }
    ev_pause = journal.append_event(cwd, target_sid, "pause", payload, critical=True, ts=now_iso)
    ev_handoff = journal.append_event(cwd, target_sid, "handoff", payload, critical=True, ts=now_iso)

    def _mutate(idx_data: dict[str, Any]) -> None:
        s = idx_data["sessions"].setdefault(target_sid, {})
        s.update(
            {
                "session_id": target_sid,
                "status": "paused",
                "host": payload["host"],
                "mode": payload["mode"],
                "pid": payload["pid"],
                "hostname": payload["hostname"],
                "started_at": s.get("started_at") or now_iso,
                "last_ts": now_iso,
                "last_seq": ev_handoff["seq"],
                "next_scope": next_scope,
                "git_head": git_state["git_head"],
                "branch": git_state["branch"],
            }
        )

    journal.update_index(cwd, _mutate)
    return {
        "ok": True,
        "action": "pause",
        "session_id": target_sid,
        "status": "paused",
        "seq": ev_pause["seq"],
        "next_scope": next_scope,
        "git_head": git_state["git_head"],
        "branch": git_state["branch"],
        "dirty_files": git_state["dirty_files"],
    }


def _handle_resume(cwd: Path, sid: str | None, *, force: bool = False) -> dict[str, Any]:
    idx = journal.read_index(cwd)
    target_sid, entry = _select_session(idx.get("sessions", {}), sid)
    if not target_sid or not entry:
        return {"ok": False, "error": "No journal sessions found"}

    eff_status = journal.detect_session_status(entry)
    events = journal.read_events(cwd, target_sid)
    last_task = entry.get("last_task")
    last_phase = entry.get("last_phase")
    next_scope = entry.get("next_scope")
    saved_head = entry.get("git_head")
    saved_branch = entry.get("branch")

    for ev in events:
        d = ev.get("data") if isinstance(ev.get("data"), dict) else {}
        if d.get("task_id"):
            last_task = d["task_id"]
        if d.get("phase"):
            last_phase = d["phase"]
        if d.get("next_scope"):
            next_scope = d["next_scope"]
        if d.get("git_head"):
            saved_head = d["git_head"]
        if d.get("branch"):
            saved_branch = d["branch"]

    live_git = _inspect_git(cwd)
    head_changed = bool(saved_head and live_git["git_head"] and saved_head != live_git["git_head"])
    branch_changed = bool(saved_branch and live_git["branch"] and saved_branch != live_git["branch"])
    drift_detected = head_changed or branch_changed
    hold = drift_detected and not force

    allowed_files = _load_plan_files(cwd)
    dirty_files = [_norm_rel_path(f) for f in live_git["dirty_files"]]
    dirty_in_plan = sorted(f for f in dirty_files if f in allowed_files)
    dirty_outside_plan = sorted(
        f for f in dirty_files if f not in allowed_files and not _is_bootstrap_artifact(f)
    )
    memory_summary = _summarize_memory_md(cwd)

    return {
        "ok": True,
        "action": "hold" if hold else "resume",
        "requires_confirmation": hold,
        "session_id": target_sid,
        "status": eff_status,
        "host": entry.get("host"),
        "mode": entry.get("mode"),
        "last_task": last_task,
        "last_phase": last_phase,
        "next_scope": next_scope,
        "plan_hash": entry.get("plan_hash"),
        "memory_summary": memory_summary,
        "git_drift": {
            "detected": drift_detected,
            "head_changed": head_changed,
            "branch_changed": branch_changed,
            "saved_head": saved_head,
            "current_head": live_git["git_head"],
            "saved_branch": saved_branch,
            "current_branch": live_git["branch"],
        },
        "dirty_files": dirty_files,
        "dirty_in_plan": dirty_in_plan,
        "dirty_outside_plan": dirty_outside_plan,
    }


def _format_md(res: dict[str, Any]) -> str:
    if not res.get("ok"):
        return f"Resume unavailable: {res.get('error', 'unknown error')}"
    drift = res.get("git_drift", {})
    lines = [
        f"## Session Resume: `{res['session_id']}`",
        f"- **Status**: `{res['status']}` (host=`{res.get('host')}`, mode=`{res.get('mode')}`)",
        f"- **Last Task / Phase**: `{res.get('last_task') or 'none'}` / `{res.get('last_phase') or 'none'}`",
        f"- **Next Scope**: {res.get('next_scope') or 'Continue active plan'}",
        f"- **Git Drift**: `{'YES' if drift.get('detected') else 'no'}` "
        f"(branch `{drift.get('saved_branch')}` -> `{drift.get('current_branch')}`, "
        f"head `{str(drift.get('saved_head') or '')[:7]}` -> `{str(drift.get('current_head') or '')[:7]}`)",
        f"- **Dirty In Plan**: {', '.join(res.get('dirty_in_plan') or []) or 'none'}",
        f"- **Dirty Outside Plan**: {', '.join(res.get('dirty_outside_plan') or []) or 'none'}",
    ]
    if res.get("action") == "hold":
        lines.insert(
            1,
            "- **Action**: `HOLD` (git_drift detected; requires human confirmation, re-run with `--force`)",
        )
    mem = res.get("memory_summary") or {}
    if mem.get("present"):
        lines.append(
            f"- **memory.md**: active_tasks={', '.join(mem.get('active_tasks') or []) or 'none'}, counts={mem.get('counts') or {}}"
        )
    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(description="Pause or resume yani-skill durable session")
    parser.add_argument("--cwd", default=".", help="Workspace root directory")
    parser.add_argument("--session-id", dest="session_id", help="Target session ID")
    parser.add_argument("--pause", action="store_true", help="Pause session and record handoff")
    parser.add_argument("--next-scope", default="", help="Next scope instruction for resume")
    parser.add_argument("--host", default="unknown", help="Host identifier (gemini|claude|agy)")
    parser.add_argument("--format", choices=["json", "md"], default="json", help="Output format")
    parser.add_argument("--force", action="store_true", help="Proceed with resume even when git_drift is detected")
    args = parser.parse_args()

    cwd = Path(args.cwd).resolve()
    if args.pause:
        res = _handle_pause(cwd, args.session_id, args.next_scope, args.host)
    else:
        res = _handle_resume(cwd, args.session_id, force=args.force)

    if args.format == "md":
        print(_format_md(res))
    else:
        print(json.dumps(res, ensure_ascii=False, indent=2))
    if res.get("action") == "hold":
        return 2
    return 0 if res.get("ok") else 1


if __name__ == "__main__":
    sys.exit(main())
