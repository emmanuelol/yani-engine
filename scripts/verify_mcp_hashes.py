"""Verify MCP server version pins and tool schema SHA-256 hashes."""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Iterable

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from scripts.pin_mcp_hashes import compute_lockfile_payload  # noqa: E402

DEFAULT_LOCKFILE = REPO_ROOT / ".mcp.hashes.json"

DEFAULT_PIN_FILES = [
    REPO_ROOT / ".mcp.json",
    REPO_ROOT / "claude-plugin" / ".mcp.json",
    REPO_ROOT / "gemini-extension.json",
]

_VERSION_AT_RE = re.compile(r"^(@[^/]+/[^@]+|[^@/]+)@(\d+\.\d+\.\d+(?:[-+.\w]+)?)$")
_DOCKER_PINNED_IMAGE_RE = re.compile(
    r"^(?:[^\s:=]+(?::\d+)?/)?[a-z0-9._-]+(?:/[a-z0-9._-]+)*:v?\d+\.\d+\.\d+(?:[-+.\w]+)?$"
    r"|^(?:[^\s:=]+(?::\d+)?/)?[a-z0-9._-]+(?:/[a-z0-9._-]+)*@sha256:[0-9a-fA-F]{64}$"
)
_DOCKER_VALUE_FLAGS = {
    "-e", "--env", "-v", "--volume", "-p", "--publish", "-w", "--workdir",
    "-u", "--user", "-m", "--memory", "--cpus", "--name", "--network",
    "--entrypoint", "--mount", "--env-file", "--label",
}


def _extract_docker_run_image(args: list[str]) -> str | None:
    if not args or args[0] != "run":
        return None
    idx = 1
    while idx < len(args):
        tok = str(args[idx])
        if tok in _DOCKER_VALUE_FLAGS:
            idx += 2
            continue
        if tok.startswith("-"):
            idx += 1
            continue
        return tok
    return None


def _extract_servers(data: dict) -> dict[str, dict]:
    servers = data.get("mcpServers")
    if isinstance(servers, dict):
        return servers
    return {}


def check_pins(paths: Iterable[Path]) -> list[str]:
    """Return list of pin violations across given MCP config files."""
    errors: list[str] = []
    for path in paths:
        if not path.exists():
            errors.append(f"{path}: file not found")
            continue
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            errors.append(f"{path}: invalid JSON ({exc})")
            continue

        for name, cfg in _extract_servers(data).items():
            if not isinstance(cfg, dict):
                continue
            cmd = cfg.get("command")
            args = cfg.get("args") or []
            if not isinstance(args, list):
                args = []
            joined = " ".join(str(a) for a in args)

            if "-y" in args or "--yes" in args:
                errors.append(f"{path} [{name}]: forbidden auto-confirm flag (-y/--yes)")
            if "@latest" in joined or ":latest" in joined:
                errors.append(f"{path} [{name}]: forbidden @latest/:latest floating tag")

            if cmd == "npx":
                explicit_pkgs: list[str] = []
                positionals: list[str] = []
                idx = 0
                while idx < len(args):
                    tok = str(args[idx])
                    if tok.startswith("--package="):
                        explicit_pkgs.append(tok[len("--package=") :])
                    elif tok in {"-p", "--package"} and idx + 1 < len(args):
                        explicit_pkgs.append(str(args[idx + 1]))
                        idx += 1
                    elif not tok.startswith("-"):
                        positionals.append(tok)
                    idx += 1
                specs_to_check = explicit_pkgs if explicit_pkgs else positionals[:1]
                if not specs_to_check or not all(_VERSION_AT_RE.match(spec) for spec in specs_to_check):
                    errors.append(f"{path} [{name}]: npx server must pin exact package version")
            elif cmd == "docker":
                if args[:3] == ["mcp", "gateway", "run"]:
                    continue
                image = _extract_docker_run_image([str(a) for a in args])
                if not image or not _DOCKER_PINNED_IMAGE_RE.match(image):
                    errors.append(f"{path} [{name}]: docker server must pin exact image tag or @sha256")
    return errors


def check_hashes(
    *,
    lockfile_path: Path = DEFAULT_LOCKFILE,
    local_only: bool = False,
) -> list[str]:
    """Compare live MCP tool schema hashes against committed lockfile."""
    errors: list[str] = []
    if not lockfile_path.exists():
        return [f"{lockfile_path}: lockfile not found"]

    expected = json.loads(lockfile_path.read_text(encoding="utf-8"))
    expected_hashes = expected.get("hashes", {})
    if not expected_hashes:
        return [f"{lockfile_path}: lockfile contains zero hash entries"]
    actual = compute_lockfile_payload(local_only=local_only)
    actual_hashes = actual.get("hashes", {})

    for key, exp_entry in sorted(expected_hashes.items()):
        act_entry = actual_hashes.get(key)
        if act_entry is None:
            errors.append(f"{key}: missing from live computation")
            continue
        if exp_entry.get("sha256") != act_entry.get("sha256"):
            errors.append(
                f"{key}: sha256 mismatch (lockfile={exp_entry.get('sha256')}, actual={act_entry.get('sha256')})"
            )

    for key in sorted(set(actual_hashes) - set(expected_hashes)):
        errors.append(f"{key}: extra unpinned server not in lockfile")
    return errors


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Verify MCP pins and tool schema hashes")
    parser.add_argument(
        "--check-pins",
        nargs="*",
        type=Path,
        default=None,
        help="Check MCP config files for exact version pins (defaults to host configs + profiles/*.mcp.json)",
    )
    parser.add_argument(
        "--check-hashes",
        action="store_true",
        help="Verify live tool schema hashes match .mcp.hashes.json",
    )
    parser.add_argument(
        "--local-only",
        action="store_true",
        help="Skip remote servers when checking hashes",
    )
    parser.add_argument(
        "--lockfile",
        type=Path,
        default=DEFAULT_LOCKFILE,
        help="Path to .mcp.hashes.json lockfile",
    )
    args = parser.parse_args(argv)

    if args.check_pins is None and not args.check_hashes:
        parser.error("Specify --check-pins and/or --check-hashes")

    all_errors: list[str] = []
    if args.check_pins is not None:
        files = args.check_pins if args.check_pins else [*DEFAULT_PIN_FILES, *sorted((REPO_ROOT / "profiles").glob("*.mcp.json"))]
        all_errors.extend(check_pins(files))

    if args.check_hashes:
        all_errors.extend(check_hashes(lockfile_path=args.lockfile, local_only=args.local_only))

    if all_errors:
        for err in all_errors:
            print(f"FAIL: {err}", file=sys.stderr)
        return 1

    print(json.dumps({"ok": True, "checked_pins": args.check_pins is not None, "checked_hashes": args.check_hashes}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
