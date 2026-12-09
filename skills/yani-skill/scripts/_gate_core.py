#!/usr/bin/env python3
"""Stdlib-only Plane-C deterministic security gate core shared by engine and lite scripts."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

try:
    import tomllib
except ModuleNotFoundError:  # pragma: no cover
    tomllib = None  # type: ignore[assignment]

MAX_STDOUT_CHARS = 1200
DEFAULT_EXCLUDE_DIRS = (".yani", ".git")
_SHRINK_LADDER: tuple[tuple[int, bool, bool], ...] = (
    (3, True, True),
    (1, True, False),
    (0, True, False),
    (0, False, False),
)
_SECRET_RE = re.compile(
    r"(AIza[0-9A-Za-z_-]{20,}|sk-ant-[0-9A-Za-z_-]{10,}|ghp_[0-9A-Za-z]{20,}|AKIA[0-9A-Z]{16})"
)


@dataclass
class GateResult:
    gate: str
    status: str  # passed | failed | skipped_missing_tool | skipped_policy
    blocking: bool
    findings: list[dict[str, Any]] = field(default_factory=list)
    finding_count: int = 0
    note: str = ""
    artifact_ref: str | None = None
    duration_ms: int = 0


def _redact_text(text: str) -> str:
    return _SECRET_RE.sub("[REDACTED]", text)


def _redact_obj(obj: Any) -> Any:
    if isinstance(obj, str):
        return _redact_text(obj)
    if isinstance(obj, list):
        return [_redact_obj(item) for item in obj]
    if isinstance(obj, dict):
        out: dict[str, Any] = {}
        for k, v in obj.items():
            if str(k).lower() in {"secret", "raw", "match", "token", "password"} and isinstance(v, str):
                out[k] = "[REDACTED]"
            else:
                out[k] = _redact_obj(v)
        return out
    return obj


def _find_bundled_file(rel_path: str) -> Path | None:
    """Resolve repo-bundled policy/ruleset files from both engine and lite script depths."""
    here = Path(__file__).resolve()
    for parent in here.parents[:5]:
        candidate = parent / rel_path
        if candidate.is_file():
            return candidate
    return None


def load_gate_policy(repo_root: Path) -> dict[str, Any]:
    """Load [gate_policy] and [plane_t] from policies/yani-safety.toml (fail-closed on <3.11)."""
    if tomllib is None:
        return {
            "fail_closed": True,
            "note": "python>=3.11 required",
            "scan_exclude_dirs": list(DEFAULT_EXCLUDE_DIRS),
            "gates": {},
            "cli_gate_ms": 45000,
            "lite_script_stdout_max_chars": MAX_STDOUT_CHARS,
        }

    policy_path = repo_root / "policies" / "yani-safety.toml"
    if not policy_path.is_file():
        bundled = _find_bundled_file("policies/yani-safety.toml")
        if bundled is not None:
            policy_path = bundled

    if not policy_path.is_file():
        return {
            "fail_closed": False,
            "note": "",
            "scan_exclude_dirs": list(DEFAULT_EXCLUDE_DIRS),
            "gates": {},
            "cli_gate_ms": 45000,
            "lite_script_stdout_max_chars": MAX_STDOUT_CHARS,
        }

    try:
        data = tomllib.loads(policy_path.read_text(encoding="utf-8"))
    except (tomllib.TOMLDecodeError, OSError) as exc:
        return {
            "fail_closed": True,
            "note": f"invalid policy file: {exc}",
            "scan_exclude_dirs": list(DEFAULT_EXCLUDE_DIRS),
            "gates": {},
            "cli_gate_ms": 45000,
            "lite_script_stdout_max_chars": MAX_STDOUT_CHARS,
        }
    gp = data.get("gate_policy", {}) if isinstance(data.get("gate_policy"), dict) else {}
    sb = data.get("span_budgets", {}) if isinstance(data.get("span_budgets"), dict) else {}
    pt = data.get("plane_t", {}) if isinstance(data.get("plane_t"), dict) else {}
    return {
        "fail_closed": False,
        "note": "",
        "scan_exclude_dirs": list(gp.get("scan_exclude_dirs", DEFAULT_EXCLUDE_DIRS)),
        "gates": dict(gp.get("gates", {})),
        "cli_gate_ms": int(sb.get("cli_gate_ms", 45000)),
        "lite_script_stdout_max_chars": int(pt.get("lite_script_stdout_max_chars", MAX_STDOUT_CHARS)),
    }


def _run_cli(
    cmd: list[str],
    *,
    cwd: Path,
    timeout_s: float = 45.0,
) -> tuple[int, str, str, str]:
    """Execute subprocess deterministically; never raises TimeoutExpired or OSError."""
    env = dict(os.environ)
    env.setdefault("SEMGREP_ENABLE_VERSION_CHECK", "0")
    env.setdefault("SEMGREP_SEND_METRICS", "off")
    try:
        proc = subprocess.run(
            cmd,
            cwd=str(cwd),
            env=env,
            capture_output=True,
            text=True,
            timeout=timeout_s,
            check=False,
        )
        return proc.returncode, proc.stdout or "", proc.stderr or "", ""
    except subprocess.TimeoutExpired:
        return 124, "", "", f"timeout after {timeout_s:.1f}s"
    except OSError as exc:
        return 127, "", "", f"os_error: {exc}"


def _write_evidence(
    evidence_dir: Path,
    gate_name: str,
    payload: dict[str, Any],
) -> str:
    evidence_dir.mkdir(parents=True, exist_ok=True)
    ts_ns = time.time_ns()
    out_path = evidence_dir / f"{gate_name}_{ts_ns}.json"
    redacted = _redact_obj(payload)
    out_path.write_text(json.dumps(redacted, indent=2, ensure_ascii=False), encoding="utf-8")
    return str(out_path)


def _is_excluded_path(path_str: str, exclude_dirs: list[str]) -> bool:
    norm = path_str.replace("\\", "/")
    while norm.startswith("./"):
        norm = norm[2:]
    parts = norm.split("/")
    return any(ex in parts for ex in exclude_dirs)


def _run_gate(
    gate_name: str,
    *,
    repo_root: Path,
    bin_name: str,
    cmd_builder: Callable[[dict[str, Any], list[str]], list[str]],
    parser: Callable[[int, str, str, list[str]], tuple[str, list[dict[str, Any]], str]],
    evidence_dir: Path | None = None,
) -> GateResult:
    t0 = time.monotonic()
    policy = load_gate_policy(repo_root)
    if policy.get("fail_closed"):
        return GateResult(
            gate=gate_name,
            status="failed",
            blocking=True,
            note=str(policy.get("note", "python>=3.11 required")),
        )

    gate_cfg = dict(policy.get("gates", {}).get(gate_name, {}))
    if gate_cfg.get("enabled") is False:
        return GateResult(
            gate=gate_name,
            status="skipped_policy",
            blocking=False,
            note="disabled by policy",
        )

    exclude_dirs = list(policy.get("scan_exclude_dirs", DEFAULT_EXCLUDE_DIRS))
    if shutil.which(bin_name) is None:
        block_missing = bool(gate_cfg.get("block_on_missing_tool", True))
        return GateResult(
            gate=gate_name,
            status="skipped_missing_tool",
            blocking=block_missing,
            note=f"missing binary: {bin_name}",
            duration_ms=int((time.monotonic() - t0) * 1000),
        )

    timeout_s = max(float(policy.get("cli_gate_ms", 45000)) / 1000.0, 1.0)
    cmd = cmd_builder(gate_cfg, exclude_dirs)
    rc, stdout, stderr, err_note = _run_cli(cmd, cwd=repo_root, timeout_s=timeout_s)
    dur_ms = int((time.monotonic() - t0) * 1000)

    if err_note:
        return GateResult(
            gate=gate_name,
            status="failed",
            blocking=True,
            note=err_note,
            duration_ms=dur_ms,
        )

    try:
        status, findings, note = parser(rc, stdout, stderr, exclude_dirs)
    except json.JSONDecodeError as exc:
        return GateResult(
            gate=gate_name,
            status="failed",
            blocking=True,
            note=f"invalid scanner JSON: {exc}",
            duration_ms=dur_ms,
        )

    had_findings = bool(findings)
    findings = [
        f
        for f in findings
        if isinstance(f, dict)
        and not _is_excluded_path(
            str(
                f.get("File")
                or f.get("file")
                or f.get("path")
                or f.get("target")
                or f.get("SymlinkFile")
                or ""
            ),
            exclude_dirs,
        )
    ]
    if had_findings and not findings and status == "failed":
        status = "passed"
        note = ""

    redacted_findings = _redact_obj(findings)
    ev_dir = evidence_dir or (repo_root / ".yani" / "evidence")
    artifact_ref = _write_evidence(
        ev_dir,
        gate_name,
        {
            "gate": gate_name,
            "status": status,
            "finding_count": len(redacted_findings),
            "findings": redacted_findings,
            "note": _redact_text(note),
        },
    )

    fail_mode = str(gate_cfg.get("fail_mode", "fail_closed"))
    blocking = (status == "failed") and (fail_mode == "fail_closed")
    return GateResult(
        gate=gate_name,
        status=status,
        blocking=blocking,
        findings=redacted_findings,
        finding_count=len(redacted_findings),
        note=_redact_text(note),
        artifact_ref=artifact_ref,
        duration_ms=dur_ms,
    )


def run_gitleaks(
    repo_root: Path,
    *,
    mode: str | None = None,
    evidence_dir: Path | None = None,
) -> GateResult:
    """Run offline gitleaks with --redact and .yani/.git exclusions."""
    def _build(cfg: dict[str, Any], _excl: list[str]) -> list[str]:
        effective_mode = mode or str(cfg.get("mode", "git"))
        cfg_args: list[str] = []
        local_cfg = repo_root / ".gitleaks.toml"
        if local_cfg.is_file():
            cfg_args = ["--config", str(local_cfg)]
        else:
            bundled_cfg = _find_bundled_file(".gitleaks.toml")
            if bundled_cfg is not None:
                cfg_args = ["--config", str(bundled_cfg)]

        if effective_mode == "dir":
            return [
                "gitleaks",
                "dir",
                "--no-banner",
                "--redact",
                "--report-format",
                "json",
                "--report-path",
                "/dev/stdout",
                *cfg_args,
                ".",
            ]
        return [
            "gitleaks",
            "git",
            "--staged",
            "--no-banner",
            "--redact",
            "--report-format",
            "json",
            "--report-path",
            "/dev/stdout",
            *cfg_args,
        ]

    def _parse(rc: int, stdout: str, stderr: str, excl: list[str]) -> tuple[str, list[dict[str, Any]], str]:
        if rc not in (0, 1):
            return "failed", [], stderr.strip() or f"gitleaks exit {rc}"
        raw_text = stdout.strip()
        items = json.loads(raw_text) if raw_text else []
        if not isinstance(items, list):
            items = []
        filtered = [
            f
            for f in items
            if isinstance(f, dict) and not _is_excluded_path(str(f.get("File", "")), excl)
        ]
        if filtered:
            return "failed", filtered, f"{len(filtered)} secret(s) detected"
        return "passed", [], ""

    return _run_gate(
        "gitleaks",
        repo_root=repo_root,
        bin_name="gitleaks",
        cmd_builder=_build,
        parser=_parse,
        evidence_dir=evidence_dir,
    )


def run_semgrep(
    repo_root: Path,
    *,
    files: list[str] | None = None,
    evidence_dir: Path | None = None,
) -> GateResult:
    """Run offline semgrep --metrics=off with vendored ruleset."""
    if files is not None and len(files) == 0:
        return GateResult(gate="semgrep", status="passed", blocking=False, note="no changed files")

    def _build(cfg: dict[str, Any], excl: list[str]) -> list[str]:
        cfg_rel = str(cfg.get("config", "policies/semgrep-rules.yml"))
        cfg_path = repo_root / cfg_rel
        if not cfg_path.is_file():
            bundled = _find_bundled_file(cfg_rel)
            if bundled is not None:
                cfg_path = bundled
        cmd = [
            "semgrep",
            "scan",
            "--metrics=off",
            "--json",
            "--quiet",
            "--config",
            str(cfg_path),
        ]
        for ex in excl:
            cmd.extend(["--exclude", ex])
        if files:
            cmd.extend(files)
        else:
            cmd.append(".")
        return cmd

    def _parse(rc: int, stdout: str, stderr: str, excl: list[str]) -> tuple[str, list[dict[str, Any]], str]:
        if rc not in (0, 1):
            return "failed", [], stderr.strip() or f"semgrep exit {rc}"
        raw_text = stdout.strip()
        data = json.loads(raw_text) if raw_text else {}
        results = data.get("results", []) if isinstance(data, dict) else []
        filtered = [
            r
            for r in results
            if isinstance(r, dict) and not _is_excluded_path(str(r.get("path", "")), excl)
        ]
        if filtered:
            return "failed", filtered, f"{len(filtered)} SAST finding(s)"
        return "passed", [], ""

    return _run_gate(
        "semgrep",
        repo_root=repo_root,
        bin_name="semgrep",
        cmd_builder=_build,
        parser=_parse,
        evidence_dir=evidence_dir,
    )


def run_trivy(
    repo_root: Path,
    *,
    evidence_dir: Path | None = None,
) -> GateResult:
    """Run offline trivy fs with --skip-db-update and .yani/.git exclusions."""
    def _build(_cfg: dict[str, Any], excl: list[str]) -> list[str]:
        return [
            "trivy",
            "fs",
            "--scanners",
            "vuln,misconfig",
            "--format",
            "json",
            "--quiet",
            "--skip-db-update",
            "--skip-java-db-update",
            "--skip-dirs",
            ",".join(excl),
            ".",
        ]

    def _parse(rc: int, stdout: str, stderr: str, excl: list[str]) -> tuple[str, list[dict[str, Any]], str]:
        if rc not in (0, 1):
            return "failed", [], stderr.strip() or f"trivy exit {rc}"
        raw_text = stdout.strip()
        data = json.loads(raw_text) if raw_text else {}
        findings: list[dict[str, Any]] = []
        for res in data.get("Results", []) if isinstance(data, dict) else []:
            if not isinstance(res, dict):
                continue
            target = str(res.get("Target", ""))
            if _is_excluded_path(target, excl):
                continue
            for v in res.get("Vulnerabilities") or []:
                if isinstance(v, dict):
                    findings.append({"target": target, "id": v.get("VulnerabilityID"), "severity": v.get("Severity")})
            for m in res.get("Misconfigurations") or []:
                if isinstance(m, dict):
                    findings.append({"target": target, "id": m.get("ID"), "severity": m.get("Severity")})
        if findings:
            return "failed", findings, f"{len(findings)} trivy finding(s)"
        return "passed", [], ""

    return _run_gate(
        "trivy",
        repo_root=repo_root,
        bin_name="trivy",
        cmd_builder=_build,
        parser=_parse,
        evidence_dir=evidence_dir,
    )


def run_ast_grep_policy(
    repo_root: Path,
    *,
    files: list[str] | None = None,
    evidence_dir: Path | None = None,
) -> GateResult:
    """Run optional ast-grep (`sg`) policy-rule check when `sg` is available on PATH."""
    def _build(_cfg: dict[str, Any], _excl: list[str]) -> list[str]:
        cmd = ["sg", "scan", "--json"]
        if files:
            cmd.extend(files)
        else:
            cmd.append(".")
        return cmd

    def _parse(rc: int, stdout: str, stderr: str, excl: list[str]) -> tuple[str, list[dict[str, Any]], str]:
        if rc not in (0, 1):
            return "failed", [], stderr.strip() or f"sg exit {rc}"
        raw_text = stdout.strip()
        if not raw_text:
            return "passed", [], ""
        data = json.loads(raw_text)
        items = data if isinstance(data, list) else data.get("matches", [])
        findings: list[dict[str, Any]] = []
        for item in items or []:
            if not isinstance(item, dict):
                continue
            path = str(item.get("file", ""))
            if _is_excluded_path(path, excl):
                continue
            findings.append({"path": path, "rule_id": item.get("ruleId", "sg")})
        if findings:
            return "failed", findings, f"{len(findings)} ast-grep policy finding(s)"
        return "passed", [], ""

    return _run_gate(
        "ast_grep_policy",
        repo_root=repo_root,
        bin_name="sg",
        cmd_builder=_build,
        parser=_parse,
        evidence_dir=evidence_dir,
    )


def format_bounded_digest(
    results: list[GateResult],
    *,
    max_chars: int = MAX_STDOUT_CHARS,
) -> str:
    """Emit valid JSON <= max_chars using a deterministic structural shrink ladder."""
    any_blocking = any(r.blocking for r in results)
    for max_findings, include_note, include_ref in _SHRINK_LADDER:
        gates_payload: list[dict[str, Any]] = []
        for r in results:
            entry: dict[str, Any] = {
                "gate": r.gate,
                "status": r.status,
                "blocking": r.blocking,
                "finding_count": r.finding_count,
            }
            if max_findings > 0 and r.findings:
                entry["findings"] = r.findings[:max_findings]
            if include_note and r.note:
                entry["note"] = r.note[:120]
            if include_ref and r.artifact_ref:
                entry["artifact_ref"] = r.artifact_ref
            gates_payload.append(entry)

        rendered = json.dumps(
            {"ok": not any_blocking, "blocking": any_blocking, "gates": gates_payload},
            separators=(",", ":"),
            ensure_ascii=False,
        )
        if len(rendered) <= max_chars:
            return rendered

    # Minimal valid-JSON fallback
    minimal = json.dumps(
        {
            "ok": not any_blocking,
            "blocking": any_blocking,
            "gates": [{"g": r.gate, "s": r.status, "b": r.blocking} for r in results],
        },
        separators=(",", ":"),
        ensure_ascii=False,
    )
    if len(minimal) <= max_chars:
        return minimal
    return json.dumps({"ok": not any_blocking, "blocking": any_blocking}, separators=(",", ":"))


def results_to_dicts(results: list[GateResult]) -> list[dict[str, Any]]:
    return [asdict(r) for r in results]


def run_plane_c_gates(
    repo_root: Path,
    *,
    files: list[str] | None = None,
    gitleaks_mode: str | None = None,
    evidence_dir: Path | None = None,
) -> list[GateResult]:
    """Execute gitleaks, semgrep, and trivy deterministically for Plane-C Diff-Gate."""
    return [
        run_gitleaks(repo_root, mode=gitleaks_mode, evidence_dir=evidence_dir),
        run_semgrep(repo_root, files=files, evidence_dir=evidence_dir),
        run_trivy(repo_root, evidence_dir=evidence_dir),
    ]
