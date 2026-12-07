#!/usr/bin/env python3
"""Re-verify cochange.py evidence reproducibly at a pinned git revision."""

from __future__ import annotations

import json
import pathlib
import subprocess
import sys

HERE = pathlib.Path(__file__).resolve().parent
COCHANGE = HERE / "cochange.py"
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import _gate_core  # noqa: E402


def main() -> int:
    if "--plane-c" in sys.argv[1:]:
        files_arg = [a for a in sys.argv[1:] if a != "--plane-c" and not a.startswith("-")]
        results = _gate_core.run_plane_c_gates(
            pathlib.Path.cwd(),
            files=files_arg or None,
        )
        print(_gate_core.format_bounded_digest(results))
        return 2 if any(r.blocking for r in results) else 0

    if len(sys.argv) < 2:
        print(json.dumps({"ok": False, "error": "falta archivo objetivo"}))
        return 1

    target: str | None = None
    at = "HEAD"
    i = 1
    while i < len(sys.argv):
        tok = sys.argv[i]
        if tok == "--at":
            if i + 1 >= len(sys.argv):
                print(json.dumps({"ok": False, "error": "--at requiere una revision"}))
                return 1
            at = sys.argv[i + 1]
            i += 2
            continue
        if target is None:
            target = tok
        i += 1

    if not target:
        print(json.dumps({"ok": False, "error": "falta archivo objetivo"}))
        return 1

    try:
        proc = subprocess.run(
            [sys.executable, str(COCHANGE), target, "--at", at],
            capture_output=True,
            text=True,
            timeout=30,
        )
    except (subprocess.TimeoutExpired, OSError) as e:
        print(json.dumps({"ok": False, "error": f"no se pudo re-ejecutar: {str(e)[:200]}"}))
        return 1

    if proc.returncode != 0:
        detail = proc.stderr.strip()
        if not detail and proc.stdout.strip():
            try:
                detail = str(json.loads(proc.stdout).get("error") or proc.stdout.strip())
            except json.JSONDecodeError:
                detail = proc.stdout.strip()
        print(json.dumps({"ok": False, "error": f"no se pudo re-ejecutar: {detail[:200]}"}))
        return 1

    try:
        real = json.loads(proc.stdout)
    except json.JSONDecodeError as e:
        print(json.dumps({"ok": False, "error": f"JSON invalido: {e}"}))
        return 1

    if real.get("commits", 0) == 0:
        print(json.dumps({"ok": True, "note": "sin historial", "real": real}))
        return 0

    print(
        json.dumps(
            {
                "ok": True,
                "reproducible": True,
                "computed_at_head": real.get("computed_at_head"),
                "commits": real.get("commits"),
                "coupled_files": [c["file"] for c in real.get("coupled", [])],
                "note": "evidencia re-ejecutada exitosamente",
            },
            ensure_ascii=False,
        )
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
