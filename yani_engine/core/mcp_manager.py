#!/usr/bin/env python3
"""
mcp_manager.py — MCP Client Lifecycle Management.

Extracted from LLMOrchestrator.connect_mcp() to decouple process
spawning and RPC bridging from the core orchestration engine.

Design decision:
  create_mcp_wrapper() is a standalone pure function in this module.
  LLMOrchestrator no longer maintains legacy shims for tool wrapping.

Circuit-breaking:
  Each server connection is independently guarded by a file-backed
  PersistentCircuitBreaker and strict timeout boundaries on both
  subprocess execution (15s) and JSON-RPC handshakes (10s).
  If a server repeatedly fails or times out, the circuit trips to OPEN,
  allowing subsequent CLI runs to boot instantly in degraded mode
  without suffering repeated connection penalties.

Ownership:
  The exit_stack passed in is owned by LLMOrchestrator. MCP transports
  are registered on it so they are closed when the orchestrator's
  AsyncExitStack is closed at the end of run().
"""

from __future__ import annotations

import asyncio
import inspect
import json
import os
import shutil
import subprocess
import sys
import time
from contextlib import AsyncExitStack
from pathlib import Path
from typing import TYPE_CHECKING, Any

from mcp.client.session import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client

from yani_engine.core.mcp_policy import (
    FailMode,
    McpPolicyGuard,
    RuntimeSchemaPinError,
    ToolEnvelope,
    extract_tool_input_schema,
)

if TYPE_CHECKING:
    from yani_engine.core.orchestrator import LLMOrchestrator


class PersistentCircuitBreaker:
    """File-backed circuit breaker for ephemeral CLI runs."""

    def __init__(
        self,
        name: str,
        threshold: int = 2,
        recovery_window: int = 300,
        state_dir: str = ".yani",
    ) -> None:
        self.name = name
        self.threshold = threshold
        self.recovery_window = recovery_window
        self.state_file = Path(state_dir) / f"mcp_cb_{name}.json"

    def _read_state(self) -> dict:
        if not self.state_file.exists():
            return {"failures": 0, "last_failure": 0.0}
        try:
            return json.loads(self.state_file.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            return {"failures": 0, "last_failure": 0.0}

    def _write_state(self, state: dict) -> None:
        try:
            self.state_file.parent.mkdir(parents=True, exist_ok=True)
            temp_file = self.state_file.with_suffix(f".tmp.{os.getpid()}")
            temp_file.write_text(json.dumps(state), encoding="utf-8")
            os.replace(temp_file, self.state_file)
        except Exception:  # noqa: BLE001, S110
            pass

    def is_open(self) -> bool:
        state = self._read_state()
        if state.get("failures", 0) >= self.threshold:
            if time.time() - state.get("last_failure", 0.0) < self.recovery_window:
                from yani_engine.core.telemetry import record_circuit_breaker_event

                record_circuit_breaker_event(self.name, "open")
                return True
            else:
                # Half-open: reset to threshold - 1 so single failure trips again
                self._write_state(
                    {"failures": self.threshold - 1, "last_failure": time.time()}
                )
                from yani_engine.core.telemetry import record_circuit_breaker_event

                record_circuit_breaker_event(self.name, "half_open")
                return False
        return False

    def record_failure(self, reason: str | None = None) -> None:
        state = self._read_state()
        new_failures = state.get("failures", 0) + 1
        state["failures"] = new_failures
        state["last_failure"] = time.time()
        self._write_state(state)
        from yani_engine.core.telemetry import record_circuit_breaker_event

        event_type = "tripped" if new_failures >= self.threshold else "failure"
        record_circuit_breaker_event(self.name, event_type, reason=reason)

    def record_success(self) -> None:
        try:
            if self.state_file.exists():
                self.state_file.unlink()
                from yani_engine.core.telemetry import record_circuit_breaker_event

                record_circuit_breaker_event(self.name, "reset")
        except Exception:  # noqa: BLE001, S110
            pass


def _unavailable_envelope(
    guard: McpPolicyGuard, server_name: str, tool_name: str, detail: str
) -> ToolEnvelope:
    policy = guard.get_policy(server_name)
    limit = max(policy.max_output_chars if policy else 8000, 0)
    msg = f"Unavailable ({server_name}.{tool_name}): {detail}"
    bounded = msg[:limit]
    return ToolEnvelope(
        server=server_name,
        tool=tool_name,
        status="unavailable",
        content=bounded,
        truncated=len(msg) > limit,
        emitted_chars=len(bounded),
        total_chars=len(msg),
    )


async def invoke_mcp_tool(
    server_name: str,
    tool_name: str,
    arguments: dict,
    session,
    guard: McpPolicyGuard,
    circuit_breaker: PersistentCircuitBreaker | None = None,
) -> ToolEnvelope:
    """Authorize, execute with span-budget timeout, and bound output into a ToolEnvelope."""
    guard.authorize_call(server_name, tool_name, arguments)
    timeout_s = guard.timeout_ms_for(server_name) / 1000.0
    policy = guard.get_policy(server_name)
    is_fail_open = policy is not None and policy.fail_mode == FailMode.FAIL_OPEN

    try:
        result = await asyncio.wait_for(
            session.call_tool(tool_name, arguments=arguments),
            timeout=timeout_s,
        )
        raw_text = "\n".join([x.text for x in result.content if hasattr(x, "text")])
        return guard.bound_output(server_name, tool_name, raw_text)
    except Exception as exc:
        if is_fail_open:
            return _unavailable_envelope(guard, server_name, tool_name, str(exc))
        cb = circuit_breaker or PersistentCircuitBreaker(server_name)
        cb.record_failure(reason=str(exc))
        raise


def refresh_server_tools(
    server_name: str,
    tools: list,
    guard: McpPolicyGuard,
    *,
    env: dict[str, str] | None = None,
) -> list:
    """Re-verify server tool surface on tools/list (listChanged) notifications."""
    return guard.verify_and_filter_tools(server_name, tools, env=env)


def create_mcp_wrapper(
    server_name: str,
    tool,
    mcp_sessions: dict,
    mcp_locks: dict,
    config,
    policy_guard: McpPolicyGuard | None = None,
):
    """
    Build a type-annotated async wrapper around an MCP tool.

    The wrapper is callable as a plain Python async function that the
    LLM SDK sees as a first-class tool. It enforces SpanBudgetClass
    RPC timeouts, McpPolicyGuard authorization + output bounding, and
    uses a per-server semaphore to prevent thundering-herd against the
    MCP subprocess.
    """
    guard = policy_guard or McpPolicyGuard.from_repo(Path.cwd())

    async def mcp_wrapper(**kwargs):
        guard.authorize_call(server_name, tool.name, kwargs)
        sem = mcp_locks.setdefault(
            server_name,
            asyncio.Semaphore(getattr(config, "max_parallel_tasks", 3) or 3),
        )
        from yani_engine.core.telemetry import record_mcp_duration, trace_span

        timeout_s = guard.timeout_ms_for(server_name) / 1000.0
        policy = guard.get_policy(server_name)
        is_fail_open = policy is not None and policy.fail_mode == FailMode.FAIL_OPEN

        async with (
            sem,
            trace_span(
                "mcp.call_tool",
                {"mcp.server": server_name, "mcp.tool": tool.name},
            ) as span,
        ):
                t0 = time.time()
                try:
                    session = mcp_sessions.get(server_name)
                    if session is None:
                        raise RuntimeSchemaPinError(
                            f"MCP session unavailable or revoked for server: {server_name}"
                        )
                    result = await asyncio.wait_for(
                        session.call_tool(tool.name, arguments=kwargs), timeout=timeout_s
                    )
                    dur = time.time() - t0
                    if span.is_recording():
                        span.set_attribute("mcp.duration_seconds", dur)
                        span.set_attribute("mcp.status", "success")
                    record_mcp_duration(server_name, tool.name, dur, status="success")
                    raw_text = "\n".join([x.text for x in result.content if hasattr(x, "text")])
                    return guard.bound_output(server_name, tool.name, raw_text).content
                except TimeoutError as exc:
                    dur = time.time() - t0
                    if span.is_recording():
                        span.set_attribute("mcp.duration_seconds", dur)
                        span.set_attribute("mcp.status", "timeout")
                    record_mcp_duration(server_name, tool.name, dur, status="timeout")
                    if is_fail_open:
                        return _unavailable_envelope(
                            guard,
                            server_name,
                            tool.name,
                            f"timeout after {timeout_s:.1f}s",
                        ).content
                    PersistentCircuitBreaker(server_name).record_failure(reason=str(exc))
                    return (
                        f"Error: Tool '{tool.name}' timed out after {timeout_s:.1f} seconds. "
                        "The query was too broad or the server hung. Narrow your target symbol."
                    )
                except Exception as exc:
                    dur = time.time() - t0
                    if span.is_recording():
                        span.set_attribute("mcp.duration_seconds", dur)
                        span.set_attribute("mcp.status", "error")
                    record_mcp_duration(server_name, tool.name, dur, status="error")
                    if is_fail_open:
                        return _unavailable_envelope(
                            guard, server_name, tool.name, str(exc)
                        ).content
                    PersistentCircuitBreaker(server_name).record_failure(reason=str(exc))
                    raise

    # 1. Strip slashes and hyphens for Gemini compatibility
    safe_name = tool.name.replace("-", "_").replace("/", "_")
    final_name = safe_name if safe_name.startswith(server_name) else f"{server_name}_{safe_name}"

    # 2. Hard-bind both name attributes so the SDK caching doesn't overwrite it
    mcp_wrapper.__name__ = final_name
    mcp_wrapper.__qualname__ = final_name

    # 3. Dynamic Signature Injection — maps JSON Schema types to Python annotations
    params = []
    annotations: dict = {}
    tool_schema = extract_tool_input_schema(tool)

    if "properties" in tool_schema:
        for prop_name, prop_schema in tool_schema["properties"].items():
            ptype = str
            if prop_schema.get("type") == "integer":
                ptype = int
            elif prop_schema.get("type") == "boolean":
                ptype = bool
            elif prop_schema.get("type") == "number":
                ptype = float
            elif prop_schema.get("type") == "array":
                ptype = list

            is_req = prop_name in tool_schema.get("required", [])
            default = inspect.Parameter.empty if is_req else None

            annotations[prop_name] = ptype
            params.append(
                inspect.Parameter(
                    name=prop_name,
                    kind=inspect.Parameter.KEYWORD_ONLY,
                    annotation=ptype,
                    default=default,
                )
            )

    mcp_wrapper.__signature__ = inspect.Signature(parameters=params)
    mcp_wrapper.__annotations__ = annotations

    # 4. Guard: Limit tool descriptions to prevent token window exhaustion
    doc_str = getattr(tool, "description", "")
    if doc_str and len(doc_str) > 1024:
        doc_str = doc_str[:1021] + "..."
    mcp_wrapper.__doc__ = doc_str
    mcp_wrapper._mcp_input_schema = tool_schema or None

    return mcp_wrapper


async def connect_mcp(
    orchestrator: LLMOrchestrator,
    policy_guard: McpPolicyGuard | None = None,
) -> None:
    """
    Initialise all MCP server connections and register wrappers on
    orchestrator.gemini_tools and orchestrator.mcp_sessions.
    """
    from yani_engine.core.config import config as _config

    guard = (
        policy_guard
        or getattr(orchestrator, "mcp_policy_guard", None)
        or McpPolicyGuard.from_repo(Path.cwd())
    )
    orchestrator.mcp_policy_guard = guard

    exit_stack = orchestrator.exit_stack
    gemini_tools = orchestrator.gemini_tools
    mcp_sessions = orchestrator.mcp_sessions
    mcp_locks = orchestrator.mcp_locks

    def _make_wrapper(server_name, tool):
        return create_mcp_wrapper(
            server_name, tool, mcp_sessions, mcp_locks, _config, policy_guard=guard
        )

    bg_tasks: set[asyncio.Task] = set()

    async def _cancel_bg_tasks() -> None:
        pending = list(bg_tasks)
        for task in pending:
            task.cancel()
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)

    exit_stack.push_async_callback(_cancel_bg_tasks)

    def _make_list_changed_handler(
        server_name: str,
        cb: PersistentCircuitBreaker,
        env: dict[str, str],
    ):
        async def _verify_on_list_changed() -> None:
            session = mcp_sessions.get(server_name)
            if session is None:
                return
            policy = guard.get_policy(server_name)
            is_fail_closed = policy is None or policy.fail_mode == FailMode.FAIL_CLOSED
            try:
                refreshed = await asyncio.wait_for(session.list_tools(), timeout=10.0)
                refresh_server_tools(server_name, refreshed.tools, guard, env=env)
            except RuntimeSchemaPinError as exc:
                print(
                    f"{server_name} mid-session listChanged schema violation: {exc}",
                    file=sys.stderr,
                )
                cb.record_failure(reason=str(exc))
                mcp_sessions.pop(server_name, None)
            except Exception as exc:  # noqa: BLE001
                print(
                    f"{server_name} listChanged refresh failed: {exc}",
                    file=sys.stderr,
                )
                if is_fail_closed:
                    cb.record_failure(reason=f"listChanged refresh failed: {exc}")
                    mcp_sessions.pop(server_name, None)

        async def _on_message(message) -> None:
            inner = getattr(message, "root", message)
            if getattr(inner, "method", None) != "notifications/tools/list_changed":
                return
            # Spawn off-loop: awaiting session.list_tools() inline blocks
            # ClientSession._receive_loop from reading the tools/list response.
            task = asyncio.create_task(_verify_on_list_changed())
            bg_tasks.add(task)
            task.add_done_callback(bg_tasks.discard)

        return _on_message

    # ------------------------------------------------------------------
    # 1. CodeGraph MCP
    # ------------------------------------------------------------------
    cg_env = {
        "CODEGRAPH_MCP_TOOLS": "explore,node,impact,callers,callees,status",
        "CODEGRAPH_NO_DAEMON": "1",
        "DO_NOT_TRACK": "1",
    }
    cg_cb = PersistentCircuitBreaker("codegraph")
    if not cg_cb.is_open():
        try:
            if not os.path.exists(".codegraph/codegraph.json"):
                os.makedirs(".codegraph", exist_ok=True)
                print("Initializing CodeGraph index...", file=sys.stderr)
                await asyncio.to_thread(
                    subprocess.run,
                    ["npx", "--yes", "--package=@colbymchenry/codegraph", "codegraph", "init"],
                    check=True,
                    timeout=15.0,
                )

            codegraph_params = StdioServerParameters(
                command="npx",
                args=[
                    "--yes",
                    "--quiet",
                    "--package=@colbymchenry/codegraph",
                    "codegraph",
                    "serve",
                    "--mcp",
                    "--no-telemetry",
                ],
                env={**os.environ, **cg_env},
            )
            codegraph_transport, codegraph_stream = await asyncio.wait_for(
                exit_stack.enter_async_context(stdio_client(codegraph_params)),
                timeout=10.0,
            )
            codegraph_session = await exit_stack.enter_async_context(
                ClientSession(
                    codegraph_transport,
                    codegraph_stream,
                    message_handler=_make_list_changed_handler("codegraph", cg_cb, cg_env),
                )
            )
            await asyncio.wait_for(codegraph_session.initialize(), timeout=10.0)
            cg_tools = await asyncio.wait_for(codegraph_session.list_tools(), timeout=10.0)
            verified_cg = guard.verify_and_filter_tools("codegraph", cg_tools.tools, env=cg_env)

            for tool in verified_cg:
                gemini_tools.append(_make_wrapper("codegraph", tool))
            mcp_sessions["codegraph"] = codegraph_session
            cg_cb.record_success()
        except RuntimeSchemaPinError as e:
            print(f"CodeGraph MCP schema pin violation: {e}", file=sys.stderr)
            cg_cb.record_failure(reason=str(e))
        except subprocess.TimeoutExpired:
            print("CodeGraph init timed out (npx stalled).", file=sys.stderr)
            cg_cb.record_failure()
        except TimeoutError:
            print("CodeGraph RPC handshake timed out.", file=sys.stderr)
            cg_cb.record_failure()
        except Exception as e:  # noqa: BLE001
            print(f"CodeGraph MCP degraded: {e}", file=sys.stderr)
            cg_cb.record_failure()
    else:
        print("CodeGraph MCP Circuit Breaker OPEN: Skipping connection.", file=sys.stderr)

    # ------------------------------------------------------------------
    # 2. Context7 MCP
    # ------------------------------------------------------------------
    c7_cb = PersistentCircuitBreaker("context7")
    if not c7_cb.is_open():
        try:
            context7_params = StdioServerParameters(
                command="npx",
                args=["--yes", "--quiet", "@upstash/context7-mcp"],
            )
            context7_transport, context7_stream = await asyncio.wait_for(
                exit_stack.enter_async_context(stdio_client(context7_params)),
                timeout=10.0,
            )
            context7_session = await exit_stack.enter_async_context(
                ClientSession(
                    context7_transport,
                    context7_stream,
                    message_handler=_make_list_changed_handler("context7", c7_cb, {}),
                )
            )
            await asyncio.wait_for(context7_session.initialize(), timeout=10.0)
            c7_tools = await asyncio.wait_for(context7_session.list_tools(), timeout=10.0)
            verified_c7 = guard.verify_and_filter_tools("context7", c7_tools.tools, env={})

            for tool in verified_c7:
                gemini_tools.append(_make_wrapper("context7", tool))
            mcp_sessions["context7"] = context7_session
            c7_cb.record_success()
        except RuntimeSchemaPinError as e:
            print(f"Context7 MCP schema pin violation: {e}", file=sys.stderr)
            c7_cb.record_failure(reason=str(e))
        except TimeoutError:
            print("Context7 RPC handshake timed out.", file=sys.stderr)
            c7_cb.record_failure()
        except Exception as e:  # noqa: BLE001
            print(f"Context7 MCP degraded: {e}", file=sys.stderr)
            c7_cb.record_failure()
    else:
        print("Context7 MCP Circuit Breaker OPEN: Skipping connection.", file=sys.stderr)

    # 3. Set codegraph health flag for tool filtering
    existing_names = [getattr(t, "__name__", "") for t in gemini_tools]
    orchestrator.is_codegraph_active = any(
        name.startswith("codegraph_") for name in existing_names
    )


async def connect_plane_b_sessions(
    exit_stack: AsyncExitStack,
    repo_root: Path,
    policy_guard: McpPolicyGuard | None = None,
) -> dict[str, Any]:
    """Connect enabled Plane-B MCP servers (`codegraph`, `mcp_language_server`) under McpPolicyGuard."""
    from yani_engine.core.mcp_policy import ENGINE_ROOT
    from yani_engine.core.sandbox import build_lsp_server_args, build_worktree_env

    root = repo_root.resolve()
    guard = policy_guard or McpPolicyGuard.from_repo(
        ENGINE_ROOT,
        evidence_dir=root / ".yani" / "evidence",
    )
    sessions: dict[str, Any] = {}

    if guard.is_server_enabled("codegraph"):
        cg_env = {
            "CODEGRAPH_MCP_TOOLS": "explore,node,impact,callers,callees,status",
            "CODEGRAPH_NO_DAEMON": "1",
            "DO_NOT_TRACK": "1",
        }
        cg_cb = PersistentCircuitBreaker("codegraph", state_dir=str(root / ".yani"))
        if not cg_cb.is_open():
            try:
                cg_bin = shutil.which("codegraph")
                if cg_bin:
                    cg_params = StdioServerParameters(
                        command=cg_bin,
                        args=["serve", "--mcp", "--no-telemetry"],
                        env={**os.environ, **cg_env},
                    )
                else:
                    cg_params = StdioServerParameters(
                        command="npx",
                        args=[
                            "--no-install",
                            "--package=@colbymchenry/codegraph@1.6.7",
                            "codegraph",
                            "serve",
                            "--mcp",
                            "--no-telemetry",
                        ],
                        env={**os.environ, **cg_env},
                    )
                cg_r, cg_w = await asyncio.wait_for(
                    exit_stack.enter_async_context(stdio_client(cg_params)),
                    timeout=10.0,
                )
                cg_sess = await exit_stack.enter_async_context(ClientSession(cg_r, cg_w))
                await asyncio.wait_for(cg_sess.initialize(), timeout=10.0)
                cg_tools = await asyncio.wait_for(cg_sess.list_tools(), timeout=10.0)
                guard.verify_and_filter_tools("codegraph", cg_tools.tools, env=cg_env)
                sessions["codegraph"] = cg_sess
                cg_cb.record_success()
            except Exception as exc:  # noqa: BLE001
                print(f"Plane-B codegraph unavailable: {exc}", file=sys.stderr)
                cg_cb.record_failure(reason=str(exc))

    if guard.is_server_enabled("mcp_language_server"):
        lsp_cb = PersistentCircuitBreaker("mcp_language_server", state_dir=str(root / ".yani"))
        lsp_args = build_lsp_server_args(str(root))
        if not lsp_cb.is_open() and shutil.which(lsp_args[0]):
            try:
                lsp_env = build_worktree_env(str(root))
                lsp_params = StdioServerParameters(
                    command=lsp_args[0],
                    args=lsp_args[1:],
                    env=lsp_env,
                )
                lsp_r, lsp_w = await asyncio.wait_for(
                    exit_stack.enter_async_context(stdio_client(lsp_params)),
                    timeout=15.0,
                )
                lsp_sess = await exit_stack.enter_async_context(ClientSession(lsp_r, lsp_w))
                await asyncio.wait_for(lsp_sess.initialize(), timeout=15.0)
                lsp_tools = await asyncio.wait_for(lsp_sess.list_tools(), timeout=15.0)
                lsp_has_pin = any(
                    k in guard._lockfile_hashes
                    for k in ("root:mcp_language_server", "lsp:mcp_language_server", "mcp_language_server")
                )
                lsp_guard = (
                    guard
                    if lsp_has_pin
                    else McpPolicyGuard(
                        policies=guard._policies,
                        lockfile_hashes=guard._lockfile_hashes,
                        span_budgets_ms=guard._span_budgets_ms,
                        evidence_dir=guard._evidence_dir,
                        require_lockfile_pin=False,
                    )
                )
                lsp_guard.verify_and_filter_tools(
                    "mcp_language_server",
                    lsp_tools.tools,
                    env={},
                    profile="lsp" if "lsp:mcp_language_server" in guard._lockfile_hashes else "root",
                )
                sessions["mcp_language_server"] = lsp_sess
                lsp_cb.record_success()
            except Exception as exc:  # noqa: BLE001
                print(f"Plane-B mcp_language_server unavailable: {exc}", file=sys.stderr)
                lsp_cb.record_failure(reason=str(exc))

    return sessions
