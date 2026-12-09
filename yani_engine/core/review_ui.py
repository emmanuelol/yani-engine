"""
review_ui.py — Stateless Diff-Gate UI module.

Extracted from LLMOrchestrator.batch_diff_review to decouple terminal
rendering, VS Code subprocess orchestration, and user prompt logic from
the core execution engine.

I/O contract: synchronous file operations (open, shutil, os.remove) are
preserved verbatim from the original. asyncio.to_thread() wrapping is
deferred to Phase 2 (async I/O hardening) to prevent untraceable
regressions during structural extraction.
"""

import asyncio
import datetime
import difflib
import logging
import os
import re
import shutil
import subprocess
import sys
import urllib.parse
from pathlib import Path
from typing import Any

from yani_engine.core.config import config
from yani_engine.core.locks import _MEMORY_MUTEX, get_registry_lock
from yani_engine.core.state import (
    ASTMemoryMapper,
    CheckpointManager,
    OrphanRecoveryScanner,
    TaskRegistryState,
    flush_task_registry,
    split_markdown_cells,
    update_task_registry_row,
)

logger = logging.getLogger(__name__)


async def batch_diff_review(
    wave_tmp_files: list,
    *,
    journal=None,
    session_id: str | None = None,
):
    """
    Stateless async function that drives the diff-gate UI.

    Renders diffs in VS Code (when available and verbose) and in the
    terminal, prompts the user for approval, then atomically applies or
    rolls back each file in wave_tmp_files.

    Args:
        wave_tmp_files: List of absolute/relative .tmp paths staged for
                        review, typically produced by a completed wave.
    """
    if not wave_tmp_files:
        return

    has_code = shutil.which("code") is not None

    # ------------------------------------------------------------------ #
    # Phase A: VS Code GUI diff (only when -v flag is set and code exists) #
    # ------------------------------------------------------------------ #
    if config.verbose and has_code:
        print("Opening proposed changes in VS Code for review...", file=sys.stderr)

        # Read memory.md once to build a target->task_id mapping
        task_mapping = {}
        if os.path.exists("memory.md"):
            async with _MEMORY_MUTEX:
                async with get_registry_lock():
                    with open("memory.md", "r", encoding="utf-8") as f:
                        for line in f:
                            if line.strip().startswith("|") and "---" not in line and "Timestamp" not in line:
                                parts = split_markdown_cells(line)
                                if len(parts) >= 5 and parts[4] == "planned":
                                    task_id, target = parts[1], parts[2]
                                    task_mapping[target] = task_id

        for tmp_path in wave_tmp_files:
            basename = os.path.basename(tmp_path)
            actual_filename = basename.split("_", 1)[1] if "_" in basename else basename
            actual_filename = actual_filename.replace(".tmp", "").replace("__", "/")

            # Deterministic rollback lookup (no glob wildcards -- Fix 2A)
            rollback_path = None
            task_id = task_mapping.get(actual_filename)
            if task_id:
                encoded_path = actual_filename.replace("/", "__").replace(":", "__colon__")
                possible_rollback = os.path.join(".yani", "rollbacks", task_id, encoded_path)
                if os.path.exists(possible_rollback):
                    rollback_path = possible_rollback

            if rollback_path and os.path.exists(rollback_path):
                vscode_args = ["code", "--wait", "--diff", rollback_path, tmp_path]
            else:
                vscode_args = ["code", "--wait", "--diff", os.devnull, tmp_path]

            print(f"Opening diff in VS Code: {' '.join(vscode_args)}")
            await asyncio.to_thread(subprocess.run, vscode_args, check=False)

    # ------------------------------------------------------------------ #
    # Phase B: Terminal unified-diff (always shown as fallback)           #
    # ------------------------------------------------------------------ #
    from rich.console import Console
    from rich.syntax import Syntax

    console_diff = Console()
    for tmp_path in wave_tmp_files:
        basename = os.path.basename(tmp_path)
        actual_filename = basename.split("_", 1)[1] if "_" in basename else basename
        actual_filename = actual_filename.replace(".tmp", "").replace("__", "/")

        original_text = ""
        rollback_path = None
        task_id = None

        # Deterministic rollback lookup per file (no glob wildcards -- Fix 2B)
        if os.path.exists("memory.md"):
            async with _MEMORY_MUTEX:
                async with get_registry_lock():
                    with open("memory.md", "r", encoding="utf-8") as mem:
                        for line in mem:
                            if line.strip().startswith("|") and "---" not in line and "Timestamp" not in line:
                                parts = split_markdown_cells(line)
                                if (
                                    len(parts) >= 5
                                    and parts[4] == "planned"
                                    and parts[2] == actual_filename
                                ):
                                    task_id = parts[1]
                                    break

        if task_id:
            encoded_path = actual_filename.replace("/", "__").replace(":", "__colon__")
            possible_rollback = os.path.join(".yani", "rollbacks", task_id, encoded_path)
            if os.path.exists(possible_rollback):
                rollback_path = possible_rollback

        if rollback_path and os.path.exists(rollback_path):
            with open(rollback_path, "r") as f:
                original_text = f.read()

        with open(tmp_path, "r") as f:
            new_text = f.read()

        rendered_difft = False
        difft_bin = shutil.which("difft")
        if difft_bin and original_text != new_text:
            left_path = rollback_path if (rollback_path and os.path.exists(rollback_path)) else os.devnull
            try:
                res = await asyncio.to_thread(
                    subprocess.run,
                    [difft_bin, "--display=inline", "--color=always", left_path, tmp_path],
                    capture_output=True,
                    text=True,
                    timeout=10,
                    check=False,
                )
                if res.returncode == 0 and res.stdout.strip():
                    from rich.text import Text

                    console_diff.print(f"\n[bold cyan]Diff for {actual_filename}:[/bold cyan]")
                    console_diff.print(Text.from_ansi(res.stdout))
                    rendered_difft = True
            except (OSError, subprocess.SubprocessError) as exc:
                logger.debug("difft fallback to unified_diff: %s", exc)
                rendered_difft = False

        if not rendered_difft:
            diff = list(
                difflib.unified_diff(
                    original_text.splitlines(keepends=True),
                    new_text.splitlines(keepends=True),
                    fromfile=f"a/{actual_filename}",
                    tofile=f"b/{actual_filename}",
                )
            )
            if diff:
                diff_text = "".join(diff)
                syntax = Syntax(diff_text, "diff", theme="monokai")
                console_diff.print(f"\n[bold cyan]Diff for {actual_filename}:[/bold cyan]")
                console_diff.print(syntax)

    # ------------------------------------------------------------------ #
    # Phase C: User approval prompt                                        #
    # ------------------------------------------------------------------ #
    from rich.prompt import Prompt

    console = Console()
    if config.verbose:
        if journal is not None and session_id:
            journal.enqueue_event(session_id, "heartbeat", {"phase": "diff_review"}, critical=False)
        choice = await asyncio.to_thread(
            Prompt.ask,
            "Approve wave changes? [Y(all)/N(none)/S(select)]",
            choices=["Y", "N", "S"],
            default="Y",
        )
        if journal is not None and session_id:
            journal.enqueue_event(session_id, "heartbeat", {"phase": "diff_review"}, critical=False)
    else:
        console.print("[green]Auto-approving wave changes (run with -v to review)[/green]")
        choice = "Y"

    rejected_files: set = set()
    if choice == "S":
        sel = await asyncio.to_thread(
            Prompt.ask, "Enter filenames to reject (comma separated)"
        )
        rejected_files = {s.strip() for s in sel.split(",") if s.strip()}
    elif choice == "N":
        rejected_files = {os.path.basename(f) for f in wave_tmp_files}

    # ------------------------------------------------------------------ #
    # Phase D: Atomic apply or rollback per file                          #
    # ------------------------------------------------------------------ #
    _state = TaskRegistryState()  # instantiated for registry side-effects
    for tmp_path in wave_tmp_files:
        basename = os.path.basename(tmp_path)
        uuid_match = re.match(r"^[0-9a-f]{32}_(.+)$", basename)
        actual_filename = uuid_match.group(1) if uuid_match else basename
        actual_filename = actual_filename.replace(".tmp", "").replace("__", "/")

        target_path = actual_filename
        task_id = None
        try:
            async with _MEMORY_MUTEX:
                async with get_registry_lock():
                    with open("memory.md", "r", encoding="utf-8") as f:
                        content = f.read()
            start_idx, end_idx = ASTMemoryMapper.locate_heading_block(
                content, "##", "Change Log"
            )
            if start_idx != -1:
                for line in content.splitlines()[start_idx + 1 : end_idx]:
                    if line.strip().startswith("|") and "---" not in line and "Timestamp" not in line:
                        parts = split_markdown_cells(line)
                        if (
                            len(parts) >= 5
                            and parts[4].strip() == "planned"
                            and parts[2].strip() == actual_filename
                        ):
                            target_path = parts[2].strip()
                            task_id = parts[1].strip()
                            break
        except Exception:
            pass

        if actual_filename in rejected_files or basename in rejected_files:
            # Rejection path: remove tmp and restore from rollback (Fix 2C)
            # All mutating I/O wrapped in to_thread() to avoid blocking event loop.
            if os.path.exists(tmp_path):
                await asyncio.to_thread(os.remove, tmp_path)

            encoded_path = actual_filename.replace("/", "__").replace(":", "__colon__")
            possible_rollback = (
                os.path.join(".yani", "rollbacks", task_id, encoded_path)
                if task_id
                else None
            )

            if possible_rollback and os.path.exists(possible_rollback):
                await asyncio.to_thread(shutil.copy2, possible_rollback, target_path)
                console.print(
                    f"[yellow]Rejected and rolled back changes for {actual_filename}[/yellow]"
                )
            elif os.path.exists(target_path):
                # Newly created file -- no rollback exists, safe to delete
                await asyncio.to_thread(os.remove, target_path)
                console.print(
                    f"[yellow]Rejected new file creation, deleted {actual_filename}[/yellow]"
                )

            if task_id:
                await update_task_registry_row(task_id, "pending")
                await flush_task_registry()
        else:
            # Approval path: atomic rename from .tmp to target
            if os.path.exists(tmp_path):
                await asyncio.to_thread(
                    os.makedirs,
                    os.path.dirname(os.path.abspath(target_path)),
                    exist_ok=True,
                )
                await CheckpointManager().atomic_rename_to_target(tmp_path, target_path)

            console.print(f"[green]Approved changes for {actual_filename}[/green]")
            if task_id:
                await update_task_registry_row(task_id, "completed")
                await flush_task_registry()
                await CheckpointManager().log_applied_change(
                    target_path,
                    {
                        "Task ID": task_id,
                        "Timestamp": datetime.datetime.now().isoformat(),
                    },
                )

    if rejected_files:
        await OrphanRecoveryScanner().run(True)


def encode_rollback_key(rel_path: str) -> str:
    """Collision-free rollback filename encoding (`a/b.py` != `a__b.py`)."""
    norm = rel_path.replace("\\", "/").removeprefix("./")
    return urllib.parse.quote(norm, safe="")


def _atomic_write_bytes_sync(target: Path, data: bytes) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = target.with_name(f".{target.name}.tmp.{os.getpid()}")
    with open(tmp_path, "wb") as handle:
        handle.write(data)
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(tmp_path, target)


def compute_file_diff(original_text: str, new_text: str, rel_path: str) -> str:
    """Render deterministic unified diff for headless Diff-Gate inspection."""
    if original_text == new_text:
        return ""
    diff = difflib.unified_diff(
        original_text.splitlines(keepends=True),
        new_text.splitlines(keepends=True),
        fromfile=f"a/{rel_path}",
        tofile=f"b/{rel_path}",
    )
    return "".join(diff)


async def run_headless_diff_gate(
    workspace: Path,
    target_file: str,
    new_content: str,
    *,
    approved: bool = True,
    max_diff_chars: int = 800,
) -> dict[str, Any]:
    """Stage `.tmp`, inspect diff, and atomically apply or roll back without terminal UI."""
    ws = workspace.resolve()
    rel_norm = target_file.replace("\\", "/").removeprefix("./")
    resolved_target = (ws / rel_norm).resolve()
    if not resolved_target.is_relative_to(ws):
        raise PermissionError(f"Forbidden: target_file escapes workspace: {target_file}")

    existed = resolved_target.exists()
    orig_bytes = await asyncio.to_thread(resolved_target.read_bytes) if existed else b""
    orig_text = orig_bytes.decode("utf-8", errors="replace") if existed else ""
    diff_text = compute_file_diff(orig_text, new_content, rel_norm)

    key = encode_rollback_key(rel_norm)
    tmp_file = ws / ".yani" / "tmp" / f"{key}.tmp"
    await asyncio.to_thread(_atomic_write_bytes_sync, tmp_file, new_content.encode("utf-8"))

    if not approved:
        if tmp_file.exists():
            await asyncio.to_thread(tmp_file.unlink)
        return {
            "approved": False,
            "blocked": True,
            "diff": diff_text[:max_diff_chars],
            "rollback_path": None,
        }

    rollback_path: str | None = None
    if existed:
        rb_file = ws / ".yani" / "rollbacks" / "mcp" / key
        await asyncio.to_thread(_atomic_write_bytes_sync, rb_file, orig_bytes)
        rollback_path = str(rb_file)

    await asyncio.to_thread(_atomic_write_bytes_sync, resolved_target, new_content.encode("utf-8"))
    if tmp_file.exists():
        await asyncio.to_thread(tmp_file.unlink)

    return {
        "approved": True,
        "blocked": False,
        "diff": diff_text[:max_diff_chars],
        "rollback_path": rollback_path,
    }
