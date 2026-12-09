#!/usr/bin/env python3
"""Transport security, bearer authn, workspace containment, quotas, and isolation for yani-mcp."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import os
import socket
import stat
import sys
import threading
import time
import tomllib
from collections import deque
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from fastmcp.exceptions import ToolError
from fastmcp.server.dependencies import get_http_headers, get_http_request
from fastmcp.server.middleware import Middleware, MiddlewareContext
from filelock import FileLock

from yani_engine.core._journal_core import _utc_now_iso, read_index, redact_secrets
from yani_engine.core.locks import MultiLoopAsyncLock

ENGINE_ROOT = Path(__file__).resolve().parent.parent.parent
DEFAULT_RPM_LIMIT = 30
DEFAULT_HOURLY_TOKEN_LIMIT = 250_000
DEFAULT_MAX_NEW_CONTENT_BYTES = 1_048_576
DEFAULT_JOURNAL_TAIL_BYTES = 65_536
ALLOWED_LOCAL_HOSTS = frozenset({"127.0.0.1"})
VALID_AUTHZ_MODES = frozenset({"read_verify_only", "gated_execute"})

_WORKSPACE_LOCK_GUARD = threading.Lock()
_WORKSPACE_ASYNC_LOCKS: dict[str, MultiLoopAsyncLock] = {}


class TransportSecurityError(ValueError):
    """Raised when server bind configuration violates loopback/Unix-socket policy."""


@dataclass(frozen=True)
class FastMcpServerConfig:
    """Resolved `[fastmcp_server]` policy configuration."""

    transport: str = "stdio"
    host: str = "127.0.0.1"
    port: int = 8765
    socket_path: str = "~/.yani/mcp.sock"
    authz_mode: str | None = None
    expose_gated_execute: bool = False
    workspace_allowlist: tuple[str, ...] = ()
    bearer_token: str | None = None
    bearer_token_env: str = "YANI_MCP_TOKEN"
    rpm_limit: int = DEFAULT_RPM_LIMIT
    hourly_token_limit: int = DEFAULT_HOURLY_TOKEN_LIMIT
    max_new_content_bytes: int = DEFAULT_MAX_NEW_CONTENT_BYTES
    audit_in_sandbox: bool = False

    def __post_init__(self) -> None:
        resolved_mode = (
            self.authz_mode
            if self.authz_mode is not None
            else ("gated_execute" if self.expose_gated_execute else "read_verify_only")
        )
        if resolved_mode not in VALID_AUTHZ_MODES:
            raise ValueError(
                f"Invalid fastmcp_server.authz_mode '{resolved_mode}'; expected one of {sorted(VALID_AUTHZ_MODES)}"
            )
        object.__setattr__(self, "authz_mode", resolved_mode)

    @classmethod
    def from_repo(cls, repo_root: Path | None = None) -> FastMcpServerConfig:
        """Load `[fastmcp_server]` from repo_root/policies/yani-safety.toml with ENGINE_ROOT fallback."""
        root = repo_root or Path.cwd()
        toml_path = root / "policies" / "yani-safety.toml"
        if not toml_path.is_file():
            toml_path = ENGINE_ROOT / "policies" / "yani-safety.toml"

        raw_cfg: dict[str, Any] = {}
        if toml_path.is_file():
            data = tomllib.loads(toml_path.read_text(encoding="utf-8"))
            section = data.get("fastmcp_server", {})
            if isinstance(section, dict):
                raw_cfg = section

        token_env = str(raw_cfg.get("bearer_token_env", "YANI_MCP_TOKEN"))
        env_token = os.environ.get(token_env)
        raw_allowlist = raw_cfg.get("workspace_allowlist", [])
        allowlist = tuple(str(item) for item in raw_allowlist) if isinstance(raw_allowlist, list) else ()

        return cls(
            transport=str(raw_cfg.get("transport", "stdio")),
            host=str(raw_cfg.get("host", "127.0.0.1")),
            port=int(raw_cfg.get("port", 8765)),
            socket_path=str(raw_cfg.get("socket_path", "~/.yani/mcp.sock")),
            authz_mode=str(raw_cfg.get("authz_mode", "read_verify_only")),
            expose_gated_execute=bool(raw_cfg.get("expose_gated_execute", False)),
            workspace_allowlist=allowlist,
            bearer_token=env_token.strip() if env_token and env_token.strip() else None,
            bearer_token_env=token_env,
            rpm_limit=int(raw_cfg.get("rpm_limit", DEFAULT_RPM_LIMIT)),
            hourly_token_limit=int(raw_cfg.get("hourly_token_limit", DEFAULT_HOURLY_TOKEN_LIMIT)),
            max_new_content_bytes=int(raw_cfg.get("max_new_content_bytes", DEFAULT_MAX_NEW_CONTENT_BYTES)),
            audit_in_sandbox=bool(raw_cfg.get("audit_in_sandbox", False)),
        )


def validate_transport_bind(
    transport: str,
    *,
    host: str | None = None,
    socket_path: str | None = None,
) -> tuple[str, str]:
    """Validate transport & bind target; permit only stdio, Unix socket, or 127.0.0.1."""
    norm_transport = (transport or "stdio").strip().lower()
    if norm_transport == "stdio":
        return ("stdio", "stdio")

    if norm_transport == "unix":
        target_sock = (socket_path or "~/.yani/mcp.sock").strip()
        if not target_sock:
            raise TransportSecurityError("Unix socket path must not be empty")
        return ("unix", target_sock)

    if norm_transport in {"http", "streamable-http", "sse"}:
        if socket_path and not host:
            return ("unix", socket_path.strip())
        norm_host = (host or "").strip()
        if norm_host not in ALLOWED_LOCAL_HOSTS:
            raise TransportSecurityError(
                f"Refusing insecure bind host '{norm_host}'; only 127.0.0.1 or Unix socket is allowed"
            )
        return (norm_transport, norm_host)

    raise TransportSecurityError(f"Unsupported transport '{transport}'")


def enforce_transport_or_exit(
    transport: str,
    *,
    host: str | None = None,
    socket_path: str | None = None,
) -> tuple[str, str]:
    """Validate transport bind target or abort startup with exit code 1."""
    try:
        return validate_transport_bind(transport, host=host, socket_path=socket_path)
    except TransportSecurityError as exc:
        print(f"FATAL: {exc}", file=sys.stderr)
        sys.exit(1)


def bind_unix_socket(socket_path: str | Path) -> socket.socket:
    """Bind an AF_UNIX socket with 0o600 mode and zero race window."""
    target = Path(socket_path).expanduser()
    parent = target.parent

    old_umask = os.umask(0o077)
    try:
        parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        os.chmod(parent, 0o700)
        if target.is_symlink():
            raise PermissionError(f"Refusing to bind symlink socket path: {target}")
        if target.exists():
            st_existing = target.stat()
            if not stat.S_ISSOCK(st_existing.st_mode):
                raise PermissionError(f"Refusing to overwrite non-socket path: {target}")
            probe = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            probe.settimeout(0.2)
            try:
                probe.connect(str(target))
            except OSError:
                pass
            else:
                raise PermissionError(f"Unix socket is already active: {target}")
            finally:
                probe.close()
            target.unlink()

        # Tighten to 0o177 before bind() so Linux AF_UNIX inode starts at 0o600 atomically.
        os.umask(0o177)
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            sock.bind(str(target))
            sock.listen(128)
            mode = stat.S_IMODE(os.stat(target).st_mode)
            if mode != 0o600:
                os.chmod(target, 0o600)
                mode = stat.S_IMODE(os.stat(target).st_mode)
            if mode != 0o600:
                raise PermissionError(f"Unix socket mode expected 0o600, got {oct(mode)}")
            return sock
        except Exception:
            sock.close()
            raise
    finally:
        os.umask(old_umask)


def resolve_allowed_workspace(workspace_path: str, allowlist: Sequence[str | Path]) -> Path:
    """Resolve workspace_path via Path.resolve() and require strict containment in allowlist."""
    if not isinstance(workspace_path, str) or not workspace_path.strip():
        raise ToolError("Forbidden: missing workspace path")
    if not allowlist:
        raise ToolError("Forbidden: workspace_allowlist is empty (fail-closed)")

    raw_parts = Path(workspace_path).parts
    if ".." in raw_parts:
        raise ToolError("Forbidden: path traversal ('..') rejected")

    raw_path = Path(workspace_path).expanduser()
    resolved = raw_path.resolve()
    if not resolved.exists() or not resolved.is_dir():
        raise ToolError(f"Forbidden: workspace directory does not exist: {workspace_path}")

    resolved_roots = [Path(root).expanduser().resolve() for root in allowlist if str(root).strip()]
    if not any(resolved.is_relative_to(root) for root in resolved_roots):
        raise ToolError(f"Forbidden: workspace '{workspace_path}' escapes workspace_allowlist")
    return resolved


def verify_bearer_token(presented: str | None, expected: str | None) -> bool:
    """Constant-time bearer token verification via hmac.compare_digest."""
    if not presented or not expected:
        return False
    return hmac.compare_digest(presented.encode("utf-8"), expected.encode("utf-8"))


def _extract_meta_mapping(context: MiddlewareContext[Any]) -> dict[str, Any]:
    fc = getattr(context, "fastmcp_context", None)
    rc = getattr(fc, "request_context", None) if fc is not None else None
    meta = getattr(rc, "meta", None) if rc is not None else None
    if meta is None:
        return {}
    if isinstance(meta, Mapping):
        return dict(meta)
    out: dict[str, Any] = {}
    for attr in ("authorization", "Authorization", "bearer_token"):
        val = getattr(meta, attr, None)
        if val is not None:
            out[attr] = val
    extra = getattr(meta, "model_extra", None)
    if isinstance(extra, Mapping):
        out.update(extra)
    return out


def extract_bearer_token(
    headers: Mapping[str, str] | None = None,
    meta: Mapping[str, Any] | None = None,
) -> str | None:
    """Extract bearer token from HTTP Authorization header or MCP request metadata."""
    sources: list[Mapping[str, Any]] = []
    if headers:
        sources.append({str(k).lower(): v for k, v in headers.items()})
    if meta:
        sources.append({str(k).lower(): v for k, v in meta.items()})

    for src in sources:
        raw_auth = src.get("authorization")
        if isinstance(raw_auth, str) and raw_auth.strip():
            parts = raw_auth.strip().split(" ", 1)
            if len(parts) == 2 and parts[0].lower() == "bearer":
                tok = parts[1].strip()
                if tok:
                    return tok
        raw_tok = src.get("bearer_token")
        if isinstance(raw_tok, str) and raw_tok.strip():
            return raw_tok.strip()
    return None


def estimate_tokens(text: str) -> int:
    """Deterministic ~4 chars/token estimator used for Plane-T schema & quota accounting."""
    if not text:
        return 0
    return max(1, (len(text) + 3) // 4)


class SlidingWindowQuotaTracker:
    """Thread-safe per-client sliding-window RPM and hourly token quota enforcer."""

    def __init__(
        self,
        *,
        rpm_limit: int = DEFAULT_RPM_LIMIT,
        hourly_token_limit: int = DEFAULT_HOURLY_TOKEN_LIMIT,
        clock: Callable[[], float] | None = None,
    ) -> None:
        self.rpm_limit = max(1, int(rpm_limit))
        self.hourly_token_limit = max(1, int(hourly_token_limit))
        self._clock = clock or time.monotonic
        self._lock = threading.Lock()
        self._rpm_windows: dict[str, deque[float]] = {}
        self._token_windows: dict[str, deque[tuple[float, int]]] = {}

    def _prune_unlocked(self, client_id: str, now: float) -> tuple[deque[float], deque[tuple[float, int]]]:
        rpm_q = self._rpm_windows.setdefault(client_id, deque())
        while rpm_q and (now - rpm_q[0]) >= 60.0:
            rpm_q.popleft()

        tok_q = self._token_windows.setdefault(client_id, deque())
        while tok_q and (now - tok_q[0][0]) >= 3600.0:
            tok_q.popleft()
        return rpm_q, tok_q

    def check_and_consume(self, client_id: str, tokens: int = 0) -> None:
        """Enforce RPM and hourly token quotas atomically before executing a request."""
        now = self._clock()
        req_tokens = max(0, int(tokens))
        with self._lock:
            rpm_q, tok_q = self._prune_unlocked(client_id, now)
            if len(rpm_q) >= self.rpm_limit:
                raise ToolError(f"Rate limit exceeded: max {self.rpm_limit} requests/min")

            used_tokens = sum(t for _, t in tok_q)
            if used_tokens >= self.hourly_token_limit or (used_tokens + req_tokens) > self.hourly_token_limit:
                raise ToolError(f"Token quota exceeded: max {self.hourly_token_limit} tokens/hour")

            rpm_q.append(now)
            if req_tokens > 0:
                tok_q.append((now, req_tokens))

    def record_tokens(self, client_id: str, tokens: int) -> None:
        """Record post-execution output tokens against the client's 1h sliding window."""
        add = max(0, int(tokens))
        if add <= 0:
            return
        now = self._clock()
        with self._lock:
            _, tok_q = self._prune_unlocked(client_id, now)
            tok_q.append((now, add))

    def usage_snapshot(self, client_id: str) -> dict[str, int]:
        """Return current sliding-window RPM and hourly token counts for diagnostics."""
        now = self._clock()
        with self._lock:
            rpm_q, tok_q = self._prune_unlocked(client_id, now)
            return {"rpm": len(rpm_q), "hourly_tokens": sum(t for _, t in tok_q)}


def get_workspace_async_lock(resolved_workspace: Path) -> MultiLoopAsyncLock:
    """Return a loop-safe per-workspace MultiLoopAsyncLock."""
    key = str(resolved_workspace.resolve())
    with _WORKSPACE_LOCK_GUARD:
        lock = _WORKSPACE_ASYNC_LOCKS.get(key)
        if lock is None:
            lock = MultiLoopAsyncLock()
            _WORKSPACE_ASYNC_LOCKS[key] = lock
        return lock


def get_workspace_file_lock(resolved_workspace: Path) -> FileLock:
    """Return a cross-process FileLock scoped strictly to the resolved workspace."""
    yani_dir = resolved_workspace / ".yani"
    yani_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    return FileLock(str(yani_dir / "mcp.lock"), timeout=30)


def workspace_journal_path(resolved_workspace: Path) -> Path:
    """Return `<resolved_workspace>/.yani/journal.jsonl`."""
    return resolved_workspace / ".yani" / "journal.jsonl"


def _append_workspace_journal_sync(resolved_workspace: Path, event: dict[str, Any]) -> dict[str, Any]:
    jpath = workspace_journal_path(resolved_workspace)
    jpath.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    payload = redact_secrets(dict(event))
    payload.setdefault("ts", _utc_now_iso())
    payload.setdefault("workspace", str(resolved_workspace))
    line = (json.dumps(payload, separators=(",", ":"), ensure_ascii=False) + "\n").encode("utf-8")

    with get_workspace_file_lock(resolved_workspace):
        fd = os.open(str(jpath), os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        try:
            os.write(fd, line)
            os.fsync(fd)
        finally:
            os.close(fd)
        try:
            os.chmod(jpath, 0o600)
        except OSError:
            pass
    return payload


async def append_workspace_journal_event(resolved_workspace: Path, event: dict[str, Any]) -> dict[str, Any]:
    """Append a redacted event atomically to `<resolved_workspace>/.yani/journal.jsonl`."""
    return await asyncio.to_thread(_append_workspace_journal_sync, resolved_workspace, event)


def read_workspace_journal_status(
    resolved_workspace: Path,
    *,
    tail_bytes: int = DEFAULT_JOURNAL_TAIL_BYTES,
) -> dict[str, Any]:
    """Read isolated workspace journal tail from `.yani/journal.jsonl` and `.yani/journal/index.json`."""
    jpath = workspace_journal_path(resolved_workspace)
    events: list[dict[str, Any]] = []
    tail_truncated = False
    if jpath.is_file():
        file_size = jpath.stat().st_size
        tail_truncated = file_size > tail_bytes
        offset = max(0, file_size - tail_bytes)
        with open(jpath, "rb") as handle:
            if offset > 0:
                handle.seek(offset)
            chunk = handle.read().decode("utf-8", errors="replace")
        raw_lines = chunk.splitlines()
        if offset > 0 and raw_lines:
            raw_lines = raw_lines[1:]
        for raw_line in raw_lines:
            stripped = raw_line.strip()
            if not stripped:
                continue
            try:
                parsed = json.loads(stripped)
            except json.JSONDecodeError:
                continue
            if isinstance(parsed, dict):
                events.append(parsed)

    durable_sessions = 0
    if (resolved_workspace / ".yani" / "journal").is_dir():
        try:
            idx = read_index(resolved_workspace)
            durable_sessions = len(idx.get("sessions", {}))
        except (OSError, ValueError, json.JSONDecodeError, RuntimeError):
            durable_sessions = 0

    latest = events[-1] if events else None
    return {
        "workspace": str(resolved_workspace),
        "journal_path": str(jpath),
        "event_count": len(events),
        "tail_truncated": tail_truncated,
        "durable_sessions": durable_sessions,
        "latest_event": latest,
    }


def _extract_result_text(result: Any) -> str:
    content = getattr(result, "content", None)
    if isinstance(content, list):
        return "\n".join(getattr(block, "text", str(block)) for block in content)
    return str(result or "")


def _is_http_request_active() -> bool:
    try:
        get_http_request()
        return True
    except RuntimeError:
        return False


def resolve_quota_client_id(
    bearer_token: str | None,
    *,
    session_id: str | None = None,
) -> str:
    """Derive per-session quota key when `mcp-session-id` exists, else token hash (stdio)."""
    tok_hash = hashlib.sha256((bearer_token or "").encode("utf-8")).hexdigest()[:16]
    cleaned_sid = (session_id or "").strip()
    return f"{tok_hash}:{cleaned_sid}" if cleaned_sid else tok_hash


def _extract_session_id(
    headers: Mapping[str, str],
    meta: Mapping[str, Any],
    context: MiddlewareContext[Any],
) -> str:
    lower_h = {str(k).lower(): str(v).strip() for k, v in headers.items() if v}
    if lower_h.get("mcp-session-id"):
        return lower_h["mcp-session-id"]
    lower_m = {str(k).lower(): str(v).strip() for k, v in meta.items() if v}
    if lower_m.get("mcp-session-id") or lower_m.get("session_id"):
        return lower_m.get("mcp-session-id") or lower_m.get("session_id", "")
    fc = getattr(context, "fastmcp_context", None)
    sid = getattr(fc, "session_id", None) if fc is not None else None
    return str(sid).strip() if sid else ""


class AuthzMiddleware(Middleware):
    """Fail-closed bearer authn, workspace containment, quota, and per-workspace lock middleware."""

    def __init__(
        self,
        *,
        workspace_allowlist: Sequence[str | Path],
        bearer_token: str | None,
        authz_mode: str = "read_verify_only",
        rpm_limit: int = DEFAULT_RPM_LIMIT,
        hourly_token_limit: int = DEFAULT_HOURLY_TOKEN_LIMIT,
        quota_tracker: SlidingWindowQuotaTracker | None = None,
        header_provider: Callable[[], Mapping[str, str]] | None = None,
    ) -> None:
        if authz_mode not in VALID_AUTHZ_MODES:
            raise ValueError(f"Invalid authz_mode '{authz_mode}'")
        self.workspace_allowlist = tuple(str(p) for p in workspace_allowlist)
        self._expected_token = bearer_token
        self.authz_mode = authz_mode
        self.quota_tracker = quota_tracker or SlidingWindowQuotaTracker(
            rpm_limit=rpm_limit,
            hourly_token_limit=hourly_token_limit,
        )
        self._has_custom_header_provider = header_provider is not None
        self._header_provider = header_provider or (lambda: get_http_headers(include_all=True))

    async def on_request(self, context: MiddlewareContext[Any], call_next: Any) -> Any:
        if self._has_custom_header_provider or _is_http_request_active():
            headers = self._header_provider() or {}
            meta = _extract_meta_mapping(context)
            presented = extract_bearer_token(headers=headers, meta=meta)
            if not verify_bearer_token(presented, self._expected_token):
                raise ToolError("Unauthorized: missing or invalid bearer token")
        return await call_next(context)

    async def on_call_tool(self, context: MiddlewareContext[Any], call_next: Any) -> Any:
        headers = self._header_provider() or {}
        meta = _extract_meta_mapping(context)
        presented = extract_bearer_token(headers=headers, meta=meta)
        if not verify_bearer_token(presented, self._expected_token):
            raise ToolError("Unauthorized: missing or invalid bearer token")

        tool_name = getattr(context.message, "name", "")
        if tool_name == "yani_gated_execute" and self.authz_mode == "read_verify_only":
            raise ToolError("Forbidden: authz_mode='read_verify_only' prohibits gated execution")

        raw_args = getattr(context.message, "arguments", None) or {}
        if not isinstance(raw_args, Mapping):
            raise ToolError("Forbidden: tool arguments must be a mapping")

        raw_workspace = raw_args.get("workspace") or raw_args.get("workspace_path") or ""
        resolved_ws = resolve_allowed_workspace(str(raw_workspace), self.workspace_allowlist)

        session_id = _extract_session_id(headers, meta, context)
        client_id = resolve_quota_client_id(presented, session_id=session_id)
        input_tokens = estimate_tokens(json.dumps(dict(raw_args), sort_keys=True, default=str))
        self.quota_tracker.check_and_consume(client_id, input_tokens)

        ws_lock = get_workspace_async_lock(resolved_ws)
        async with ws_lock:
            result = await call_next(context)

        self.quota_tracker.record_tokens(client_id, estimate_tokens(_extract_result_text(result)))
        return result
