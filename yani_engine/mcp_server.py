#!/usr/bin/env python3
"""FastMCP read/verify facade and authz-hardened gated-execute server (`yani-mcp`)."""

from __future__ import annotations

import ast
import asyncio
import json
import os
import shutil
import subprocess
import sys
import tomllib
from collections.abc import Awaitable, Callable, Mapping
from pathlib import Path
from typing import Any

from fastmcp import FastMCP
from fastmcp.exceptions import ToolError
from fastmcp.server.middleware import Middleware, MiddlewareContext

from yani_engine.core._gate_core import (
    GateResult,
    format_bounded_digest,
    load_gate_policy,
    run_plane_c_gates,
)
from yani_engine.core.locks import MultiLoopAsyncLock
from yani_engine.core.mcp_authz import (
    AuthzMiddleware,
    FastMcpServerConfig,
    SlidingWindowQuotaTracker,
    TransportSecurityError,
    append_workspace_journal_event,
    bind_unix_socket,
    enforce_transport_or_exit,
    read_workspace_journal_status,
    resolve_allowed_workspace,
    validate_transport_bind,
)
from yani_engine.core.planner import SymbolRef, WavePlanner, resolve_enclosing_symbol
from yani_engine.core.sandbox import execute_bash
from yani_engine.core.task_executor import (
    _compute_import_dependents,
    run_scoped_diagnostics_sweep,
)

__all__ = [
    "AuthzMiddleware",
    "FastMcpServerConfig",
    "JournalAuditMiddleware",
    "MissingToolchainError",
    "TransportSecurityError",
    "bind_unix_socket",
    "check_audit_toolchain",
    "create_mcp_server",
    "enforce_transport_or_exit",
    "run_mcp_server",
    "validate_audit_toolchain_or_exit",
    "validate_transport_bind",
]

REQUIRED_AUDIT_CLIS = ("gitleaks", "semgrep", "trivy")
MAX_BLAST_RADIUS_CHARS = 800
MAX_FACADE_CHARS = 1200
_CWD_EXEC_LOCK = MultiLoopAsyncLock()


class MissingToolchainError(RuntimeError):
    """Raised when required Plane-C CLIs or Docker sandbox binary are unavailable."""


def check_audit_toolchain(
    repo_root: Path | None = None,
    *,
    audit_in_sandbox: bool = False,
    which_fn: Callable[[str], str | None] | None = None,
) -> list[str]:
    """Return missing required binaries for Plane-C audit execution."""
    which = which_fn or shutil.which
    if audit_in_sandbox:
        return [] if which("docker") else ["docker"]

    root = repo_root or Path.cwd()
    policy = load_gate_policy(root)
    gates = policy.get("gates", {}) if isinstance(policy, dict) else {}

    missing: list[str] = []
    for cli in REQUIRED_AUDIT_CLIS:
        gate_cfg = gates.get(cli, {}) if isinstance(gates, dict) else {}
        enabled = bool(gate_cfg.get("enabled", True))
        block_missing = bool(gate_cfg.get("block_on_missing_tool", True))
        if enabled and block_missing and not which(cli):
            missing.append(cli)
    return missing


def validate_audit_toolchain_or_exit(
    *,
    repo_root: Path | None = None,
    audit_in_sandbox: bool = False,
    which_fn: Callable[[str], str | None] | None = None,
) -> None:
    """Fail fast at startup if required Plane-C audit binaries are absent."""
    missing = check_audit_toolchain(
        repo_root=repo_root,
        audit_in_sandbox=audit_in_sandbox,
        which_fn=which_fn,
    )
    if missing:
        print(
            f"FATAL: Missing required Plane-C toolchain binaries: {', '.join(missing)}",
            file=sys.stderr,
        )
        sys.exit(1)


def _bounded_json(payload: dict[str, Any], *, max_chars: int = MAX_FACADE_CHARS) -> str:
    """Serialize payload into valid compact JSON strictly <= max_chars."""
    rendered = json.dumps(payload, separators=(",", ":"), ensure_ascii=False)
    if len(rendered) <= max_chars:
        return rendered

    trimmed = dict(payload)
    trimmed["truncated"] = True
    for list_cap in (5, 2, 0):
        candidate = dict(trimmed)
        for key, val in list(candidate.items()):
            if isinstance(val, list):
                candidate[key] = val[:list_cap]
            elif isinstance(val, str) and key not in {"ok", "valid", "blocked", "stage"} and len(val) > 120:
                candidate[key] = val[:117] + "..."
        out = json.dumps(candidate, separators=(",", ":"), ensure_ascii=False)
        if len(out) <= max_chars:
            return out

    # Strip non-essential string fields before minimal fallback
    for str_cap in (48, 16):
        candidate = {
            k: (v[:str_cap] if isinstance(v, str) else ([] if isinstance(v, list) else v))
            for k, v in trimmed.items()
        }
        out = json.dumps(candidate, separators=(",", ":"), ensure_ascii=False)
        if len(out) <= max_chars:
            return out

    fallback: dict[str, Any] = {"truncated": True}
    for key in ("ok", "valid", "blocked", "count"):
        if key in payload:
            fallback[key] = payload[key]
    return json.dumps(fallback, separators=(",", ":"), ensure_ascii=False)[:max_chars]


def _resolve_contained_path(workspace: Path, raw_rel: str) -> Path:
    if not raw_rel or not isinstance(raw_rel, str):
        raise ToolError("Forbidden: missing relative path")
    rel_obj = Path(raw_rel)
    if rel_obj.is_absolute() or ".." in rel_obj.parts:
        raise ToolError(f"Forbidden: invalid relative path '{raw_rel}'")
    resolved = (workspace / rel_obj).resolve()
    if not resolved.is_relative_to(workspace):
        raise ToolError(f"Forbidden: path '{raw_rel}' escapes workspace")
    return resolved


def _validate_plan_file(plan_file: Path) -> dict[str, Any]:
    try:
        plan = json.loads(plan_file.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        return {"valid": False, "task_count": 0, "errors": [f"Cannot read/parse JSON: {exc}"]}

    if not isinstance(plan, dict):
        return {"valid": False, "task_count": 0, "errors": ["Root plan must be a JSON object"]}

    tasks = plan.get("tasks")
    if not isinstance(tasks, list) or not tasks:
        return {"valid": False, "task_count": 0, "errors": ["'tasks' must be a non-empty list"]}

    errors: list[str] = []
    seen: set[str] = set()
    for idx, task in enumerate(tasks):
        if not isinstance(task, dict):
            errors.append(f"Task {idx}: must be a JSON object")
            continue
        tid = task.get("id")
        label = tid.strip() if isinstance(tid, str) and tid.strip() else str(idx)
        if not isinstance(tid, str) or not tid.strip():
            errors.append(f"Task {idx}: missing 'id'")
        files_touched = task.get("files_touched")
        if not isinstance(files_touched, list) or not files_touched:
            errors.append(f"Task {label}: missing non-empty 'files_touched'")
        else:
            for item in files_touched:
                if not isinstance(item, str) or not item.strip():
                    errors.append(f"Task {label}: invalid file entry")
                    continue
                norm = item.strip().replace("\\", "/").removeprefix("./")
                if norm in seen:
                    errors.append(f"Overlap on '{norm}'")
                seen.add(norm)
        verification = task.get("verification")
        if not isinstance(verification, dict) or not isinstance(verification.get("command"), str) or not verification["command"].strip():
            errors.append(f"Task {label}: missing verification.command")

    return {"valid": len(errors) == 0, "task_count": len(tasks), "errors": errors}


def _scan_ast_references(workspace: Path, target_symbol: str, file_path: str) -> set[SymbolRef]:
    target_stem = Path(file_path).stem
    refs: set[SymbolRef] = set()
    for py_file in sorted(workspace.rglob("*.py")):
        if ".yani" in py_file.parts or ".git" in py_file.parts:
            continue
        rel = py_file.relative_to(workspace).as_posix()
        try:
            src = py_file.read_text(encoding="utf-8")
            tree = ast.parse(src)
        except (OSError, SyntaxError):
            continue

        matched_lines: list[int] = []
        for node in ast.walk(tree):
            if (
                (isinstance(node, ast.ImportFrom) and node.module and target_stem in node.module)
                or (isinstance(node, ast.Name) and node.id == target_symbol)
                or (isinstance(node, ast.Attribute) and node.attr == target_symbol)
            ):
                matched_lines.append(getattr(node, "lineno", 1))

        for line_no in matched_lines:
            refs.add(resolve_enclosing_symbol(rel, line_no, repo_root=workspace))
    return refs


def _load_max_union_symbols(workspace: Path) -> int:
    toml_path = workspace / "policies" / "yani-safety.toml"
    if not toml_path.is_file():
        toml_path = Path(__file__).resolve().parent.parent / "policies" / "yani-safety.toml"
    if toml_path.is_file():
        data = tomllib.loads(toml_path.read_text(encoding="utf-8"))
        val = data.get("blast_radius", {}).get("max_union_symbols")
        if isinstance(val, int) and val > 0:
            return val
    return 20


async def _default_sandbox_audit(resolved_ws: Path, files: list[str] | None) -> list[GateResult]:
    """Run Plane-C gates inside the `yani-base:latest` container image offline."""
    gate_core = Path(__file__).resolve().parent / "core" / "_gate_core.py"
    files_arg = json.dumps(files)
    py_script = (
        "import json, sys; from pathlib import Path; "
        "sys.path.insert(0, '/tmp'); "
        "import _gate_core as gc; "
        f"res = gc.run_plane_c_gates(Path('/workspace'), files={files_arg}); "
        "print(json.dumps(gc.results_to_dicts(res)))"
    )
    proc = await asyncio.to_thread(
        subprocess.run,
        [
            "docker",
            "run",
            "--rm",
            "--network=none",
            "-v",
            f"{resolved_ws}:/workspace:ro",
            "-v",
            f"{gate_core}:/tmp/_gate_core.py:ro",
            "yani-base:latest",
            "python3",
            "-c",
            py_script,
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0 or not proc.stdout.strip():
        return [
            GateResult(
                gate="sandbox_audit",
                status="failed",
                blocking=True,
                finding_count=1,
                note=(proc.stderr or proc.stdout or "sandbox audit failed")[:120],
            )
        ]
    raw_items = json.loads(proc.stdout.strip().splitlines()[-1])
    return [GateResult(**item) for item in raw_items]


class JournalAuditMiddleware(Middleware):
    """Persist per-workspace audit events into `<resolved_workspace>/.yani/journal.jsonl`."""

    def __init__(self, workspace_allowlist: tuple[str, ...]) -> None:
        self.workspace_allowlist = workspace_allowlist

    async def on_call_tool(self, context: MiddlewareContext[Any], call_next: Any) -> Any:
        raw_args = getattr(context.message, "arguments", None) or {}
        raw_ws = raw_args.get("workspace") or raw_args.get("workspace_path") or ""
        resolved_ws = resolve_allowed_workspace(str(raw_ws), self.workspace_allowlist)
        result = await call_next(context)
        await append_workspace_journal_event(
            resolved_ws,
            {
                "event": "mcp_tool_call",
                "tool": getattr(context.message, "name", "unknown"),
                "status": "ok",
            },
        )
        return result


def create_mcp_server(
    cfg: FastMcpServerConfig,
    *,
    quota_tracker: SlidingWindowQuotaTracker | None = None,
    header_provider: Callable[[], Mapping[str, str]] | None = None,
    sandbox_audit_runner: Callable[[Path, list[str] | None], Awaitable[list[GateResult]]] | None = None,
    mcp_sessions: dict[str, Any] | None = None,
) -> FastMCP:
    """Construct the `yani-mcp` FastMCP server with AuthzMiddleware and bounded facade tools."""
    server = FastMCP("yani-mcp")
    server.add_middleware(
        AuthzMiddleware(
            workspace_allowlist=cfg.workspace_allowlist,
            bearer_token=cfg.bearer_token,
            rpm_limit=cfg.rpm_limit,
            hourly_token_limit=cfg.hourly_token_limit,
            quota_tracker=quota_tracker,
            header_provider=header_provider,
        )
    )
    server.add_middleware(JournalAuditMiddleware(cfg.workspace_allowlist))

    audit_runner = sandbox_audit_runner or _default_sandbox_audit
    sessions = mcp_sessions or {}

    @server.tool
    async def yani_blast_radius(
        workspace: str,
        target_symbol: str,
        file_path: str,
        line: int = 1,
    ) -> str:
        """Compute bounded AST+LSP blast radius for a symbol."""
        ws = resolve_allowed_workspace(workspace, cfg.workspace_allowlist)
        _resolve_contained_path(ws, file_path)
        max_union = _load_max_union_symbols(ws)

        if "codegraph" in sessions and "mcp_language_server" in sessions:
            planner = WavePlanner(mcp_sessions=sessions, lsp_enabled=True)
            consensus = await planner.compute_consensus_blast_radius(
                target_symbol,
                file_path,
                line=line,
                max_union_symbols=max_union,
                lsp_enabled=True,
                repo_root=ws,
            )
            keys = sorted(ref.key() for ref in consensus.union_symbols)
            blocked = consensus.blocked
        else:
            refs = await asyncio.to_thread(_scan_ast_references, ws, target_symbol, file_path)
            keys = sorted(ref.key() for ref in refs)
            blocked = len(keys) > max_union

        return _bounded_json(
            {
                "ok": not blocked,
                "blocked": blocked,
                "count": len(keys),
                "max_union": max_union,
                "symbols": keys,
            },
            max_chars=MAX_BLAST_RADIUS_CHARS,
        )

    @server.tool
    async def yani_validate_plan(workspace: str, plan_path: str = "plan.json") -> str:
        """Validate atomic plan.json structure and non-overlapping files."""
        ws = resolve_allowed_workspace(workspace, cfg.workspace_allowlist)
        plan_file = _resolve_contained_path(ws, plan_path)
        res = await asyncio.to_thread(_validate_plan_file, plan_file)
        return _bounded_json(res, max_chars=MAX_FACADE_CHARS)

    @server.tool
    async def yani_diff_audit(workspace: str, files: list[str] | None = None) -> str:
        """Run Plane-C deterministic security gates and return bounded digest."""
        ws = resolve_allowed_workspace(workspace, cfg.workspace_allowlist)
        scoped: list[str] | None = None
        if files is not None:
            scoped = [_resolve_contained_path(ws, f).relative_to(ws).as_posix() for f in files]

        if cfg.audit_in_sandbox:
            results = await audit_runner(ws, scoped)
        else:
            results = await asyncio.to_thread(run_plane_c_gates, ws, files=scoped)
        return format_bounded_digest(results, max_chars=MAX_FACADE_CHARS)

    @server.tool
    async def yani_journal_status(workspace: str) -> str:
        """Read isolated workspace journal status summary."""
        ws = resolve_allowed_workspace(workspace, cfg.workspace_allowlist)
        status = await asyncio.to_thread(read_workspace_journal_status, ws)
        return _bounded_json(status, max_chars=MAX_FACADE_CHARS)

    if cfg.expose_gated_execute:

        @server.tool
        async def yani_gated_execute(
            workspace: str,
            command: str = "",
            target_file: str = "",
            new_content: str = "",
        ) -> str:
            """Execute gated workspace mutation through sandbox, Plane-C, diagnostics, and Diff-Gate."""
            ws = resolve_allowed_workspace(workspace, cfg.workspace_allowlist)
            resolved_target: Path | None = None
            existed = False
            orig_bytes: bytes | None = None
            pre_sources: dict[str, str] = {}
            post_sources: dict[str, str] = {}
            staged_file: Path | None = None

            if target_file:
                resolved_target = _resolve_contained_path(ws, target_file)
                existed = resolved_target.exists()
                if existed:
                    orig_bytes = resolved_target.read_bytes()
                    pre_sources[target_file] = orig_bytes.decode("utf-8", errors="replace")
                tmp_dir = ws / ".yani" / "tmp"
                tmp_dir.mkdir(parents=True, exist_ok=True)
                staged_file = tmp_dir / (target_file.replace("/", "__") + ".tmp")
                staged_file.write_text(new_content, encoding="utf-8")
                resolved_target.parent.mkdir(parents=True, exist_ok=True)
                resolved_target.write_text(new_content, encoding="utf-8")
                post_sources[target_file] = new_content

            def _rollback_target() -> None:
                if resolved_target is not None:
                    if existed and orig_bytes is not None:
                        resolved_target.write_bytes(orig_bytes)
                    elif not existed and resolved_target.exists():
                        resolved_target.unlink()
                if staged_file is not None and staged_file.exists():
                    staged_file.unlink()

            try:
                sandbox_out = ""
                if command.strip():
                    async with _CWD_EXEC_LOCK:
                        prev_cwd = Path.cwd()
                        os.chdir(ws)
                        try:
                            sandbox_out = await execute_bash(command)
                        finally:
                            os.chdir(prev_cwd)

                scoped_files = [target_file] if target_file else None
                if cfg.audit_in_sandbox:
                    gate_results = await audit_runner(ws, scoped_files)
                else:
                    gate_results = await asyncio.to_thread(
                        run_plane_c_gates,
                        ws,
                        files=scoped_files,
                        gitleaks_mode="dir",
                    )

                if any(r.blocking for r in gate_results):
                    _rollback_target()
                    digest = format_bounded_digest(gate_results, max_chars=900)
                    return _bounded_json(
                        {"ok": False, "blocked": True, "stage": "plane_c", "digest": digest},
                        max_chars=MAX_FACADE_CHARS,
                    )

                if resolved_target is not None and "mcp_language_server" in sessions:
                    edited = {target_file}
                    direct_deps, trans_deps = await asyncio.to_thread(
                        _compute_import_dependents,
                        edited,
                        ws,
                    )
                    orch_stub = type("OrchStub", (), {"mcp_sessions": sessions})()
                    has_diag_err, diag_digest = await run_scoped_diagnostics_sweep(
                        orch_stub,
                        edited_files=edited,
                        direct_dependents=direct_deps,
                        transitive_dependents=trans_deps,
                        pre_sources=pre_sources,
                        post_sources=post_sources,
                        lsp_enabled=True,
                    )
                    if has_diag_err:
                        _rollback_target()
                        return _bounded_json(
                            {"ok": False, "blocked": True, "stage": "diagnostics", "digest": diag_digest},
                            max_chars=MAX_FACADE_CHARS,
                        )

                if resolved_target is not None and existed and orig_bytes is not None:
                    rb_dir = ws / ".yani" / "rollbacks" / "mcp"
                    rb_dir.mkdir(parents=True, exist_ok=True)
                    (rb_dir / target_file.replace("/", "__")).write_bytes(orig_bytes)
                if staged_file is not None and staged_file.exists():
                    staged_file.unlink()

                return _bounded_json(
                    {
                        "ok": True,
                        "blocked": False,
                        "target_file": target_file,
                        "sandbox_summary": sandbox_out[:200],
                    },
                    max_chars=MAX_FACADE_CHARS,
                )
            except Exception:
                _rollback_target()
                raise

    return server


async def run_mcp_server_async(cfg: FastMcpServerConfig, *, repo_root: Path | None = None) -> None:
    """Validate transport/toolchain and serve `yani-mcp` asynchronously."""
    norm_transport, target = enforce_transport_or_exit(
        cfg.transport,
        host=cfg.host,
        socket_path=cfg.socket_path,
    )
    validate_audit_toolchain_or_exit(
        repo_root=repo_root,
        audit_in_sandbox=cfg.audit_in_sandbox,
    )
    if norm_transport != "stdio" and not cfg.bearer_token:
        print(
            f"FATAL: Missing bearer token env '{cfg.bearer_token_env}' for non-stdio transport",
            file=sys.stderr,
        )
        sys.exit(1)

    server = create_mcp_server(cfg)
    if norm_transport == "stdio":
        await server.run_stdio_async(show_banner=False)
    elif norm_transport == "unix":
        sock = bind_unix_socket(target)
        try:
            await server.run_http_async(transport="http", sockets=[sock], show_banner=False)
        finally:
            sock.close()
    else:
        await server.run_http_async(
            transport=norm_transport,  # type: ignore[arg-type]
            host=cfg.host,
            port=cfg.port,
            show_banner=False,
        )


def run_mcp_server(cfg: FastMcpServerConfig, *, repo_root: Path | None = None) -> None:
    """Synchronous entrypoint running `yani-mcp`."""
    asyncio.run(run_mcp_server_async(cfg, repo_root=repo_root))
