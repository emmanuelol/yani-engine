#!/usr/bin/env python3
"""Strict validator for yani-skill atomic plan.json files."""

from __future__ import annotations

import json
import sys


def _norm_rel_path(raw: str) -> str:
    norm = raw.strip().replace("\\", "/")
    while norm.startswith("./"):
        norm = norm[2:]
    return norm


def _emit(valid: bool, errors: list[str]) -> int:
    print(json.dumps({"valid": valid, "errors": errors}, ensure_ascii=False, indent=2))
    return 0 if valid else 1


def main() -> int:
    if len(sys.argv) < 2:
        return _emit(False, ["Uso: validate_plan.py <plan.json>"])

    try:
        with open(sys.argv[1], "r", encoding="utf-8") as f:
            plan = json.load(f)
    except Exception as exc:
        return _emit(False, [f"No se pudo leer/parsear JSON: {exc}"])

    if not isinstance(plan, dict):
        return _emit(False, ["El plan raíz debe ser un objeto JSON"])

    tasks = plan.get("tasks")
    if not isinstance(tasks, list) or len(tasks) < 1:
        return _emit(False, ["'tasks' debe ser una lista con al menos 1 tarea"])

    errors: list[str] = []
    seen: set[str] = set()

    for i, t in enumerate(tasks):
        if not isinstance(t, dict):
            errors.append(f"Tarea {i}: debe ser un objeto JSON")
            continue

        tid = t.get("id")
        if not isinstance(tid, str) or not tid.strip():
            errors.append(f"Tarea {i}: falta 'id' válido")
            label = str(i)
        else:
            label = tid.strip()

        files_touched = t.get("files_touched")
        if not isinstance(files_touched, list) or len(files_touched) < 1:
            errors.append(f"Tarea {label}: falta 'files_touched' (lista no vacía)")
        else:
            for f in files_touched:
                if not isinstance(f, str) or not f.strip():
                    errors.append(f"Tarea {label}: ruta inválida en 'files_touched'")
                    continue
                norm = _norm_rel_path(f)
                if norm in seen:
                    errors.append(f"Solapamiento en '{norm}'")
                seen.add(norm)

        verification = t.get("verification")
        if not isinstance(verification, dict):
            errors.append(f"Tarea {label}: falta 'verification'")
        else:
            cmd = verification.get("command")
            if not isinstance(cmd, str) or not cmd.strip():
                errors.append(f"Tarea {label}: falta comando de verificación")

    return _emit(len(errors) == 0, errors)


if __name__ == "__main__":
    sys.exit(main())
