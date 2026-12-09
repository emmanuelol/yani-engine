"""
task_executor.py — Single-Task LLM Execution Engine.

Extracted from LLMOrchestrator.execute_task() which previously embedded
197 lines of sandbox routing, tiered provider selection, prompt assembly,
and change-task LLM loop directly on the orchestrator instance.

Responsibilities:
  - Parse sandbox_mode and effort tier from memory.md
  - Route to heavy or fast provider based on effort
  - Assemble the per-task prompt payload with CodeGraph/checkpoint protocols
  - Dispatch via _run_with_tools and handle BudgetExhaustedException
  - Deterministic short-circuit for validation tasks (0 LLM tokens)
  - Post-execution garbage artifact sweep (non-blocking git subprocess)

Dependency injection:
  TaskExecutor(orchestrator) receives the live LLMOrchestrator instance.
  All state access (providers, budget_manager, plugin_root, etc.) is via
  the orchestrator reference — no state is copied or held locally.

Usage:
  WaveExecutor and test callers instantiate TaskExecutor(orchestrator)
  and call execute_task(...) directly.
"""

from __future__ import annotations

import ast
import asyncio
import datetime
import hashlib
import json
import os
import re
import socket
import subprocess
import sys
import time
import uuid
from pathlib import Path
from typing import TYPE_CHECKING, Any

from yani_engine.core.config import config
from yani_engine.core.locks import _MEMORY_MUTEX, get_registry_lock
from yani_engine.core.mcp_policy import (
    DEFAULT_SPAN_BUDGETS_MS,
    McpPolicyGuard,
    SpanBudgetClass,
)
from yani_engine.core.sandbox import execute_bash
from yani_engine.core.state import (
    ASTMemoryMapper,
    append_session_log_row,
    flush_task_registry,
    read_file,
    update_task_registry_row,
)
from yani_engine.core.telemetry import bind_journal_session
from yani_engine.core.types import BudgetExhaustedException

if TYPE_CHECKING:
    from yani_engine.core.orchestrator import LLMOrchestrator


def _format_fn_sig(node: ast.FunctionDef | ast.AsyncFunctionDef) -> tuple[str, ...]:
    """Canonical signature tuple for a Python function or method."""
    kind = "async" if isinstance(node, ast.AsyncFunctionDef) else "def"
    posonly = tuple(f"{a.arg}/" for a in node.args.posonlyargs)
    args = tuple(a.arg for a in node.args.args)
    vararg = (f"*{node.args.vararg.arg}",) if node.args.vararg else ()
    kwonly = tuple(f"{a.arg}*" for a in node.args.kwonlyargs)
    kwarg = (f"**{node.args.kwarg.arg}",) if node.args.kwarg else ()
    defaults = tuple(f"={ast.unparse(d)}" for d in node.args.defaults)
    kw_defaults = tuple(
        f"kw={ast.unparse(d) if d is not None else 'REQUIRED'}" for d in node.args.kw_defaults
    )
    ret = ast.unparse(node.returns) if node.returns is not None else ""
    return (kind, *posonly, *args, *vararg, *kwonly, *kwarg, *defaults, *kw_defaults, f"->{ret}")


def extract_exported_signatures(source_text: str) -> dict[str, tuple[str, ...]]:
    """Extract top-level non-private Python function and class method signatures."""
    try:
        tree = ast.parse(source_text)
    except SyntaxError:
        return {}
    sigs: dict[str, tuple[str, ...]] = {}
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and not node.name.startswith("_"):
            sigs[node.name] = _format_fn_sig(node)
        elif isinstance(node, ast.ClassDef) and not node.name.startswith("_"):
            methods: list[str] = []
            for child in node.body:
                if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)) and not child.name.startswith("_"):
                    methods.append(child.name)
                    sigs[f"{node.name}.{child.name}"] = _format_fn_sig(child)
            sigs[node.name] = tuple(methods)
    return sigs


def compute_export_changed(pre_sources: dict[str, str], post_sources: dict[str, str]) -> bool:
    """Return True iff any edited file's exported AST signatures changed."""
    for path in set(pre_sources) | set(post_sources):
        if extract_exported_signatures(pre_sources.get(path, "")) != extract_exported_signatures(
            post_sources.get(path, "")
        ):
            return True
    return False


def build_diagnostics_scope(
    edited_files: set[str],
    direct_dependents: set[str],
    transitive_dependents: set[str],
    *,
    export_changed: bool,
) -> list[str]:
    """Scope diagnostics to edited + 1-hop dependents, escalating only on export_changed."""
    scope = set(edited_files) | set(direct_dependents)
    if export_changed:
        scope |= set(transitive_dependents)
    return sorted(scope)


def format_diagnostics_digest(diagnostics: list[dict[str, Any]], *, max_chars: int = 1600) -> str:
    """Format diagnostics as file:line:code:message strictly <= max_chars."""
    lines: list[str] = []
    for d in diagnostics:
        file_p = str(d.get("file") or d.get("path") or "<unknown>")
        line_no = int(d.get("line", 1))
        code = str(d.get("code") or "LSP")
        msg = str(d.get("message") or "").replace("\n", " ").strip()
        lines.append(f"{file_p}:{line_no}:{code}:{msg}")
    joined = "\n".join(lines)
    if len(joined) <= max_chars:
        return joined
    return joined[: max(max_chars - 3, 0)] + "..."


async def run_scoped_diagnostics_sweep(
    orchestrator: Any,
    *,
    edited_files: set[str],
    direct_dependents: set[str],
    transitive_dependents: set[str],
    pre_sources: dict[str, str],
    post_sources: dict[str, str],
    lsp_enabled: bool = True,
    repo_root: Path | None = None,
) -> tuple[bool, str]:
    """Run scoped post-edit LSP diagnostics under SpanBudgetClass.DIAGNOSTICS_SWEEP (30000ms)."""
    export_changed = compute_export_changed(pre_sources, post_sources)
    scope = build_diagnostics_scope(
        edited_files,
        direct_dependents,
        transitive_dependents,
        export_changed=export_changed,
    )
    if not lsp_enabled or not scope:
        return False, ""

    sessions = getattr(orchestrator, "mcp_sessions", {}) or {}
    if "mcp_language_server" not in sessions:
        raise RuntimeError("LSP diagnostics session unavailable (fail-closed)")

    target_root = Path(repo_root or getattr(orchestrator, "repo_root", None) or Path.cwd()).resolve()
    guard = getattr(orchestrator, "mcp_policy_guard", None) or McpPolicyGuard.from_repo(
        target_root,
        evidence_dir=target_root / ".yani" / "evidence",
    )
    raw_budgets = getattr(guard, "_span_budgets_ms", None)
    if isinstance(raw_budgets, dict) and SpanBudgetClass.DIAGNOSTICS_SWEEP.value in raw_budgets:
        sweep_timeout_ms = float(raw_budgets[SpanBudgetClass.DIAGNOSTICS_SWEEP.value])
    elif hasattr(guard, "timeout_ms_for"):
        sweep_timeout_ms = float(guard.timeout_ms_for("mcp_language_server"))
    else:
        sweep_timeout_ms = float(DEFAULT_SPAN_BUDGETS_MS[SpanBudgetClass.DIAGNOSTICS_SWEEP.value])
    sweep_timeout_s = max(sweep_timeout_ms / 1000.0, 0.01)
    deadline = time.monotonic() + sweep_timeout_s

    session = sessions["mcp_language_server"]
    all_diags: list[dict[str, Any]] = []
    for file_path in scope:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise RuntimeError(
                f"LSP diagnostics sweep exceeded {sweep_timeout_s:.1f}s DIAGNOSTICS_SWEEP budget"
            )
        diag_args = {"filePath": file_path}
        guard.authorize_call("mcp_language_server", "diagnostics", diag_args)
        try:
            res = await asyncio.wait_for(
                session.call_tool("diagnostics", arguments=diag_args),
                timeout=remaining,
            )
        except TimeoutError as exc:
            raise RuntimeError(
                f"LSP diagnostics sweep timed out after {sweep_timeout_s:.1f}s on {file_path}"
            ) from exc

        raw_text = "\n".join(x.text for x in getattr(res, "content", []) if hasattr(x, "text"))
        if not raw_text.strip():
            continue
        guard.bound_output("mcp_language_server", "diagnostics", raw_text)
        try:
            parsed = json.loads(raw_text)
        except json.JSONDecodeError:
            lowered = raw_text.lower()
            if "no diagnostics" in lowered or "0 errors" in lowered or "0 diagnostics" in lowered:
                continue
            all_diags.append(
                {
                    "file": file_path,
                    "line": 1,
                    "code": "LSP_RAW",
                    "message": raw_text.strip()[:300],
                }
            )
            continue
        items = parsed if isinstance(parsed, list) else parsed.get("diagnostics", [])
        for item in items or []:
            if isinstance(item, dict):
                item.setdefault("file", file_path)
                all_diags.append(item)

    if not all_diags:
        return False, ""
    return True, format_diagnostics_digest(all_diags, max_chars=1600)


def _extract_task_outputs(t_block: str) -> set[str]:
    m = re.search(r"- \*\*Outputs\*\*:\s*(.+)", t_block)
    if not m:
        return set()
    raw = m.group(1).strip()
    if not raw or raw.lower() == "none":
        return set()
    return {p.strip().strip("`") for p in raw.split(",") if p.strip() and p.strip().lower() != "none"}


def _read_python_sources(paths: set[str]) -> dict[str, str]:
    sources: dict[str, str] = {}
    for rel in paths:
        if not rel.endswith(".py"):
            continue
        p = Path(rel)
        if p.is_file():
            try:
                sources[rel] = p.read_text(encoding="utf-8")
            except OSError:
                pass
    return sources


def _compute_import_dependents(edited_files: set[str], repo_root: Path) -> tuple[set[str], set[str]]:
    """Compute 1-hop and 2-hop Python import dependents within repo_root."""
    edited_mods = {
        rel.replace("\\", "/").removesuffix(".py").replace("/", ".")
        for rel in edited_files
        if rel.endswith(".py")
    }
    if not edited_mods:
        return set(), set()

    imports_by_file: dict[str, set[str]] = {}
    for py_file in repo_root.rglob("*.py"):
        try:
            rel = str(py_file.relative_to(repo_root)).replace("\\", "/")
        except ValueError:
            continue
        if rel.startswith((".git/", ".venv/", "venv/", "__pycache__/", ".yani/")):
            continue
        try:
            tree = ast.parse(py_file.read_text(encoding="utf-8"))
        except (SyntaxError, OSError):
            continue
        pkg_parts = rel.split("/")[:-1]
        mods: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                mods.update(alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom):
                if node.level > 0:
                    up = node.level - 1
                    base_parts = pkg_parts[: max(len(pkg_parts) - up, 0)]
                    if node.module:
                        mods.add(".".join([*base_parts, node.module]))
                    else:
                        for alias in node.names:
                            mods.add(".".join([*base_parts, alias.name]))
                elif node.module:
                    mods.add(node.module)
        imports_by_file[rel] = mods

    direct: set[str] = set()
    for rel, mods in imports_by_file.items():
        if rel in edited_files:
            continue
        if any(em == m or em.endswith(f".{m}") or m.startswith(f"{em}.") for em in edited_mods for m in mods):
            direct.add(rel)

    direct_mods = {d.removesuffix(".py").replace("/", ".") for d in direct}
    transitive: set[str] = set()
    for rel, mods in imports_by_file.items():
        if rel in edited_files or rel in direct:
            continue
        if any(dm == m or dm.endswith(f".{m}") or m.startswith(f"{dm}.") for dm in direct_mods for m in mods):
            transitive.add(rel)

    return direct, transitive


async def _collect_git_edited_files() -> set[str]:
    try:
        res = await asyncio.to_thread(
            subprocess.run,
            ["git", "diff", "--name-only", "HEAD"],
            check=False,
            capture_output=True,
            text=True,
        )
        if res.returncode != 0:
            res = await asyncio.to_thread(
                subprocess.run,
                ["git", "diff", "--name-only"],
                check=False,
                capture_output=True,
                text=True,
            )
        return {line.strip() for line in res.stdout.splitlines() if line.strip()}
    except (OSError, subprocess.SubprocessError):
        return set()


_PYTEST_PASS_RE = re.compile(r"(\d+\s+passed(?:\s+in\s+[\d.]+s)?)")
_PYTEST_FAILED_LINE_RE = re.compile(r"^FAILED\s+(\S+)")


def select_affected_tests(
    *,
    repo_root: Path | None = None,
    edited_files: list[str] | None = None,
) -> list[str]:
    """Select affected test files via git diff HEAD | codegraph affected, with module fallback."""
    root = repo_root or Path.cwd()
    if edited_files is None:
        try:
            diff_res = subprocess.run(
                ["git", "diff", "--name-only", "HEAD"],
                cwd=root,
                capture_output=True,
                text=True,
                timeout=10,
            )
            diff_stdout = diff_res.stdout if diff_res.returncode == 0 else ""
        except (OSError, subprocess.TimeoutExpired):
            diff_stdout = ""
        changed = [line.strip() for line in diff_stdout.splitlines() if line.strip()]
    else:
        changed = [f.strip() for f in edited_files if f.strip()]
        diff_stdout = "\n".join(changed) + ("\n" if changed else "")

    if diff_stdout.strip():
        try:
            cg_res = subprocess.run(
                ["codegraph", "affected", "--stdin", "--quiet"],
                cwd=root,
                input=diff_stdout,
                capture_output=True,
                text=True,
                timeout=10,
            )
            if cg_res.returncode == 0:
                affected = [
                    line.strip()
                    for line in cg_res.stdout.splitlines()
                    if line.strip() and ("test_" in line or line.strip().startswith("tests/"))
                ]
                if affected:
                    return sorted(set(affected))
        except (OSError, subprocess.TimeoutExpired):
            pass

    tests_dir = root / "tests"
    fallback: set[str] = set()
    if tests_dir.is_dir():
        all_tests = list(tests_dir.glob("test_*.py"))
        for rel in changed:
            if rel.startswith("tests/") and (root / rel).is_file():
                fallback.add(rel)
                continue
            stem = Path(rel).stem
            if not stem:
                continue
            for tf in all_tests:
                if stem in tf.stem:
                    fallback.add(tf.relative_to(root).as_posix())
    return sorted(fallback)


def compress_test_output(
    stdout: str,
    *,
    exit_code: int = 0,
    evidence_dir: Path | None = None,
    max_pass_chars: int = 120,
    max_fail_chars: int = 1200,
) -> dict[str, Any]:
    """Compress pytest/ruff stdout to PASS summary or failing test names + minimal tracebacks."""
    target_dir = evidence_dir or (Path.cwd() / ".yani" / "evidence")
    target_dir.mkdir(parents=True, exist_ok=True)
    digest = hashlib.sha256(stdout.encode("utf-8", errors="replace")).hexdigest()[:12]
    artifact_path = target_dir / f"test_output_{digest}.log"
    artifact_path.write_text(stdout, encoding="utf-8", errors="replace")

    lines = [ln.rstrip() for ln in stdout.splitlines() if ln.strip()]
    is_fail = exit_code != 0 or any(
        ln.startswith("FAILED ") or "AssertionError" in ln or "Error:" in ln for ln in lines
    )

    if not is_fail:
        m = None
        for ln in reversed(lines):
            m = _PYTEST_PASS_RE.search(ln)
            if m:
                break
        core = f"PASS: {m.group(1)}" if m else "PASS: 0 failed"
        summary = core[:max_pass_chars]
    else:
        failed_names: list[str] = []
        trace_lines: list[str] = []
        for ln in lines:
            fm = _PYTEST_FAILED_LINE_RE.match(ln)
            if fm:
                failed_names.append(fm.group(1))
            elif ln.lstrip().startswith((">", "E ", "E\t")) or "Error" in ln or (":" in ln and ".py:" in ln):
                trace_lines.append(ln.strip())
        parts: list[str] = []
        if failed_names:
            parts.append("FAILED: " + ", ".join(failed_names[:10]))
        if trace_lines:
            parts.append("\n".join(trace_lines[:15]))
        if not parts:
            parts.append("\n".join(lines[-10:]))
        summary = "\n".join(parts)[:max_fail_chars]

    return {
        "ok": not is_fail,
        "summary": summary,
        "artifact_ref": str(artifact_path),
    }


class TaskExecutor:
    """Stateless single-task execution context.

    Instantiated once per task by WaveExecutor._worker(). Reads all
    required state from the injected orchestrator reference.
    """

    def __init__(self, orchestrator: "LLMOrchestrator") -> None:
        self._o = orchestrator

    async def execute_task(
        self, task_id: str, description: str = "", worker_id: str = None
    ) -> None:
        """Execute a single task end-to-end.

        Reads memory.md atomically, routes to the appropriate provider
        tier, assembles the prompt payload, and runs the LLM tool loop.

        Raises:
            BudgetExhaustedException: re-raised after marking task as
                interrupted, so WaveExecutor can propagate it upward.
        """
        from yani_engine.core.sandbox import _ensure_warm_sandbox

        o = self._o  # shorthand reference

        # ------------------------------------------------------------------
        # 1. Read memory.md atomically
        # ------------------------------------------------------------------
        mem_content = ""
        try:
            async with _MEMORY_MUTEX:
                async with get_registry_lock():
                    if os.path.exists("memory.md"):
                        with open("memory.md", "r", encoding="utf-8") as f:
                            mem_content = f.read()
        except Exception:
            mem_content = ""

        # ------------------------------------------------------------------
        # 2. Resolve description from memory if omitted
        # ------------------------------------------------------------------
        if not description and mem_content:
            start_idx, end_idx = ASTMemoryMapper.locate_heading_block(mem_content, "###", task_id)
            if start_idx != -1:
                first_line = mem_content.splitlines()[start_idx].strip()
                description = (
                    first_line.replace(f"### {task_id}", "").lstrip(": ").strip()
                    or f"Task {task_id}"
                )
            else:
                description = f"Task {task_id}"
        elif not description:
            description = f"Task {task_id}"

        # ------------------------------------------------------------------
        # 3. Parse sandbox_mode from memory.md Config block
        # ------------------------------------------------------------------
        o.sandbox_mode = getattr(o, "sandbox_mode", "yani-base")
        if mem_content:
            config_start, config_end = ASTMemoryMapper.locate_heading_block(
                mem_content, "##", "Config"
            )
            if config_start != -1:
                for line in mem_content.splitlines()[config_start:config_end]:
                    if "- sandbox_mode:" in line:
                        o.sandbox_mode = line.split(":", 1)[1].strip()

        print(f"Initializing isolated sandbox ({o.sandbox_mode}) for task {task_id}...")

        if not o.sandbox_mode.startswith("compose:") and o.sandbox_mode != "native":
            await _ensure_warm_sandbox(worker_id or task_id, sandbox_mode=o.sandbox_mode)

        print(f"Executing task {task_id}: {description}")

        # ------------------------------------------------------------------
        # 4. Claim task with session ID
        # ------------------------------------------------------------------
        session_id = (
            f"S-{datetime.datetime.now().strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:6]}"
        )
        await update_task_registry_row(task_id, "in_progress", session_id)
        await append_session_log_row(session_id, task_id)

        journal = getattr(o, "journal", None)
        o.active_session_id = session_id
        if journal is not None:
            bind_journal_session(journal, session_id)
            snap = await asyncio.to_thread(self._collect_checkpoint_snapshot)
            await journal.append_event(
                session_id,
                "task_started",
                {
                    "host": "engine",
                    "mode": "autonomous",
                    "pid": os.getpid(),
                    "hostname": socket.gethostname(),
                    "task_id": task_id,
                    "phase": "execute",
                    "git_head": snap["git_head"],
                    "branch": snap["branch"],
                },
                critical=True,
            )
            await journal.update_index(
                lambda idx: idx["sessions"].setdefault(session_id, {}).update(
                    {
                        "session_id": session_id,
                        "status": "active",
                        "host": "engine",
                        "mode": "autonomous",
                        "pid": os.getpid(),
                        "hostname": socket.gethostname(),
                        "last_task": task_id,
                        "last_phase": "execute",
                        "git_head": snap["git_head"],
                        "branch": snap["branch"],
                    }
                )
            )

        # ------------------------------------------------------------------
        # 5. Parse effort tier and route to provider
        # ------------------------------------------------------------------
        effort = "small"
        if mem_content:
            start_idx, end_idx = ASTMemoryMapper.locate_heading_block(mem_content, "###", task_id)
            if start_idx != -1:
                task_block = "\n".join(mem_content.splitlines()[start_idx:end_idx])
                match = re.search(
                    r"- \*\*Estimated Effort\*\*: (small|medium|large)", task_block, re.IGNORECASE
                )
                if match:
                    effort = match.group(1).lower()

        active_provider = list(o.providers.values())[0]

        if getattr(config, "model_overridden", False) and getattr(config, "model", None):
            target_model = config.model
            active_provider = o.providers.get("cloud", list(o.providers.values())[0])
            print(f"[Override] Task {task_id} ({effort} effort) -> Routing to {target_model}")
        elif effort in ["medium", "large"] or getattr(o, "model", config.model_fast) == config.model_heavy:
            target_model = config.model_heavy
            active_provider = o.providers.get("cloud", list(o.providers.values())[0])
            print(f"[Heavy Tier] Task {task_id} ({effort} effort) -> Routing to {target_model}")
        else:
            target_model = config.model_fast
            active_provider = o.providers.get(
                "local", o.providers.get("cloud", list(o.providers.values())[0])
            )
            print(f"[Fast Tier] Task {task_id} ({effort} effort) -> Routing to {target_model}")

        system_instructions = await o.prompt_builder._get_system_instructions(command="execute", task_id=task_id)
        import inspect

        create_kwargs: dict[str, Any] = {
            "model_name": target_model,
            "tools": o._get_tools_for_command("execute"),
            "system_instruction": system_instructions,
        }
        try:
            sig = inspect.signature(active_provider.create_chat_session)
            has_varkw = any(
                p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()
            )
            if has_varkw or "session_role" in sig.parameters:
                create_kwargs["session_role"] = "worker"
            if has_varkw or "allow_history_eviction" in sig.parameters:
                create_kwargs["allow_history_eviction"] = False
        except (TypeError, ValueError):
            pass

        chat_session = await active_provider.create_chat_session(**create_kwargs)
        wave_id = getattr(o, "active_wave_id", None) or f"wave-{task_id}"
        if isinstance(chat_session, dict):
            chat_session["_yani_wave_id"] = wave_id
        else:
            try:
                setattr(chat_session, "_yani_wave_id", wave_id)
            except AttributeError:
                pass

        # ------------------------------------------------------------------
        # 6. Assemble prompt payload with CodeGraph/checkpoint protocols
        # ------------------------------------------------------------------
        cp_protocol = await read_file(os.path.join(o.plugin_root, "lib", "checkpoint-protocol.md"))

        if getattr(o, "is_codegraph_active", False):
            cg_protocol = await read_file(
                os.path.join(o.plugin_root, "lib", "codegraph-integration.md")
            )
            cg_injection = f"# CODEGRAPH INTEGRATION PROTOCOL\n{cg_protocol}"
        else:
            cg_injection = (
                "> **🚨 SYSTEM OVERRIDE: CODEGRAPH OFFLINE 🚨**\n"
                "> The structural analysis server is currently unreachable. You are explicitly "
                "authorized to BYPASS the 10-step data flow.\n"
                "> Rely exclusively on `read_file`, `read_code_block`, and `execute_bash` for "
                "codebase discovery."
            )

        is_cg_active = getattr(o, "is_codegraph_active", False)
        if is_cg_active:
            cg_rules = f"""1. You have already been provided the CodeGraph Integration and Checkpoint Protocols. Follow them strictly.
2. Follow the 10-step data flow for change tasks exactly.
3. Log your codegraph_impact result to memory.md task {task_id} CodeGraph Impact field."""
        else:
            cg_rules = """1. CODEGRAPH IS OFFLINE. Bypass the 10-step structural flow. Rely on bash and file reads.
2. Skip codegraph_impact logging.
3. Focus strictly on executing the code modification safely."""

        prompt_payload = f"""{cg_injection}

# CHECKPOINT PROTOCOL
{cp_protocol}

You are executing task {task_id}: {description}.

Mandatory rules:
{cg_rules}
4. The `write_file_with_review` tool AUTOMATICALLY handles the entire Checkpoint Protocol for you. Just pass the target file path and final content. Do not manually create rollbacks, tmp files, or checkpoints.
5. Do not modify any file listed in another in_progress task's Outputs.
6. Output compression: render your conversational replies at the appropriate caveman level.
7. Documentation lookup: check if this task involves external dependencies and consult context7 if needed.
8. **DO NOT USE BASH TO PARSE MEMORY.MD.** If you need to read `memory.md`, you MUST use the native `read_file` tool. If you need to update a task status, you MUST use the native `update_task_registry_row` tool. Do not write python scripts via bash to parse the ledger.
9. **STRICT DISCOVERY LIMITATIONS:** You are strictly forbidden from using `execute_bash` to run `find`, `ls`, or `which`. You MUST use `codegraph_search` for discovery.
10. **TOOL CONTEXT:** `run_rtk` is strictly for clearing token cache. NEVER pass python or bash scripts to `run_rtk`.
11. **TEST EXECUTION:** All testing MUST respect the project's native scheduling. Run tests via `uv run pytest` to ensure local `.venv` modules are loaded. A `ModuleNotFoundError` means you are using the wrong environment, not that the file is missing.
12. **NO DUMMY COMMANDS:** You are strictly forbidden from running empty test commands like `echo hello`, `whoami`, or `echo $PATH`. Every bash command must be a meaningful step toward completing the assigned task.
13. **CLEAN UP YOUR ARTIFACTS:** If you create any temporary bash scripts or python files (e.g., `run_test.sh`) to execute multi-line logic, you MUST delete them using `rm` via `execute_bash` immediately after they finish running. Do not leave garbage files in the workspace."""

        effort_to_iterations = {"small": 15, "medium": 25, "large": 40}
        max_iters = effort_to_iterations.get(effort, 25)

        # ------------------------------------------------------------------
        # 7. Execute
        # ------------------------------------------------------------------
        try:
            # Parse task type
            task_type = "change"
            start_idx, end_idx = ASTMemoryMapper.locate_heading_block(
                mem_content, "###", task_id
            )
            if start_idx != -1:
                t_block = "\n".join(mem_content.splitlines()[start_idx:end_idx])
                m_type = re.search(
                    r"- \*\*Type\*\*: (analysis|change|validation|report)", t_block, re.IGNORECASE
                )
                if m_type:
                    task_type = m_type.group(1).lower()

            if task_type == "validation":
                # TOKEN-FREE: deterministic test runner, no LLM loop
                test_cmd = "pytest tests/ -v"
                config_start, config_end = ASTMemoryMapper.locate_heading_block(
                    mem_content, "##", "Config"
                )
                if config_start != -1:
                    for line in mem_content.splitlines()[config_start:config_end]:
                        if "- test_command:" in line:
                            test_cmd = line.split(":", 1)[1].strip()

                if test_cmd.strip() == "pytest tests/ -v":
                    affected = select_affected_tests()
                    if affected:
                        test_cmd = "pytest " + " ".join(affected) + " -q"

                print(
                    f"[Deterministic Validator] Task {task_id} is a validation task. "
                    "Running test suite natively (0 tokens)..."
                )
                print(f"Command: {test_cmd}")
                res = await execute_bash(test_cmd, sandbox_mode=o.sandbox_mode, task_id=task_id)
                compressed = compress_test_output(res, exit_code=1 if ("FAILED" in res or "error" in res.lower()) else 0)
                print(compressed["summary"])

                if (
                    "No such file or directory" not in res
                    and "FAILED" not in res
                    and "error" not in res.lower()
                ):
                    await update_task_registry_row(task_id, "completed", session_id)
                    print(f"Task {task_id} validated successfully via sandbox run.")
                else:
                    raise RuntimeError(
                        "Sandbox validation failed. Test output indicated errors or missing files."
                    )
            else:
                # Snapshot pre-edit sources and untracked files before LLM loop
                task_outputs = _extract_task_outputs(t_block) if start_idx != -1 else set()
                pre_sources = _read_python_sources(task_outputs)
                try:
                    pre_untracked = set(
                        (
                            await asyncio.to_thread(
                                subprocess.run,
                                ["git", "ls-files", "--others", "--exclude-standard"],
                                capture_output=True,
                                text=True,
                            )
                        ).stdout.splitlines()
                    )
                except Exception:
                    pre_untracked = set()

                # Standard LLM tool loop
                response = await o.agent_runner._run_with_tools(
                    chat_session,
                    prompt_payload,
                    active_provider,
                    task_id=task_id,
                    max_iterations=max_iters,
                    worker_id=worker_id,
                    session_id=session_id,
                )
                o.budget_manager.check_and_harvest()

                lsp_active = bool(getattr(o, "lsp_enabled", False)) or (
                    "mcp_language_server" in (getattr(o, "mcp_sessions", {}) or {})
                )
                if lsp_active:
                    git_modified = await _collect_git_edited_files()
                    edited_files = {p for p in (task_outputs | git_modified) if p}
                    post_sources = _read_python_sources(edited_files)
                    direct_deps, transitive_deps = _compute_import_dependents(edited_files, Path.cwd())
                    has_diag_err, diag_digest = await run_scoped_diagnostics_sweep(
                        o,
                        edited_files=edited_files,
                        direct_dependents=direct_deps,
                        transitive_dependents=transitive_deps,
                        pre_sources=pre_sources,
                        post_sources=post_sources,
                        lsp_enabled=True,
                    )
                    if has_diag_err:
                        response = await o.agent_runner._run_with_tools(
                            chat_session,
                            f"Post-edit LSP diagnostics failed. Fix these issues before tests:\n{diag_digest}",
                            active_provider,
                            task_id=task_id,
                            max_iterations=min(max_iters, 5),
                            worker_id=worker_id,
                            session_id=session_id,
                        )
                        o.budget_manager.check_and_harvest()
                        git_modified = await _collect_git_edited_files()
                        edited_files = {p for p in (task_outputs | git_modified) if p}
                        post_sources = _read_python_sources(edited_files)
                        direct_deps, transitive_deps = _compute_import_dependents(edited_files, Path.cwd())
                        has_diag_err, diag_digest = await run_scoped_diagnostics_sweep(
                            o,
                            edited_files=edited_files,
                            direct_dependents=direct_deps,
                            transitive_dependents=transitive_deps,
                            pre_sources=pre_sources,
                            post_sources=post_sources,
                            lsp_enabled=True,
                        )
                        if has_diag_err:
                            raise RuntimeError(f"Post-edit LSP diagnostics failed:\n{diag_digest}")

                # Sweep ephemeral artifacts leaked by the sandbox (non-blocking)
                try:
                    post_untracked = set(
                        (
                            await asyncio.to_thread(
                                subprocess.run,
                                ["git", "ls-files", "--others", "--exclude-standard"],
                                capture_output=True,
                                text=True,
                            )
                        ).stdout.splitlines()
                    )
                    cwd_real = os.path.realpath(os.getcwd())
                    for garbage_file in post_untracked - pre_untracked:
                        abs_path = os.path.realpath(garbage_file)
                        if (
                            abs_path.startswith(cwd_real)
                            and os.path.exists(abs_path)
                            and not garbage_file.startswith(".yani/")
                        ):
                            if garbage_file.endswith(".tmp") or garbage_file.endswith(".sh"):
                                print(f"🧹 Purging ephemeral artifact leaked by sandbox: {garbage_file}")
                                await asyncio.to_thread(os.remove, abs_path)
                except Exception:
                    pass

                print(f"Task {task_id} completed: {getattr(response, 'text', str(response))}")
                await update_task_registry_row(task_id, "awaiting-review")
                await flush_task_registry()

            if journal is not None:
                await journal.flush()
                snap = await asyncio.to_thread(self._collect_checkpoint_snapshot)
                await journal.append_event(
                    session_id,
                    "checkpoint",
                    {"task_id": task_id, "phase": "checkpoint", **snap},
                    critical=True,
                )
                ev_done = await journal.append_event(
                    session_id,
                    "task_completed",
                    {"task_id": task_id, "phase": "completed", "git_head": snap["git_head"], "branch": snap["branch"]},
                    critical=True,
                )
                await journal.update_index(
                    lambda idx: idx["sessions"].setdefault(session_id, {}).update(
                        {
                            "session_id": session_id,
                            "status": "completed",
                            "last_task": task_id,
                            "last_phase": "completed",
                            "last_seq": ev_done["seq"] if ev_done else None,
                            "git_head": snap["git_head"],
                            "branch": snap["branch"],
                        }
                    )
                )

        except BudgetExhaustedException:
            if journal is not None:
                await journal.flush()
                ev_fail = await journal.append_event(
                    session_id,
                    "task_failed",
                    {"task_id": task_id, "reason": "budget_exhausted"},
                    critical=True,
                )
                await journal.update_index(
                    lambda idx: idx["sessions"].setdefault(session_id, {}).update(
                        {
                            "session_id": session_id,
                            "status": "interrupted",
                            "last_task": task_id,
                            "last_phase": "failed",
                            "last_seq": ev_fail["seq"] if ev_fail else None,
                        }
                    )
                )
            print(
                f"Task {task_id} interrupted: Budget exhausted at "
                f"{o.budget_manager.estimated_tokens} tokens.",
                file=sys.stderr,
            )
            await update_task_registry_row(task_id, "interrupted")
            await flush_task_registry()
            if hasattr(o, "_graceful_shadow_shutdown"):
                await o._graceful_shadow_shutdown(task_id)
            else:
                await o._graceful_shutdown(task_id)
            raise
        except Exception as exc:
            if journal is not None:
                await journal.flush()
                ev_err = await journal.append_event(
                    session_id,
                    "task_failed",
                    {"task_id": task_id, "reason": str(exc)[:300]},
                    critical=True,
                )
                await journal.update_index(
                    lambda idx: idx["sessions"].setdefault(session_id, {}).update(
                        {
                            "session_id": session_id,
                            "status": "interrupted",
                            "last_task": task_id,
                            "last_phase": "failed",
                            "last_seq": ev_err["seq"] if ev_err else None,
                        }
                    )
                )
            raise
        finally:
            bind_journal_session(None, None)

    @staticmethod
    def _collect_checkpoint_snapshot() -> dict:
        def _file_hash(path: str) -> str | None:
            if not os.path.isfile(path):
                return None
            with open(path, "rb") as f:
                return hashlib.sha256(f.read()).hexdigest()

        git_head = None
        branch = None
        dirty_files: list[str] = []
        try:
            r_h = subprocess.run(["git", "rev-parse", "HEAD"], capture_output=True, text=True, timeout=5)
            if r_h.returncode == 0:
                git_head = r_h.stdout.strip() or None
            r_b = subprocess.run(["git", "rev-parse", "--abbrev-ref", "HEAD"], capture_output=True, text=True, timeout=5)
            if r_b.returncode == 0:
                branch = r_b.stdout.strip() or None
            r_s = subprocess.run(["git", "status", "--porcelain", "-uall"], capture_output=True, text=True, timeout=5)
            if r_s.returncode == 0:
                dirty_files = [line[3:].strip() for line in r_s.stdout.splitlines() if len(line) > 3]
        except Exception:
            pass
        return {
            "memory_hash": _file_hash("memory.md"),
            "plan_hash": _file_hash("plan.json"),
            "git_head": git_head,
            "branch": branch,
            "dirty_files": dirty_files,
        }
