#!/usr/bin/env python3
"""Validate and atomically persist plan.json + record plan_created in .yani/journal/."""

from __future__ import annotations

import argparse
import datetime
import hashlib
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


def _validate_plan(plan: Any) -> list[str]:
    if not isinstance(plan, dict):
        return ["El plan raíz debe ser un objeto JSON"]
    tasks = plan.get("tasks")
    if not isinstance(tasks, list) or len(tasks) < 1:
        return ["'tasks' debe ser una lista con al menos 1 tarea"]

    errors: list[str] = []
    seen: set[str] = set()
    for i, t in enumerate(tasks):
        if not isinstance(t, dict):
            errors.append(f"Tarea {i}: debe ser un objeto JSON")
            continue
        tid = t.get("id")
        if not isinstance(tid, str) or not tid.strip():
            errors.append(f"Tarea {i}: falta 'id' válido")
            label = str(i)
        else:
            label = tid.strip()

        files_touched = t.get("files_touched")
        if not isinstance(files_touched, list) or len(files_touched) < 1:
            errors.append(f"Tarea {label}: falta 'files_touched' (lista no vacía)")
        else:
            for f in files_touched:
                if not isinstance(f, str) or not f.strip():
                    errors.append(f"Tarea {label}: ruta inválida en 'files_touched'")
                    continue
                norm = _norm_rel_path(f)
                if norm in seen:
                    errors.append(f"Solapamiento en '{norm}'")
                seen.add(norm)

        verification = t.get("verification")
        if not isinstance(verification, dict):
            errors.append(f"Tarea {label}: falta 'verification'")
        else:
            cmd = verification.get("command")
            if not isinstance(cmd, str) or not cmd.strip():
                errors.append(f"Tarea {label}: falta comando de verificación")
    return errors


def _git_info(cwd: Path) -> tuple[str | None, str | None]:
    head: str | None = None
    branch: str | None = None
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
    except Exception:
        pass
    return head, branch


def main() -> int:
    parser = argparse.ArgumentParser(description="Validate and atomically save plan.json")
    parser.add_argument("--cwd", default=".", help="Workspace root directory")
    parser.add_argument("--file", dest="plan_file", help="Input JSON file (defaults to stdin)")
    parser.add_argument("--session-id", dest="session_id", help="Session ID override")
    parser.add_argument("--host", default="unknown", help="Host identifier (gemini|claude|agy)")
    args = parser.parse_args()

    cwd = Path(args.cwd).resolve()
    try:
        if args.plan_file:
            raw_text = Path(args.plan_file).read_text(encoding="utf-8")
        else:
            raw_text = sys.stdin.read()
        plan = json.loads(raw_text)
    except Exception as exc:
        print(json.dumps({"ok": False, "errors": [f"JSON inválido: {exc}"]}, ensure_ascii=False))
        return 1

    errors = _validate_plan(plan)
    if errors:
        print(json.dumps({"ok": False, "errors": errors}, ensure_ascii=False))
        return 1

    canonical = json.dumps(plan, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    plan_hash = hashlib.sha256(canonical).hexdigest()
    formatted = (json.dumps(plan, ensure_ascii=False, indent=2) + "\n").encode("utf-8")

    # Atomic write of workspace plan.json (0o644) and .yani/journal/plan.json (0o600 under lock)
    journal.atomic_write_bytes(cwd / "plan.json", formatted, mode=0o644)
    with journal.journal_lock(cwd) as jdir:
        journal.atomic_write_bytes(jdir / "plan.json", formatted, mode=0o600)

    sid = args.session_id or f"S-lite-{datetime.datetime.now(datetime.timezone.utc).strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:6]}"
    git_head, branch = _git_info(cwd)
    now_iso = datetime.datetime.now(datetime.timezone.utc).isoformat()

    ev = journal.append_event(
        cwd,
        sid,
        "plan_created",
        {
            "host": args.host,
            "mode": "lite",
            "pid": os.getpid(),
            "hostname": socket.gethostname(),
            "plan_hash": plan_hash,
            "git_head": git_head,
            "branch": branch,
            "phase": "plan",
            "task_count": len(plan["tasks"]),
        },
        critical=True,
        ts=now_iso,
    )

    def _mutate(idx: dict[str, Any]) -> None:
        sess = idx["sessions"].setdefault(sid, {})
        sess.update(
            {
                "session_id": sid,
                "status": "active",
                "host": args.host,
                "mode": "lite",
                "pid": os.getpid(),
                "hostname": socket.gethostname(),
                "started_at": sess.get("started_at") or now_iso,
                "last_ts": now_iso,
                "last_seq": max(int(sess.get("last_seq") or 0), int(ev["seq"])),
                "last_phase": "plan",
                "plan_hash": plan_hash,
                "git_head": git_head,
                "branch": branch,
            }
        )

    journal.update_index(cwd, _mutate)

    print(
        json.dumps(
            {
                "ok": True,
                "session_id": sid,
                "plan_hash": plan_hash,
                "git_head": git_head,
                "branch": branch,
            },
            ensure_ascii=False,
        )
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
