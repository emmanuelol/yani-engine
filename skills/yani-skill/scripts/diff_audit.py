#!/usr/bin/env python3
"""Deterministic diff audit against declared files_touched and expected coupled files."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import _gate_core  # noqa: E402


def _norm_rel_path(path: str) -> str:
    norm = path.strip().replace("\\", "/")
    while norm.startswith("./"):
        norm = norm[2:]
    return norm


def _is_bootstrap_artifact(path: str) -> bool:
    norm = _norm_rel_path(path)
    return norm in {"plan.json", "memory.md", "memory.md.lock"} or norm.startswith(".yani/")


def run(args: list[str]) -> str:
    return subprocess.run(args, capture_output=True, text=True, check=True, timeout=10).stdout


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
    if "--plane-c" in raw_args:
        files_arg = [a for a in raw_args if a != "--plane-c" and not a.startswith("-")]
        results = _gate_core.run_plane_c_gates(
            Path.cwd(),
            files=files_arg or None,
        )
        print(_gate_core.format_bounded_digest(results))
        return 2 if any(r.blocking for r in results) else 0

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

    declared_files = {_norm_rel_path(f) for f in declared_list}
    expected_set = {_norm_rel_path(f) for f in expected_list}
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

        diff_output = run(["git", "-c", "core.quotepath=false", "diff", "--name-only", f"{base_branch}...HEAD"])
        raw_actual = {_norm_rel_path(f) for f in diff_output.splitlines() if f}
        raw_actual |= {
            _norm_rel_path(f)
            for f in run(["git", "-c", "core.quotepath=false", "diff", "--name-only", "HEAD"]).splitlines()
            if f
        }
        st = run(["git", "-c", "core.quotepath=false", "status", "--porcelain", "-uall"])
        for line in st.splitlines():
            if len(line) > 3:
                p = line[3:].strip().strip('"')
                if " -> " in p:
                    old_p, new_p = p.split(" -> ", 1)
                    for part in (old_p.strip().strip('"'), new_p.strip().strip('"')):
                        if part:
                            raw_actual.add(_norm_rel_path(part))
                elif p:
                    raw_actual.add(_norm_rel_path(p))
    except Exception as e:
        print(json.dumps({"valid": False, "error": str(e)}))
        return 1

    actual_files = {
        f for f in raw_actual
        if not (_is_bootstrap_artifact(f) and f not in declared_files and f not in expected_set)
    }
    violations = actual_files - declared_files
    missing_expected = expected_set - actual_files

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
