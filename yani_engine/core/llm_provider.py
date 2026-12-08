from abc import ABC, abstractmethod
import inspect
import json
import logging
import os
import tomllib
import types
import typing
from pathlib import Path
from typing import Any, Dict, List
import uuid

from google import genai
from google.genai.types import Part
import httpx

logger = logging.getLogger(__name__)
DYNAMIC_MEMORY_MARKER = "\n\n# DURABLE SEMANTIC MEMORY (Knowledge Vault)\n"
_REPO_ROOT = Path(__file__).resolve().parent.parent.parent


def _load_plane_t_cache_config() -> tuple[str, int]:
    """Return (anthropic_interactive_cache_ttl, gemini_explicit_cache_min_tokens) from policy."""
    ttl = "1h"
    min_tokens = 4096
    policy_path = Path.cwd() / "policies" / "yani-safety.toml"
    if not policy_path.is_file():
        policy_path = _REPO_ROOT / "policies" / "yani-safety.toml"
    if policy_path.is_file():
        try:
            data = tomllib.loads(policy_path.read_text(encoding="utf-8"))
            plane_t = data.get("plane_t", {})
            if isinstance(plane_t, dict):
                raw_ttl = plane_t.get("anthropic_interactive_cache_ttl")
                if isinstance(raw_ttl, str) and raw_ttl.strip():
                    ttl = raw_ttl.strip()
                raw_min = plane_t.get("gemini_explicit_cache_min_tokens")
                if isinstance(raw_min, int) and raw_min > 0:
                    min_tokens = raw_min
        except (OSError, tomllib.TOMLDecodeError) as exc:
            logger.warning("Failed to parse %s for [plane_t] cache config: %s", policy_path, exc)
    return ttl, min_tokens


def _unwrap_optional(annotation: Any) -> Any:
    origin = typing.get_origin(annotation)
    if origin in (typing.Union, types.UnionType):
        args = [a for a in typing.get_args(annotation) if a is not type(None)]
        if len(args) == 1:
            return args[0]
    return annotation


def _extract_parameters_schema(tool_func) -> dict:
    """Extracts JSON Schema object parameters from a Python callable signature."""
    name = getattr(tool_func, "__name__", "unknown_tool")
    try:
        sig = inspect.signature(tool_func)
    except (TypeError, ValueError):
        sig = inspect.Signature()

    try:
        resolved_hints = typing.get_type_hints(tool_func)
    except Exception:
        resolved_hints = {}

    properties: dict[str, Any] = {}
    required: list[str] = []

    for param_name, param in sig.parameters.items():
        if param_name in ("self", "cls"):
            continue
        if param.kind in (inspect.Parameter.VAR_POSITIONAL, inspect.Parameter.VAR_KEYWORD):
            continue

        raw_ann = resolved_hints.get(param_name, param.annotation)
        annotation = _unwrap_optional(raw_ann)
        origin = typing.get_origin(annotation)
        type_args = typing.get_args(annotation)

        param_type = "string"
        if annotation is int:
            param_type = "integer"
        elif annotation is bool:
            param_type = "boolean"
        elif annotation is float:
            param_type = "number"
        elif annotation is dict or origin in (dict, typing.Dict, typing.Mapping):
            param_type = "object"
        elif annotation is list or origin in (list, tuple, set, typing.List, typing.Sequence):
            param_type = "array"

        prop_schema: dict[str, Any] = {
            "type": param_type,
            "description": f"Parameter {param_name} for {name}",
        }
        if param_type == "array":
            inner = _unwrap_optional(type_args[0]) if type_args else str
            inner_origin = typing.get_origin(inner)
            if inner is dict or inner_origin in (dict, typing.Dict, typing.Mapping):
                prop_schema["items"] = {"type": "object"}
            elif inner is int:
                prop_schema["items"] = {"type": "integer"}
            elif inner is float:
                prop_schema["items"] = {"type": "number"}
            elif inner is bool:
                prop_schema["items"] = {"type": "boolean"}
            else:
                prop_schema["items"] = {"type": "string"}

        properties[param_name] = prop_schema

        if param.default == inspect.Parameter.empty:
            required.append(param_name)

    return {
        "type": "object",
        "properties": properties,
        "required": required,
    }


def _convert_tool_to_openai_schema(tool_func) -> dict:
    """Converts a yani-engine Python/MCP tool signature into an OpenAI-compatible function schema."""
    name = getattr(tool_func, "__name__", "unknown_tool")
    description = getattr(tool_func, "__doc__", "") or ""
    return {
        "type": "function",
        "function": {
            "name": name,
            "description": description.strip()[:1024],
            "parameters": _extract_parameters_schema(tool_func),
        },
    }


def _convert_tool_to_anthropic_schema(tool_func) -> dict:
    """Converts a yani-engine Python/MCP tool callable into an Anthropic Messages tool schema."""
    name = getattr(tool_func, "__name__", "unknown_tool")
    description = (getattr(tool_func, "__doc__", "") or "").strip()[:1024]
    mcp_schema = getattr(tool_func, "_mcp_input_schema", None)
    if isinstance(mcp_schema, dict) and mcp_schema.get("type") == "object":
        input_schema = mcp_schema
    else:
        input_schema = _extract_parameters_schema(tool_func)
    return {
        "name": name,
        "description": description,
        "input_schema": input_schema,
    }


class AbstractLLMProvider(ABC):
    @abstractmethod
    async def create_chat_session(
        self,
        model_name: str,
        tools: List[Any],
        system_instruction: str | None = None,
    ) -> Any:
        pass

    @abstractmethod
    async def send_message(self, session: Any, payload: str | List[Any]) -> Any:
        pass

    @abstractmethod
    def parse_tool_calls(self, response: Any) -> List[Dict]:
        pass

    @abstractmethod
    def format_tool_response(self, tool_name: str, result: str, call_id: str = None) -> Any:
        pass

    @abstractmethod
    def format_tool_error(self, tool_name: str, error: str, call_id: str = None) -> Any:
        pass

    @abstractmethod
    async def prune_history(self, session: Any, max_turns: int) -> tuple[Any, bool]:
        """Prunes the session history to prevent context window bloat. Returns (updated_session, bool_if_pruned)."""
        pass

    async def aclose(self):
        """Cleanup hook for lingering HTTP sessions."""
        pass


class GeminiProvider(AbstractLLMProvider):
    def __init__(self, api_key: str):
        self.client = genai.Client(api_key=api_key)

    async def create_chat_session(
        self,
        model_name: str,
        tools: List[Any],
        system_instruction: str | None = None,
        *,
        session_role: str = "worker",
        allow_history_eviction: bool = True,
    ) -> Any:
        sorted_tools = sorted(
            tools,
            key=lambda t: getattr(t, "__name__", str(t)),
        )
        _, min_tokens = _load_plane_t_cache_config()
        est_tokens = len(system_instruction or "") // 4
        explicit_cache_eligible = est_tokens >= min_tokens
        cfg: dict[str, Any] = {
            "tools": sorted_tools,
            "automatic_function_calling": {"disable": True},
        }
        if system_instruction:
            cfg["system_instruction"] = system_instruction

        if explicit_cache_eligible:
            caches_api = getattr(getattr(self.client, "aio", None), "caches", None)
            create_cache = getattr(caches_api, "create", None)
            if callable(create_cache):
                try:
                    cached = await create_cache(
                        model=model_name,
                        config={
                            "system_instruction": system_instruction,
                            "tools": sorted_tools,
                        },
                    )
                    cache_name = getattr(cached, "name", None)
                    if cache_name:
                        cfg["cached_content"] = cache_name
                except Exception as exc:
                    logger.debug("Gemini explicit context cache skipped: %s", exc)

        session = await self.client.aio.chats.create(
            model=model_name,
            config=cfg,
        )
        session._yani_model = model_name
        session._yani_tools = sorted_tools
        session._yani_system_instruction = system_instruction
        session._yani_session_role = session_role
        session._yani_allow_history_eviction = allow_history_eviction
        session._yani_explicit_cache_eligible = explicit_cache_eligible
        return session

    async def send_message(self, session: Any, payload: str | List[Any]) -> Any:
        return await session.send_message(payload)

    def parse_tool_calls(self, response: Any) -> List[Dict]:
        calls = []
        if response.function_calls:
            for call in response.function_calls:
                calls.append({
                    "id": getattr(call, "id", None) or f"call_{uuid.uuid4().hex[:10]}",
                    "name": call.name,
                    "args": dict(call.args) if call.args else {},
                })
        return calls

    def format_tool_response(self, tool_name: str, result: str, call_id: str = None) -> Any:
        part = Part.from_function_response(name=tool_name, response={"result": result})
        if call_id and hasattr(part.function_response, "id"):
            part.function_response.id = call_id
        return part

    def format_tool_error(self, tool_name: str, error: str, call_id: str = None) -> Any:
        part = Part.from_function_response(name=tool_name, response={"error": error})
        if call_id and hasattr(part.function_response, "id"):
            part.function_response.id = call_id
        return part

    async def prune_history(self, session: Any, max_turns: int) -> tuple[Any, bool]:
        if not getattr(session, "_yani_allow_history_eviction", True):
            return session, False
        history = getattr(session, "history", None) or getattr(session, "_history", None)
        if history is None and hasattr(session, "get_history") and callable(session.get_history):
            history = session.get_history()
        if history is not None and len(history) > max_turns:
            found_safe_boundary = False
            slice_index = -(max_turns - 1)

            while abs(slice_index) <= len(history):
                item = history[slice_index]
                item_role = getattr(item, "role", None) or (item.get("role") if isinstance(item, dict) else None)
                if item_role == "model":
                    found_safe_boundary = True
                    break
                slice_index -= 1

            if found_safe_boundary:
                new_history = [history[0]] + history[slice_index:]
                cfg: dict[str, Any] = {
                    "tools": getattr(session, "_yani_tools", []),
                    "automatic_function_calling": {"disable": True},
                }
                sys_inst = getattr(session, "_yani_system_instruction", None)
                if sys_inst:
                    cfg["system_instruction"] = sys_inst
                new_session = await self.client.aio.chats.create(
                    model=getattr(session, "_yani_model", "gemini-3.6-flash"),
                    config=cfg,
                    history=new_history,
                )
                new_session._yani_model = getattr(session, "_yani_model", "gemini-3.6-flash")
                new_session._yani_tools = getattr(session, "_yani_tools", [])
                new_session._yani_system_instruction = sys_inst
                return new_session, True
        return session, False

    async def aclose(self):
        aio = getattr(self.client, "aio", None)
        close_fn = getattr(aio, "aclose", None)
        if callable(close_fn):
            await close_fn()


class AnthropicUsageCompat:
    """Bridges Anthropic usage fields to usage_metadata attributes for cross-provider callers."""

    def __init__(self, usage: Any):
        in_tok = getattr(usage, "input_tokens", 0) or 0
        cache_create = getattr(usage, "cache_creation_input_tokens", 0) or 0
        cache_read = getattr(usage, "cache_read_input_tokens", 0) or 0
        out_tok = getattr(usage, "output_tokens", 0) or 0
        self.prompt_token_count = in_tok + cache_create + cache_read
        self.candidates_token_count = out_tok
        self.total_token_count = self.prompt_token_count + out_tok


class AnthropicResponse:
    """Normalized response envelope for AnthropicProvider."""

    def __init__(self, raw_response: Any):
        self.raw = raw_response
        self.content = list(getattr(raw_response, "content", None) or [])
        self.stop_reason = getattr(raw_response, "stop_reason", None)
        self.usage = getattr(raw_response, "usage", None)
        self.usage_metadata = AnthropicUsageCompat(self.usage) if self.usage is not None else None

        text_parts: list[str] = []
        for block in self.content:
            b_type = getattr(block, "type", None) or (block.get("type") if isinstance(block, dict) else None)
            if b_type == "text":
                t = getattr(block, "text", None) if not isinstance(block, dict) else block.get("text")
                if t:
                    text_parts.append(str(t))
        self.text = "\n".join(text_parts)


def _serialize_anthropic_block(block: Any) -> dict | None:
    if isinstance(block, dict):
        b_type = block.get("type")
        if b_type == "text":
            return {"type": "text", "text": str(block.get("text", ""))}
        if b_type == "tool_use":
            inp = block.get("input")
            return {
                "type": "tool_use",
                "id": block.get("id") or f"toolu_{uuid.uuid4().hex[:12]}",
                "name": block.get("name", "unknown"),
                "input": inp if isinstance(inp, dict) else {},
            }
        if b_type == "thinking":
            return {
                "type": "thinking",
                "thinking": block.get("thinking", ""),
                "signature": block.get("signature", ""),
            }
        if b_type == "redacted_thinking":
            return {"type": "redacted_thinking", "data": block.get("data", "")}
        return dict(block)

    b_type = getattr(block, "type", None)
    if b_type == "text":
        return {"type": "text", "text": getattr(block, "text", "")}
    if b_type == "tool_use":
        inp = getattr(block, "input", {})
        return {
            "type": "tool_use",
            "id": getattr(block, "id", None) or f"toolu_{uuid.uuid4().hex[:12]}",
            "name": getattr(block, "name", "unknown"),
            "input": inp if isinstance(inp, dict) else {},
        }
    if b_type == "thinking":
        return {
            "type": "thinking",
            "thinking": getattr(block, "thinking", ""),
            "signature": getattr(block, "signature", ""),
        }
    if b_type == "redacted_thinking":
        return {"type": "redacted_thinking", "data": getattr(block, "data", "")}
    return None


class AnthropicProvider(AbstractLLMProvider):
    """Native Anthropic Messages API provider with prompt caching and assistant-boundary pruning."""

    def __init__(self, api_key: str, max_tokens: int | None = None):
        from anthropic import AsyncAnthropic

        if max_tokens is None:
            raw_env = os.environ.get("YANI_MAX_TOKENS", "").strip()
            if raw_env.isdigit() and int(raw_env) > 0:
                max_tokens = int(raw_env)
            else:
                max_tokens = 8192
        self.max_tokens = max_tokens
        self.client = AsyncAnthropic(api_key=api_key, max_retries=0, timeout=120.0)

    async def create_chat_session(
        self,
        model_name: str,
        tools: List[Any],
        system_instruction: str | None = None,
        *,
        session_role: str = "worker",
        allow_history_eviction: bool = True,
    ) -> Any:
        sorted_tools = sorted(
            (t for t in tools if callable(t)),
            key=lambda t: getattr(t, "__name__", ""),
        )
        anthropic_tools = [_convert_tool_to_anthropic_schema(t) for t in sorted_tools]
        ttl, _ = _load_plane_t_cache_config()
        cache_control: dict[str, Any] = (
            {"type": "ephemeral", "ttl": ttl}
            if session_role == "brain"
            else {"type": "ephemeral"}
        )

        system_blocks: list[dict[str, Any]] = []
        if system_instruction:
            if DYNAMIC_MEMORY_MARKER in system_instruction:
                static_part, dynamic_part = system_instruction.split(DYNAMIC_MEMORY_MARKER, 1)
                system_blocks = [
                    {
                        "type": "text",
                        "text": static_part,
                        "cache_control": cache_control,
                    },
                    {
                        "type": "text",
                        "text": "# DURABLE SEMANTIC MEMORY (Knowledge Vault)\n" + dynamic_part,
                    },
                ]
            else:
                system_blocks = [
                    {
                        "type": "text",
                        "text": system_instruction,
                        "cache_control": cache_control,
                    }
                ]

        return {
            "model": model_name,
            "_history": [],
            "tools": anthropic_tools,
            "system": system_blocks,
            "max_tokens": self.max_tokens,
            "session_role": session_role,
            "allow_history_eviction": allow_history_eviction,
        }

    async def send_message(self, session: Any, payload: str | List[Any]) -> AnthropicResponse:
        candidate_history = list(session["_history"])

        if isinstance(payload, list):
            user_blocks: list[dict[str, Any]] = []
            for part in payload:
                if isinstance(part, dict) and part.get("type") == "tool_result":
                    user_blocks.append(part)
                else:
                    user_blocks.append({"type": "text", "text": str(part)})
            candidate_history.append({"role": "user", "content": user_blocks})
        else:
            candidate_history.append({"role": "user", "content": str(payload)})

        req_kwargs: dict[str, Any] = {
            "model": session["model"],
            "max_tokens": session.get("max_tokens", 8192),
            "messages": candidate_history,
        }
        if session.get("system"):
            req_kwargs["system"] = session["system"]
        if session.get("tools"):
            req_kwargs["tools"] = session["tools"]

        raw_response = await self.client.messages.create(**req_kwargs)
        assistant_blocks = [
            b for b in (_serialize_anthropic_block(blk) for blk in (getattr(raw_response, "content", None) or []))
            if b is not None
        ]
        if not assistant_blocks:
            assistant_blocks = [{"type": "text", "text": "(empty response)"}]
        candidate_history.append({"role": "assistant", "content": assistant_blocks})
        session["_history"] = candidate_history

        return AnthropicResponse(raw_response)

    def parse_tool_calls(self, response: Any) -> List[Dict]:
        calls: list[dict[str, Any]] = []
        for block in getattr(response, "content", None) or []:
            is_dict = isinstance(block, dict)
            b_type = block.get("type") if is_dict else getattr(block, "type", None)
            if b_type != "tool_use":
                continue
            call_id = (block.get("id") if is_dict else getattr(block, "id", None)) or f"toolu_{uuid.uuid4().hex[:12]}"
            name = (block.get("name") if is_dict else getattr(block, "name", "unknown")) or "unknown"
            raw_inp = block.get("input", {}) if is_dict else getattr(block, "input", {})
            if isinstance(raw_inp, dict):
                args = raw_inp
            elif isinstance(raw_inp, str):
                try:
                    parsed = json.loads(raw_inp)
                    args = parsed if isinstance(parsed, dict) else {}
                except json.JSONDecodeError:
                    args = {}
            else:
                args = {}
            calls.append({"id": call_id, "name": name, "args": args})
        return calls

    def format_tool_response(self, tool_name: str, result: str, call_id: str = None) -> Any:
        return {
            "type": "tool_result",
            "tool_use_id": call_id or f"toolu_{uuid.uuid4().hex[:12]}",
            "content": str(result),
        }

    def format_tool_error(self, tool_name: str, error: str, call_id: str = None) -> Any:
        return {
            "type": "tool_result",
            "tool_use_id": call_id or f"toolu_{uuid.uuid4().hex[:12]}",
            "content": f"Error: {error}",
            "is_error": True,
        }

    async def prune_history(self, session: Any, max_turns: int) -> tuple[Any, bool]:
        """Prune history cutting strictly on role=='assistant' so [history[0]] + history[slice_index:]
        always preserves user -> assistant -> user alternation, thinking+signature blocks, and
        tool_use/tool_result pairing."""
        if not session.get("allow_history_eviction", True):
            return session, False
        history = session.get("_history", [])
        if len(history) <= max_turns:
            return session, False

        slice_index = -(max_turns - 1)
        while abs(slice_index) < len(history):
            pos = len(history) + slice_index
            if pos < 2:
                break
            if history[slice_index].get("role") == "assistant":
                session["_history"] = [history[0]] + history[slice_index:]
                return session, True
            slice_index -= 1

        return session, False

    async def aclose(self):
        await self.client.close()


class MockUsage:
    def __init__(self, count):
        self.total_token_count = count


class LocalResponse:
    def __init__(self, msg, usage_obj):
        self.text = msg.get("content", "") or ""
        self.function_calls = msg.get("tool_calls", None)
        self.usage_metadata = usage_obj


class LocalProvider(AbstractLLMProvider):
    """Interfaces with a local Ollama or vLLM instance using standard OpenAI schema."""

    def __init__(self, base_url: str = "http://localhost:11434/v1"):
        self.base_url = base_url
        self.client = httpx.AsyncClient(timeout=120.0)

    async def create_chat_session(
        self,
        model_name: str,
        tools: List[Any],
        system_instruction: str | None = None,
        *,
        session_role: str = "worker",
        allow_history_eviction: bool = True,
    ) -> Any:
        sorted_tools = sorted(
            (t for t in tools if callable(t)),
            key=lambda t: getattr(t, "__name__", ""),
        )
        openai_tools = [_convert_tool_to_openai_schema(t) for t in sorted_tools]
        return {
            "model": model_name,
            "_history": [],
            "tools": openai_tools,
            "system_instruction": system_instruction,
            "session_role": session_role,
            "allow_history_eviction": allow_history_eviction,
        }

    async def send_message(self, session: Any, payload: str | List[Any]) -> Any:
        candidate_history = list(session["_history"])

        if isinstance(payload, list):
            for part in payload:
                if isinstance(part, dict) and part.get("role") == "tool":
                    candidate_history.append(part)
                else:
                    candidate_history.append({"role": "user", "content": str(part)})
        else:
            candidate_history.append({"role": "user", "content": str(payload)})

        messages = list(candidate_history)
        if session.get("system_instruction"):
            messages = [{"role": "system", "content": session["system_instruction"]}] + messages

        request_body: dict[str, Any] = {
            "model": session["model"],
            "messages": messages,
        }

        if session.get("tools"):
            request_body["tools"] = session["tools"]
            request_body["tool_choice"] = "auto"

        response = await self.client.post(
            f"{self.base_url}/chat/completions",
            json=request_body,
        )
        response.raise_for_status()
        data = response.json()

        message = data["choices"][0]["message"]
        candidate_history.append(message)

        session["_history"] = candidate_history

        usage_data = data.get("usage", {})
        return LocalResponse(message, MockUsage(usage_data.get("total_tokens", 0)))

    def parse_tool_calls(self, response: Any) -> List[Dict]:
        calls = []
        raw_tool_calls = getattr(response, "function_calls", None)
        if raw_tool_calls:
            for call in raw_tool_calls:
                if isinstance(call, dict) and "function" in call:
                    func_data = call["function"]
                    args_raw = func_data.get("arguments", "{}")

                    try:
                        args = json.loads(args_raw) if isinstance(args_raw, str) else args_raw
                        if not isinstance(args, dict):
                            args = {}
                    except json.JSONDecodeError:
                        args = {}

                    call_id = call.get("id") or f"call_{uuid.uuid4().hex[:10]}"
                    call["id"] = call_id

                    calls.append({
                        "id": call_id,
                        "name": func_data.get("name", "unknown"),
                        "args": args,
                    })
        return calls

    def format_tool_response(self, tool_name: str, result: str, call_id: str = None) -> Any:
        call_id = call_id or f"call_{uuid.uuid4().hex[:10]}"
        return {"role": "tool", "name": tool_name, "content": result, "tool_call_id": call_id}

    def format_tool_error(self, tool_name: str, error: str, call_id: str = None) -> Any:
        call_id = call_id or f"call_{uuid.uuid4().hex[:10]}"
        return {"role": "tool", "name": tool_name, "content": f"Error: {error}", "tool_call_id": call_id}

    async def prune_history(self, session: Any, max_turns: int) -> tuple[Any, bool]:
        if not session.get("allow_history_eviction", True):
            return session, False
        history = session["_history"]
        if len(history) > max_turns:
            found_safe_boundary = False
            slice_index = -(max_turns - 1)

            while abs(slice_index) <= len(history):
                item = history[slice_index]
                if item.get("role") == "user":
                    found_safe_boundary = True
                    break
                slice_index -= 1

            if found_safe_boundary:
                session["_history"] = [history[0]] + history[slice_index:]
                return session, True

        return session, False

    async def aclose(self):
        await self.client.aclose()


class AntigravityProvider(AbstractLLMProvider):
    """Hooks directly into the native 'agy' client to use native account credits."""

    def __init__(self):
        try:
            from agy.core.session import AgySession

            self.agy_session = AgySession()
        except ImportError:
            raise RuntimeError("CRITICAL: Antigravity native modules not found. Are you running inside agy?")

    async def create_chat_session(
        self,
        model_name: str,
        tools: List[Any],
        system_instruction: str | None = None,
    ) -> Any:
        session = await self.agy_session.spawn_agent(
            model=model_name,
            tools=tools,
            enforce_json=False,
        )
        if system_instruction:
            try:
                session._yani_pending_sys_inst = system_instruction
            except AttributeError:
                pass
        return session

    async def send_message(self, session: Any, payload: str | List[Any]) -> Any:
        pending = getattr(session, "_yani_pending_sys_inst", None)
        if pending and isinstance(payload, str):
            payload = f"{pending}\n\n{payload}"
            try:
                session._yani_pending_sys_inst = None
            except AttributeError:
                pass
        return await session.send(payload)

    def parse_tool_calls(self, response: Any) -> List[Dict]:
        calls = []
        if getattr(response, "tool_calls", None):
            for call in response.tool_calls:
                args_raw = call.arguments
                try:
                    args = args_raw if isinstance(args_raw, dict) else json.loads(args_raw)
                    if not isinstance(args, dict):
                        args = {}
                except (json.JSONDecodeError, TypeError):
                    args = {}

                calls.append({
                    "id": getattr(call, "id", None) or f"call_{uuid.uuid4().hex[:10]}",
                    "name": call.name,
                    "args": args,
                })
        return calls

    def format_tool_response(self, tool_name: str, result: str, call_id: str = None) -> Any:
        from agy.core.types import ToolResult

        return ToolResult(name=tool_name, content=result, tool_call_id=call_id)

    def format_tool_error(self, tool_name: str, error: str, call_id: str = None) -> Any:
        from agy.core.types import ToolResult

        return ToolResult(name=tool_name, content=f"Error: {error}", is_error=True, tool_call_id=call_id)

    async def prune_history(self, session: Any, max_turns: int) -> tuple[Any, bool]:
        if hasattr(session, "truncate_context"):
            session.truncate_context(keep_recent=max_turns)
            return session, True
        return session, False
