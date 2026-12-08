"""
executor.py — Wave Execution Engine.

Extracted from LLMOrchestrator.run() "execute" branch.

Responsibilities:
  - Drive the outer while-True wave loop via WavePlanner
  - Manage an asyncio.Queue of tasks per wave
  - Spawn and supervise worker coroutines (capped at safe_parallel)
  - Render Rich progress bar per wave
  - Propagate BudgetExhaustedException to caller for graceful shutdown
  - Trigger batch_diff_review after each wave completes

Design decision:
  The worker() inner function has been promoted to a method on
  WaveExecutor to eliminate the closure-scope lifetime issue: the
  original inner function held references to progress, queue,
  orchestrator, and budget_manager until the entire wave completed,
  preventing GC of those objects. As a method, lifetimes are explicit.

Concurrency contract:
  - max_parallel is read from memory.md Config once before the wave loop.
  - Worker count is hard-capped at min(3, max_parallel, len(wave)).
  - BudgetExhaustedException drains the queue before propagating.
  - asyncio.wait with FIRST_EXCEPTION cancels all remaining workers
    immediately on the first unhandled exception.
"""

import asyncio
import glob
import os
import re
from pathlib import Path
from typing import TYPE_CHECKING, Any

from yani_engine.core.locks import _MEMORY_MUTEX, get_registry_lock
from yani_engine.core.state import (
    ASTMemoryMapper,
    TaskRegistryState,
    OrphanRecoveryScanner,
    update_task_registry_row,
    flush_task_registry,
)
from yani_engine.core.review_ui import batch_diff_review
from yani_engine.core.config import config
from yani_engine.core.types import BudgetExhaustedException

if TYPE_CHECKING:
    from yani_engine.core.orchestrator import LLMOrchestrator


_ELLIPSIS_META_RE = re.compile(r"\$\$\$([A-Z_][A-Z0-9_]*)")
_SINGLE_META_RE = re.compile(r"\$([A-Z_][A-Z0-9_]*)")


def _render_rewrite(m_node: Any, tmpl: str, orig_bytes: bytes) -> str:
    """Render $$$VAR multi-node ellipsis and $VAR single-node metavariables."""
    def _sub_multi(match_obj: re.Match[str]) -> str:
        nodes = m_node.get_multiple_matches(match_obj.group(1))
        if not nodes:
            return ""
        start = nodes[0].range().start.index
        end = nodes[-1].range().end.index
        return orig_bytes[start:end].decode("utf-8")

    def _sub_single(match_obj: re.Match[str]) -> str:
        captured = m_node.get_match(match_obj.group(1))
        return captured.text() if captured is not None else match_obj.group(0)

    rendered = _ELLIPSIS_META_RE.sub(_sub_multi, tmpl)
    return _SINGLE_META_RE.sub(_sub_single, rendered)


class WaveExecutor:
    """
    Drives the pending-task wave execution loop.

    Instantiate once per `execute` command invocation; call
    execute_pending_waves() to run all waves to completion.
    """

    def __init__(self, orchestrator: "LLMOrchestrator") -> None:
        self._orch = orchestrator

    # ------------------------------------------------------------------
    # Public entry point
    # ------------------------------------------------------------------

    async def execute_pending_waves(self, args: list) -> None:
        """
        Full wave-loop entry point called from LLMOrchestrator.run().

        Args:
            args: Raw CLI argument list (forwarded for future flag support).
        """
        from yani_engine.core.planner import WavePlanner

        orch = self._orch

        # ----------------------------------------------------------------
        # Pre-wave: review any orphaned .tmp files from a previous run
        # ----------------------------------------------------------------
        await OrphanRecoveryScanner().run(unattended=True)
        existing_tmps = set(glob.glob(".yani/tmp/*.tmp"))
        if existing_tmps:
            print(
                f"Found {len(existing_tmps)} unreviewed files from a previous run. "
                "Starting review..."
            )
            await batch_diff_review(
                list(existing_tmps),
                journal=getattr(orch, "journal", None),
                session_id=getattr(orch, "active_session_id", None),
            )

        # ----------------------------------------------------------------
        # Read max_parallel_tasks from memory.md Config
        # ----------------------------------------------------------------
        max_parallel = 0
        try:
            async with _MEMORY_MUTEX:
                async with get_registry_lock():
                    with open("memory.md", "r", encoding="utf-8") as f:
                        mem_content = f.read()
            config_start, config_end = ASTMemoryMapper.locate_heading_block(
                mem_content, "##", "Config"
            )
            if config_start != -1:
                for line in mem_content.splitlines()[config_start:config_end]:
                    if "- max_parallel_tasks:" in line:
                        max_parallel = int(line.split(":")[1].strip())
        except Exception:
            pass

        wave_index = 0
        planner = WavePlanner(
            start_at_index=config.start_at_index,
            mcp_sessions=orch.mcp_sessions,
        )

        # ----------------------------------------------------------------
        # Main wave loop
        # ----------------------------------------------------------------
        while True:
            waves = await planner.get_pending_waves()
            if not waves:
                if wave_index == 0:
                    print("No pending tasks to execute.")
                    # Detect ghosted tasks from a manual kill
                    state = TaskRegistryState()
                    tasks_dict = await state.load_tasks()
                    stuck = [
                        t_id
                        for t_id, t in tasks_dict.items()
                        if t["status"] in ["in_progress", "interrupted"]
                    ]
                    if stuck:
                        print(
                            f"⚠ Found tasks stuck in 'in_progress' from a previous aborted run: "
                            f"{', '.join(stuck)}"
                        )
                        print("Run '/yani-engine resume' to safely clear the locks and execute them.")
                break

            wave = waves[0]
            wave_index += 1
            wave_i = wave_index - 1

            if (
                len(wave) == 1
                and wave[0].get("wave_type") == "mechanical_rewrite"
            ):
                spec = wave[0]
                print(f"Starting mechanical_rewrite wave {wave_index}...")
                await self.execute_mechanical_rewrite_wave(
                    pattern=spec["pattern"],
                    rewrite=spec["rewrite"],
                    files=spec.get("files", []),
                    worktree_path=spec.get("worktree_path"),
                    language=spec.get("language", "python"),
                )
                if hasattr(orch, "compact_at_wave_boundary"):
                    await orch.compact_at_wave_boundary(wave_index=wave_index)
                continue

            from yani_engine.core.orchestrator import WaveInputCeilingError

            sub_waves: list[list] = [wave]
            if hasattr(orch, "build_fresh_wave_context"):
                try:
                    await orch.build_fresh_wave_context(wave_index=wave_index, tasks=wave)
                except WaveInputCeilingError:
                    sub_waves = planner.decompose_over_ceiling_wave(wave)
                    for sub_wave in sub_waves:
                        await orch.build_fresh_wave_context(wave_index=wave_index, tasks=sub_wave)

            for sub_wave in sub_waves:
                print(f"Starting execution wave {wave_index} with {len(sub_wave)} tasks...")
                before_tmps = set(glob.glob(".yani/tmp/*.tmp"))

                try:
                    await self._run_wave(sub_wave, wave_i, len(waves), max_parallel)
                except BudgetExhaustedException:
                    await orch._graceful_shutdown()
                    return

                after_tmps = set(glob.glob(".yani/tmp/*.tmp"))
                wave_tmps = list(after_tmps - before_tmps)
                if wave_tmps:
                    await batch_diff_review(
                        wave_tmps,
                        journal=getattr(orch, "journal", None),
                        session_id=getattr(orch, "active_session_id", None),
                    )
            if hasattr(orch, "compact_at_wave_boundary"):
                await orch.compact_at_wave_boundary(wave_index=wave_index)

    async def execute_mechanical_rewrite_wave(
        self,
        *,
        pattern: str,
        rewrite: str,
        files: list[str],
        worktree_path: Path | str | None = None,
        language: str = "python",
    ) -> dict[str, Any]:
        """Execute a mechanical_rewrite wave via ast-grep-py with 0 LLM tokens."""
        from ast_grep_py import SgRoot

        root = (Path(worktree_path) if worktree_path is not None else Path.cwd()).resolve()
        modified_files: list[str] = []
        pre_sources: dict[str, str] = {}
        post_sources: dict[str, str] = {}

        for rel in files:
            fpath = (root / rel).resolve()
            if not fpath.is_relative_to(root) or not fpath.is_file():
                continue
            orig = fpath.read_text(encoding="utf-8")
            orig_bytes = orig.encode("utf-8")
            sg = SgRoot(orig, language)
            node_root = sg.root()
            matches = node_root.find_all(pattern=pattern)
            if not matches:
                continue

            edits = [m.replace(_render_rewrite(m, rewrite, orig_bytes)) for m in matches]
            new_src = node_root.commit_edits(edits)
            if new_src != orig:
                pre_sources[rel] = orig
                post_sources[rel] = new_src
                modified_files.append(rel)

        orch = self._orch
        if modified_files:
            lsp_active = bool(getattr(orch, "lsp_enabled", False)) or (
                "mcp_language_server" in (getattr(orch, "mcp_sessions", {}) or {})
            )
            if lsp_active:
                from yani_engine.core.task_executor import (
                    _compute_import_dependents,
                    run_scoped_diagnostics_sweep,
                )

                try:
                    for rel in modified_files:
                        (root / rel).write_text(post_sources[rel], encoding="utf-8")
                    edited_set = set(modified_files)
                    direct_deps, transitive_deps = _compute_import_dependents(edited_set, root)
                    has_err, digest = await run_scoped_diagnostics_sweep(
                        orch,
                        edited_files=edited_set,
                        direct_dependents=direct_deps,
                        transitive_dependents=transitive_deps,
                        pre_sources=pre_sources,
                        post_sources=post_sources,
                        lsp_enabled=True,
                    )
                    if has_err:
                        raise RuntimeError(f"Mechanical rewrite diagnostics failed:\n{digest}")
                finally:
                    for rel, orig in pre_sources.items():
                        (root / rel).write_text(orig, encoding="utf-8")

            tmp_dir = root / ".yani" / "tmp"
            tmp_dir.mkdir(parents=True, exist_ok=True)
            staged_paths: list[str] = []
            for rel in modified_files:
                tmp_file = tmp_dir / (rel.replace("/", "__") + ".tmp")
                tmp_file.write_text(post_sources[rel], encoding="utf-8")
                staged_paths.append(str(tmp_file))
            await batch_diff_review(
                staged_paths,
                journal=getattr(orch, "journal", None),
                session_id=getattr(orch, "active_session_id", None),
            )

        return {
            "wave_type": "mechanical_rewrite",
            "llm_tokens": 0,
            "modified_files": modified_files,
        }

    # ------------------------------------------------------------------
    # Internal: run a single wave under a Rich progress bar
    # ------------------------------------------------------------------

    async def _run_wave(
        self,
        wave: list,
        wave_i: int,
        total_waves: int,
        max_parallel: int,
    ) -> None:
        """
        Dispatches all tasks in a single wave through a bounded worker pool.
        Raises BudgetExhaustedException if budget is hit mid-wave.
        """
        from rich.progress import (
            Progress,
            SpinnerColumn,
            TextColumn,
            BarColumn,
            TaskProgressColumn,
        )
        from rich.console import Console

        with Progress(
            SpinnerColumn(),
            TextColumn("[progress.description]{task.description}"),
            BarColumn(),
            TaskProgressColumn(),
            console=Console(force_terminal=True),
        ) as progress:
            wave_task = progress.add_task(
                f"[cyan]Executing Wave {wave_i + 1}/{total_waves}...",
                total=len(wave),
            )

            queue: asyncio.Queue = asyncio.Queue()
            for t in wave:
                queue.put_nowait(t)

            safe_parallel = 3 if max_parallel <= 0 else max_parallel
            num_workers = min(safe_parallel, len(wave))

            from yani_engine.core.telemetry import trace_span

            async with trace_span(
                "wave.execute",
                {
                    "wave.index": wave_i + 1,
                    "wave.total": total_waves,
                    "wave.task_count": len(wave),
                    "wave.workers": num_workers,
                },
            ):
                workers = [
                    asyncio.create_task(
                        self._worker(f"w{i}", queue, progress, wave_task)
                    )
                    for i in range(num_workers)
                ]
                done, pending = await asyncio.wait(workers, return_when=asyncio.FIRST_EXCEPTION)

                for p in pending:
                    p.cancel()

                for d in done:
                    exc = d.exception()
                    if exc is not None:
                        raise exc

    # ------------------------------------------------------------------
    # Internal: single worker coroutine (previously a closure)
    # ------------------------------------------------------------------

    async def _worker(
        self,
        worker_id: str,
        queue: asyncio.Queue,
        progress,
        wave_task,
    ) -> None:
        """
        Drains the queue, executing one task at a time.

        Raises BudgetExhaustedException to terminate all sibling workers
        via asyncio.wait(FIRST_EXCEPTION).
        """
        from yani_engine.core.telemetry import trace_span

        orch = self._orch

        while True:
            try:
                t = queue.get_nowait()
            except asyncio.QueueEmpty:
                break

            task_id: str = t["id"]
            task_title: str = t.get("title", "")

            try:
                orch.budget_manager.check_and_harvest()
            except BudgetExhaustedException:
                queue.task_done()
                # Drain queue so other workers exit cleanly
                while not queue.empty():
                    queue.get_nowait()
                    queue.task_done()
                raise

            progress.console.print(
                f"  [bold yellow]🔄 [IN_PROGRESS][/bold yellow] "
                f"[cyan]{task_id}[/cyan]: {task_title}"
            )

            async with trace_span(
                "wave.worker_task",
                {
                    "worker.id": worker_id,
                    "task.id": task_id,
                    "task.title": task_title,
                    "sandbox.mode": getattr(orch, "sandbox_mode", "native"),
                },
            ) as task_span:
                try:
                    from yani_engine.core.task_executor import TaskExecutor

                    await TaskExecutor(orch).execute_task(task_id, task_title, worker_id=worker_id)
                    if task_span.is_recording():
                        task_span.set_attribute("task.status", "awaiting_review")
                    progress.console.print(
                        f"  [bold green]✅ [AWAITING_REVIEW][/bold green] "
                        f"[cyan]{task_id}[/cyan]: {task_title}"
                    )
                except BudgetExhaustedException:
                    if task_span.is_recording():
                        task_span.set_attribute("task.status", "interrupted")
                    progress.console.print(
                        f"  [bold magenta]⏸ [INTERRUPTED][/bold magenta] "
                        f"[cyan]{task_id}[/cyan]: Budget exhausted"
                    )
                    while not queue.empty():
                        queue.get_nowait()
                        queue.task_done()
                    raise
                except Exception as e:
                    if task_span.is_recording():
                        task_span.set_attribute("task.status", "error")
                    progress.console.print(
                        f"  [bold red]❌ [ERROR][/bold red] [cyan]{task_id}[/cyan]: {e}"
                    )
                    await update_task_registry_row(task_id, "error")
                    await flush_task_registry()
                finally:
                    progress.advance(wave_task)
                    queue.task_done()
                    await flush_task_registry()

        # Per-worker sandbox teardown (runs once after the task loop exits)
        sandbox_mode = getattr(orch, "sandbox_mode", "native")
        if sandbox_mode not in ["native"] and not sandbox_mode.startswith("compose:"):
            from yani_engine.core.sandbox import _teardown_warm_sandbox
            await _teardown_warm_sandbox(worker_id)
