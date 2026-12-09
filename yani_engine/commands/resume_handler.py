"""
resume_handler.py — Resume Command Handler.

Extracted from LLMOrchestrator.run() resume branch.

Contract:
  handle_resume() returns either None (terminal — command was fully
  handled) or the string "execute" (signal to the caller that it should
  re-dispatch to the execute wave engine after lock clearing).

I/O:
  - os.makedirs and file writes inside checkpoint restore are wrapped
    in asyncio.to_thread() to prevent event loop starvation.
  - open(chk_path, "r") stays synchronous: read-only, single JSON blob,
    no concurrent writers possible at this point in the flow.
"""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
from typing import TYPE_CHECKING

from yani_engine.core.config import config
from yani_engine.core.journal import AsyncSessionJournal
from yani_engine.core.state import (
    OrphanRecoveryScanner,
    TaskRegistryState,
    flush_task_registry,
    update_task_registry_row,
)

if TYPE_CHECKING:
    from yani_engine.core.orchestrator import LLMOrchestrator


async def handle_resume(
    orchestrator: "LLMOrchestrator", args: list
) -> str | None:
    """Scan for interrupted tasks, offer recovery options, then signal execute.

    Returns:
        "execute"  — caller should hand off to WaveExecutor immediately.
        None       — command was fully handled (no tasks, rollback, or skip).
    """
    from rich.console import Console
    from rich.prompt import Prompt

    await OrphanRecoveryScanner().run()

    # Reconcile with durable session journal (.yani/journal/) while keeping memory.md as SSOT (ADR-001)
    journal = getattr(orchestrator, "journal", None)
    if journal is None and os.path.isdir(os.path.join(".yani", "journal")):
        journal = AsyncSessionJournal(os.getcwd())

    drift: list[str] = []
    journal_error: str | None = None
    latest_sid: str | None = None
    if journal is not None and os.path.isdir(os.path.join(".yani", "journal")):
        try:
            idx = await journal.read_index()
            sessions = idx.get("sessions", {})
            if sessions:
                latest_sid, latest_entry = max(
                    sessions.items(), key=lambda item: str(item[1].get("last_ts") or "")
                )
                eff_status = journal.detect_session_status(
                    latest_entry,
                    heartbeat_seconds=getattr(config, "journal_heartbeat_seconds", 900),
                )
                events = await journal.read_events(latest_sid)
                next_scope = latest_entry.get("next_scope")
                saved_head = latest_entry.get("git_head")
                saved_branch = latest_entry.get("branch")
                for ev in events:
                    d = ev.get("data") if isinstance(ev.get("data"), dict) else {}
                    if d.get("next_scope"):
                        next_scope = d["next_scope"]
                    if d.get("git_head"):
                        saved_head = d["git_head"]
                    if d.get("branch"):
                        saved_branch = d["branch"]

                def _live_git():
                    h = b = None
                    try:
                        rh = subprocess.run(["git", "rev-parse", "HEAD"], capture_output=True, text=True, timeout=5)
                        if rh.returncode == 0:
                            h = rh.stdout.strip() or None
                        rb = subprocess.run(["git", "rev-parse", "--abbrev-ref", "HEAD"], capture_output=True, text=True, timeout=5)
                        if rb.returncode == 0:
                            b = rb.stdout.strip() or None
                    except Exception:
                        pass
                    return h, b

                curr_head, curr_branch = await asyncio.to_thread(_live_git)
                drift = []
                if saved_branch and curr_branch and saved_branch != curr_branch:
                    drift.append(f"branch {saved_branch} -> {curr_branch}")
                if saved_head and curr_head and saved_head != curr_head:
                    drift.append(f"HEAD {saved_head[:7]} -> {curr_head[:7]}")
                print(f"[Journal] Latest session {latest_sid} ({eff_status})")
                if next_scope:
                    print(f"[Journal] Last handoff next_scope: {next_scope}")
                if drift:
                    print(f"[Journal] Git drift detected: {', '.join(drift)}")
        except Exception as exc:
            journal_error = str(exc)
            print(f"[Journal] Warning: failed reading session journal: {exc}")

    state = TaskRegistryState()
    tasks = await state.load_tasks()

    interrupted = [
        t_id
        for t_id, t in tasks.items()
        if t["status"] in ["interrupted", "in_progress", "error"]
    ]

    if not interrupted:
        print("\nNo interrupted tasks or stale locks found. Run /yani-engine:execute to process pending tasks.")
        return None

    console = Console()
    import argparse
    force_parser = argparse.ArgumentParser(add_help=False)
    force_parser.add_argument("--force", action="store_true")
    parsed_force, _ = force_parser.parse_known_args(list(args or []))
    force_resume = bool(parsed_force.force or getattr(config, "force_resume", False))
    if journal_error and not force_resume:
        if not config.verbose:
            console.print(
                f"[bold red]Session journal unreadable ({journal_error}). "
                "Aborting headless resume; re-run with --force after confirmation.[/bold red]"
            )
            return None
        if journal is not None and latest_sid:
            journal.enqueue_event(latest_sid, "heartbeat", {"phase": "resume_prompt"}, critical=False)
        confirm_j = Prompt.ask(
            "Session journal unreadable. Resume anyway? [y/N]",
            choices=["y", "n", "Y", "N"],
            default="n",
        )
        if confirm_j.lower() != "y":
            console.print("[yellow]Resume aborted due to unreadable session journal.[/yellow]")
            return None

    if drift and not force_resume:
        if not config.verbose:
            console.print(
                f"[bold red]Git drift detected ({', '.join(drift)}). "
                "Aborting headless resume; re-run with --force after confirmation.[/bold red]"
            )
            return None
        if journal is not None and latest_sid:
            journal.enqueue_event(latest_sid, "heartbeat", {"phase": "resume_prompt"}, critical=False)
        confirm = Prompt.ask(
            "Git drift detected. Resume anyway? [y/N]",
            choices=["y", "n", "Y", "N"],
            default="n",
        )
        if confirm.lower() != "y":
            console.print("[yellow]Resume aborted due to git drift.[/yellow]")
            return None

    console.print(
        f"\n[bold yellow]Found interrupted or stale tasks: {', '.join(interrupted)}[/bold yellow]"
    )

    # Verbose gate: prevent agent lockups on headless execution
    if config.verbose:
        if journal is not None and latest_sid:
            journal.enqueue_event(latest_sid, "heartbeat", {"phase": "resume_prompt"}, critical=False)
        choice = Prompt.ask(
            "How would you like to handle them? [R(esume)/B(Rollback)/S(Skip)]",
            choices=["R", "B", "S"],
            default="R",
        )
    else:
        console.print(
            "[green]Auto-selecting 'Resume' for interrupted tasks "
            "(run with -v for interactive options)[/green]"
        )
        choice = "R"

    if choice == "B":
        for t_id in interrupted:
            await update_task_registry_row(t_id, "pending")
        await flush_task_registry()
        console.print(
            "[yellow]Tasks demoted to pending. "
            "Please run /yani-engine:rollback to revert file changes manually.[/yellow]"
        )
        return None

    if choice == "S":
        for t_id in interrupted:
            await update_task_registry_row(t_id, "deferred")
        await flush_task_registry()
        console.print("[green]Tasks deferred.[/green]")
        return None

    # choice == "R" — restore from checkpoints and chain into execute
    for t_id in interrupted:
        task_data = tasks.get(t_id, {})
        checkpoint_id = task_data.get("checkpoint", "none").strip()

        if checkpoint_id != "none":
            chk_path = os.path.join(".yani", "checkpoints", f"{checkpoint_id}.json")
            if os.path.exists(chk_path):
                with open(chk_path, "r") as f:
                    chk_data = json.load(f)
                for file_path, file_content in chk_data.get("files", {}).items():
                    await asyncio.to_thread(
                        os.makedirs,
                        os.path.dirname(os.path.abspath(file_path)),
                        exist_ok=True,
                    )

                    def _write(fp=file_path, fc=file_content):
                        with open(fp, "w") as tf:
                            tf.write(fc)

                    await asyncio.to_thread(_write)
                console.print(
                    f"[green]Restored file state from checkpoint {checkpoint_id} for {t_id}[/green]"
                )
            else:
                console.print(
                    f"[yellow]Checkpoint {checkpoint_id} referenced by {t_id} "
                    "not found on disk. Resetting task.[/yellow]"
                )

        await update_task_registry_row(t_id, "pending", "—")

    await flush_task_registry()

    console.print(
        "[green]Locks cleared and checkpoints restored. "
        "Handing off to execution engine...[/green]"
    )

    # Signal the caller to re-dispatch as "execute"
    return "execute"
