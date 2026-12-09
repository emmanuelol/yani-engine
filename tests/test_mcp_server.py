#!/usr/bin/env python3
"""Security, transport, authz, tool-budget, concurrency, and gated-execute suite for yani-mcp."""

from __future__ import annotations

import asyncio
import json
import os
import stat
import subprocess
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
from fastmcp import Client
from fastmcp.exceptions import ToolError

from yani_engine.core._gate_core import GateResult


def _auth_meta(token: str = "secret-token-123") -> dict[str, str]:
    return {"authorization": f"Bearer {token}"}


def _init_git_workspace(ws: Path) -> None:
    ws.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-q"], cwd=str(ws), check=True)
    (ws / "app.py").write_text(
        "def target_fn(x: int) -> int:\n    return x + 1\n",
        encoding="utf-8",
    )
    (ws / "caller.py").write_text(
        "from app import target_fn\n\ndef run() -> int:\n    return target_fn(1)\n",
        encoding="utf-8",
    )
    (ws / "plan.json").write_text(
        json.dumps(
            {
                "tasks": [
                    {
                        "id": "T-1",
                        "files_touched": ["app.py"],
                        "verification": {"command": "pytest -q"},
                    }
                ]
            }
        ),
        encoding="utf-8",
    )


def test_transport_refuses_wildcard_and_non_loopback_binds():
    from yani_engine.mcp_server import enforce_transport_or_exit

    for bad_host in ("0.0.0.0", "::", "192.168.1.10", "localhost", ""):
        with pytest.raises(SystemExit) as exc:
            enforce_transport_or_exit("http", host=bad_host)
        assert exc.value.code == 1

    with pytest.raises(SystemExit) as exc:
        enforce_transport_or_exit("tcp", host="127.0.0.1")
    assert exc.value.code == 1

    assert enforce_transport_or_exit("stdio") == ("stdio", "stdio")
    assert enforce_transport_or_exit("http", host="127.0.0.1") == ("http", "127.0.0.1")
    assert enforce_transport_or_exit("unix", socket_path="~/.yani/mcp.sock") == (
        "unix",
        "~/.yani/mcp.sock",
    )


def test_transport_unix_socket_umask_before_bind_creates_0600(tmp_path: Path, monkeypatch):
    from yani_engine.mcp_server import bind_unix_socket

    seen_umasks: list[int] = []
    real_umask = os.umask

    def spy_umask(mask: int) -> int:
        seen_umasks.append(mask)
        return real_umask(mask)

    monkeypatch.setattr(os, "umask", spy_umask)

    sock_path = tmp_path / ".yani" / "mcp.sock"
    sock = bind_unix_socket(sock_path)
    try:
        assert sock_path.exists()
        assert stat.S_ISSOCK(sock_path.stat().st_mode)
        assert stat.S_IMODE(sock_path.stat().st_mode) == 0o600
        assert any((m & 0o077) == 0o077 for m in seen_umasks), f"Expected 0o077 umask before bind: {seen_umasks}"
    finally:
        sock.close()

    # Symlink socket target must be rejected
    evil_target = tmp_path / "real.txt"
    evil_target.write_text("x", encoding="utf-8")
    symlink_sock = tmp_path / "link.sock"
    symlink_sock.symlink_to(evil_target)
    with pytest.raises(PermissionError):
        bind_unix_socket(symlink_sock)


@pytest.mark.asyncio
async def test_authz_rejects_missing_and_invalid_bearer_token(tmp_path: Path):
    from yani_engine.mcp_server import FastMcpServerConfig, create_mcp_server

    ws = tmp_path / "ws"
    _init_git_workspace(ws)
    cfg = FastMcpServerConfig(
        workspace_allowlist=(str(ws),),
        bearer_token="top-secret-token",
    )
    server = create_mcp_server(cfg)

    async with Client(server) as client:
        with pytest.raises(ToolError, match="Unauthorized"):
            await client.call_tool("yani_journal_status", {"workspace": str(ws)})

        with pytest.raises(ToolError, match="Unauthorized"):
            await client.call_tool(
                "yani_journal_status",
                {"workspace": str(ws)},
                meta={"authorization": "Bearer wrong-token"},
            )

        res = await client.call_tool(
            "yani_journal_status",
            {"workspace": str(ws)},
            meta=_auth_meta("top-secret-token"),
        )
        payload = json.loads(res.content[0].text)
        assert payload["workspace"] == str(ws.resolve())


@pytest.mark.asyncio
async def test_authz_rejects_traversal_and_symlink_escape_outside_allowlist(tmp_path: Path):
    from yani_engine.mcp_server import FastMcpServerConfig, create_mcp_server

    allowed_root = tmp_path / "allowed"
    ws = allowed_root / "repo"
    _init_git_workspace(ws)

    outside_dir = tmp_path / "outside"
    outside_dir.mkdir()
    symlink_escape = allowed_root / "escape_link"
    symlink_escape.symlink_to(outside_dir)

    cfg = FastMcpServerConfig(
        workspace_allowlist=(str(allowed_root),),
        bearer_token="tok-1",
    )
    server = create_mcp_server(cfg)

    async with Client(server) as client:
        # Path traversal with ..
        with pytest.raises(ToolError, match="Forbidden"):
            await client.call_tool(
                "yani_journal_status",
                {"workspace": f"{ws}/../outside"},
                meta=_auth_meta("tok-1"),
            )

        # Direct outside path
        with pytest.raises(ToolError, match="Forbidden"):
            await client.call_tool(
                "yani_journal_status",
                {"workspace": str(outside_dir)},
                meta=_auth_meta("tok-1"),
            )

        # Symlink inside allowlist pointing outside allowlist
        with pytest.raises(ToolError, match="Forbidden"):
            await client.call_tool(
                "yani_journal_status",
                {"workspace": str(symlink_escape)},
                meta=_auth_meta("tok-1"),
            )

        # Legitimate contained workspace succeeds
        ok_res = await client.call_tool(
            "yani_journal_status",
            {"workspace": str(ws)},
            meta=_auth_meta("tok-1"),
        )
        assert json.loads(ok_res.content[0].text)["workspace"] == str(ws.resolve())


@pytest.mark.asyncio
async def test_authz_sliding_window_rpm_and_hourly_token_quotas(tmp_path: Path):
    from yani_engine.core.mcp_authz import SlidingWindowQuotaTracker
    from yani_engine.mcp_server import FastMcpServerConfig, create_mcp_server

    ws = tmp_path / "ws"
    _init_git_workspace(ws)

    now = [1000.0]
    tracker = SlidingWindowQuotaTracker(
        rpm_limit=30,
        hourly_token_limit=250_000,
        clock=lambda: now[0],
    )
    cfg = FastMcpServerConfig(
        workspace_allowlist=(str(ws),),
        bearer_token="tok-quota",
        rpm_limit=30,
        hourly_token_limit=250_000,
    )
    server = create_mcp_server(cfg, quota_tracker=tracker)

    async with Client(server) as client:
        for _ in range(30):
            await client.call_tool(
                "yani_journal_status",
                {"workspace": str(ws)},
                meta=_auth_meta("tok-quota"),
            )

        with pytest.raises(ToolError, match="Rate limit"):
            await client.call_tool(
                "yani_journal_status",
                {"workspace": str(ws)},
                meta=_auth_meta("tok-quota"),
            )

        # Advance 61s so RPM window clears while 1h token window stays intact
        now[0] += 61.0
        await client.call_tool(
            "yani_journal_status",
            {"workspace": str(ws)},
            meta=_auth_meta("tok-quota"),
        )

    # Hourly token quota exhaustion (250,000 tokens)
    tok_now = [2000.0]
    tok_tracker = SlidingWindowQuotaTracker(
        rpm_limit=100,
        hourly_token_limit=250_000,
        clock=lambda: tok_now[0],
    )
    tok_tracker.record_tokens("client-a", 249_950)
    with pytest.raises(ToolError, match="Token quota"):
        tok_tracker.check_and_consume("client-a", 100)

    tok_now[0] += 3601.0
    tok_tracker.check_and_consume("client-a", 100)


@pytest.mark.asyncio
async def test_tools_default_four_vs_opt_in_five_and_schema_budget(tmp_path: Path):
    from yani_engine.core.mcp_authz import estimate_tokens
    from yani_engine.mcp_server import FastMcpServerConfig, create_mcp_server

    ws = tmp_path / "ws"
    _init_git_workspace(ws)

    cfg_default = FastMcpServerConfig(
        workspace_allowlist=(str(ws),),
        bearer_token="tok",
        expose_gated_execute=False,
    )
    srv_default = create_mcp_server(cfg_default)
    async with Client(srv_default) as client:
        tools_default = await client.list_tools()

    names_default = {t.name for t in tools_default}
    assert names_default == {
        "yani_blast_radius",
        "yani_validate_plan",
        "yani_diff_audit",
        "yani_journal_status",
    }
    schema_default_tokens = estimate_tokens(
        json.dumps([t.model_dump() for t in tools_default], sort_keys=True)
    )
    assert schema_default_tokens <= 1200

    cfg_optin = FastMcpServerConfig(
        workspace_allowlist=(str(ws),),
        bearer_token="tok",
        expose_gated_execute=True,
    )
    srv_optin = create_mcp_server(cfg_optin)
    async with Client(srv_optin) as client:
        tools_optin = await client.list_tools()

    names_optin = {t.name for t in tools_optin}
    assert names_optin == names_default | {"yani_gated_execute"}
    schema_optin_tokens = estimate_tokens(
        json.dumps([t.model_dump() for t in tools_optin], sort_keys=True)
    )
    assert schema_optin_tokens <= 1200


def test_tools_startup_toolchain_check_fails_fast_when_missing(tmp_path: Path):
    from yani_engine.mcp_server import validate_audit_toolchain_or_exit

    # Missing Plane-C binaries on host when audit_in_sandbox=False must abort startup
    with pytest.raises(SystemExit) as exc:
        validate_audit_toolchain_or_exit(
            repo_root=tmp_path,
            audit_in_sandbox=False,
            which_fn=lambda name: None,
        )
    assert exc.value.code == 1

    # Missing docker when audit_in_sandbox=True must abort startup
    with pytest.raises(SystemExit) as exc:
        validate_audit_toolchain_or_exit(
            repo_root=tmp_path,
            audit_in_sandbox=True,
            which_fn=lambda name: None,
        )
    assert exc.value.code == 1

    # Passes when docker exists in sandbox mode or when host CLIs exist
    validate_audit_toolchain_or_exit(
        repo_root=tmp_path,
        audit_in_sandbox=True,
        which_fn=lambda name: "/usr/bin/docker" if name == "docker" else None,
    )
    validate_audit_toolchain_or_exit(
        repo_root=tmp_path,
        audit_in_sandbox=False,
        which_fn=lambda name: f"/usr/local/bin/{name}",
    )


@pytest.mark.asyncio
async def test_tools_output_caps_and_sandbox_routed_audit(tmp_path: Path):
    from yani_engine.mcp_server import FastMcpServerConfig, create_mcp_server

    ws = tmp_path / "ws"
    _init_git_workspace(ws)
    # Create many callers to stress blast radius output size
    for i in range(40):
        (ws / f"mod_{i}.py").write_text(
            f"from app import target_fn\n\ndef fn_{i}():\n    return target_fn({i})\n",
            encoding="utf-8",
        )

    sandbox_calls: list[dict[str, object]] = []

    async def fake_sandbox_audit(resolved_ws: Path, files: list[str] | None) -> list[GateResult]:
        sandbox_calls.append({"workspace": str(resolved_ws), "files": files})
        return [
            GateResult(
                gate="gitleaks",
                status="passed",
                blocking=False,
                finding_count=0,
                findings=[{"msg": "X" * 500} for _ in range(10)],
                note="N" * 300,
                artifact_ref=str(resolved_ws / ".yani" / "evidence" / ("a" * 200 + ".json")),
            ),
            GateResult(gate="semgrep", status="passed", blocking=False, finding_count=0),
            GateResult(gate="trivy", status="passed", blocking=False, finding_count=0),
        ]

    cfg = FastMcpServerConfig(
        workspace_allowlist=(str(ws),),
        bearer_token="tok-cap",
        audit_in_sandbox=True,
    )
    server = create_mcp_server(cfg, sandbox_audit_runner=fake_sandbox_audit)

    async with Client(server) as client:
        br = await client.call_tool(
            "yani_blast_radius",
            {"workspace": str(ws), "target_symbol": "target_fn", "file_path": "app.py", "line": 1},
            meta=_auth_meta("tok-cap"),
        )
        br_txt = br.content[0].text
        assert len(br_txt) <= 800
        assert json.loads(br_txt)["blocked"] is True

        vp = await client.call_tool(
            "yani_validate_plan",
            {"workspace": str(ws), "plan_path": "plan.json"},
            meta=_auth_meta("tok-cap"),
        )
        vp_txt = vp.content[0].text
        assert len(vp_txt) <= 1200
        assert json.loads(vp_txt)["valid"] is True

        da = await client.call_tool(
            "yani_diff_audit",
            {"workspace": str(ws)},
            meta=_auth_meta("tok-cap"),
        )
        da_txt = da.content[0].text
        assert len(da_txt) <= 1200
        assert json.loads(da_txt)["ok"] is True
        assert len(sandbox_calls) == 1

        js = await client.call_tool(
            "yani_journal_status",
            {"workspace": str(ws)},
            meta=_auth_meta("tok-cap"),
        )
        js_txt = js.content[0].text
        assert len(js_txt) <= 1200
        assert json.loads(js_txt)["event_count"] >= 3


@pytest.mark.asyncio
async def test_concurrency_two_workspaces_isolated_journals_and_locks(tmp_path: Path):
    from yani_engine.core.mcp_authz import get_workspace_async_lock
    from yani_engine.mcp_server import FastMcpServerConfig, create_mcp_server

    ws_a = tmp_path / "ws_a"
    ws_b = tmp_path / "ws_b"
    _init_git_workspace(ws_a)
    _init_git_workspace(ws_b)

    assert get_workspace_async_lock(ws_a) is not get_workspace_async_lock(ws_b)

    cfg = FastMcpServerConfig(
        workspace_allowlist=(str(ws_a), str(ws_b)),
        bearer_token="tok-conc",
        rpm_limit=100,
    )
    server = create_mcp_server(cfg)

    async with Client(server) as client:
        calls = []
        for idx in range(6):
            target_ws = ws_a if idx % 2 == 0 else ws_b
            calls.append(
                client.call_tool(
                    "yani_validate_plan",
                    {"workspace": str(target_ws), "plan_path": "plan.json"},
                    meta=_auth_meta("tok-conc"),
                )
            )
        await asyncio.gather(*calls)

    ja = ws_a / ".yani" / "journal.jsonl"
    jb = ws_b / ".yani" / "journal.jsonl"
    assert ja.is_file() and jb.is_file()

    lines_a = [json.loads(line) for line in ja.read_text(encoding="utf-8").splitlines() if line.strip()]
    lines_b = [json.loads(line) for line in jb.read_text(encoding="utf-8").splitlines() if line.strip()]
    assert len(lines_a) == 3
    assert len(lines_b) == 3
    assert all(ev["workspace"] == str(ws_a.resolve()) for ev in lines_a)
    assert all(ev["workspace"] == str(ws_b.resolve()) for ev in lines_b)


@pytest.mark.asyncio
async def test_gated_execute_uncallable_when_disabled_and_clean_on_gate_fail(tmp_path: Path):
    from yani_engine.mcp_server import FastMcpServerConfig, create_mcp_server

    ws = tmp_path / "ws"
    _init_git_workspace(ws)
    original_code = (ws / "app.py").read_text(encoding="utf-8")

    # 1. Disabled by default: uncallable
    srv_disabled = create_mcp_server(
        FastMcpServerConfig(
            workspace_allowlist=(str(ws),),
            bearer_token="tok-ge",
            expose_gated_execute=False,
        )
    )
    async with Client(srv_disabled) as client:
        with pytest.raises(ToolError):
            await client.call_tool(
                "yani_gated_execute",
                {"workspace": str(ws), "target_file": "app.py", "new_content": "x = 1\n"},
                meta=_auth_meta("tok-ge"),
            )

    # 2. Enabled + failing Plane-C gate: blocks and leaves workspace completely clean
    failing_gates = [
        GateResult(
            gate="gitleaks",
            status="failed",
            blocking=True,
            finding_count=1,
            findings=[{"rule": "generic-api-key"}],
        )
    ]
    with (
        patch("yani_engine.mcp_server.run_plane_c_gates", return_value=failing_gates),
        patch(
            "yani_engine.mcp_server.execute_bash",
            new_callable=AsyncMock,
            return_value="STDOUT:\nok\nSTDERR:\n",
        ),
    ):
        srv_enabled = create_mcp_server(
            FastMcpServerConfig(
                workspace_allowlist=(str(ws),),
                bearer_token="tok-ge",
                expose_gated_execute=True,
            )
        )
        async with Client(srv_enabled) as client:
            res = await client.call_tool(
                "yani_gated_execute",
                {
                    "workspace": str(ws),
                    "command": "pytest -q",
                    "target_file": "app.py",
                    "new_content": "API_KEY = 'secret123'\n",
                },
                meta=_auth_meta("tok-ge"),
            )
            txt = res.content[0].text
            assert len(txt) <= 1200
            body = json.loads(txt)
            assert body["ok"] is False
            assert body["blocked"] is True

    # Original file restored, no leftover staged tmp files
    assert (ws / "app.py").read_text(encoding="utf-8") == original_code
    assert not (ws / ".yani" / "tmp").exists() or list((ws / ".yani" / "tmp").iterdir()) == []

    # 3. Enabled + passing Plane-C gates: applies mutation cleanly and records rollback
    passing_gates = [
        GateResult(gate="gitleaks", status="passed", blocking=False, finding_count=0),
        GateResult(gate="semgrep", status="passed", blocking=False, finding_count=0),
        GateResult(gate="trivy", status="passed", blocking=False, finding_count=0),
    ]
    new_code = "def target_fn(x: int) -> int:\n    return x + 2\n"
    with (
        patch("yani_engine.mcp_server.run_plane_c_gates", return_value=passing_gates),
        patch(
            "yani_engine.mcp_server.execute_bash",
            new_callable=AsyncMock,
            return_value="STDOUT:\n1 passed\nSTDERR:\n",
        ),
        patch(
            "yani_engine.mcp_server.run_scoped_diagnostics_sweep",
            new_callable=AsyncMock,
            return_value=(False, ""),
        ),
    ):
        srv_ok = create_mcp_server(
            FastMcpServerConfig(
                workspace_allowlist=(str(ws),),
                bearer_token="tok-ge",
                expose_gated_execute=True,
            ),
            mcp_sessions={"mcp_language_server": SimpleNamespace()},
        )
        async with Client(srv_ok) as client:
            ok_res = await client.call_tool(
                "yani_gated_execute",
                {
                    "workspace": str(ws),
                    "command": "pytest -q",
                    "target_file": "app.py",
                    "new_content": new_code,
                },
                meta=_auth_meta("tok-ge"),
            )
            ok_txt = ok_res.content[0].text
            assert len(ok_txt) <= 1200
            ok_body = json.loads(ok_txt)
            assert ok_body["ok"] is True
            assert ok_body["blocked"] is False

    assert (ws / "app.py").read_text(encoding="utf-8") == new_code


@pytest.mark.asyncio
async def test_authz_http_header_bearer_and_plan_overlap_rejection(tmp_path: Path):
    from yani_engine.mcp_server import FastMcpServerConfig, create_mcp_server

    ws = tmp_path / "ws"
    _init_git_workspace(ws)
    (ws / "bad_plan.json").write_text(
        json.dumps(
            {
                "tasks": [
                    {"id": "T-1", "files_touched": ["app.py"], "verification": {"command": "pytest"}},
                    {"id": "T-2", "files_touched": ["./app.py"], "verification": {"command": "pytest"}},
                ]
            }
        ),
        encoding="utf-8",
    )

    headers_state = {"authorization": "Bearer http-tok-1"}
    cfg = FastMcpServerConfig(
        workspace_allowlist=(str(ws),),
        bearer_token="http-tok-1",
    )
    server = create_mcp_server(cfg, header_provider=lambda: headers_state)

    async with Client(server) as client:
        res = await client.call_tool(
            "yani_validate_plan",
            {"workspace": str(ws), "plan_path": "bad_plan.json"},
        )
        parsed = json.loads(res.content[0].text)
        assert parsed["valid"] is False
        assert any("Overlap" in err for err in parsed["errors"])

        with pytest.raises(ToolError, match="Forbidden"):
            await client.call_tool(
                "yani_validate_plan",
                {"workspace": str(ws), "plan_path": "../secret.json"},
            )

        headers_state["authorization"] = "Bearer bad-tok"
        with pytest.raises(ToolError, match="Unauthorized"):
            await client.call_tool("yani_journal_status", {"workspace": str(ws)})


@pytest.mark.asyncio
async def test_gated_execute_diagnostics_failure_rolls_back_cleanly(tmp_path: Path):
    from yani_engine.mcp_server import FastMcpServerConfig, create_mcp_server

    ws = tmp_path / "ws"
    _init_git_workspace(ws)
    original_code = (ws / "app.py").read_text(encoding="utf-8")

    passing_gates = [
        GateResult(gate="gitleaks", status="passed", blocking=False, finding_count=0),
        GateResult(gate="semgrep", status="passed", blocking=False, finding_count=0),
        GateResult(gate="trivy", status="passed", blocking=False, finding_count=0),
    ]
    with (
        patch("yani_engine.mcp_server.run_plane_c_gates", return_value=passing_gates),
        patch(
            "yani_engine.mcp_server.run_scoped_diagnostics_sweep",
            new_callable=AsyncMock,
            return_value=(True, "caller.py:4:reportCallIssue:bad arg"),
        ),
    ):
        server = create_mcp_server(
            FastMcpServerConfig(
                workspace_allowlist=(str(ws),),
                bearer_token="tok-diag",
                expose_gated_execute=True,
            ),
            mcp_sessions={"mcp_language_server": SimpleNamespace()},
        )
        async with Client(server) as client:
            res = await client.call_tool(
                "yani_gated_execute",
                {
                    "workspace": str(ws),
                    "target_file": "app.py",
                    "new_content": "def broken():\n    pass\n",
                },
                meta=_auth_meta("tok-diag"),
            )
            txt = res.content[0].text
            assert len(txt) <= 1200
            body = json.loads(txt)
            assert body["ok"] is False
            assert body["blocked"] is True
            assert body["stage"] == "diagnostics"

    assert (ws / "app.py").read_text(encoding="utf-8") == original_code
