"""
llm_handlers.py — LLM Bootstrapping Command Handlers (start, iterate).

Extracted from LLMOrchestrator.run() branches for 'start' and 'iterate'.

Responsibilities:
  - 'start': Initialize memory.md from template, then run the planning
    agent loop to populate Project Goal and Task Registry.
  - 'iterate': Validate prompt length, optionally enrich with Context7,
    then dispatch a bounded LLM loop to generate new task batches.

Dependency injection:
  Both handlers receive `orchestrator: LLMOrchestrator` which provides:
    - provider (for create_chat_session)
    - model (set by run() preamble before dispatch)
    - plugin_root (for template resolution)
    - _get_tools_for_command, _get_system_instructions, _run_with_tools
    - mcp_sessions (for context7 enrichment)
    - budget_manager

Token clamping:
  iterate hard-caps at max_iterations=30 and at most 5 tasks per batch.
  This matches the original inline constraint in LLMOrchestrator.run().
"""

from __future__ import annotations

import asyncio
import glob
import os
from pathlib import Path
from typing import TYPE_CHECKING

from yani_engine.core.locks import _MEMORY_MUTEX, get_registry_lock
from yani_engine.core.mcp_policy import McpPolicyGuard, SpanBudgetClass
from yani_engine.core.review_ui import batch_diff_review
from yani_engine.core.telemetry import get_logger, trace_span

if TYPE_CHECKING:
    from yani_engine.core.orchestrator import LLMOrchestrator


def _find_probe_python_file(repo_root: Path) -> str | None:
    """Return a valid relative Python file path for LSP warmup, or None if none exists."""
    for candidate in repo_root.rglob("*.py"):
        try:
            rel = candidate.relative_to(repo_root).as_posix()
        except ValueError:
            continue
        if not rel.startswith((".git/", ".venv/", "venv/", "__pycache__/", ".yani/")):
            return rel
    return None


async def warmup_plane_b(orchestrator: LLMOrchestrator) -> dict[str, object]:
    """Warm up CodeGraph + LSP concurrently under SpanBudgetClass.WARMUP (60000ms)."""
    warmup_ms = 60000
    guard = getattr(orchestrator, "mcp_policy_guard", None)
    if guard is None:
        try:
            guard = McpPolicyGuard.from_repo(Path.cwd())
        except (OSError, ValueError, PermissionError, RuntimeError):
            guard = None
    if guard is not None and hasattr(guard, "_span_budgets_ms"):
        warmup_ms = int(guard._span_budgets_ms.get(SpanBudgetClass.WARMUP.value, 60000))
    timeout_s = warmup_ms / 1000.0
    logger = get_logger("plane_b.warmup")
    warmed: list[str] = []

    async def _probe_codegraph() -> str | None:
        try:
            if guard is not None:
                guard.authorize_call("codegraph", "codegraph_status", {})
            await asyncio.wait_for(
                sessions["codegraph"].call_tool("codegraph_status", arguments={}),
                timeout=timeout_s,
            )
            return "codegraph"
        except (OSError, TimeoutError, RuntimeError, PermissionError, ValueError) as exc:
            logger.warning("CodeGraph warmup failed", error=str(exc))
            return None

    async def _probe_lsp() -> str | None:
        probe_file = _find_probe_python_file(Path.cwd())
        if not probe_file:
            logger.warning("LSP warmup skipped: no Python probe file found")
            return None
        try:
            args = {"filePath": probe_file}
            if guard is not None:
                guard.authorize_call("mcp_language_server", "diagnostics", args)
            await asyncio.wait_for(
                sessions["mcp_language_server"].call_tool("diagnostics", arguments=args),
                timeout=timeout_s,
            )
            return "mcp_language_server"
        except (OSError, TimeoutError, RuntimeError, PermissionError, ValueError) as exc:
            logger.warning("LSP warmup failed", file=probe_file, error=str(exc))
            return None

    async with trace_span(
        "plane_b.warmup",
        {"mcp.span_budget_class": SpanBudgetClass.WARMUP.value, "mcp.timeout_ms": warmup_ms},
    ):
        sessions = getattr(orchestrator, "mcp_sessions", {}) or {}
        tasks = []
        if "codegraph" in sessions:
            tasks.append(_probe_codegraph())
        if "mcp_language_server" in sessions:
            tasks.append(_probe_lsp())
        if tasks:
            results = await asyncio.gather(*tasks)
            warmed.extend(r for r in results if r is not None)

    return {
        "warmed": warmed,
        "span_budget_class": SpanBudgetClass.WARMUP.value,
        "timeout_ms": warmup_ms,
    }


async def handle_start(orchestrator: "LLMOrchestrator", args: list) -> None:
    """
    Bootstraps memory.md from the project template, then runs the
    planning agent loop to set the Project Goal and Task Registry.

    Expects orchestrator.model to be set by run() preamble (heavy tier).
    """
    from datetime import datetime

    from rich.console import Console

    if os.path.exists("memory.md"):
        print("Error: memory.md already exists. Run /yani-engine:resume to continue.")
        return

    print("Bootstrapping native memory.md state machine...")
    await warmup_plane_b(orchestrator)
    template_path = os.path.join(orchestrator.plugin_root, "templates", "memory-template.md")

    try:
        with open(template_path, "r", encoding="utf-8") as f:
            init_content = f.read()

        init_content = init_content.replace("{{DATE}}", datetime.utcnow().strftime("%Y-%m-%d"))
        init_content = init_content.replace("{{PROJECT_GOAL}}", "Pending LLM analysis...")
        init_content = init_content.replace("{{SCOPE_ITEMS}}", "- Pending LLM analysis...")

        async with _MEMORY_MUTEX:
            async with get_registry_lock():
                with open("memory.md", "w", encoding="utf-8") as f:
                    f.write(init_content)
    except Exception as e:
        print(f"CRITICAL: Failed to bootstrap memory.md: {e}")
        return

    sys_inst = await orchestrator.prompt_builder._get_system_instructions("start")
    orchestrator.chat_session = await orchestrator.provider.create_chat_session(
        model_name=orchestrator.model,
        tools=orchestrator._get_tools_for_command("start"),
        system_instruction=sys_inst,
        session_role="brain",
    )

    payload = (
        f"USER DIRECTIVE: Execute the `start` command with arguments {args}. "
        "Follow your COMMAND SPECIFIC INSTRUCTIONS strictly."
    )

    console = Console()
    with console.status("[bold cyan]Running start agent...", spinner="dots") as status:
        try:
            response = await orchestrator.agent_runner._run_with_tools(
                orchestrator.chat_session, payload, orchestrator.provider, status=status
            )
        except Exception as e:
            print(f"\n[bold red]Agent execution aborted: {e}[/bold red]")
            return

    # Review any diff-gate orphans generated during start
    existing_tmps = set(glob.glob(".yani/tmp/*.tmp"))
    if existing_tmps:
        print(f"\nFound {len(existing_tmps)} unreviewed files from initialization. Starting review...")
        await batch_diff_review(list(existing_tmps))

    final_text = getattr(response, "text", "") if hasattr(response, "text") else str(response)
    print(final_text)


async def handle_iterate(orchestrator: "LLMOrchestrator", args: list) -> None:
    """
    Validates the prompt, optionally enriches context via Context7,
    and dispatches a bounded LLM loop to generate a new task batch.

    Token clamping: max_iterations=30, at most 5 tasks per call.
    Expects orchestrator.model to be set by run() preamble (heavy tier).
    """
    from rich.console import Console

    enrich_flag = any(
        arg.startswith("--enrich") and "true" in arg.lower() for arg in args
    )
    prompt_text = " ".join([a for a in args if not a.startswith("--enrich")]).strip()

    if len(prompt_text) < 20:
        print(
            "Error: /yani-engine iterate requires a detailed prompt (min 20 chars). "
            "Vague prompts cause hallucinated task loops."
        )
        return

    from yani_engine.core.config import config

    sys_inst = await orchestrator.prompt_builder._get_system_instructions("iterate")
    orchestrator.chat_session = await orchestrator.provider.create_chat_session(
        model_name=getattr(orchestrator, "model", None) or config.model or config.model_heavy,
        tools=orchestrator._get_tools_for_command("iterate"),
        system_instruction=sys_inst,
        session_role="brain",
    )

    enrich_context = ""
    if enrich_flag and "context7" in orchestrator.mcp_sessions:
        enrich_context = (
            "\n# ENRICHED CONTEXT\n"
            + await orchestrator.mcp_sessions["context7"].call_tool(
                "query-docs", arguments={"query": prompt_text}
            )
        )

    payload = (
        f"USER DIRECTIVE: Execute the `iterate` command with the following instruction: "
        f"{prompt_text}\n{enrich_context}\n\n"
        "STRICT LIMIT: You may call `register_task_batch` at most ONE time, "
        "and you may schedule at most 5 tasks total for this iteration."
    )

    console = Console()
    with console.status("[bold cyan]Running iterate agent...", spinner="dots") as status:
        try:
            response = await orchestrator.agent_runner._run_with_tools(
                orchestrator.chat_session,
                payload,
                orchestrator.provider,
                status=status,
                max_iterations=30,
            )
        except Exception as e:
            print(f"\n[bold red]Agent execution aborted: {e}[/bold red]")
            return

    final_text = getattr(response, "text", "") if hasattr(response, "text") else str(response)
    print(final_text)
