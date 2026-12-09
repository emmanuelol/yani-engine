# Configuration Guide

This guide documents runtime configuration for both the **Autonomous Python Engine** (`yani_engine`) and the **Multi-Host Lite Plane** (`skills/yani-skill/` across Antigravity `agy`, Gemini CLI, and Claude Code).

## 1. Environment Variables & `.env`

`AppConfig` (`yani_engine/core/config.py`) loads overrides from `.env` and environment variables:

| Variable | Default | Purpose |
|---|---|---|
| `YANI_PROVIDER` | `gemini` | Active LLM provider (`gemini`, `anthropic`, `local`, `antigravity`). |
| `GEMINI_API_KEY` / `GOOGLE_API_KEY` | `None` | API key for Gemini standalone engine execution. |
| `ANTHROPIC_API_KEY` | `None` | API key for Anthropic standalone engine execution (not required in Claude Code plugin mode). |
| `AGY_MODEL` | `gemini-2.5-pro` | Default model override. |
| `YANI_ENFORCEMENT` | `block` | Hook containment mode (`block`, `warn`, `off`) enforced by `hook_bridge.py`. |

## 2. Project-Level `.yani/config.toml`

In repositories where Gemini CLI sanitizes environment variables, `hook_bridge.py` falls back to `.yani/config.toml`:

```toml
enforcement = "block"
```

Environment variable `YANI_ENFORCEMENT` always takes precedence over `.yani/config.toml`.

## 3. Durable Session Journal (`.yani/journal/`)

Both execution planes share `.yani/journal/` (`schema_version: 1`, see [ADR-003](adrs/ADR-003-durable-session-journal.md)):
- `journal_retention_days` (default `30`): Rotates closed/stale `.jsonl` logs to `.yani/journal/archive/`.
- `journal_max_blob_mb` (default `50`): LRU cap on `.yani/journal/blobs/`.

## 4. Optional Docker MCP Gateway (`profiles/gateway.mcp.json`)

For isolated multi-server tool execution via Docker MCP Gateway without Docker Desktop:
- Install the headless CLI plugin binary at `~/.docker/cli-plugins/docker-mcp` (`chmod +x ~/.docker/cli-plugins/docker-mcp`).
- Enable the opt-in profile [gateway.mcp.json](../profiles/gateway.mcp.json), which launches `docker mcp gateway run --cpus=2 --memory=2g`.
- Default host configs (including `claude-plugin/.mcp.json`) remain Docker-free and stdio-pinned.

### Host Non-Interactive `npx` Prerequisite
Host configs omit `-y`/`--yes` for supply-chain safety; pre-install pinned stdio MCP binaries once on developer hosts so non-interactive clients do not prompt:
```bash
npm install -g @upstash/context7-mcp@4.9.7 @colbymchenry/codegraph@1.6.7
```

## 5. `yani-mcp` FastMCP Server Authz & Transport Boundaries

`yani serve-mcp` validates transport, toolchain, and per-request authorization in [mcp_authz.py](../yani_engine/core/mcp_authz.py):
- **Loopback/Unix-only transport:** Refuses any bind other than `stdio`, a local Unix domain socket (`~/.yani/mcp.sock`, created with `os.umask(0o077)` before bind -> mode `0600`), or `127.0.0.1`.
- **`stdio` vs HTTP authz boundary:** Over `stdio`, `tools/list` (and `initialize`) are unauthenticated by design because `stdio` runs over a local trusted parent-child pipe; `on_call_tool` still enforces workspace allowlist containment and bearer authn when configured. Over HTTP and Unix domain sockets, `AuthzMiddleware.on_request` gates **all** MCP methods (including `initialize`, `tools/list`, resources, and prompts) with constant-time bearer verification.
- **Per-client quota keying:** `SlidingWindowQuotaTracker` keys rate limits (`30` RPM, `250000` tokens/hour) on `<token_hash>:<mcp-session-id>` when `mcp-session-id` is present so concurrent HTTP clients sharing a bearer token retain independent budgets, falling back to `<token_hash>` on single-tenant `stdio`.
- **Execution gating:** `authz_mode` defaults to `"read_verify_only"`, rejecting `yani_gated_execute` unless explicitly enabled alongside `expose_gated_execute = true`.

## Related Docs

- [Installation Guide](01-installation.md)
- [Use Guide](03-use-guide.md)
- [Multi-Host Extension & Hook Contracts (ADR-002)](adrs/ADR-002-multi-host-contracts.md)
- [Durable Session Journal (ADR-003)](adrs/ADR-003-durable-session-journal.md)
