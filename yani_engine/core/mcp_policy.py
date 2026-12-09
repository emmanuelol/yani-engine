#!/usr/bin/env python3
"""Runtime MCP governance: schema hash pinning, tool whitelists, and bounded envelopes."""

from __future__ import annotations

import hashlib
import json
import re
import tomllib
from enum import StrEnum
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict

ENGINE_ROOT = Path(__file__).resolve().parent.parent.parent
_SAFE_SEGMENT_RE = re.compile(r"[^A-Za-z0-9_.-]+")
_INDEXED_FILES_RE = re.compile(r"\(\d+ files indexed\)")


def _safe_path_segment(value: str) -> str:
    cleaned = _SAFE_SEGMENT_RE.sub("_", value).strip("._")
    return cleaned or "unknown"

DEFAULT_SPAN_BUDGETS_MS: dict[str, int] = {
    "warmup": 60000,
    "query": 5000,
    "diagnostics_sweep": 30000,
    "cli_gate": 45000,
}

PHASE_ALLOWED_TOOLS: dict[str, set[str]] = {
    "diagnostics_sweep": {"diagnostics"},
    "plan": {
        "codegraph_explore",
        "codegraph_node",
        "codegraph_impact",
        "codegraph_callers",
        "codegraph_callees",
        "codegraph_status",
        "definition",
        "references",
        "hover",
        "resolve-library-id",
        "get-library-docs",
        "read_wiki_structure",
        "read_wiki_contents",
        "ask_question",
    },
}


class GateStatus(StrEnum):
    PASSED = "passed"
    FAILED = "failed"
    SKIPPED_MISSING_TOOL = "skipped_missing_tool"
    SKIPPED_POLICY = "skipped_policy"


class FailMode(StrEnum):
    FAIL_CLOSED = "fail_closed"
    FAIL_OPEN = "fail_open"


class SpanBudgetClass(StrEnum):
    WARMUP = "warmup"
    QUERY = "query"
    DIAGNOSTICS_SWEEP = "diagnostics_sweep"
    CLI_GATE = "cli_gate"


class RuntimeSchemaPinError(RuntimeError):
    """Raised when an MCP server's live tool surface violates hash or whitelist pins."""


class McpServerPolicy(BaseModel):
    model_config = ConfigDict(frozen=True)

    server: str
    fail_mode: FailMode = FailMode.FAIL_CLOSED
    span_budget_class: SpanBudgetClass = SpanBudgetClass.QUERY
    max_output_chars: int = 8000
    allowed_tools: tuple[str, ...] = ()
    blocked_tools: tuple[str, ...] = ()
    allow_private_repo_queries: bool = True
    enabled: bool = True


class ToolEnvelope(BaseModel):
    model_config = ConfigDict(frozen=True)

    server: str
    tool: str
    status: str
    content: str = ""
    truncated: bool = False
    emitted_chars: int = 0
    total_chars: int = 0
    artifact_ref: str | None = None


def _tool_name(tool: Any) -> str:
    if isinstance(tool, dict):
        return str(tool.get("name", ""))
    return str(getattr(tool, "name", ""))


def extract_tool_input_schema(tool: Any) -> dict[str, Any]:
    """Extract JSON input schema across dict and mcp 1.x (inputSchema) / 2.x (input_schema)."""
    if isinstance(tool, dict):
        schema = tool.get("inputSchema", tool.get("input_schema"))
    elif hasattr(tool, "inputSchema"):
        schema = tool.inputSchema
    elif hasattr(tool, "input_schema"):
        schema = tool.input_schema
    else:
        schema = None
    return schema if isinstance(schema, dict) else {}


def _normalize_tool(tool: Any) -> dict[str, Any]:
    raw_desc = tool.get("description", "") if isinstance(tool, dict) else getattr(tool, "description", "")
    desc = _INDEXED_FILES_RE.sub("(N files indexed)", str(raw_desc))
    name = str(tool.get("name", "")) if isinstance(tool, dict) else str(getattr(tool, "name", ""))
    return {
        "name": name,
        "description": desc,
        "inputSchema": extract_tool_input_schema(tool),
    }


def compute_tool_schema_hash(tools: list[Any], env: dict[str, str] | None = None) -> str:
    """Compute canonical SHA-256 over sorted tool schemas and sorted surface-shaping env."""
    normalized_tools = sorted(
        (_normalize_tool(t) for t in tools),
        key=lambda item: item["name"],
    )
    sorted_env = {str(k): str(v) for k, v in sorted((env or {}).items())}
    payload = json.dumps(
        {"tools": normalized_tools, "env": sorted_env},
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


class McpPolicyGuard:
    """Enforces MCP tool whitelists, runtime schema hash pins, and bounded outputs."""

    def __init__(
        self,
        policies: dict[str, McpServerPolicy] | None = None,
        lockfile_hashes: dict[str, str] | None = None,
        span_budgets_ms: dict[str, int] | None = None,
        evidence_dir: Path | None = None,
        require_lockfile_pin: bool = True,
    ) -> None:
        self._policies: dict[str, McpServerPolicy] = dict(policies or {})
        self._lockfile_hashes: dict[str, str] = dict(lockfile_hashes or {})
        self._span_budgets_ms: dict[str, int] = dict(DEFAULT_SPAN_BUDGETS_MS)
        if span_budgets_ms:
            self._span_budgets_ms.update(span_budgets_ms)
        self._evidence_dir: Path = evidence_dir or (Path.cwd() / ".yani" / "evidence")
        self._require_lockfile_pin: bool = require_lockfile_pin
        self._session: dict[str, str] = {}
        self._frozen_tool_arrays: dict[str, str] = {}

    @classmethod
    def from_repo(
        cls,
        repo_root: Path,
        *,
        evidence_dir: Path | None = None,
    ) -> McpPolicyGuard:
        """Load policy & lockfile from repo_root, falling back to bundled ENGINE_ROOT."""
        policies: dict[str, McpServerPolicy] = {}
        span_budgets = dict(DEFAULT_SPAN_BUDGETS_MS)
        lockfile_hashes: dict[str, str] = {}
        lockfile_rel = ".mcp.hashes.json"

        toml_path = repo_root / "policies" / "yani-safety.toml"
        if not toml_path.is_file():
            toml_path = ENGINE_ROOT / "policies" / "yani-safety.toml"

        if toml_path.is_file():
            data = tomllib.loads(toml_path.read_text(encoding="utf-8"))
            sb = data.get("span_budgets", {})
            if isinstance(sb, dict):
                for cls_key in ("warmup", "query", "diagnostics_sweep", "cli_gate"):
                    val = sb.get(f"{cls_key}_ms")
                    if isinstance(val, int) and val > 0:
                        span_budgets[cls_key] = val

            mcp_sec = data.get("mcp_security", {})
            if isinstance(mcp_sec, dict) and isinstance(mcp_sec.get("hash_lockfile"), str):
                lockfile_rel = mcp_sec["hash_lockfile"]

            servers = data.get("mcp_servers", {})
            if isinstance(servers, dict):
                for srv_name, cfg in servers.items():
                    if not isinstance(cfg, dict):
                        continue
                    policies[srv_name] = McpServerPolicy(
                        server=srv_name,
                        fail_mode=FailMode(cfg.get("fail_mode", "fail_closed")),
                        span_budget_class=SpanBudgetClass(
                            cfg.get("span_budget_class", "query")
                        ),
                        max_output_chars=int(cfg.get("max_output_chars", 8000)),
                        allowed_tools=tuple(cfg.get("allowed_tools", ())),
                        blocked_tools=tuple(cfg.get("blocked_tools", ())),
                        allow_private_repo_queries=bool(
                            cfg.get("allow_private_repo_queries", True)
                        ),
                        enabled=bool(cfg.get("enabled", True)),
                    )

        lock_path = repo_root / lockfile_rel
        if not lock_path.is_file():
            lock_path = ENGINE_ROOT / lockfile_rel
        if lock_path.is_file():
            raw_lock = json.loads(lock_path.read_text(encoding="utf-8"))
            entries = raw_lock.get("hashes", raw_lock) if isinstance(raw_lock, dict) else {}
            if isinstance(entries, dict):
                for k, v in entries.items():
                    if isinstance(v, str):
                        lockfile_hashes[k] = v
                    elif isinstance(v, dict) and isinstance(v.get("sha256"), str):
                        lockfile_hashes[k] = v["sha256"]

        return cls(
            policies=policies,
            lockfile_hashes=lockfile_hashes,
            span_budgets_ms=span_budgets,
            evidence_dir=evidence_dir or (repo_root / ".yani" / "evidence"),
        )

    def get_policy(self, server: str) -> McpServerPolicy | None:
        return self._policies.get(server)

    def is_server_enabled(self, server: str) -> bool:
        policy = self._policies.get(server)
        return bool(policy is not None and policy.enabled)

    def timeout_ms_for(self, server: str) -> int:
        policy = self._policies.get(server)
        budget_cls = policy.span_budget_class.value if policy else SpanBudgetClass.QUERY.value
        return self._span_budgets_ms.get(budget_cls, DEFAULT_SPAN_BUDGETS_MS["query"])

    def verify_and_filter_tools(
        self,
        server: str,
        tools: list[Any],
        *,
        env: dict[str, str] | None = None,
        profile: str = "root",
    ) -> list[Any]:
        """Verify lockfile + session hash pins, enforce whitelist, and sort tools."""
        policy = self._policies.get(server)
        if policy is None:
            raise RuntimeSchemaPinError(f"Unconfigured MCP server denied: {server}")

        schema_hash = compute_tool_schema_hash(tools, env)

        lock_key = f"{profile}:{server}"
        expected = self._lockfile_hashes.get(lock_key)
        if expected is None:
            if self._require_lockfile_pin and policy.fail_mode == FailMode.FAIL_CLOSED:
                raise RuntimeSchemaPinError(
                    f"Missing lockfile hash pin for fail_closed server {lock_key}"
                )
        elif schema_hash != expected:
            raise RuntimeSchemaPinError(
                f"Lockfile hash mismatch for {lock_key}: expected {expected}, got {schema_hash}"
            )

        prev = self._session.get(server)
        if prev is not None and schema_hash != prev:
            raise RuntimeSchemaPinError(
                f"Mid-session schema drift for {server}: expected {prev}, got {schema_hash}"
            )
        self._session[server] = schema_hash

        blocked = set(policy.blocked_tools)
        allowed = set(policy.allowed_tools)
        present_names = {_tool_name(t) for t in tools}

        if policy.fail_mode == FailMode.FAIL_CLOSED and allowed:
            missing = sorted(allowed - present_names)
            if missing:
                raise RuntimeSchemaPinError(
                    f"Missing whitelisted tools on fail_closed server {server}: {missing}"
                )

        filtered = [
            t
            for t in tools
            if _tool_name(t) not in blocked and (not allowed or _tool_name(t) in allowed)
        ]
        return sorted(filtered, key=_tool_name)

    def authorize_call(
        self,
        server: str,
        tool: str,
        args: dict[str, Any] | None = None,
        *,
        phase: str | None = None,
    ) -> None:
        """Raise PermissionError if server/tool is not authorized by policy or phase."""
        del args
        policy = self._policies.get(server)
        if policy is None:
            raise PermissionError(f"Unconfigured MCP server denied: {server}")
        if tool in policy.blocked_tools:
            raise PermissionError(f"Tool explicitly blocked by policy: {server}.{tool}")
        if policy.allowed_tools and tool not in policy.allowed_tools:
            raise PermissionError(f"Tool not in whitelist for {server}: {tool}")
        if phase is not None:
            phase_allowed = PHASE_ALLOWED_TOOLS.get(phase)
            if phase_allowed is not None and tool not in phase_allowed:
                raise PermissionError(
                    f"Tool {server}.{tool} not permitted in phase {phase}"
                )

    def freeze_tool_array(self, scope: str, tools: list[Any]) -> str:
        """Freeze deterministic tool-array hash for a wave/session scope."""
        digest = compute_tool_schema_hash(tools)
        self._frozen_tool_arrays[scope] = digest
        return digest

    def verify_tool_array_immutable(self, scope: str, tools: list[Any]) -> str:
        """Verify tool array has not mutated since freeze_tool_array(scope, ...)."""
        expected = self._frozen_tool_arrays.get(scope)
        current = compute_tool_schema_hash(tools)
        if expected is not None and current != expected:
            raise RuntimeSchemaPinError(
                f"Tool array mutation forbidden for {scope}: expected {expected}, got {current}"
            )
        return current

    def bound_output(
        self,
        server: str,
        tool: str,
        raw_text: str,
        *,
        max_output_chars: int | None = None,
        evidence_dir: Path | None = None,
    ) -> ToolEnvelope:
        """Bound tool output to max_output_chars, offloading full text to .yani/evidence/."""
        policy = self._policies.get(server)
        limit = max(
            int(
                max_output_chars
                if max_output_chars is not None
                else (policy.max_output_chars if policy else 8000)
            ),
            0,
        )
        total = len(raw_text)
        if total <= limit:
            return ToolEnvelope(
                server=server,
                tool=tool,
                status="ok",
                content=raw_text,
                truncated=False,
                emitted_chars=total,
                total_chars=total,
                artifact_ref=None,
            )

        target_dir = (evidence_dir or self._evidence_dir).resolve()
        target_dir.mkdir(parents=True, exist_ok=True)
        digest = hashlib.sha256(raw_text.encode("utf-8")).hexdigest()[:12]
        filename = f"{_safe_path_segment(server)}_{_safe_path_segment(tool)}_{digest}.txt"
        artifact_path = (target_dir / filename).resolve()
        if not artifact_path.is_relative_to(target_dir):
            raise ValueError(f"Artifact path escapes evidence directory: {artifact_path}")
        artifact_path.write_text(raw_text, encoding="utf-8")
        artifact_ref = str(artifact_path)

        marker = f"\n...[TRUNCATED: {artifact_ref}]...\n"
        if limit < len(marker):
            # Never slice the truncation marker mid-artifact_ref; emit minimal valid JSON within budget.
            bounded = ""
            for candidate in ('{"truncated":true}', '{"t":1}', "{}"):
                if len(candidate) <= limit:
                    bounded = candidate
                    break
        else:
            remaining = limit - len(marker)
            head_len = int(remaining * 0.65)
            tail_len = remaining - head_len
            tail = raw_text[-tail_len:] if tail_len > 0 else ""
            bounded = (raw_text[:head_len] + marker + tail)[:limit]

        return ToolEnvelope(
            server=server,
            tool=tool,
            status="ok",
            content=bounded,
            truncated=True,
            emitted_chars=len(bounded),
            total_chars=total,
            artifact_ref=artifact_ref,
        )
