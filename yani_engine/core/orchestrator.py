import asyncio
import hashlib
import os
import signal
import socket
import subprocess
import sys
from dotenv import load_dotenv
import argparse
import subprocess
import shlex
import re
from contextlib import AsyncExitStack
import shutil
import difflib


from yani_engine.core.locks import _MEMORY_MUTEX, _REGISTRY_LOCK, get_registry_lock
from yani_engine.core.sandbox import execute_bash, _ensure_warm_sandbox, _teardown_warm_sandbox, run_rtk
from yani_engine.core.state import (
    append_handoff_summary, append_session_log_row,
    get_registry_lock, ASTMemoryMapper, 
    update_task_registry_row, CheckpointManager, OrphanRecoveryScanner, 
    TaskRegistryState, read_file, write_file_with_review,
    read_code_block, record_knowledge, register_task_batch,
    flush_task_registry
)
from yani_engine.core.planner import WavePlanner
from yani_engine.core.llm_provider import AbstractLLMProvider

from yani_engine.core.config import config
from yani_engine.core.archiver import archive_stale_sessions


from yani_engine.core.types import (
    BudgetExhaustedException,
    DependencyGraphError,
    UpdateTaskStatusPayload,
    TaskBatchItem,
    TaskBatchPayload,
)


class WaveInputCeilingError(BudgetExhaustedException):
    """Raised when projected wave input exceeds task_input_ceiling_tokens (fail-closed)."""
    pass


def _load_task_input_ceiling_tokens() -> int:
    import logging
    import tomllib
    from pathlib import Path

    for candidate in (
        Path.cwd() / "policies" / "yani-safety.toml",
        Path(__file__).resolve().parent.parent.parent / "policies" / "yani-safety.toml",
    ):
        if candidate.is_file():
            try:
                data = tomllib.loads(candidate.read_text(encoding="utf-8"))
                val = data.get("plane_t", {}).get("task_input_ceiling_tokens")
                if isinstance(val, int) and val > 0:
                    return val
            except (OSError, tomllib.TOMLDecodeError) as exc:
                logging.getLogger(__name__).warning("Failed to parse %s: %s", candidate, exc)
    return 48000


class PlanValidator:
    pass

class BudgetManager:
    def __init__(self, config_text: str):
        self.estimated_tokens = 0
        self.budget_limit = 5000000
        self.threshold_pct = 80
        
        for line in config_text.splitlines():
            line = line.strip()
            if line.startswith("- budget_limit:"):
                try: self.budget_limit = int(line.split(":")[1].strip())
                except ValueError: pass
            elif line.startswith("- budget_threshold_pct:"):
                try: self.threshold_pct = int(line.split(":")[1].strip())
                except ValueError: pass
                
        self.shutdown_threshold = int(self.budget_limit * (self.threshold_pct / 100.0))
                    
    def add_tokens(self, count: int):
        self.estimated_tokens += count if isinstance(count, int) else 0
        
    def check_and_harvest(self):
        if self.estimated_tokens >= self.shutdown_threshold:
            raise BudgetExhaustedException(f"Budget exhausted: {self.estimated_tokens} >= {self.shutdown_threshold}")

class LLMOrchestrator:
    def __init__(self, **kwargs):
        # FIX: Add an extra ".." to correctly resolve the repository root
        self.plugin_root = kwargs.get("plugin_dir", os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..")))
        self.exit_stack = AsyncExitStack()
        self.mcp_sessions = {}
        self.mcp_locks = {}
        self._shutdown_lock = asyncio.Lock()
        self._signal_tasks: set[asyncio.Task] = set()

        # Inject providers securely from the app config
        self.providers = config.providers

        # Determine the primary provider for backwards compatibility in tools
        self.provider = self.providers.get("cloud", list(self.providers.values())[0])

        self.local_tools = [read_file, read_code_block, write_file_with_review, execute_bash, update_task_registry_row, run_rtk, register_task_batch, record_knowledge]
        self.gemini_tools = list(self.local_tools)
        try:
            with open("memory.md", "r", encoding="utf-8") as f:
                self.budget_manager = BudgetManager(f.read())
        except Exception:
            self.budget_manager = BudgetManager("")

        if config.budget_limit is not None:
            self.budget_manager.budget_limit = config.budget_limit
            self.budget_manager.shutdown_threshold = int(self.budget_manager.budget_limit * (self.budget_manager.threshold_pct / 100.0))
        if config.budget_threshold_pct is not None:
            self.budget_manager.threshold_pct = config.budget_threshold_pct
            self.budget_manager.shutdown_threshold = int(self.budget_manager.budget_limit * (self.budget_manager.threshold_pct / 100.0))

        if "budget_limit" in kwargs:
            self.budget_manager.budget_limit = kwargs["budget_limit"]
            self.budget_manager.shutdown_threshold = int(self.budget_manager.budget_limit * (self.budget_manager.threshold_pct / 100.0))

        from yani_engine.core.agent_loop import AgentRunner
        from yani_engine.core.journal import AsyncSessionJournal
        from yani_engine.core.prompt_builder import PromptBuilder
        self.journal = AsyncSessionJournal(
            os.getcwd(),
            enabled=getattr(config, "journal_enabled", True),
            max_blob_mb=getattr(config, "journal_max_blob_mb", 50),
        )
        self.active_session_id: str | None = None
        self.agent_runner = AgentRunner(self)
        self.prompt_builder = PromptBuilder(self)


    # Dynamic tool filtering per command to reduce token consumption
    COMMAND_TOOL_WHITELIST = {
        # ADDED: execute_bash and wildcard codegraph_* so the LLM can actually discover the repo
        "start":   {"read_file", "register_task_batch", "write_file_with_review", "execute_bash", "codegraph_*", "context7_*"},
        # STRICT iterate WHITELIST: Blocked add_task to force register_task_batch
        "iterate": {"register_task_batch", "read_file", "read_code_block", "update_task_registry_row", "codegraph_search", "codegraph_impact", "context7_*"},
        # --- NEW EXPLICIT WHITELIST FOR EXECUTE ---
        "execute": {"read_file", "read_code_block", "write_file_with_review", "execute_bash", "update_task_registry_row", "codegraph_*", "context7_*"},
        # ------------------------------------------
        "status":  {"read_file", "execute_bash"},
        "rollback": {"read_file", "execute_bash"},
        "report":  {"read_file", "execute_bash", "update_task_registry_row"},
        "audit":   {"read_file", "read_code_block", "execute_bash", "register_task_batch", "update_task_registry_row", "codegraph_*", "context7_*"},
        "resume":  {"read_file", "execute_bash"},
        "pause":   {"read_file", "execute_bash"},
        "update-docs": {"read_file", "execute_bash", "codegraph_*", "context7_*"}
    }

    def _get_tools_for_command(self, command: str):
        allowed = self.COMMAND_TOOL_WHITELIST.get(command)
        if not allowed:
            filtered = self.gemini_tools
        else:
            filtered = []
            for t in self.gemini_tools:
                t_name = getattr(t, "__name__", "")
                if t_name in allowed or any(t_name.startswith(a.replace("*", "")) for a in allowed if a.endswith("*")):
                    filtered.append(t)
                    
        # GLOBAL SAFETY NET: Physically strip codegraph tools from the schema if the MCP server is offline.
        is_cg_active = getattr(self, "is_codegraph_active", False)
        if not is_cg_active:
            filtered = [t for t in filtered if not getattr(t, "__name__", "").startswith("codegraph_")]
            
        return filtered

    def enforce_wave_input_ceiling(
        self,
        projected_tokens: int,
        *,
        ceiling_tokens: int | None = None,
    ) -> None:
        """Fail closed if projected wave input exceeds task_input_ceiling_tokens."""
        limit = ceiling_tokens if ceiling_tokens is not None else _load_task_input_ceiling_tokens()
        if projected_tokens > limit:
            raise WaveInputCeilingError(
                f"Projected wave input ({projected_tokens} tokens) exceeds ceiling ({limit}); "
                "split wave instead of retrying with larger prompt"
            )

    async def build_fresh_wave_context(
        self,
        *,
        wave_index: int,
        tasks: list[dict],
        radius_skeleton: str = "",
        wave_delta: str = "",
        ceiling_tokens: int | None = None,
    ) -> dict:
        """Boot O(1) fresh wave worker context with empty transcript and ceiling enforcement."""
        static_sys = await self.prompt_builder._get_system_instructions(command="execute")
        task_summary = ", ".join(f"{t.get('id')}:{t.get('title', '')}" for t in tasks)
        assembled = self.prompt_builder.build_cache_safe_prefix(
            tools=[],
            system_rules=static_sys,
            repo_skeleton=radius_skeleton,
            wave_task=f"Wave {wave_index}: {task_summary}",
            delta_hunks=wave_delta,
        )
        prompt_text = assembled["full_prompt"]
        if prompt_text.startswith("# TOOL SCHEMAS (SORTED)\n[]\n\n"):
            prompt_text = prompt_text[len("# TOOL SCHEMAS (SORTED)\n[]\n\n"):]
        projected_tokens = len(prompt_text) // 4
        self.enforce_wave_input_ceiling(projected_tokens, ceiling_tokens=ceiling_tokens)
        return {
            "wave_index": wave_index,
            "worker_history": [],
            "prefix_hash": assembled["prefix_hash"],
            "prompt": prompt_text,
            "projected_tokens": projected_tokens,
        }

    async def compact_at_wave_boundary(self, *, wave_index: int) -> dict:
        """Invoke archiver compaction strictly at wave boundaries."""
        from yani_engine.core.archiver import compact_wave_boundary

        return await compact_wave_boundary(wave_index)

    async def _graceful_shutdown(self, task_id: str = None, reason: str = "budget"):
        if not hasattr(self, "_shutdown_lock"):
            self._shutdown_lock = asyncio.Lock()
        async with self._shutdown_lock:
            if getattr(self, "_is_shutting_down", False):
                return
            self._is_shutting_down = True
            if reason == "budget":
                print("CRITICAL: Budget Exhausted. Initiating Graceful Shutdown Sequence...")
            else:
                print(f"CRITICAL: Shutdown requested ({reason}). Initiating Graceful Shutdown Sequence...")
            
            # 1. Update task statuses safely via the state manager
            state = TaskRegistryState()
            tasks = await state.get_tasks()
            interrupted_ids = []
            for tid, t in tasks.items():
                if t['status'].strip() == 'in_progress':
                    await update_task_registry_row(tid, 'interrupted')
                    interrupted_ids.append(tid)
            await flush_task_registry()

            outcome = f"interrupted-{reason}"
            # 2. Build the summary string
            summary = f"## Session Handoff Summary\n- Outcome: {outcome}\n"
            if task_id:
                summary += f"- Interrupted Task: {task_id}\n"
            elif interrupted_ids:
                summary += f"- Interrupted Tasks: {', '.join(interrupted_ids)}\n"
            summary += "- Recommended Next Scope: Resume interrupted tasks\n"
            
            # 3. Dispatch to the async-safe state writer
            await append_handoff_summary(summary)

            # 4. Persist durable handoff + pause in .yani/journal/
            if getattr(self, "journal", None) is not None:
                sid = getattr(self, "active_session_id", None) or "S-shutdown"
                payload = {
                    "host": "engine",
                    "mode": "autonomous",
                    "pid": os.getpid(),
                    "hostname": socket.gethostname(),
                    "task_id": task_id,
                    "interrupted_tasks": interrupted_ids,
                    "next_scope": "Resume interrupted tasks",
                    "outcome": outcome,
                }
                await self.journal.append_event(sid, "handoff", payload, critical=True)
                await self.journal.append_event(sid, "pause", payload, critical=True)
                await self.journal.update_index(
                    lambda idx: idx["sessions"].setdefault(sid, {}).update(
                        {
                            "session_id": sid,
                            "status": "interrupted",
                            "host": "engine",
                            "mode": "autonomous",
                            "pid": os.getpid(),
                            "hostname": socket.gethostname(),
                            "last_task": task_id or (interrupted_ids[0] if interrupted_ids else None),
                            "next_scope": "Resume interrupted tasks",
                        }
                    )
                )

            await _teardown_warm_sandbox()
            print("Graceful Shutdown Sequence Complete. State preserved in memory.md.")

    async def run(self, command: str, args: list):
        if getattr(config, "model_overridden", False) and getattr(config, "model", None):
            self.model = config.model
        elif command in ["iterate", "audit", "start"]:
            self.model = config.model_heavy
        else:
            self.model = config.model_fast
        print(f"yani-engine running command: {command}")

        from yani_engine.core.telemetry import init_telemetry, shutdown_telemetry, trace_span

        init_telemetry(
            service_name="yani-engine",
            enable_telemetry=getattr(config, "enable_telemetry", False),
            otlp_endpoint=getattr(config, "otlp_endpoint", None),
            log_format=getattr(config, "log_format", "console"),
            debug=getattr(config, "verbose", False),
        )

        if command == "resume":
            from yani_engine.commands.resume_handler import handle_resume
            resume_args = list(args or [])
            if getattr(config, "force_resume", False) and "--force" not in resume_args:
                resume_args.append("--force")
            result = await handle_resume(self, resume_args)
            if result != "execute":
                return
            args = [a for a in resume_args if a != "--force"]
            command = "execute"

        # Skip MCP initialization for commands that do not need structural code analysis or semantic search
        if command not in ("status", "rollback", "report", "pause", "serve-mcp"):
            from yani_engine.core.mcp_manager import connect_mcp
            await connect_mcp(self)

        async def _dispatch() -> None:
            async with trace_span("command.execute", {"command.name": command}):
                if command == "rollback":
                    from yani_engine.commands.handlers import handle_rollback
                    await handle_rollback(self, args)
                elif command == "pause":
                    from yani_engine.commands.handlers import handle_pause
                    await handle_pause(self, args)
                elif command == "execute":
                    from yani_engine.core.executor import WaveExecutor
                    await WaveExecutor(self).execute_pending_waves(args)
                elif command == "report":
                    from yani_engine.commands.handlers import handle_report
                    await handle_report(self, args)
                elif command == "audit":
                    from yani_engine.commands.audit_handler import handle_audit
                    await handle_audit(self, args)
                elif command == "update-docs":
                    from yani_engine.commands.docs_handler import handle_update_docs
                    await handle_update_docs(self, args)
                elif command == "iterate":
                    from yani_engine.commands.llm_handlers import handle_iterate
                    await handle_iterate(self, args)
                elif command == "status":
                    from yani_engine.commands.handlers import handle_status
                    await handle_status(self, args)
                elif command == "start":
                    from yani_engine.commands.llm_handlers import handle_start
                    await handle_start(self, args)
                elif command == "serve-mcp":
                    from yani_engine.mcp_server import run_mcp_server_async
                    await run_mcp_server_async(config.build_fastmcp_config())
                else:
                    print(f"Error: Unknown command '{command}'")

        main_task = asyncio.create_task(_dispatch())

        async def _on_signal(sig_name: str) -> None:
            await self._graceful_shutdown(reason=f"signal:{sig_name}")
            if not main_task.done():
                main_task.cancel()

        def _schedule_signal(sig_name: str) -> None:
            t = asyncio.create_task(_on_signal(sig_name))
            self._signal_tasks.add(t)
            t.add_done_callback(self._signal_tasks.discard)

        installed_signals: list[signal.Signals] = []
        try:
            loop = asyncio.get_running_loop()
            for sig in (signal.SIGTERM, signal.SIGINT):
                try:
                    loop.add_signal_handler(sig, lambda s=sig: _schedule_signal(s.name))
                    installed_signals.append(sig)
                except (NotImplementedError, RuntimeError, ValueError):
                    pass
        except RuntimeError:
            pass

        try:
            await main_task
        except asyncio.CancelledError:
            pass
        finally:
            try:
                loop = asyncio.get_running_loop()
                for sig in installed_signals:
                    try:
                        loop.remove_signal_handler(sig)
                    except (NotImplementedError, RuntimeError, ValueError):
                        pass
            except RuntimeError:
                pass

            if self._signal_tasks:
                await asyncio.gather(*list(self._signal_tasks), return_exceptions=True)

            from yani_engine.core.sandbox import _teardown_warm_sandbox
            from yani_engine.core.archiver import archive_stale_sessions
            from yani_engine.core.telemetry import bind_journal_session

            if getattr(self, "journal", None) is not None:
                await self.journal.flush()
            bind_journal_session(None, None)

            await _teardown_warm_sandbox()
            if command not in ["status", "report", "serve-mcp"]:
                await archive_stale_sessions()

            if hasattr(self, "providers"):
                for provider in self.providers.values():
                    if hasattr(provider, "aclose"):
                        await provider.aclose()

            await self.exit_stack.aclose()
            shutdown_telemetry()
