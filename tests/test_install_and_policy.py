#!/usr/bin/env python3
import json
import os
import re
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
INSTALL_SH = REPO_ROOT / "install.sh"
SAFETY_TOML = REPO_ROOT / "policies" / "yani-safety.toml"


def test_install_sh_exits_zero_for_non_last_flag(tmp_path):
    fake_home = tmp_path / "home"
    fake_home.mkdir()
    env = dict(os.environ, HOME=str(fake_home))
    res = subprocess.run(
        ["bash", str(INSTALL_SH), "--gemini-skill-only"],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert res.returncode == 0, f"stdout={res.stdout}\nstderr={res.stderr}"
    assert (fake_home / ".gemini" / "skills" / "yani-skill" / "SKILL.md").is_file()


def test_yani_safety_toml_uses_literal_regex_and_blocks_force_push():
    raw = SAFETY_TOML.read_text(encoding="utf-8")
    assert "commandRegex = '^git\\s+push\\s+.*(--force|-f)(\\s|$)'" in raw

    data = tomllib.loads(raw)
    rules = data["rule"]
    force_rules = [r for r in rules if "commandRegex" in r]
    assert len(force_rules) == 1
    rx = force_rules[0]["commandRegex"]
    assert re.search(rx, "git push origin main --force")
    assert re.search(rx, "git push -f origin main")
    assert not re.search(rx, "git push origin main")


def test_root_plugin_json_registers_all_commands():
    plugin_data = json.loads((REPO_ROOT / "plugin.json").read_text(encoding="utf-8"))
    registered = set(plugin_data.get("commands", []))
    on_disk = {f"commands/{p.name}" for p in (REPO_ROOT / "commands").glob("*.json")}
    assert "commands/resume.json" in registered
    assert "commands/update-docs.json" in registered
    assert registered == on_disk


def test_build_claude_bundle_check_verifies_manifests_and_commands():
    res = subprocess.run(
        [sys.executable, str(REPO_ROOT / "scripts" / "build_claude_bundle.py"), "--check"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert res.returncode == 0, res.stdout + res.stderr
    payload = json.loads(res.stdout)
    assert payload["ok"] is True
    assert payload.get("command_count") == 11


def test_install_sh_dry_run_does_not_write_files(tmp_path):
    fake_home = tmp_path / "home"
    fake_home.mkdir()
    env = dict(os.environ, HOME=str(fake_home))
    res = subprocess.run(
        ["bash", str(INSTALL_SH), "--gemini-skill-only", "--dry-run"],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert res.returncode == 0, f"stdout={res.stdout}\nstderr={res.stderr}"
    assert not (fake_home / ".gemini" / "skills").exists()


def test_hook_bridge_load_safety_policy_reads_v2_and_legacy_rules(tmp_path):
    sys.path.insert(0, str(REPO_ROOT / "skills" / "yani-skill" / "scripts"))
    try:
        import hook_bridge
    finally:
        sys.path.pop(0)

    policy_dir = tmp_path / "policies"
    policy_dir.mkdir()
    (policy_dir / "yani-safety.toml").write_text(
        """
schema_version = "2.0"

[gate_policy.gates.gitleaks]
enabled = true
fail_mode = "fail_closed"

[mcp_servers.codegraph]
fail_mode = "fail_closed"
allowed_tools = ["codegraph_explore"]

[[rule]]
toolName = "run_shell_command"
commandPrefix = "rm -rf"
decision = "ask_user"
priority = 800
""".lstrip(),
        encoding="utf-8",
    )

    loaded = hook_bridge.load_safety_policy(tmp_path)
    assert loaded["schema_version"] == "2.0"
    assert loaded["fail_closed"] is False
    assert loaded["gate_policy"]["gates"]["gitleaks"]["fail_mode"] == "fail_closed"
    assert loaded["mcp_servers"]["codegraph"]["allowed_tools"] == ["codegraph_explore"]
    assert len(loaded["rule"]) == 1

    # C1 fail-closed when tomllib is None
    orig_tomllib = hook_bridge.tomllib
    hook_bridge.tomllib = None
    try:
        fc = hook_bridge.load_safety_policy(tmp_path)
        assert fc["fail_closed"] is True
        assert fc["error"] == "python>=3.11 required"
    finally:
        hook_bridge.tomllib = orig_tomllib


def test_real_policies_yani_safety_toml_v2_contract():
    raw = SAFETY_TOML.read_text(encoding="utf-8")
    for forbidden in ("find_symbol", "query-docs", "protect"):
        assert forbidden not in raw, f"Forbidden/deprecated name in yani-safety.toml: {forbidden}"

    data = tomllib.loads(raw)
    assert data["schema_version"] == "2.0"
    gates = data["gate_policy"]["gates"]
    assert gates
    for gate_name, gate_cfg in gates.items():
        assert "fail_mode" in gate_cfg, f"{gate_name} missing fail_mode"
        assert "block_on_missing_tool" in gate_cfg, f"{gate_name} missing block_on_missing_tool"


def test_verify_mcp_hashes_check_pins_rejects_unpinned_and_floating(tmp_path):
    from scripts.verify_mcp_hashes import check_pins

    bad_mcp = tmp_path / "bad.mcp.json"
    bad_mcp.write_text(
        json.dumps(
            {
                "mcpServers": {
                    "floating": {"command": "npx", "args": ["-y", "@upstash/context7-mcp@latest"]},
                    "unpinned_pkg": {"command": "npx", "args": ["codegraph"]},
                    "docker_latest": {"command": "docker", "args": ["run", "mcp/server:latest"]},
                }
            }
        ),
        encoding="utf-8",
    )
    errors = check_pins([bad_mcp])
    assert len(errors) >= 3
    joined = "\n".join(errors)
    assert "-y" in joined
    assert "@latest" in joined
    assert "unpinned" in joined.lower() or "version" in joined.lower()

    good_mcp = tmp_path / "good.mcp.json"
    good_mcp.write_text(
        json.dumps(
            {
                "mcpServers": {
                    "context7": {
                        "command": "npx",
                        "args": ["--package=@upstash/context7-mcp@4.9.7", "context7-mcp"],
                    },
                    "codegraph": {
                        "command": "npx",
                        "args": ["--package=@colbymchenry/codegraph@1.6.7", "codegraph", "--no-telemetry"],
                    },
                    "deepwiki": {"type": "http", "url": "https://mcp.deepwiki.com/mcp"},
                }
            }
        ),
        encoding="utf-8",
    )
    assert check_pins([good_mcp]) == []


def test_verify_mcp_hashes_check_hashes_detects_drift(tmp_path, monkeypatch):
    from scripts import verify_mcp_hashes

    lockfile = tmp_path / ".mcp.hashes.json"
    lockfile.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "mode": "stdio",
                "hashes": {
                    "default:codegraph": {
                        "env": "default",
                        "profile": "default",
                        "server": "codegraph",
                        "sha256": "0" * 64,
                        "tool_count": 1,
                    }
                },
            }
        ),
        encoding="utf-8",
    )

    monkeypatch.setattr(
        verify_mcp_hashes,
        "compute_lockfile_payload",
        lambda **kwargs: {
            "schema_version": 1,
            "mode": "stdio",
            "hashes": {
                "default:codegraph": {
                    "env": "default",
                    "profile": "default",
                    "server": "codegraph",
                    "sha256": "1" * 64,
                    "tool_count": 1,
                }
            },
        },
    )

    errors = verify_mcp_hashes.check_hashes(lockfile_path=lockfile, local_only=True)
    assert errors
    assert "default:codegraph" in "\n".join(errors)

    monkeypatch.setattr(
        verify_mcp_hashes,
        "compute_lockfile_payload",
        lambda **kwargs: json.loads(lockfile.read_text(encoding="utf-8")),
    )
    assert verify_mcp_hashes.check_hashes(lockfile_path=lockfile, local_only=True) == []


def test_verify_mcp_hashes_check_pins_closes_npx_and_docker_bypasses(tmp_path):
    from scripts.verify_mcp_hashes import check_pins

    bypass_mcp = tmp_path / "bypass.mcp.json"
    bypass_mcp.write_text(
        json.dumps(
            {
                "mcpServers": {
                    "npx_multi_unpinned": {
                        "command": "npx",
                        "args": ["--package=@upstash/context7-mcp@4.9.7", "--package=evilpkg", "context7-mcp"],
                    },
                    "docker_gateway_spoof": {
                        "command": "docker",
                        "args": ["run", "gateway"],
                    },
                    "docker_volume_colon_spoof": {
                        "command": "docker",
                        "args": ["run", "-v", "/host:/container", "-p", "8080:80", "mcp/grafana"],
                    },
                }
            }
        ),
        encoding="utf-8",
    )
    errors = check_pins([bypass_mcp])
    joined = "\n".join(errors)
    assert "npx_multi_unpinned" in joined
    assert "docker_gateway_spoof" in joined
    assert "docker_volume_colon_spoof" in joined

    valid_mcp = tmp_path / "valid_docker.mcp.json"
    valid_mcp.write_text(
        json.dumps(
            {
                "mcpServers": {
                    "registry_port": {
                        "command": "docker",
                        "args": ["run", "-i", "--rm", "localhost:5000/org/img:1.0.0"],
                    },
                    "sha256_pin": {
                        "command": "docker",
                        "args": ["run", f"ghcr.io/org/img@sha256:{'a' * 64}"],
                    },
                    "gateway": {
                        "command": "docker",
                        "args": ["mcp", "gateway", "run", "--cpus=2", "--memory=2g"],
                    },
                }
            }
        ),
        encoding="utf-8",
    )
    assert check_pins([valid_mcp]) == []


def test_real_policies_playwright_envelope_and_profile_env_passthrough():
    safety = tomllib.loads(SAFETY_TOML.read_text(encoding="utf-8"))
    pw = safety["mcp_servers"]["playwright"]
    assert pw["max_output_chars"] == 1600

    obs = json.loads((REPO_ROOT / "profiles" / "observability.mcp.json").read_text(encoding="utf-8"))
    obs_args = obs["mcpServers"]["grafana"]["args"]
    assert "GRAFANA_URL" in obs_args and "GRAFANA_API_KEY" in obs_args

    ent = json.loads((REPO_ROOT / "profiles" / "enterprise.mcp.json").read_text(encoding="utf-8"))
    ent_args = ent["mcpServers"]["sonarqube"]["args"]
    assert "SONARQUBE_TOKEN" in ent_args and "SONARQUBE_URL" in ent_args


def test_verify_mcp_hashes_rejects_floating_docker_tags_and_empty_lockfile(tmp_path, monkeypatch):
    from scripts import verify_mcp_hashes

    floating_tags = tmp_path / "floating_tags.mcp.json"
    floating_tags.write_text(
        json.dumps(
            {
                "mcpServers": {
                    "docker_main": {"command": "docker", "args": ["run", "mcp/grafana:main"]},
                    "docker_edge": {"command": "docker", "args": ["run", "--mount", "src=a,dst=/b", "mcp/grafana:edge"]},
                }
            }
        ),
        encoding="utf-8",
    )
    errors = verify_mcp_hashes.check_pins([floating_tags])
    joined = "\n".join(errors)
    assert "docker_main" in joined
    assert "docker_edge" in joined

    empty_lock = tmp_path / "empty.hashes.json"
    empty_lock.write_text(json.dumps({"schema_version": 1, "mode": "stdio", "hashes": {}}), encoding="utf-8")
    monkeypatch.setattr(
        verify_mcp_hashes,
        "compute_lockfile_payload",
        lambda **kwargs: {"schema_version": 1, "mode": "stdio", "hashes": {}},
    )
    hash_errors = verify_mcp_hashes.check_hashes(lockfile_path=empty_lock, local_only=True)
    assert hash_errors
    assert "zero" in "\n".join(hash_errors).lower() or "empty" in "\n".join(hash_errors).lower()


def test_real_policies_fastmcp_server_defaults_and_config_loader(tmp_path, monkeypatch):
    from yani_engine.core.mcp_authz import FastMcpServerConfig

    safety = tomllib.loads(SAFETY_TOML.read_text(encoding="utf-8"))
    fm = safety["fastmcp_server"]
    assert fm["transport"] == "stdio"
    assert fm["host"] == "127.0.0.1"
    assert fm["port"] == 8765
    assert fm["socket_path"] == "~/.yani/mcp.sock"
    assert fm["authz_mode"] == "read_verify_only"
    assert fm["expose_gated_execute"] is False
    assert fm["workspace_allowlist"] == []
    assert fm["bearer_token_env"] == "YANI_MCP_TOKEN"
    assert fm["rpm_limit"] == 30
    assert fm["hourly_token_limit"] == 250000
    assert fm["max_new_content_bytes"] == 1048576

    monkeypatch.setenv("YANI_MCP_TOKEN", "test-secret-token")
    cfg = FastMcpServerConfig.from_repo(REPO_ROOT)
    assert cfg.host == "127.0.0.1"
    assert cfg.expose_gated_execute is False
    assert cfg.rpm_limit == 30
    assert cfg.hourly_token_limit == 250000
    assert cfg.max_new_content_bytes == 1048576
    assert cfg.bearer_token == "test-secret-token"

    # Fallback to ENGINE_ROOT when tmp_path has no policies/yani-safety.toml
    fallback_cfg = FastMcpServerConfig.from_repo(tmp_path)
    assert fallback_cfg.expose_gated_execute is False
    assert fallback_cfg.rpm_limit == 30

    with pytest.raises(ValueError, match="authz_mode"):
        FastMcpServerConfig(authz_mode="allow_all")

    explicit_ro = FastMcpServerConfig(expose_gated_execute=True, authz_mode="read_verify_only")
    assert explicit_ro.authz_mode == "read_verify_only"


def test_bind_unix_socket_liveness_probe_and_journal_tail_read(tmp_path):
    import socket as _socket

    from yani_engine.core.mcp_authz import (
        bind_unix_socket,
        read_workspace_journal_status,
    )

    sock_path = tmp_path / ".yani" / "mcp.sock"
    live_sock = bind_unix_socket(sock_path)
    try:
        # Second bind while first server is listening must fail closed
        with pytest.raises(PermissionError, match="active"):
            bind_unix_socket(sock_path)
    finally:
        live_sock.close()

    # Stale socket (closed listener) can be reclaimed safely
    reclaimed = bind_unix_socket(sock_path)
    reclaimed.close()

    # Tail-read > 100 KB journal without reading entire file
    ws = tmp_path / "ws"
    (ws / ".yani").mkdir(parents=True)
    jpath = ws / ".yani" / "journal.jsonl"
    big_pad = "x" * 200
    with open(jpath, "w", encoding="utf-8") as f:
        for i in range(600):
            f.write(json.dumps({"seq": i, "pad": big_pad}) + "\n")

    status = read_workspace_journal_status(ws)
    assert status["tail_truncated"] is True
    assert status["latest_event"]["seq"] == 599
    assert _socket.AF_UNIX is not None


@pytest.mark.asyncio
async def test_authz_middleware_enforces_authz_mode_and_session_quota_and_on_request(tmp_path):
    from types import SimpleNamespace

    from fastmcp.exceptions import ToolError

    from yani_engine.core.mcp_authz import AuthzMiddleware, SlidingWindowQuotaTracker

    ws = tmp_path / "ws"
    ws.mkdir()

    headers_state = {"authorization": "Bearer tok-1", "mcp-session-id": "sess-a"}
    tracker = SlidingWindowQuotaTracker(rpm_limit=2, hourly_token_limit=250_000)
    mw = AuthzMiddleware(
        workspace_allowlist=(str(ws),),
        bearer_token="tok-1",
        authz_mode="read_verify_only",
        quota_tracker=tracker,
        header_provider=lambda: headers_state,
    )

    # on_request denies unauthenticated HTTP/header-backed list_tools
    headers_state["authorization"] = "Bearer wrong"
    req_ctx = SimpleNamespace(method="tools/list", message=SimpleNamespace())
    with pytest.raises(ToolError, match="Unauthorized"):
        await mw.on_request(req_ctx, lambda ctx: None)

    # Valid token allows on_request
    headers_state["authorization"] = "Bearer tok-1"
    called = []

    async def ok_next(ctx):
        called.append(True)
        return []

    await mw.on_request(req_ctx, ok_next)
    assert called == [True]

    # authz_mode='read_verify_only' blocks yani_gated_execute even with valid token
    gated_ctx = SimpleNamespace(
        message=SimpleNamespace(name="yani_gated_execute", arguments={"workspace": str(ws)}),
        fastmcp_context=None,
    )
    with pytest.raises(ToolError, match="read_verify_only"):
        await mw.on_call_tool(gated_ctx, ok_next)

    # Separate mcp-session-id gets separate RPM window under shared token
    read_ctx = SimpleNamespace(
        message=SimpleNamespace(name="yani_journal_status", arguments={"workspace": str(ws)}),
        fastmcp_context=None,
    )
    await mw.on_call_tool(read_ctx, ok_next)
    await mw.on_call_tool(read_ctx, ok_next)
    with pytest.raises(ToolError, match="Rate limit"):
        await mw.on_call_tool(read_ctx, ok_next)

    headers_state["mcp-session-id"] = "sess-b"
    await mw.on_call_tool(read_ctx, ok_next)


def test_pyproject_and_requirements_pin_fastmcp():
    pyproject = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    deps = pyproject["project"]["dependencies"]
    assert any(d.startswith("fastmcp==") for d in deps), f"fastmcp not pinned in pyproject.toml: {deps}"
    req_lines = [
        line.strip()
        for line in (REPO_ROOT / "requirements.txt").read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.strip().startswith("#")
    ]
    assert any(line.startswith("fastmcp==") for line in req_lines), "fastmcp not pinned in requirements.txt"

