import ast
import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from yani_engine.core.state import TaskRegistryState, execute_impact_analysis_safe, get_dynamic_timeout
from yani_engine.core.telemetry import record_consensus_disagreement
from yani_engine.core.types import DependencyGraphError


@dataclass(frozen=True)
class SymbolRef:
    """Canonical cross-paradigm symbol identity: repo_relpath::qualified_name."""

    path: str
    qualname: str

    def key(self) -> str:
        norm_path = self.path.replace("\\", "/").removeprefix("./")
        return f"{norm_path}::{self.qualname}"


@dataclass(frozen=True)
class ConsensusBlastRadius:
    ast_symbols: frozenset[SymbolRef]
    lsp_symbols: frozenset[SymbolRef]
    union_symbols: frozenset[SymbolRef]
    disagreement_count: int
    blocked: bool
    degraded_ast_only: bool = False
    dependent_files: tuple[str, ...] = ()


def resolve_enclosing_symbol(
    file_path: str,
    line: int,
    repo_root: Path | None = None,
) -> SymbolRef:
    """Resolve an LSP (file, line) location to its enclosing AST SymbolRef on base revision."""
    root = repo_root or Path.cwd()
    norm_rel = file_path.replace("\\", "/").removeprefix("./")
    full_path = root / norm_rel
    if not full_path.is_file() or not norm_rel.endswith(".py"):
        return SymbolRef(path=norm_rel, qualname="<module>")

    try:
        tree = ast.parse(full_path.read_text(encoding="utf-8"))
    except (SyntaxError, OSError):
        return SymbolRef(path=norm_rel, qualname="<module>")

    best_parts: list[str] = []
    best_span = float("inf")

    def _visit(node: ast.AST, prefix: list[str]) -> None:
        nonlocal best_parts, best_span
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
                start = getattr(child, "lineno", 0)
                end = getattr(child, "end_lineno", start) or start
                if start <= line <= end:
                    parts = [*prefix, child.name]
                    span = end - start
                    if span <= best_span:
                        best_span = span
                        best_parts = parts
                    _visit(child, parts)

    _visit(tree, [])
    qualname = ".".join(best_parts) if best_parts else "<module>"
    return SymbolRef(path=norm_rel, qualname=qualname)


def _parse_ast_impact_payload(raw_text: str) -> set[SymbolRef]:
    if not raw_text.strip():
        return set()
    try:
        data = json.loads(raw_text)
    except json.JSONDecodeError:
        return set()

    items = data if isinstance(data, list) else data.get("symbols", data.get("impacted", []))
    out: set[SymbolRef] = set()
    for item in items or []:
        if isinstance(item, dict):
            path = str(item.get("path") or item.get("file") or "")
            qualname = str(item.get("qualname") or item.get("name") or "<module>")
            if path:
                out.add(SymbolRef(path=path.replace("\\", "/").removeprefix("./"), qualname=qualname))
    return out


def _parse_lsp_references_payload(raw_text: str, repo_root: Path) -> set[SymbolRef]:
    if not raw_text.strip():
        return set()
    try:
        data = json.loads(raw_text)
    except json.JSONDecodeError:
        return set()

    refs = data if isinstance(data, list) else data.get("references", data.get("locations", []))
    out: set[SymbolRef] = set()
    for item in refs or []:
        if not isinstance(item, dict):
            continue
        file_val = str(item.get("path") or item.get("file") or item.get("uri") or "")
        if file_val.startswith("file://"):
            file_val = file_val[len("file://") :]
        try:
            rel = str(Path(file_val).resolve().relative_to(repo_root.resolve())).replace("\\", "/")
        except Exception:
            rel = file_val.replace("\\", "/").removeprefix("./")
        line = int(item.get("line", 1))
        if rel:
            out.add(resolve_enclosing_symbol(rel, line, repo_root=repo_root))
    return out

class WavePlanner:
    def __init__(self, start_at_index: int = 0, mcp_sessions: dict = None):
        self.start_at_index = start_at_index
        self._impact_cache: dict[str, str] = {}  # Cache impact outputs per file
        self.mcp_sessions = mcp_sessions or {}

    async def _get_file_impact(self, file_path: str) -> str:
        """Fetches and caches CodeGraph impact output once per file."""
        if file_path in self._impact_cache:
            return self._impact_cache[file_path]

        if "codegraph" in self.mcp_sessions:
            try:
                res = await self.mcp_sessions["codegraph"].call_tool("codegraph_impact", arguments={"file_path": file_path})
                if res and res.content:
                    output = res.content[0].text
                    self._impact_cache[file_path] = output
                    return output
            except Exception:
                pass

        if os.path.exists(".codegraph"):
            try:
                stdout_str = await execute_impact_analysis_safe(
                    ["npx", "--yes", "--package=@colbymchenry/codegraph", "codegraph", "impact", file_path],
                    timeout=get_dynamic_timeout()
                )
                self._impact_cache[file_path] = stdout_str
                return stdout_str
            except Exception:
                pass
        self._impact_cache[file_path] = ""
        return ""

    async def compute_consensus_blast_radius(
        self,
        target_symbol: str,
        file_path: str,
        *,
        line: int = 1,
        max_union_symbols: int = 20,
        lsp_enabled: bool = True,
        repo_root: Path | None = None,
    ) -> ConsensusBlastRadius:
        """Compute |AST union LSP| blast radius over canonical SymbolRef keys."""
        root = repo_root or Path.cwd()
        ast_syms: set[SymbolRef] = set()
        if "codegraph" in self.mcp_sessions:
            cg_res = await self.mcp_sessions["codegraph"].call_tool(
                "codegraph_impact",
                arguments={"target": target_symbol, "projectPath": str(root)},
            )
            raw_cg = "\n".join(x.text for x in getattr(cg_res, "content", []) if hasattr(x, "text"))
            ast_syms = _parse_ast_impact_payload(raw_cg)

        lsp_syms: set[SymbolRef] = set()
        degraded_ast_only = False
        if not lsp_enabled:
            degraded_ast_only = True
        else:
            if "mcp_language_server" not in self.mcp_sessions:
                raise DependencyGraphError(
                    "LSP circuit/session unavailable; fail-closed consensus aborted"
                )
            try:
                lsp_res = await self.mcp_sessions["mcp_language_server"].call_tool(
                    "references",
                    arguments={"symbolName": target_symbol, "filePath": file_path, "line": line},
                )
                raw_lsp = "\n".join(
                    x.text for x in getattr(lsp_res, "content", []) if hasattr(x, "text")
                )
                lsp_syms = _parse_lsp_references_payload(raw_lsp, root)
            except Exception as exc:
                raise DependencyGraphError(f"LSP consensus query failed (fail-closed): {exc}") from exc

        union = ast_syms | lsp_syms
        disagreement = len(ast_syms ^ lsp_syms)
        record_consensus_disagreement(disagreement)
        dep_files = tuple(sorted({s.path for s in union}))
        return ConsensusBlastRadius(
            ast_symbols=frozenset(ast_syms),
            lsp_symbols=frozenset(lsp_syms),
            union_symbols=frozenset(union),
            disagreement_count=disagreement,
            blocked=len(union) > max_union_symbols,
            degraded_ast_only=degraded_ast_only,
            dependent_files=dep_files,
        )

    async def _files_are_import_coupled(self, file_a: str, file_b: str) -> bool:
        """Check if file_a imports file_b or vice versa using cached impact or Python AST."""
        if os.path.exists(".codegraph") or "codegraph" in self.mcp_sessions:
            impact_a = await self._get_file_impact(file_a)
            if file_b in impact_a:
                return True
            impact_b = await self._get_file_impact(file_b)
            if file_a in impact_b:
                return True
            return False

        # Fallback shallow AST logic...
        try:
            for src, target in [(file_a, file_b), (file_b, file_a)]:
                if not os.path.exists(src) or not src.endswith(".py"):
                    continue
                with open(src, "r", encoding="utf-8") as f:
                    tree = ast.parse(f.read())
                target_module = os.path.splitext(os.path.basename(target))[0]
                target_dotpath = target.replace("/", ".").replace(".py", "")
                for node in ast.walk(tree):
                    if isinstance(node, ast.Import):
                        for alias in node.names:
                            if target_module in alias.name or target_dotpath in alias.name:
                                return True
                    elif isinstance(node, ast.ImportFrom):
                        if node.module and (target_module in node.module or target_dotpath in node.module):
                            return True
            return False
        except Exception:
            return False

    async def get_pending_waves(self) -> list[list[dict]]:
        state = TaskRegistryState()
        tasks_dict = await state.load_tasks()
        tasks = list(tasks_dict.values())
        
        # Apply the explicit bounding index constraint
        import re

        pending_tasks = {
            t['id']: t for t in tasks 
            if ("pending" in t['status'] or "error" in t['status'])
            and int(re.search(r'\d+', t['id']).group()) >= self.start_at_index
        }
        completed_task_ids = {t['id'] for t in tasks if "completed" in t['status']}
        
        waves = []
        while pending_tasks:
            current_wave = []
            claimed_files_in_wave = set()
            
            for t_id, t in list(pending_tasks.items()):
                if all(d in completed_task_ids for d in t['deps']):
                    task_files = set(t.get('outputs', []))

                    # [SEMANTIC DEPENDENCY CHECK] Detect import coupling between task outputs
                    import_coupled = False
                    for claimed_file in claimed_files_in_wave:
                        for task_file in task_files:
                            if await self._files_are_import_coupled(claimed_file, task_file):
                                import_coupled = True
                                break
                        if import_coupled:
                            break

                    if not task_files or (not task_files.intersection(claimed_files_in_wave) and not import_coupled):
                        current_wave.append(t)
                        claimed_files_in_wave.update(task_files)
                        
            if not current_wave:
                if pending_tasks:
                    blocked = []
                    for t_id, t in pending_tasks.items():
                        unfulfilled = [d for d in t['deps'] if d not in completed_task_ids]
                        blocked.append(f"{t_id} (missing: {', '.join(unfulfilled)})")
                    err_msg = f"Dependency cycle or unresolvable dependencies detected: {'; '.join(blocked)}"
                    print(f"Warning: Cannot schedule remaining pending tasks. {err_msg}")
                    raise DependencyGraphError(err_msg)

            waves.append(current_wave)
            for t in current_wave:
                del pending_tasks[t['id']]
                completed_task_ids.add(t['id'])
                
        return waves
