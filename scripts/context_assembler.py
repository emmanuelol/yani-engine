import argparse
import ast
import json
import os
import tomllib
from pathlib import Path
from typing import Any

# --- Cálculo dinámico de la raíz del proyecto ---
REPO_ROOT = Path(__file__).resolve().parent.parent
# -------------------------------------------------------


def _load_worker_code_context_max_tokens(repo_root: Path) -> int:
    for candidate in (repo_root / "policies" / "yani-safety.toml", REPO_ROOT / "policies" / "yani-safety.toml"):
        if candidate.is_file():
            try:
                data = tomllib.loads(candidate.read_text(encoding="utf-8"))
                val = data.get("plane_t", {}).get("worker_code_context_max_tokens")
                if isinstance(val, int) and val > 0:
                    return val
            except (OSError, tomllib.TOMLDecodeError):
                pass
    return 8000


def _norm_rel(path_str: str) -> str:
    return path_str.replace("\\", "/").removeprefix("./")


def _extract_signatures_and_docstrings(file_path: Path) -> list[str]:
    """Extract top-level/class signatures and docstrings without function bodies."""
    try:
        src = file_path.read_text(encoding="utf-8")
        tree = ast.parse(src, filename=str(file_path))
    except (OSError, SyntaxError):
        return []

    lines = src.splitlines()
    out: list[str] = []
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            sig_line = lines[node.lineno - 1] if 0 < node.lineno <= len(lines) else f"def {node.name}(...):"
            doc = ast.get_docstring(node)
            entry = sig_line if not doc else f'{sig_line}\n    """{doc}"""'
            out.append(entry)
        elif isinstance(node, ast.ClassDef):
            sig_line = lines[node.lineno - 1] if 0 < node.lineno <= len(lines) else f"class {node.name}:"
            doc = ast.get_docstring(node)
            entry = sig_line if not doc else f'{sig_line}\n    """{doc}"""'
            out.append(entry)
            for child in node.body:
                if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    c_sig = lines[child.lineno - 1] if 0 < child.lineno <= len(lines) else f"    def {child.name}(...):"
                    c_doc = ast.get_docstring(child)
                    out.append(c_sig if not c_doc else f'{c_sig}\n        """{c_doc}"""')
    return out


def _extract_symbol_names(file_path: Path, rel_path: str) -> list[str]:
    """Extract canonical repo_relpath::qualified_name identifiers only."""
    try:
        tree = ast.parse(file_path.read_text(encoding="utf-8"), filename=str(file_path))
    except (OSError, SyntaxError):
        return [f"{rel_path}::<module>"]

    names: list[str] = []
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            names.append(f"{rel_path}::{node.name}")
        elif isinstance(node, ast.ClassDef):
            names.append(f"{rel_path}::{node.name}")
            for child in node.body:
                if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    names.append(f"{rel_path}::{node.name}.{child.name}")
    return names or [f"{rel_path}::<module>"]


def _graph_neighbors(graph: dict[str, Any], seed_files: set[str], root: Path) -> set[str]:
    """Return 1-hop Python callers and callees for seed_files within graph."""
    neighbors: set[str] = set()
    for target in seed_files:
        node_data = graph.get(target, {})
        if node_data.get("type", "python") != "python":
            continue
        for imp in node_data.get("imports", []):
            resolved = resolve_import_to_filepath(imp, root_path=root)
            if resolved:
                try:
                    rel = _norm_rel(str(Path(resolved).relative_to(root)))
                except ValueError:
                    continue
                if rel in graph and rel not in seed_files:
                    neighbors.add(rel)
        target_mod = target.replace("/", ".").removesuffix(".py")
        for filepath, data in graph.items():
            if filepath in seed_files or data.get("type", "python") != "python":
                continue
            if any(target_mod == imp or imp.startswith(f"{target_mod}.") for imp in data.get("imports", [])):
                neighbors.add(filepath)
    return neighbors


def assemble_radius_context(
    *,
    target_files: list[str],
    consensus: Any = None,
    graph_data: dict[str, Any] | None = None,
    repo_root: Path | None = None,
    max_tokens: int | None = None,
    post_edit: bool = False,
    delta_hunks: str = "",
    diagnostics_digest: str = "",
) -> dict[str, Any]:
    """Assemble radius-scoped 3-tier worker context bounded by worker_code_context_max_tokens."""
    root = (repo_root or REPO_ROOT).resolve()
    token_cap = max_tokens if max_tokens is not None else _load_worker_code_context_max_tokens(root)
    char_cap = max(token_cap * 4, 0)

    if post_edit:
        parts: list[str] = []
        if delta_hunks:
            parts.append(f"## DELTA HUNKS\n{delta_hunks}")
        if diagnostics_digest:
            parts.append(f"## DIAGNOSTICS DIGEST\n{diagnostics_digest}")
        text = "\n\n".join(parts)[:char_cap]
        return {
            "mode": "post_edit_delta",
            "text": text,
            "estimated_tokens": len(text) // 4,
            "tier0_files": [],
            "tier1_files": [],
            "tier2_files": [],
        }

    graph = (graph_data or {}).get("files", graph_data or {})
    tier0_set = {_norm_rel(f) for f in target_files if f}
    tier1_set: set[str] = set()
    if consensus is not None:
        for dep in getattr(consensus, "dependent_files", ()) or ():
            norm = _norm_rel(dep)
            if norm not in tier0_set:
                tier1_set.add(norm)
        for sym in getattr(consensus, "union_symbols", ()) or ():
            norm = _norm_rel(getattr(sym, "path", ""))
            if norm and norm not in tier0_set:
                tier1_set.add(norm)

    if graph:
        tier1_set |= _graph_neighbors(graph, tier0_set, root)
        tier2_set = _graph_neighbors(graph, tier1_set, root) - tier0_set - tier1_set
    else:
        tier2_set = set()

    sections: list[str] = []
    remaining = char_cap

    # Tier 0: Full bodies of edited targets
    tier0_lines = ["## TIER 0 (Edited Targets - Full Body)"]
    for rel in sorted(tier0_set):
        fpath = root / rel
        if fpath.is_file():
            body = fpath.read_text(encoding="utf-8")
            tier0_lines.append(f"### {rel}\n```python\n{body}\n```")
    t0_block = "\n".join(tier0_lines)[:remaining]
    sections.append(t0_block)
    remaining = max(remaining - len(t0_block) - 2, 0)

    # Tier 1: 1-hop signatures + docstrings only (reserve space for Tier 2 if present)
    if remaining > 0 and tier1_set:
        tier2_reserve = min(len(tier2_set) * 120, remaining // 10) if tier2_set else 0
        tier1_budget = max(remaining - tier2_reserve, 0)
        t1_lines = ["## TIER 1 (1-Hop Dependents - Signatures & Docstrings)"]
        used = len(t1_lines[0])
        ordered_t1 = sorted(
            tier1_set,
            key=lambda r: ((root / r).stat().st_size if (root / r).is_file() else 0, r),
        )
        for rel in ordered_t1:
            fpath = root / rel
            if not fpath.is_file():
                continue
            sigs = _extract_signatures_and_docstrings(fpath)
            if not sigs:
                continue
            hdr = f"### {rel}"
            if used + len(hdr) + 1 > tier1_budget:
                continue
            added_any = False
            file_lines: list[str] = [hdr]
            file_used = len(hdr) + 1
            for sig in sigs:
                if used + file_used + len(sig) + 1 > tier1_budget:
                    break
                file_lines.append(sig)
                file_used += len(sig) + 1
                added_any = True
            if added_any:
                t1_lines.extend(file_lines)
                used += file_used
        if len(t1_lines) > 1:
            t1_block = "\n".join(t1_lines)
            sections.append(t1_block)
            remaining = max(remaining - len(t1_block) - 2, 0)

    # Tier 2: 2-hop symbol names + repo-relative paths only
    if remaining > 0 and tier2_set:
        t2_lines = ["## TIER 2 (2-Hop - Symbol Names & Paths)"]
        used = len(t2_lines[0])
        for rel in sorted(tier2_set):
            fpath = root / rel
            if not fpath.is_file():
                continue
            for sym_id in _extract_symbol_names(fpath, rel):
                line = f"- {sym_id}"
                if used + len(line) + 1 > remaining:
                    break
                t2_lines.append(line)
                used += len(line) + 1
        if len(t2_lines) > 1:
            sections.append("\n".join(t2_lines))

    text = "\n\n".join(sections)[:char_cap]
    return {
        "mode": "radius_tiered",
        "text": text,
        "estimated_tokens": len(text) // 4,
        "tier0_files": sorted(tier0_set),
        "tier1_files": sorted(tier1_set),
        "tier2_files": sorted(tier2_set),
    }

def load_graph_data(graph_path=None):
    """Carga el JSON completo (metadata + files)."""
    if graph_path is None:
        graph_path = REPO_ROOT / "local_codegraph.json"
        
    if not os.path.exists(graph_path):
        print(f"Error: No se encontró {graph_path}. Ejecuta scripts/map_repository.py primero.")
        return None
    with open(graph_path, 'r', encoding='utf-8') as f:
        return json.load(f)

def resolve_import_to_filepath(import_name, root_path=REPO_ROOT):
    parts = import_name.split('.')
    file_path = root_path.joinpath(*parts).with_suffix('.py')
    if file_path.exists():
        return str(file_path)
    init_path = root_path.joinpath(*parts) / '__init__.py'
    if init_path.exists():
        return str(init_path)
    return None

def get_markdown_language(filepath):
    ext, name = Path(filepath).suffix.lower(), Path(filepath).name.lower()
    if 'dockerfile' in name:
        return 'dockerfile'
    return {'.py': 'python', '.json': 'json', '.yml': 'yaml', '.yaml': 'yaml', '.md': 'markdown', '.sh': 'bash', '.js': 'javascript'}.get(ext, '')

def build_targeted_context(target_file, full_graph_data, is_audit_mode=False, output_file="targeted_context.md"):
    # Extraemos metadatos y el grafo de archivos para soportar la nueva estructura
    metadata = full_graph_data.get("metadata", {})
    graph = full_graph_data.get("files", full_graph_data) # El fallback (full_graph_data) cubre compatibilidad hacia atrás
    branch_name = metadata.get("branch", "unknown-branch")

    if target_file not in graph:
        print(f"Error: '{target_file}' no existe en el grafo de la rama '{branch_name}'. Verifica la ruta.")
        return

    node_data = graph[target_file]
    node_type = node_data.get("type", "python")
    callees, callers = set(), set()

    if node_type == "python":
        for imp in node_data.get("imports", []):
            resolved_path = resolve_import_to_filepath(imp)
            if resolved_path:
                rel_resolved = str(Path(resolved_path).relative_to(REPO_ROOT))
                if rel_resolved in graph:
                    callees.add(rel_resolved)

        target_module_name = target_file.replace('/', '.').replace('.py', '')
        for filepath, data in graph.items():
            if filepath == target_file or data.get("type") != "python":
                continue
            if any(target_module_name in imp for imp in data.get("imports", [])):
                callers.add(filepath)

    print(f"Ensamblando contexto para: {target_file} (Tipo: {node_type})")
    print(f"Rama de Git: {branch_name}")
    print(f"Modo: {'AUDITORÍA (QA)' if is_audit_mode else 'PLANEACIÓN (SRE)'}")
    
    output_path = REPO_ROOT / output_file

    with open(output_path, 'w', encoding='utf-8') as out:
        out.write("### SYSTEM INSTRUCTIONS ###\n")
        out.write(f"CURRENT GIT BRANCH: `{branch_name}`\n") # <--- INYECCIÓN DE LA RAMA
        out.write(f"TARGET FILE: `{target_file}`\n\n")
        
        if is_audit_mode:
            out.write("ROLE: Act as my Principal QA Engineer and Architecture Auditor.\n")
            out.write("OBJECTIVE: Conduct a strict post-implementation review of the newly updated code. Verify that objectives were met and no regressions were introduced.\n")
            out.write("RULES:\n")
            out.write("1. Regression Profiling: Analyze callers/callees below. Did the changes break the interface for any caller?\n")
            out.write("2. DoD Verification: Strictly evaluate the new code against the Definition of Done provided below.\n")
            out.write("3. Anti-Fragility Check: Ensure no silent failures, memory leaks, or latent bugs were introduced.\n")
            out.write("4. Branch Context: Keep in mind the current branch context when evaluating the scope of the feature/fix.\n\n")
            out.write("EXPECTED OUTPUT:\n")
            out.write("(A) Goal Achievement Status [PASS / FAIL / PARTIAL]\n")
            out.write("(B) Regression Analysis\n")
            out.write("(C) Residual Risks & Code Smells\n")
            out.write("(D) Final Verdict (Merge or Hotfix)\n")
            out.write("###########################\n\n")
            out.write("### ⚠️ USER ACTION REQUIRED: PASTE THE DEFINITION OF DONE (DoD) BELOW THIS LINE ⚠️ ###\n")
            out.write("> DoD: [Pega aquí el DoD o el objetivo que queríamos lograr]\n\n")
        else:
            out.write("ROLE: Act as my Principal Software Engineer, Site Reliability Architect (SRE), and Chaos Engineer.\n")
            out.write("OBJECTIVE: Conduct a deep code audit and scientific debugging of the provided module.\n")
            out.write("RULES:\n")
            out.write("1. Boundary Analysis: Cross-reference the code with callers/callees. Do not break contracts.\n")
            out.write("2. Chaos Engineering: Assume network fails or DB drops. Ensure idempotency.\n")
            out.write("3. Zero Quick Patches: Track down the root cause and explain the logical flaw.\n")
            out.write("4. Branch Context: Ensure any proposed fixes or architectural plans align with the purpose of the current Git branch.\n\n")
            out.write("EXPECTED OUTPUT:\n")
            out.write("(A) Architecture Diagnosis\n")
            out.write("(B) Risks and Errors (Bugs/Blockers)\n")
            out.write("(C) Execution Action Plan (Task, Target File, Location, Action, DoD, Validation Method).\n")
            out.write("###########################\n\n")

        out.write("# Arquitectura Objetivo\n\n")
        
        if node_type == "python":
            out.write("## Módulos que dependen de este archivo (Callers):\n")
            for caller in callers:
                out.write(f"- `{caller}`\n")
            if not callers:
                out.write("- Ninguno.\n")
                
            out.write("\n## Dependencias internas (Callees):\n")
            for callee in callees:
                out.write(f"- `{callee}`\n")
            if not callees:
                out.write("- Ninguna.\n")
        else:
            out.write("> *Nota: El análisis automático de dependencias (Callers/Callees) aplica principalmente a archivos Python.*\n")

        files_to_attach = [target_file] + list(callers) + list(callees)
        
        out.write("\n\n# Código Fuente\n\n")
        for filepath in files_to_attach:
            md_lang = get_markdown_language(filepath)
            out.write(f"### FILE: {filepath}\n```{md_lang}\n")
            try:
                with open(REPO_ROOT / filepath, 'r', encoding='utf-8') as f:
                    out.write(f.read())
            except Exception as e:
                out.write(f"# Error leyendo archivo: {e}\n")
            out.write("\n```\n\n")

    print(f"\n¡Contexto generado en '{output_path}'!")

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Context Assembler para RAG de Código")
    parser.add_argument("target", help="Ruta relativa del archivo a analizar (ej. app/jobs/tips_reader.py)")
    parser.add_argument("--audit", action="store_true", help="Activa el modo de Auditoría/QA para revisar cambios realizados")
    args = parser.parse_args()
    
    graph_data = load_graph_data()
    if graph_data:
        build_targeted_context(args.target, graph_data, is_audit_mode=args.audit)
        