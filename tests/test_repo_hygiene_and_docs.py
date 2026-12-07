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
