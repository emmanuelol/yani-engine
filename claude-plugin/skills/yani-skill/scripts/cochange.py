#!/usr/bin/env python3
"""Historical git co-change ratio analyzer for convention detection."""

from __future__ import annotations

import json
import subprocess
import sys
from collections import Counter


def run(args: list[str]) -> str:
    return subprocess.run(args, capture_output=True, text=True, check=True, timeout=15).stdout


def _parse_args(argv: list[str]) -> tuple[str, int, float, str] | None:
    if len(argv) < 2:
        print(json.dumps({"error": "falta el archivo"}))
        return None
    target: str | None = None
    limit = 200
    min_ratio = 0.6
    at = "HEAD"
    i = 1
    while i < len(argv):
        tok = argv[i]
        if tok in {"--limit", "--min-ratio", "--at"}:
            if i + 1 >= len(argv):
                print(json.dumps({"error": f"{tok} requiere un valor"}))
                return None
            val = argv[i + 1]
            try:
                if tok == "--limit":
                    limit = int(val)
                elif tok == "--min-ratio":
                    min_ratio = float(val)
                else:
                    at = val
            except ValueError:
                print(json.dumps({"error": f"valor inválido para {tok}: {val}"}))
                return None
            i += 2
            continue
        if target is None:
            target = tok
        i += 1
    if not target:
        print(json.dumps({"error": "falta el archivo"}))
        return None
    return target, limit, min_ratio, at


def main() -> int:
    parsed = _parse_args(sys.argv)
    if parsed is None:
        return 2
    target, limit, min_ratio, at = parsed

    try:
        head = run(["git", "rev-parse", at]).strip()
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired, OSError):
        print(json.dumps({"error": f"revision desconocida: {at}"}))
        return 1

    cmd = f"git log --format=%H -n {limit} {head} -- {target}"
    try:
        shas = [
            s
            for s in run(["git", "log", "--format=%H", "-n", str(limit), head, "--", target]).split()
            if s
        ]
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired, OSError) as e:
        err_msg = getattr(e, "stderr", "") or str(e)
        print(json.dumps({"error": f"git fallo: {err_msg.strip()[:200]}"}))
        return 1

    if not shas:
        print(
            json.dumps(
                {
                    "target": target,
                    "commits": 0,
                    "computed_at_head": head,
                    "coupled": [],
                    "note": "sin historial",
                }
            )
        )
        return 0

    counts: Counter[str] = Counter()
    try:
        shown = run(["git", "-c", "core.quotepath=false", "show", "--pretty=", "--name-only", *shas])
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired, OSError) as e:
        err_msg = getattr(e, "stderr", "") or str(e)
        print(json.dumps({"error": f"git fallo: {err_msg.strip()[:200]}"}))
        return 1

    for f in shown.splitlines():
        f = f.strip()
        if f and f != target:
            counts[f] += 1

    total = len(shas)
    coupled = [
        {
            "file": f,
            "co_commits": n,
            "of_total": total,
            "ratio": round(n / total, 4),
            "evidence": f"{n} de {total} commits que tocaron {target} tocaron tambien {f}",
        }
        for f, n in counts.most_common()
        if n / total >= min_ratio
    ]
    print(
        json.dumps(
            {
                "target": target,
                "commits": total,
                "command": cmd,
                "computed_at_head": head,
                "min_ratio": min_ratio,
                "coupled": coupled,
            },
            ensure_ascii=False,
        )
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
