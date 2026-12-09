#!/usr/bin/env python3
"""Deterministically build and verify the Ruta B isolated Claude Code plugin bundle.

Copies real files (zero symlinks) into ./claude-plugin/ and verifies version lock
across pyproject.toml, plugin.json, gemini-extension.json, .claude-plugin/marketplace.json,
and claude-plugin/.claude-plugin/plugin.json.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import stat
import sys
import tomllib
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
BUNDLE_DIR = ROOT / "claude-plugin"
SKIP_DIR_NAMES = {"__pycache__", ".DS_Store"}
SKIP_SUFFIXES = {".pyc", ".pyo", ".gif", ".tmp", ".bak", ".lock"}


def _read_ssot_version() -> str:
    data = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    version = data.get("project", {}).get("version")
    if not isinstance(version, str) or not version.strip():
        raise RuntimeError("Missing [project].version in pyproject.toml")
    return version.strip()


def _check_manifest_versions(expected_version: str) -> list[str]:
    errors: list[str] = []
    checks = [
        ("plugin.json", lambda d: d.get("version")),
        ("gemini-extension.json", lambda d: d.get("version")),
        (
            ".claude-plugin/marketplace.json",
            lambda d: (d.get("plugins") or [{}])[0].get("version"),
        ),
    ]
    for rel, getter in checks:
        p = ROOT / rel
        if not p.is_file():
            errors.append(f"Missing manifest: {rel}")
            continue
        try:
            ver = getter(json.loads(p.read_text(encoding="utf-8")))
        except Exception as exc:
            errors.append(f"Invalid JSON in {rel}: {exc}")
            continue
        if ver != expected_version:
            errors.append(f"Version mismatch in {rel}: expected {expected_version}, got {ver}")
    return errors


def _check_plugin_commands() -> tuple[list[str], int]:
    errors: list[str] = []
    on_disk = {f"commands/{p.name}" for p in (ROOT / "commands").glob("*.json")}
    plugin_path = ROOT / "plugin.json"
    if not plugin_path.is_file():
        return ["Missing manifest: plugin.json"], len(on_disk)
    try:
        registered = set(json.loads(plugin_path.read_text(encoding="utf-8")).get("commands", []))
    except Exception as exc:
        return [f"Invalid JSON in plugin.json: {exc}"], len(on_disk)

    missing = sorted(on_disk - registered)
    extra = sorted(registered - on_disk)
    if missing:
        errors.append(f"plugin.json missing commands: {missing}")
    if extra:
        errors.append(f"plugin.json lists unknown commands: {extra}")
    return errors, len(on_disk)


def _build_plugin_manifest(version: str) -> bytes:
    manifest = {
        "name": "yani-engine",
        "version": version,
        "description": "Deterministic containment harness and atomic execution skills for AI coding agents.",
        "author": {
            "name": "Emmanuel",
            "url": "https://github.com/emmanuelol",
        },
    }
    return (json.dumps(manifest, indent=2) + "\n").encode("utf-8")


def _build_claude_hooks() -> bytes:
    cmd_base = 'python3 "${CLAUDE_PLUGIN_ROOT}/skills/yani-skill/scripts/hook_bridge.py" --host claude --event'
    hooks_cfg: dict[str, Any] = {
        "description": "Claude Code hooks for yani-engine deterministic plan.json and diff enforcement",
        "hooks": {
            "SessionStart": [
                {
                    "hooks": [
                        {
                            "type": "command",
                            "command": f"{cmd_base} session_start",
                            "timeout": 10,
                        }
                    ]
                }
            ],
            "PreToolUse": [
                {
                    "matcher": "Write|Edit|MultiEdit|NotebookEdit|Bash",
                    "hooks": [
                        {
                            "type": "command",
                            "command": f"{cmd_base} pre_edit",
                            "timeout": 10,
                            "onFailure": "block",
                        }
                    ],
                }
            ],
            "PostToolUse": [
                {
                    "matcher": "Write|Edit|MultiEdit|NotebookEdit|Bash",
                    "hooks": [
                        {
                            "type": "command",
                            "command": f"{cmd_base} post_edit",
                            "timeout": 10,
                        }
                    ],
                }
            ],
            "Stop": [
                {
                    "hooks": [
                        {
                            "type": "command",
                            "command": f"{cmd_base} post_turn",
                            "timeout": 10,
                        }
                    ]
                }
            ],
            "PreCompact": [
                {
                    "hooks": [
                        {
                            "type": "command",
                            "command": f"{cmd_base} pre_compact",
                            "timeout": 10,
                        }
                    ]
                }
            ],
        },
    }
    return (json.dumps(hooks_cfg, indent=2) + "\n").encode("utf-8")


def _collect_expected_files(version: str) -> dict[str, tuple[bytes, bool]]:
    """Return mapping of bundle-relative POSIX path -> (bytes, is_executable)."""
    expected: dict[str, tuple[bytes, bool]] = {
        ".claude-plugin/plugin.json": (_build_plugin_manifest(version), False),
        "hooks/hooks.json": (_build_claude_hooks(), False),
    }

    agnes_md = ROOT / "agents" / "agnes.md"
    if not agnes_md.is_file() or agnes_md.is_symlink():
        raise RuntimeError("agents/agnes.md must exist as a regular file")
    expected["agents/agnes.md"] = (agnes_md.read_bytes(), False)

    mcp_json = ROOT / ".mcp.json"
    if not mcp_json.is_file() or mcp_json.is_symlink():
        raise RuntimeError(".mcp.json must exist as a regular file")
    expected[".mcp.json"] = (mcp_json.read_bytes(), False)

    skills_root = ROOT / "skills"
    if not skills_root.is_dir():
        raise RuntimeError("skills/ directory missing")

    for dirpath, dirnames, filenames in os.walk(skills_root, followlinks=False):
        dirnames[:] = sorted(d for d in dirnames if d not in SKIP_DIR_NAMES)
        dp = Path(dirpath)
        for d in dirnames:
            if (dp / d).is_symlink():
                raise RuntimeError(f"Symlink forbidden in source skills/: {dp / d}")
        for fn in sorted(filenames):
            src = dp / fn
            if src.is_symlink():
                raise RuntimeError(f"Symlink forbidden in source skills/: {src}")
            if fn in SKIP_DIR_NAMES or src.suffix.lower() in SKIP_SUFFIXES:
                continue
            rel = src.relative_to(ROOT).as_posix()
            is_exec = bool(src.stat().st_mode & stat.S_IXUSR) or src.suffix in {".sh", ".py"}
            expected[rel] = (src.read_bytes(), is_exec)

    return expected


def build_bundle() -> int:
    version = _read_ssot_version()
    ver_errors = _check_manifest_versions(version)
    cmd_errors, _ = _check_plugin_commands()
    ver_errors.extend(cmd_errors)
    if ver_errors:
        print(json.dumps({"ok": False, "errors": ver_errors}))
        return 1

    expected = _collect_expected_files(version)

    if BUNDLE_DIR.exists():
        shutil.rmtree(BUNDLE_DIR)
    BUNDLE_DIR.mkdir(parents=True, exist_ok=True)

    for rel, (content, is_exec) in sorted(expected.items()):
        dest = BUNDLE_DIR / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(content)
        if is_exec:
            mode = dest.stat().st_mode
            dest.chmod(mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)

    print(json.dumps({"ok": True, "action": "build", "version": version, "file_count": len(expected)}))
    return 0


def _check_codegraph_env_parity() -> list[str]:
    """Ensure mcpServers.codegraph.env and --no-telemetry match across all three host configs."""
    errors: list[str] = []
    configs = {
        ".mcp.json": ROOT / ".mcp.json",
        "claude-plugin/.mcp.json": BUNDLE_DIR / ".mcp.json",
        "gemini-extension.json": ROOT / "gemini-extension.json",
    }
    envs: dict[str, dict[str, Any]] = {}
    for label, path in configs.items():
        if not path.is_file():
            errors.append(f"Missing host config for codegraph parity check: {label}")
            continue
        data = json.loads(path.read_text(encoding="utf-8"))
        cg = data.get("mcpServers", {}).get("codegraph", {})
        args = cg.get("args", [])
        if "--no-telemetry" not in args:
            errors.append(f"{label}: codegraph.args missing --no-telemetry")
        env = cg.get("env")
        if not isinstance(env, dict):
            errors.append(f"{label}: codegraph.env must be a dict")
            continue
        envs[label] = env

    if len(envs) == len(configs):
        baseline_label = ".mcp.json"
        baseline = envs[baseline_label]
        for label, env in envs.items():
            if env != baseline:
                errors.append(
                    f"codegraph.env divergence between {baseline_label} ({baseline}) and {label} ({env})"
                )
    return errors


def check_bundle() -> int:
    errors: list[str] = []

    if (ROOT / ".claude-plugin" / "plugin.json").exists():
        errors.append("Root .claude-plugin/plugin.json must not exist under Ruta B")

    version = _read_ssot_version()
    errors.extend(_check_manifest_versions(version))
    cmd_errors, command_count = _check_plugin_commands()
    errors.extend(cmd_errors)
    errors.extend(_check_codegraph_env_parity())

    if not BUNDLE_DIR.is_dir() or BUNDLE_DIR.is_symlink():
        errors.append("claude-plugin/ directory missing or is symlink")
        print(json.dumps({"ok": False, "errors": errors}))
        return 1

    # Walk with followlinks=False and reject any symlink
    actual_files: set[str] = set()
    for dirpath, dirnames, filenames in os.walk(BUNDLE_DIR, followlinks=False):
        dp = Path(dirpath)
        for d in dirnames:
            p = dp / d
            if p.is_symlink():
                errors.append(f"Symlink forbidden in claude-plugin/: {p.relative_to(ROOT).as_posix()}")
        for fn in filenames:
            p = dp / fn
            rel = p.relative_to(BUNDLE_DIR).as_posix()
            if p.is_symlink():
                errors.append(f"Symlink forbidden in claude-plugin/: claude-plugin/{rel}")
            else:
                actual_files.add(rel)

    expected = _collect_expected_files(version)
    expected_keys = set(expected.keys())

    missing = sorted(expected_keys - actual_files)
    extra = sorted(actual_files - expected_keys)
    drifted: list[str] = []

    for rel in sorted(expected_keys & actual_files):
        exp_bytes, _ = expected[rel]
        if (BUNDLE_DIR / rel).read_bytes() != exp_bytes:
            drifted.append(rel)

    if missing:
        errors.append(f"Missing files in claude-plugin/: {missing}")
    if extra:
        errors.append(f"Extra stale files in claude-plugin/: {extra}")
    if drifted:
        errors.append(f"Drifted files in claude-plugin/: {drifted}")

    ok = len(errors) == 0
    print(
        json.dumps(
            {
                "ok": ok,
                "action": "check",
                "version": version,
                "file_count": len(actual_files),
                "command_count": command_count,
                "errors": errors,
            }
        )
    )
    return 0 if ok else 1


def main() -> int:
    parser = argparse.ArgumentParser(description="Build or check Ruta B claude-plugin bundle")
    parser.add_argument("--check", action="store_true", help="Verify claude-plugin/ matches source with zero symlinks")
    args = parser.parse_args()
    return check_bundle() if args.check else build_bundle()


if __name__ == "__main__":
    sys.exit(main())
