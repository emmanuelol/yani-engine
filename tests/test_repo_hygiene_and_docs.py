#!/usr/bin/env python3
"""Repository hygiene, binary exclusion, and docs numbering/link tests."""

from __future__ import annotations

import re
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent


def test_knowledge_entries_clean_and_index_synced():
    entries_dir = REPO_ROOT / "knowledge" / "entries"
    assert (entries_dir / ".gitkeep").is_file()
    md_files = list(entries_dir.glob("*.md"))
    assert md_files == [], f"Unexpected scratch knowledge entries: {md_files}"

    template_text = (REPO_ROOT / "templates" / "knowledge-index-template.md").read_text(encoding="utf-8")
    index_text = (REPO_ROOT / "knowledge" / "index.md").read_text(encoding="utf-8")
    assert index_text.strip() == template_text.strip()


def test_dockerignore_and_claude_plugin_exclude_gif_binaries():
    dockerignore_lines = {
        line.strip()
        for line in (REPO_ROOT / ".dockerignore").read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.strip().startswith("#")
    }
    assert "*.gif" in dockerignore_lines
    assert "*_part_*_of_*.txt" in dockerignore_lines
    assert list((REPO_ROOT / "claude-plugin").rglob("*.gif")) == []


def test_docs_numbering_sequence_and_markdown_links():
    expected_docs = [
        "01-installation.md",
        "02-configuration.md",
        "03-use-guide.md",
        "04-workflow.md",
        "05-architecture.md",
    ]
    for name in expected_docs:
        assert (REPO_ROOT / "docs" / name).is_file(), f"Missing doc: docs/{name}"

    link_re = re.compile(r"\[[^\]]+\]\(([^)]+)\)")
    md_sources = [REPO_ROOT / "README.md"] + sorted((REPO_ROOT / "docs").glob("*.md"))
    for src in md_sources:
        text = src.read_text(encoding="utf-8")
        for target in link_re.findall(text):
            if target.startswith(("http://", "https://", "#", "mailto:")):
                continue
            rel = target.split("#", 1)[0].strip()
            if not rel:
                continue
            resolved = (src.parent / rel).resolve()
            assert resolved.exists(), f"Dead link in {src.name}: {target}"

    readme_text = (REPO_ROOT / "README.md").read_text(encoding="utf-8")
    assert "docs/02-configuration.md" in readme_text

    memory_text = (REPO_ROOT / "memory.md").read_text(encoding="utf-8")
    assert "| Task ID | Title | Type | Status |" in memory_text


def test_gateway_profile_and_architecture_docs_synced():
    import json

    gateway_path = REPO_ROOT / "profiles" / "gateway.mcp.json"
    assert gateway_path.is_file(), "Missing profiles/gateway.mcp.json"
    gw = json.loads(gateway_path.read_text(encoding="utf-8"))
    servers = gw.get("mcpServers", {})
    assert servers, "profiles/gateway.mcp.json missing mcpServers"
    gw_cfg = next(iter(servers.values()))
    assert gw_cfg.get("command") == "docker"
    args = gw_cfg.get("args", [])
    assert args[:3] == ["mcp", "gateway", "run"]
    assert any(a.startswith("--cpus") for a in args)
    assert any(a.startswith("--memory") for a in args)

    cfg_doc = (REPO_ROOT / "docs" / "02-configuration.md").read_text(encoding="utf-8")
    assert "~/.docker/cli-plugins/docker-mcp" in cfg_doc
    assert "profiles/gateway.mcp.json" in cfg_doc
    assert "npm install -g @upstash/context7-mcp@4.9.7 @colbymchenry/codegraph@1.6.7" in cfg_doc

    arch_doc = (REPO_ROOT / "docs" / "05-architecture.md").read_text(encoding="utf-8")
    for token in ("Plane A", "Plane B", "Plane C", "Plane T", "claude-plugin/", "deepwiki"):
        assert token in arch_doc, f"Missing {token} in docs/05-architecture.md"
    for forbidden in ("Plane D", "Plane O", "Plane E"):
        assert forbidden not in arch_doc, f"Contradictory plane {forbidden} in docs/05-architecture.md"


def test_readme_and_roadmap_document_phase5_and_four_planes():
    readme = (REPO_ROOT / "README.md").read_text(encoding="utf-8")
    for token in (
        "Plane A",
        "Plane B",
        "Plane C",
        "Plane T",
        "GateStatus",
        "skipped_missing_tool",
        "skipped_policy",
        "8000",
        "48000",
        "1200",
        "yani-mcp",
        "AuthzMiddleware",
        "yani serve-mcp",
        "yani_gated_execute",
        "tools/list",
        "on_request",
    ):
        assert token in readme, f"Missing '{token}' in README.md"

    roadmap = (REPO_ROOT / "ROADMAP.md").read_text(encoding="utf-8")
    assert "51 / 51" in roadmap
    assert "Phases 0–5" in roadmap or "Phases 0-5" in roadmap

    sota_plan = (REPO_ROOT / "docs" / "plans" / "SOTA-EXECUTION-PLAN-v2.1.md").read_text(encoding="utf-8")
    assert "`51 / 51`" in sota_plan
    assert "T36–T40" in sota_plan
    for token in ("T47", "T48", "T49", "T50", "T51", "Accepted Risks", "estimate_tokens", "TOCTOU", "ephemeral"):
        assert token in sota_plan, f"Missing '{token}' in SOTA-EXECUTION-PLAN-v2.1.md"
    for tid in range(32, 52):
        assert f"- [ ] Task {tid}" not in sota_plan

    uv_lock = (REPO_ROOT / "uv.lock").read_text(encoding="utf-8")
    assert 'name = "fastmcp"' in uv_lock
    assert 'version = "3.4.2"' in uv_lock
    assert 'name = "ast-grep-py"' in uv_lock

    import tomllib

    py_ver = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]["version"]
    assert py_ver != "1.0.0"

