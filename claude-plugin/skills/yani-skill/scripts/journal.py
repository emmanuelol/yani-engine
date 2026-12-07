#!/usr/bin/env python3
"""Stdlib-only durable session journal core shared by yani_engine and yani-skill (ADR-003).

Provides cooperative OS-level locking (.yani/journal/.lock), atomic pointer
updates, mid-line crash tail sanitization, content-addressed blob offloading
with LRU eviction, secret redaction, and strict 0o700/0o600 permissions.
"""

from __future__ import annotations

import contextlib
import datetime
import hashlib
import json
import os
import re
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, Callable, Iterator

if os.name == "nt":  # pragma: no cover - Windows fallback
    import msvcrt
else:
    import fcntl

SCHEMA_VERSION = 1
DEFAULT_MAX_BLOB_BYTES = 50 * 1024 * 1024  # 50 MB LRU cap
BLOB_OFFLOAD_THRESHOLD = 3072  # Keep JSONL lines safely below PIPE_BUF (4 KB)
DEFAULT_HEARTBEAT_SECONDS = 900  # Cross-host / PID-reuse active session staleness threshold

_SENSITIVE_KEYS = {
    "api_key",
    "apikey",
    "gemini_api_key",
    "google_api_key",
    "anthropic_api_key",
    "secret",
    "password",
    "passwd",
    "token",
    "access_token",
    "refresh_token",
    "authorization",
}

_SECRET_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"AIza[0-9A-Za-z\-_]{20,}"), "[REDACTED]"),
    (re.compile(r"sk-ant-[0-9A-Za-z\-_]{10,}"), "[REDACTED]"),
    (re.compile(r"\bsk-[0-9A-Za-z]{20,}"), "[REDACTED]"),
    (re.compile(r"Bearer\s+[A-Za-z0-9\-._~+/]+=*", re.IGNORECASE), "Bearer [REDACTED]"),
    (
        re.compile(
            r"\b([A-Z0-9_]*(?:API_KEY|SECRET|TOKEN|PASSWORD|PASSWD))\s*([:=])\s*([^\s\"',;]+)",
            re.IGNORECASE,
        ),
        r"\1\2[REDACTED]",
    ),
    (re.compile(r"(https?://[^:/\s]+):([^@/\s]+)@"), r"\1:[REDACTED]@"),
)


def _utc_now_iso() -> str:
    return datetime.datetime.now(datetime.timezone.utc).isoformat()


def journal_dir(root: str | Path) -> Path:
    return Path(root).resolve() / ".yani" / "journal"


def _chmod_0700(path: Path) -> None:
    try:
        os.chmod(path, 0o700)
    except OSError:
        pass


def _chmod_0600(path: Path) -> None:
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass


def _ensure_journal_dirs(root: str | Path) -> Path:
    jdir = journal_dir(root)
    jdir.parent.mkdir(parents=True, exist_ok=True)
    for d in (jdir, jdir / "blobs", jdir / "archive"):
        d.mkdir(parents=True, exist_ok=True)
        _chmod_0700(d)
    return jdir


def _fsync_dir(dir_path: Path) -> None:
    if os.name == "nt":  # pragma: no cover
        return
    try:
        dfd = os.open(str(dir_path), os.O_RDONLY)
        try:
            os.fsync(dfd)
        finally:
            os.close(dfd)
    except OSError:
        pass


def _write_all(fd: int, data: bytes) -> None:
    view = memoryview(data)
    written = 0
    while written < len(view):
        n = os.write(fd, view[written:])
        if n <= 0:
            raise OSError("short write to journal descriptor")
        written += n


def atomic_write_bytes(target: Path, data: bytes, *, mode: int = 0o600) -> None:
    """Write target atomically using tmp + flush + fsync + os.replace + dir fsync."""
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="wb",
            dir=target.parent,
            prefix=f".{target.name}.",
            suffix=".tmp",
            delete=False,
        ) as tmp:
            tmp_path = Path(tmp.name)
            try:
                os.chmod(tmp_path, mode)
            except OSError:
                pass
            tmp.write(data)
            tmp.flush()
            os.fsync(tmp.fileno())
        try:
            os.chmod(tmp_path, mode)
        except OSError:
            pass
        os.replace(tmp_path, target)
        try:
            os.chmod(target, mode)
        except OSError:
            pass
        _fsync_dir(target.parent)
    except Exception:
        if tmp_path is not None and tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass
        raise


def atomic_write_json(target: Path, payload: Any, *, mode: int = 0o600) -> None:
    raw = (json.dumps(payload, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    atomic_write_bytes(target, raw, mode=mode)


@contextlib.contextmanager
def journal_lock(root: str | Path, *, nonblocking: bool = False) -> Iterator[Path]:
    """Acquire exclusive OS-level cooperative lock on .yani/journal/.lock."""
    jdir = _ensure_journal_dirs(root)
    lock_path = jdir / ".lock"
    fd = os.open(str(lock_path), os.O_CREAT | os.O_RDWR, 0o600)
    _chmod_0600(lock_path)
    try:
        if os.name == "nt":  # pragma: no cover
            mode = msvcrt.LK_NBLCK if nonblocking else msvcrt.LK_LOCK
            try:
                msvcrt.locking(fd, mode, 1)
            except OSError as exc:
                if nonblocking:
                    raise BlockingIOError("journal lock is held by another process") from exc
                raise
        else:
            flags = fcntl.LOCK_EX | (fcntl.LOCK_NB if nonblocking else 0)
            fcntl.flock(fd, flags)
        try:
            yield jdir
        finally:
            if os.name == "nt":  # pragma: no cover
                try:
                    os.lseek(fd, 0, os.SEEK_SET)
                    msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
                except OSError:
                    pass
            else:
                fcntl.flock(fd, fcntl.LOCK_UN)
    finally:
        os.close(fd)


def redact_secrets(obj: Any) -> Any:
    """Recursively scrub API keys, bearer tokens, and URL credentials."""
    if isinstance(obj, str):
        out = obj
        for pat, repl in _SECRET_PATTERNS:
            out = pat.sub(repl, out)
        return out
    if isinstance(obj, dict):
        cleaned: dict[Any, Any] = {}
        for k, v in obj.items():
            key_str = str(k).lower()
            if key_str in _SENSITIVE_KEYS and isinstance(v, str) and v:
                cleaned[k] = "[REDACTED]"
            else:
                cleaned[k] = redact_secrets(v)
        return cleaned
    if isinstance(obj, list):
        return [redact_secrets(item) for item in obj]
    if isinstance(obj, tuple):
        return [redact_secrets(item) for item in obj]
    return obj


def referenced_blobs(jdir: Path) -> set[str]:
    """Return blob filenames (<sha256>.json) referenced by unarchived .jsonl logs (mtime/size cached)."""
    referenced: set[str] = set()
    if not jdir.is_dir():
        return referenced

    cache_path = jdir / ".blob_refs_cache.json"
    files_cache: dict[str, dict[str, Any]] = {}
    if cache_path.is_file():
        try:
            raw_cache = json.loads(cache_path.read_text(encoding="utf-8"))
            if isinstance(raw_cache, dict) and isinstance(raw_cache.get("files"), dict):
                files_cache = raw_cache["files"]
        except Exception:
            files_cache = {}

    new_cache: dict[str, dict[str, Any]] = {}
    dirty = False
    for p in jdir.glob("*.jsonl"):
        try:
            st = p.stat()
        except OSError:
            continue
        cached = files_cache.get(p.name)
        if (
            isinstance(cached, dict)
            and cached.get("mtime_ns") == st.st_mtime_ns
            and cached.get("size") == st.st_size
            and isinstance(cached.get("blobs"), list)
        ):
            blobs_list = [b for b in cached["blobs"] if isinstance(b, str) and b]
        else:
            dirty = True
            seen_for_file: set[str] = set()
            for ev in _read_events_unlocked(p):
                sha = ev.get("blob_sha256")
                if isinstance(sha, str) and sha:
                    seen_for_file.add(f"{sha}.json")
            blobs_list = sorted(seen_for_file)
        new_cache[p.name] = {
            "mtime_ns": st.st_mtime_ns,
            "size": st.st_size,
            "blobs": blobs_list,
        }
        referenced.update(blobs_list)

    if dirty or set(new_cache.keys()) != set(files_cache.keys()):
        try:
            atomic_write_json(cache_path, {"schema_version": SCHEMA_VERSION, "files": new_cache})
        except OSError:
            pass
    return referenced


_referenced_blobs = referenced_blobs


def evict_blobs_lru(
    blobs_dir: Path,
    max_blob_bytes: int,
    keep_name: str | None = None,
    protected: set[str] | None = None,
) -> None:
    if max_blob_bytes <= 0 or not blobs_dir.is_dir():
        return
    entries: list[tuple[float, int, Path]] = []
    total = 0
    for p in blobs_dir.iterdir():
        if not p.is_file() or p.suffix != ".json":
            continue
        try:
            st = p.stat()
        except OSError:
            continue
        total += st.st_size
        entries.append((st.st_mtime, st.st_size, p))

    if total <= max_blob_bytes:
        return

    entries.sort(key=lambda item: item[0])
    for _mtime, size, p in entries:
        if total <= max_blob_bytes:
            break
        if keep_name and p.name == keep_name:
            continue
        if protected and p.name in protected:
            continue
        try:
            p.unlink()
            total -= size
        except OSError:
            pass

    if total > max_blob_bytes:
        print(
            f"[journal] warning: blob store size {total} bytes exceeds cap {max_blob_bytes} bytes; all remaining blobs are protected",
            file=sys.stderr,
        )


def _write_blob_unlocked(
    root: str | Path,
    payload: Any,
    *,
    max_blob_bytes: int = DEFAULT_MAX_BLOB_BYTES,
) -> str:
    jdir = _ensure_journal_dirs(root)
    blobs_dir = jdir / "blobs"
    sanitized = redact_secrets(payload)
    canonical = json.dumps(sanitized, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    digest = hashlib.sha256(canonical).hexdigest()
    target = blobs_dir / f"{digest}.json"
    if not target.exists():
        atomic_write_bytes(target, canonical + b"\n")
    else:
        _chmod_0600(target)
        try:
            now = time.time()
            os.utime(target, (now, now))
        except OSError:
            pass
    evict_blobs_lru(
        blobs_dir,
        max_blob_bytes,
        keep_name=target.name,
        protected=referenced_blobs(jdir),
    )
    return digest


def write_blob(
    root: str | Path,
    payload: Any,
    *,
    max_blob_bytes: int = DEFAULT_MAX_BLOB_BYTES,
) -> str:
    """Persist content-addressed blob atomically under journal lock with LRU cap."""
    with journal_lock(root):
        return _write_blob_unlocked(root, payload, max_blob_bytes=max_blob_bytes)


def _sanitize_jsonl_tail(jsonl_path: Path) -> int:
    """Truncate partial/corrupt trailing line without newline; return truncated byte count."""
    if not jsonl_path.is_file():
        return 0
    size = jsonl_path.stat().st_size
    if size == 0:
        return 0
    with open(jsonl_path, "r+b") as f:
        f.seek(-1, os.SEEK_END)
        if f.read(1) == b"\n":
            return 0
        pos = size
        cut_at = 0
        chunk_size = 4096
        while pos > 0:
            read_len = min(chunk_size, pos)
            pos -= read_len
            f.seek(pos, os.SEEK_SET)
            buf = f.read(read_len)
            nl = buf.rfind(b"\n")
            if nl != -1:
                cut_at = pos + nl + 1
                break
        f.truncate(cut_at)
        f.flush()
        os.fsync(f.fileno())
        return size - cut_at


def _read_events_unlocked(jsonl_path: Path) -> list[dict[str, Any]]:
    if not jsonl_path.is_file():
        return []
    events: list[dict[str, Any]] = []
    with open(jsonl_path, "r", encoding="utf-8", errors="replace") as f:
        for raw in f:
            line = raw.strip()
            if not line:
                continue
            try:
                parsed = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(parsed, dict):
                events.append(parsed)
    return events


def _read_last_seq_unlocked(jsonl_path: Path) -> int:
    """Return last valid event seq by scanning backward from EOF without reading full history."""
    if not jsonl_path.is_file():
        return 0
    size = jsonl_path.stat().st_size
    if size == 0:
        return 0
    chunk_size = 4096
    pos = size
    tail = b""
    with open(jsonl_path, "rb") as f:
        while pos > 0:
            read_len = min(chunk_size, pos)
            pos -= read_len
            f.seek(pos, os.SEEK_SET)
            buf = f.read(read_len) + tail
            lines = buf.splitlines()
            start_idx = 1 if pos > 0 else 0
            for raw in reversed(lines[start_idx:]):
                text = raw.decode("utf-8", errors="replace").strip()
                if not text:
                    continue
                try:
                    parsed = json.loads(text)
                    if isinstance(parsed, dict) and "seq" in parsed:
                        return int(parsed["seq"])
                except (json.JSONDecodeError, ValueError, TypeError):
                    continue
            tail = lines[0] if lines else b""
    events = _read_events_unlocked(jsonl_path)
    return int(events[-1].get("seq", 0)) if events else 0


def read_events(root: str | Path, session_id: str) -> list[dict[str, Any]]:
    """Read valid events for session_id, tolerating truncated trailing lines."""
    jsonl_path = journal_dir(root) / f"{session_id}.jsonl"
    return _read_events_unlocked(jsonl_path)


def append_event(
    root: str | Path,
    session_id: str,
    event: str,
    data: dict[str, Any] | None = None,
    *,
    critical: bool = True,
    ts: str | None = None,
    max_blob_bytes: int = DEFAULT_MAX_BLOB_BYTES,
    nonblocking: bool = False,
) -> dict[str, Any]:
    """Append event to <session_id>.jsonl under OS lock with tail sanitization."""
    with journal_lock(root, nonblocking=nonblocking) as jdir:
        jsonl_path = jdir / f"{session_id}.jsonl"
        is_new_file = not jsonl_path.exists()
        truncated_bytes = _sanitize_jsonl_tail(jsonl_path)
        next_seq = _read_last_seq_unlocked(jsonl_path) + 1

        clean_data = redact_secrets(data or {})
        record: dict[str, Any] = {
            "schema_version": SCHEMA_VERSION,
            "seq": next_seq,
            "ts": ts or _utc_now_iso(),
            "session_id": session_id,
            "event": event,
            "critical": bool(critical),
            "data": clean_data,
        }
        if truncated_bytes > 0:
            record["recovered_truncated_bytes"] = truncated_bytes

        line_bytes = (json.dumps(record, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")
        if len(line_bytes) > BLOB_OFFLOAD_THRESHOLD:
            blob_hash = _write_blob_unlocked(root, clean_data, max_blob_bytes=max_blob_bytes)
            record["data"] = {"offloaded": True, "bytes": len(line_bytes)}
            record["blob_sha256"] = blob_hash
            line_bytes = (json.dumps(record, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")

        fd = os.open(str(jsonl_path), os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        try:
            _chmod_0600(jsonl_path)
            _write_all(fd, line_bytes)
            if critical:
                os.fsync(fd)
        finally:
            os.close(fd)
        if critical and is_new_file:
            _fsync_dir(jdir)
        if not session_id.startswith("S-hook-") and event in (
            "heartbeat",
            "task_started",
            "session_start",
            "pause",
            "llm_turn",
        ):
            try:
                idx = _load_or_rebuild_index_unlocked(jdir)
                e = idx["sessions"].setdefault(
                    session_id,
                    {
                        "session_id": session_id,
                        "status": "active",
                        "started_at": record["ts"],
                    },
                )
                e["last_ts"] = record["ts"]
                e["last_seq"] = record["seq"]
                for k in ("host", "mode", "pid", "hostname", "plan_hash", "git_head", "branch", "next_scope"):
                    if k in clean_data and clean_data[k] is not None:
                        e[k] = clean_data[k]
                if event == "pause":
                    e["status"] = "paused"
                elif event in ("session_start", "task_started"):
                    e["status"] = "active"
                atomic_write_json(jdir / "index.json", idx)
            except OSError:
                pass
        return record


def _empty_index() -> dict[str, Any]:
    return {"schema_version": SCHEMA_VERSION, "sessions": {}}


def _rebuild_index_unlocked(jdir: Path) -> dict[str, Any]:
    index = _empty_index()
    for p in sorted(jdir.glob("*.jsonl")):
        sid = p.stem
        if sid.startswith("S-hook-"):
            continue
        events = _read_events_unlocked(p)
        if not events:
            continue
        entry: dict[str, Any] = {
            "session_id": sid,
            "status": "active",
            "host": None,
            "mode": None,
            "pid": None,
            "hostname": None,
            "started_at": events[0].get("ts"),
            "last_ts": events[-1].get("ts"),
            "last_seq": events[-1].get("seq", len(events)),
            "last_task": None,
            "last_phase": None,
            "next_scope": None,
            "plan_hash": None,
            "git_head": None,
            "branch": None,
        }
        for ev in events:
            etype = ev.get("event")
            d = ev.get("data") if isinstance(ev.get("data"), dict) else {}
            for key in ("host", "mode", "pid", "hostname", "plan_hash", "git_head", "branch", "next_scope"):
                if key in d and d[key] is not None:
                    entry[key] = d[key]
            if "task_id" in d and d["task_id"] is not None:
                entry["last_task"] = d["task_id"]
            if "phase" in d and d["phase"] is not None:
                entry["last_phase"] = d["phase"]
            if etype == "pause":
                entry["status"] = "paused"
            elif etype in ("session_completed", "completed"):
                entry["status"] = "completed"
            elif etype in ("interrupted", "session_interrupted", "task_failed"):
                entry["status"] = "interrupted"
            elif etype in ("session_start", "plan_created", "task_started"):
                entry["status"] = "active"
        index["sessions"][sid] = entry

    atomic_write_json(jdir / "index.json", index)
    return index


def rebuild_index(root: str | Path) -> dict[str, Any]:
    """Reconstruct index.json deterministically from <session_id>.jsonl logs."""
    with journal_lock(root) as jdir:
        return _rebuild_index_unlocked(jdir)


def _load_or_rebuild_index_unlocked(jdir: Path) -> dict[str, Any]:
    idx_path = jdir / "index.json"
    if idx_path.is_file() and idx_path.stat().st_size > 0:
        try:
            data = json.loads(idx_path.read_text(encoding="utf-8"))
            if isinstance(data, dict) and isinstance(data.get("sessions"), dict):
                data.setdefault("schema_version", SCHEMA_VERSION)
                return data
        except Exception:
            pass
    if list(jdir.glob("*.jsonl")):
        return _rebuild_index_unlocked(jdir)
    return _empty_index()


def read_index(root: str | Path) -> dict[str, Any]:
    """Read index.json, rebuilding from JSONL logs if missing, 0 bytes, or corrupt."""
    jdir = journal_dir(root)
    idx_path = jdir / "index.json"
    if idx_path.is_file() and idx_path.stat().st_size > 0:
        try:
            data = json.loads(idx_path.read_text(encoding="utf-8"))
            if isinstance(data, dict) and isinstance(data.get("sessions"), dict):
                return data
        except Exception:
            pass
    if jdir.is_dir() and list(jdir.glob("*.jsonl")):
        return rebuild_index(root)
    return _empty_index()


def update_index(root: str | Path, mutate: Callable[[dict[str, Any]], Any]) -> dict[str, Any]:
    """Atomically mutate index.json under exclusive journal lock."""
    with journal_lock(root) as jdir:
        data = _load_or_rebuild_index_unlocked(jdir)
        mutate(data)
        data["schema_version"] = SCHEMA_VERSION
        atomic_write_json(jdir / "index.json", data)
        return data


def detect_session_status(
    entry: dict[str, Any],
    *,
    heartbeat_seconds: int = DEFAULT_HEARTBEAT_SECONDS,
) -> str:
    """Distinguish active local/remote process from crashed/interrupted session."""
    status = str(entry.get("status") or "unknown")
    if status != "active":
        return status
    pid = entry.get("pid")
    hostname = entry.get("hostname")
    if hostname and hostname == socket.gethostname() and isinstance(pid, int) and pid > 0:
        if os.name == "nt":  # pragma: no cover - Windows safe PID probe
            try:
                import ctypes

                handle = ctypes.windll.kernel32.OpenProcess(0x1000, False, pid)
                if not handle:
                    return "interrupted"
                ctypes.windll.kernel32.CloseHandle(handle)
            except Exception:
                pass
        else:
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                return "interrupted"
            except PermissionError:
                pass
            except OSError:
                return "interrupted"

    # Cross-host, missing local PID, or secondary PID-reuse check: classify via heartbeat staleness
    last_ts_raw = entry.get("last_ts")
    if isinstance(last_ts_raw, str) and last_ts_raw.strip() and heartbeat_seconds > 0:
        try:
            parsed = datetime.datetime.fromisoformat(last_ts_raw.strip())
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=datetime.timezone.utc)
            age = (datetime.datetime.now(datetime.timezone.utc) - parsed).total_seconds()
            if age > heartbeat_seconds:
                return "interrupted"
        except ValueError:
            pass
    return "active"


def build_session_start_context(cwd: Path, base_msg: str) -> str:
    """Append concise resumable session directive and git_drift note if available."""
    if not (cwd / ".yani" / "journal").is_dir():
        return base_msg
    try:
        idx = read_index(cwd)
        sessions = idx.get("sessions", {})
        resumable: list[tuple[str, dict[str, Any], str]] = []
        for sid, entry in sessions.items():
            eff = detect_session_status(entry)
            if eff in ("paused", "interrupted"):
                resumable.append((sid, entry, eff))
        if not resumable:
            return base_msg
        sid, entry, eff = max(resumable, key=lambda item: str(item[1].get("last_ts") or ""))
        drift_parts: list[str] = []
        saved_head = entry.get("git_head")
        saved_branch = entry.get("branch")
        try:
            rh = subprocess.run(["git", "-C", str(cwd), "rev-parse", "HEAD"], capture_output=True, text=True, timeout=3)
            rb = subprocess.run(["git", "-C", str(cwd), "rev-parse", "--abbrev-ref", "HEAD"], capture_output=True, text=True, timeout=3)
            curr_head = rh.stdout.strip() if rh.returncode == 0 else None
            curr_branch = rb.stdout.strip() if rb.returncode == 0 else None
            if saved_branch and curr_branch and saved_branch != curr_branch:
                drift_parts.append(f"branch {saved_branch}->{curr_branch}")
            if saved_head and curr_head and saved_head != curr_head:
                drift_parts.append(f"head {str(saved_head)[:7]}->{curr_head[:7]}")
        except Exception:
            pass
        drift_note = f"; git_drift: {', '.join(drift_parts)}" if drift_parts else ""
        return (
            f"{base_msg} Resumable session {sid} ({eff}): "
            f"last_task={entry.get('last_task') or 'none'}, "
            f"last_phase={entry.get('last_phase') or 'none'}, "
            f"next_scope={entry.get('next_scope') or 'Continue active plan'}"
            f"{drift_note}."
        )
    except Exception as exc:
        print(f"[hook_bridge:session_start] journal read failed: {exc}", file=sys.stderr)
        return base_msg
