"""
agent_loop.py — Core LLM Agent Loop.

Extracted from LLMOrchestrator to decouple the network transport layer
(exponential backoff, rate-limit retry) and the tool execution loop from
CLI dispatch and routing.

Responsibilities:
  - _send_message_with_backoff: retry wrapper with 429/500/503 handling
  - _run_with_tools: token-bounded tool execution loop with sliding-window
    history pruning, bleed-valve output truncation, and degraded-tool detection

Dependency injection:
  AgentRunner(orchestrator) holds a reference to the live LLMOrchestrator
  instance to access budget_manager, gemini_tools, and sandbox_mode.
  No state is copied or held locally — all mutations go through the
  orchestrator reference.

Usage:
  LLMOrchestrator.__init__ instantiates self.agent_runner = AgentRunner(self).
  Callers invoke orchestrator.agent_runner._run_with_tools(...).
"""

from __future__ import annotations

import asyncio
import hashlib
import inspect
import json
import random
import re
import sys
import time
from typing import TYPE_CHECKING

from yani_engine.core.telemetry import (
    get_logger,
    record_llm_latency,
    record_token_metric,
    record_wave_token_metrics,
    trace_span,
)

if TYPE_CHECKING:
    from yani_engine.core.orchestrator import LLMOrchestrator


class AgentRunner:
    """Stateless LLM agent loop and network transport layer.

    Instantiated once per LLMOrchestrator and stored as
    orchestrator.agent_runner. All execution state lives on the
    orchestrator reference; AgentRunner holds no mutable state of its own.
    """

    def __init__(self, orchestrator: "LLMOrchestrator") -> None:
        self._o = orchestrator
        self._log = get_logger("agent_runner")
        self._last_retries = 0

    def _emit_journal(self, event: str, data: dict, *, critical: bool = False, session_id: str | None = None) -> None:
        journal = getattr(self._o, "journal", None)
        sid = session_id or getattr(self._o, "active_session_id", None)
        if journal is not None and sid:
            journal.enqueue_event(sid, event, data, critical=critical)

    def _record_llm_turn(self, response, active_provider, task_id: str | None, session_id: str | None = None) -> None:
        model_name = getattr(self._o, "model", "unknown")
        usage = getattr(response, "usage", None)
        tokens = 0
        if usage is not None:
            tokens = (
                (getattr(usage, "input_tokens", 0) or 0)
                + (getattr(usage, "cache_creation_input_tokens", 0) or 0)
                + (getattr(usage, "cache_read_input_tokens", 0) or 0)
                + (getattr(usage, "output_tokens", 0) or 0)
            )
        elif hasattr(response, "usage_metadata") and response.usage_metadata:
            tokens = getattr(response.usage_metadata, "total_token_count", 0) or 0
        self._emit_journal(
            "llm_turn",
            {
                "task_id": task_id,
                "provider": type(active_provider).__name__,
                "model": model_name,
                "tokens": tokens,
                "stop_reason": getattr(response, "stop_reason", None),
                "retries": self._last_retries,
            },
            critical=False,
            session_id=session_id,
        )

    async def _send_message_with_backoff(
        self,
        chat_session,
        payload,
        active_provider,
        *,
        task_id: str | None = None,
        session_id: str | None = None,
    ):
        max_retries = 8
        base_delay = 15
        total_elapsed = 0
        max_total_wait = 600  # Hard cap: 10 minutes total backoff to survive heavy 429 throttling
        model_name = getattr(self._o, "model", "unknown")

        async with trace_span(
            "llm.send_message",
            {"llm.model": model_name, "llm.provider": type(active_provider).__name__},
        ) as span:
            start_t = time.time()
            for attempt in range(max_retries):
                try:
                    res = await active_provider.send_message(chat_session, payload)
                    self._last_retries = attempt
                    elapsed = time.time() - start_t
                    if span.is_recording():
                        span.set_attribute("llm.retries", attempt)
                        span.set_attribute("llm.latency_seconds", elapsed)
                    record_llm_latency(model_name, elapsed, status="success")
                    return res
                except Exception as e:
                    error_str = str(e)
                    error_lower = error_str.lower()
                    status_code = getattr(e, "status_code", None)
                    # Retry on Gemini + Anthropic transient errors (429, 500, 502, 503, 529 / overloaded)
                    if (
                        status_code in (429, 500, 502, 503, 529)
                        or "429" in error_str
                        or "RESOURCE_EXHAUSTED" in error_str
                        or "Quota exceeded" in error_str
                        or "rate_limit" in error_lower
                        or "500" in error_str
                        or "INTERNAL" in error_str
                        or "503" in error_str
                        or "529" in error_str
                        or "overloaded" in error_lower
                    ):
                        if attempt == max_retries - 1:
                            record_llm_latency(model_name, time.time() - start_t, status="error")
                            raise
                        retry_after_val = None
                        resp_obj = getattr(e, "response", None)
                        headers = getattr(resp_obj, "headers", None)
                        if headers and hasattr(headers, "get"):
                            ra_hdr = headers.get("retry-after") or headers.get("Retry-After")
                            if ra_hdr is not None:
                                try:
                                    retry_after_val = float(ra_hdr)
                                except (TypeError, ValueError):
                                    retry_after_val = None

                        if retry_after_val is not None:
                            delay = retry_after_val + random.uniform(1, 3)
                        else:
                            match = re.search(r"retry[- ]after[:\s]+(\d+(?:\.\d+)?)", error_str, re.IGNORECASE)
                            if not match:
                                match = re.search(r"retry in (\d+(?:\.\d+)?)s", error_str, re.IGNORECASE)
                            if match:
                                delay = float(match.group(1)) + random.uniform(2, 5)
                            else:
                                delay = base_delay * (1.5 ** attempt) + random.uniform(0, 5)
                        if total_elapsed + delay > max_total_wait:
                            record_llm_latency(model_name, time.time() - start_t, status="timeout")
                            raise RuntimeError(
                                f"Rate limit backoff exceeded {max_total_wait}s total wait "
                                f"({total_elapsed:.0f}s elapsed)"
                            )
                        print(
                            f"API Rate Limit/Internal Error hit. Task pausing for {delay:.1f}s "
                            f"before retry {attempt+1}/{max_retries}..."
                        )
                        total_elapsed += delay
                        self._emit_journal(
                            "heartbeat",
                            {
                                "task_id": task_id,
                                "attempt": attempt + 1,
                                "delay_seconds": round(delay, 2),
                                "total_elapsed_seconds": round(total_elapsed, 2),
                            },
                            critical=False,
                            session_id=session_id,
                        )
                        await asyncio.sleep(delay)
                    else:
                        record_llm_latency(model_name, time.time() - start_t, status="error")
                        raise
            raise RuntimeError("Max retries exceeded for API rate limit")

    def _record_tokens(
        self,
        response,
        fallback_payload,
        *,
        wave_id: str | None = None,
        schema_tokens: int = 0,
    ):
        o = self._o
        model_name = getattr(o, "model", "unknown")
        usage = getattr(response, "usage", None)
        w_key = wave_id or "session"
        if usage is not None and (
            hasattr(usage, "input_tokens") or hasattr(usage, "output_tokens")
        ):
            in_tok = getattr(usage, "input_tokens", 0) or 0
            cache_create = getattr(usage, "cache_creation_input_tokens", 0) or 0
            cache_read = getattr(usage, "cache_read_input_tokens", 0) or 0
            out_tok = getattr(usage, "output_tokens", 0) or 0
            prompt_tokens = in_tok + cache_create + cache_read
            total_tokens = prompt_tokens + out_tok
            o.budget_manager.add_tokens(total_tokens if isinstance(total_tokens, int) else 0)
            record_token_metric(model_name, prompt_tokens, out_tok, total_tokens)
            record_wave_token_metrics(
                w_key,
                input_tokens=in_tok,
                output_tokens=out_tok,
                cache_read_tokens=cache_read,
                cache_write_tokens=cache_create,
                schema_tokens=schema_tokens,
            )
        elif hasattr(response, "usage_metadata") and response.usage_metadata:
            prompt_tokens = getattr(response.usage_metadata, "prompt_token_count", 0) or 0
            cand_tokens = getattr(response.usage_metadata, "candidates_token_count", 0) or 0
            token_count = getattr(response.usage_metadata, "total_token_count", 0) or 0
            cached_tok = getattr(response.usage_metadata, "cached_content_token_count", 0) or 0
            o.budget_manager.add_tokens(token_count if isinstance(token_count, int) else 0)
            record_token_metric(model_name, prompt_tokens, cand_tokens, token_count)
            record_wave_token_metrics(
                w_key,
                input_tokens=max(prompt_tokens - cached_tok, 0),
                output_tokens=cand_tokens,
                cache_read_tokens=cached_tok,
                cache_write_tokens=0,
                schema_tokens=schema_tokens,
            )
        else:
            heuristic_tokens = (len(str(fallback_payload)) // 4) + (
                len(str(getattr(response, "text", ""))) // 4
            )
            o.budget_manager.add_tokens(heuristic_tokens)
            record_token_metric(model_name, total_tokens=heuristic_tokens)
            record_wave_token_metrics(
                w_key,
                input_tokens=heuristic_tokens,
                output_tokens=0,
                cache_read_tokens=0,
                cache_write_tokens=0,
                schema_tokens=schema_tokens,
            )

    async def _run_with_tools(
        self,
        chat_session,
        initial_payload,
        active_provider,
        status=None,
        task_id=None,
        max_iterations=15,
        worker_id=None,
        session_id: str | None = None,
    ):
        o = self._o

        print("\n📡 [NETWORK] Dispatching payload to LLM... (Awaiting response)")
        t0 = time.time()

        raw_wave_id = (
            chat_session.get("_yani_wave_id")
            if isinstance(chat_session, dict)
            else getattr(chat_session, "_yani_wave_id", None)
        ) or getattr(o, "active_wave_id", None)
        wave_id = raw_wave_id if isinstance(raw_wave_id, str) and raw_wave_id.strip() else None
        active_tools = (
            chat_session.get("tools", [])
            if isinstance(chat_session, dict)
            else getattr(chat_session, "_yani_tools", [])
        ) or getattr(o, "gemini_tools", [])
        schema_tokens = len(str(active_tools)) // 4

        response = await self._send_message_with_backoff(
            chat_session,
            initial_payload,
            active_provider,
            task_id=task_id,
            session_id=session_id,
        )
        self._record_tokens(
            response,
            initial_payload,
            wave_id=wave_id,
            schema_tokens=schema_tokens,
        )
        self._record_llm_turn(response, active_provider, task_id, session_id=session_id)

        print(f"⏱️ [NETWORK] LLM responded in {time.time() - t0:.1f}s")
        degraded_consecutive = 0  # Track consecutive degraded tool calls

        # [CONTEXT MANAGEMENT CONFIG]
        MAX_HISTORY_TURNS = 6  # Aggressive prune
        MAX_TOOL_OUTPUT_CHARS = 8000  # Hard cap
        MAX_TOOL_ITERATIONS = max_iterations

        iteration_count = 0

        while True:
            tool_calls = active_provider.parse_tool_calls(response)
            if not tool_calls:
                break

            iteration_count += 1
            if iteration_count > MAX_TOOL_ITERATIONS:
                if status:
                    print(
                        f"Task {task_id} aborted: Max tool iterations exceeded.",
                        file=sys.stderr,
                    )
                raise RuntimeError(
                    f"Task {task_id} exceeded max tool iterations ({MAX_TOOL_ITERATIONS}). "
                    "Aborting to prevent infinite loop."
                )

            parts = []
            for call in tool_calls:
                call_id = call.get("id")
                tool_name = call["name"]
                tool_func = None
                for t in o.gemini_tools:
                    if getattr(t, "__name__", "") == tool_name:
                        tool_func = t
                        break

                async with trace_span(
                    "tool.execute",
                    {
                        "tool.name": tool_name,
                        "tool.call_id": call_id,
                        "task.id": task_id,
                        "worker.id": worker_id,
                    },
                ) as tool_span:
                    if tool_func:
                        try:
                            args = call["args"]
                            msg = f"Executing tool: {tool_name} with args: {args}"
                            if status:
                                status.update(f"[bold yellow]{msg}...")
                            print(msg)

                            if tool_name in ["write_file_with_review", "execute_bash"] and task_id is not None:
                                args["task_id"] = task_id
                                args["sandbox_mode"] = getattr(o, "sandbox_mode", "yani-base")
                            if tool_name == "execute_bash" and worker_id is not None:
                                args["worker_id"] = worker_id

                            if inspect.iscoroutinefunction(tool_func):
                                result = await tool_func(**args)
                            else:
                                result = tool_func(**args)

                            result_str = str(result)
                            if len(result_str) > MAX_TOOL_OUTPUT_CHARS:
                                if status:
                                    status.update(f"[bold red]Truncated massive output from {tool_name}...")
                                result_str = (
                                    result_str[:MAX_TOOL_OUTPUT_CHARS]
                                    + f"\n\n... [SYSTEM OVERRIDE: Output truncated at {MAX_TOOL_OUTPUT_CHARS} chars "
                                    "to prevent token exhaustion. You MUST use tools like `grep`, `head/tail`, "
                                    "or `codegraph_search` for targeted extraction.]"
                                )

                            if tool_span.is_recording():
                                tool_span.set_attribute("tool.status", "success")
                                tool_span.set_attribute("tool.output_length", len(result_str))

                            if isinstance(result_str, str) and "Degraded] Tool not available" in result_str:
                                degraded_consecutive += 1
                                if degraded_consecutive >= 3:
                                    parts.append(
                                        active_provider.format_tool_error(
                                            tool_name,
                                            f"STOP: {tool_name} is degraded. All codegraph tools are unavailable "
                                            "this session. Use read_file and execute_bash only.",
                                            call_id,
                                        )
                                    )
                                    continue
                            else:
                                degraded_consecutive = 0

                            parts.append(
                                active_provider.format_tool_response(tool_name, result_str, call_id)
                            )
                            args_hash = hashlib.sha256(
                                json.dumps(args, sort_keys=True, default=str).encode("utf-8")
                            ).hexdigest()[:16]
                            result_hash = hashlib.sha256(result_str.encode("utf-8", errors="replace")).hexdigest()[:16]
                            self._emit_journal(
                                "tool_call",
                                {
                                    "task_id": task_id,
                                    "name": tool_name,
                                    "args_hash": args_hash,
                                    "result_hash": result_hash,
                                    "ok": True,
                                },
                                critical=False,
                                session_id=session_id,
                            )
                        except Exception as e:
                            msg = f"Tool {tool_name} failed: {e}"
                            print(f"⚠️ [TOOL ERROR] {msg}")
                            if not status:
                                print(msg)
                            safe_e = str(e)
                            safe_e = re.sub(
                                r"(api_key|password|secret|token)=[\w\d\-]+",
                                r"\1=[REDACTED]",
                                safe_e,
                                flags=re.IGNORECASE,
                            )
                            safe_e = re.sub(r"(sk-[a-zA-Z0-9]{32,})", "[REDACTED]", safe_e)
                            if tool_span.is_recording():
                                tool_span.set_attribute("tool.status", "error")
                            parts.append(
                                active_provider.format_tool_error(tool_name, safe_e, call_id)
                            )
                            self._emit_journal(
                                "tool_call",
                                {
                                    "task_id": task_id,
                                    "name": tool_name,
                                    "ok": False,
                                    "error": safe_e[:300],
                                },
                                critical=False,
                                session_id=session_id,
                            )
                    else:
                        msg = f"Tool {tool_name} not found"
                        if not status:
                            print(msg)
                        if tool_span.is_recording():
                            tool_span.set_attribute("tool.status", "not_found")
                        parts.append(
                            active_provider.format_tool_error(tool_name, "Tool not found", call_id)
                        )

            if status:
                status.update("[bold cyan]Agent analyzing tool results...")

            print(f"\n📡 [NETWORK] Returning {len(parts)} tool result(s) to LLM... (Awaiting response)")
            t1 = time.time()

            response = await self._send_message_with_backoff(
                chat_session,
                parts,
                active_provider,
                task_id=task_id,
                session_id=session_id,
            )
            print(f"⏱️ [NETWORK] LLM responded in {time.time() - t1:.1f}s")

            # [THE SLIDING WINDOW: History Pruning]
            chat_session, pruned = await active_provider.prune_history(chat_session, MAX_HISTORY_TURNS)
            if status:
                if pruned:
                    status.update("[bold magenta]Context optimization: Pruned stale chat history...")
                else:
                    status.update(
                        "[bold yellow]Context optimization: Skipped pruning (no safe boundary found or under max)..."
                    )

            self._record_tokens(
                response,
                parts,
                wave_id=wave_id,
                schema_tokens=schema_tokens,
            )
            self._record_llm_turn(response, active_provider, task_id, session_id=session_id)
            try:
                o.budget_manager.check_and_harvest()
            except Exception:
                print("Budget threshold reached during tool loop. Stopping execution.", file=sys.stderr)
                raise

        return response
