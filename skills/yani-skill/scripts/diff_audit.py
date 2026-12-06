#!/usr/bin/env python3
"""Deterministic diff audit against declared files_touched and expected coupled files."""

from __future__ import annotations

import json
import subprocess
import sys


def run(args: list[str]) -> str:
    return subprocess.run(args, capture_output=True, text=True, check=True).stdout


def detect_base_branch() -> str | None:
    candidates = ["main", "master", "dev", "develop", "trunk"]
    for c in candidates:
        if subprocess.run(["git", "rev-parse", "--verify", f"refs/heads/{c}"], capture_output=True).returncode == 0:
            return c
    for c in candidates:
        if subprocess.run(["git", "rev-parse", "--verify", f"refs/remotes/origin/{c}"], capture_output=True).returncode == 0:
            return f"origin/{c}"
    return None


def main() -> int:
    raw_args = sys.argv[1:]
    base_branch: str | None = None
    declared_list: list[str] = []
    expected_list: list[str] = []

    in_expect = False
    i = 0
    while i < len(raw_args):
        tok = raw_args[i]
        if tok == "--base":
            if i + 1 >= len(raw_args):
                print(json.dumps({"valid": False, "error": "--base requiere un nombre de rama o ref"}))
                return 1
            base_branch = raw_args[i + 1]
            i += 2
            continue
        if tok == "--expect":
            in_expect = True
            i += 1
            continue
        if in_expect:
            expected_list.append(tok)
        else:
            declared_list.append(tok)
        i += 1

    if len(declared_list) < 1:
        print(json.dumps({"valid": False, "error": "Provee archivos en files_touched"}))
        return 1

    declared_files = set(declared_list)
    try:
        current_branch = run(["git", "rev-parse", "--abbrev-ref", "HEAD"]).strip()
        base_branch = base_branch or detect_base_branch()
        if not base_branch:
            print(json.dumps({"valid": False, "error": "No se pudo detectar rama base"}))
            return 1
        if subprocess.run(["git", "rev-parse", "--verify", base_branch], capture_output=True).returncode != 0:
            print(json.dumps({"valid": False, "error": f"Referencia base inválida: '{base_branch}'"}))
            return 1
        if current_branch == base_branch:
            print(json.dumps({"valid": False, "error": f"Estás en la rama base '{base_branch}'."}))
            return 1

        diff_output = run(["git", "diff", "--name-only", f"{base_branch}...HEAD"])
        actual_files = {f for f in diff_output.splitlines() if f}
        actual_files |= {f for f in run(["git", "diff", "--name-only", "HEAD"]).splitlines() if f}
        st = run(["git", "status", "--porcelain", "-uall"])
        for line in st.splitlines():
            if len(line) > 3:
                p = line[3:].strip().strip('"')
                if " -> " in p:
                    p = p.split(" -> ", 1)[1].strip().strip('"')
                if p:
                    actual_files.add(p)
    except Exception as e:
        print(json.dumps({"valid": False, "error": str(e)}))
        return 1

    violations = actual_files - declared_files
    missing_expected = set(expected_list) - actual_files

    result = {
        "valid": len(violations) == 0 and len(missing_expected) == 0,
        "base_branch": base_branch,
        "current_branch": current_branch,
        "declared": sorted(declared_files),
        "actual": sorted(actual_files),
        "violations": sorted(violations),
        "missing_expected": sorted(missing_expected),
    }
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result["valid"] else 1


if __name__ == "__main__":
    sys.exit(main())
