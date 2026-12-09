#!/usr/bin/env python3
"""Pin MCP server tool schemas + surface-shaping env vars into .mcp.hashes.json."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import shutil
import sys
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from yani_engine.core.mcp_policy import (  # noqa: E402
    compute_tool_schema_hash,
    extract_tool_input_schema,
)

HOST_CONFIGS: dict[str, Path] = {
    "root": REPO_ROOT / ".mcp.json",
    "claude-plugin": REPO_ROOT / "claude-plugin" / ".mcp.json",
    "gemini-extension": REPO_ROOT / "gemini-extension.json",
    "lsp": REPO_ROOT / "profiles" / "lsp.mcp.json",
}

REMOTE_TYPES = {"http", "sse", "streamable_http", "streamable-http"}


def _load_host_servers() -> dict[str, dict[str, dict[str, Any]]]:
    result: dict[str, dict[str, dict[str, Any]]] = {}
    for profile, path in HOST_CONFIGS.items():
        if not path.is_file():
            continue
        data = json.loads(path.read_text(encoding="utf-8"))
        servers = data.get("mcpServers", {})
        if isinstance(servers, dict):
            result[profile] = {k: v for k, v in servers.items() if isinstance(v, dict)}
    return result


def _is_remote_server(cfg: dict[str, Any]) -> bool:
    if str(cfg.get("type", "")).lower() in REMOTE_TYPES:
        return True
    return "url" in cfg and "command" not in cfg


def _resolve_local_command(command: str, args: list[str]) -> tuple[str, list[str]]:
    """Prefer globally installed MCP binary over npx when present on PATH."""
    if command == "npx":
        if "codegraph" in args and shutil.which("codegraph"):
            idx = args.index("codegraph")
            return "codegraph", args[idx + 1 :]
        if "@upstash/context7-mcp" in args and shutil.which("context7-mcp"):
            idx = args.index("@upstash/context7-mcp")
            return "context7-mcp", args[idx + 1 :]
        if "context7-mcp" in args and shutil.which("context7-mcp"):
            idx = args.index("context7-mcp")
            return "context7-mcp", args[idx + 1 :]
    return command, args


async def _snapshot_stdio_server(cfg: dict[str, Any]) -> list[dict[str, Any]]:
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    env = dict(os.environ)
    for k, v in (cfg.get("env") or {}).items():
        env[str(k)] = str(v)

    raw_cmd = str(cfg["command"])
    raw_args = [str(a).replace("${WORKTREE_PATH}", str(REPO_ROOT)) for a in (cfg.get("args") or [])]
    cmd, args = _resolve_local_command(raw_cmd, raw_args)

    params = StdioServerParameters(
        command=cmd,
        args=args,
        env=env,
    )
    async with (
        stdio_client(params) as (read_stream, write_stream),
        ClientSession(read_stream, write_stream) as session,
    ):
        await asyncio.wait_for(session.initialize(), timeout=15.0)
        resp = await asyncio.wait_for(session.list_tools(), timeout=15.0)
        return [
            {
                "name": t.name,
                "description": t.description or "",
                "inputSchema": extract_tool_input_schema(t),
            }
            for t in resp.tools
        ]


def compute_lockfile_payload(
    *,
    fixtures_path: Path | None = None,
    local_only: bool = False,
) -> dict[str, Any]:
    host_servers = _load_host_servers()
    fixtures: dict[str, list[dict[str, Any]]] = {}
    if fixtures_path is not None:
        fixtures = json.loads(fixtures_path.read_text(encoding="utf-8"))

    hashes: dict[str, dict[str, Any]] = {}
    for profile in sorted(host_servers):
        servers = host_servers[profile]
        for server_name in sorted(servers):
            cfg = servers[server_name]
            if local_only and _is_remote_server(cfg):
                continue

            env = {str(k): str(v) for k, v in sorted((cfg.get("env") or {}).items())}
            if fixtures_path is not None:
                if server_name not in fixtures:
                    continue
                tools = fixtures[server_name]
            else:
                if _is_remote_server(cfg):
                    continue
                tools = asyncio.run(_snapshot_stdio_server(cfg))

            key = f"{profile}:{server_name}"
            hashes[key] = {
                "profile": profile,
                "server": server_name,
                "tool_count": len(tools),
                "env": env,
                "sha256": compute_tool_schema_hash(tools, env),
            }

    return {
        "schema_version": 1,
        "mode": "fixtures" if fixtures_path is not None else "stdio",
        "hashes": hashes,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Pin MCP server tool schema hashes")
    parser.add_argument("--fixtures", type=Path, default=None, help="Path to recorded tools/list JSON fixtures")
    parser.add_argument("--local-only", action="store_true", help="Skip remote HTTP/SSE servers")
    parser.add_argument("--output", type=Path, default=REPO_ROOT / ".mcp.hashes.json", help="Lockfile output path")
    parser.add_argument("--check", action="store_true", help="Verify existing lockfile matches computed hashes")
    args = parser.parse_args()

    payload = compute_lockfile_payload(
        fixtures_path=args.fixtures,
        local_only=args.local_only,
    )
    rendered = json.dumps(payload, indent=2, sort_keys=True) + "\n"

    if args.check:
        if not args.output.is_file():
            print(json.dumps({"ok": False, "error": f"Missing lockfile: {args.output}"}))
            return 1
        existing_data = json.loads(args.output.read_text(encoding="utf-8"))
        if existing_data.get("hashes") != payload["hashes"]:
            print(json.dumps({"ok": False, "error": "Lockfile drift detected"}))
            return 1
        print(json.dumps({"ok": True, "entries": len(payload["hashes"])}))
        return 0

    args.output.write_text(rendered, encoding="utf-8")
    print(json.dumps({"ok": True, "written": str(args.output), "entries": len(payload["hashes"])}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
