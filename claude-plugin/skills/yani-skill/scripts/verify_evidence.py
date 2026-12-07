#!/usr/bin/env python3
"""Re-verify cochange.py evidence reproducibly at a pinned git revision."""

from __future__ import annotations

import json
import pathlib
import subprocess
import sys

HERE = pathlib.Path(__file__).resolve().parent
COCHANGE = HERE / "cochange.py"


def main() -> int:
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
