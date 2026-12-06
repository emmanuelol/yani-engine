"""Async facade for the ADR-003 Durable Session Journal in yani_engine.

Implements the exact schema_version=1, .yani/journal/.lock, 0o700/0o600,
secret redaction, mid-line tail sanitization, and content-addressed blob
protocol without requiring skills/ on sys.path in wheel installations.
"""

from __future__ import annotations

import asyncio
import contextlib
import datetime
import hashlib
import json
import os
import re
import socket
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, Callable, Iterator

if os.name == "nt":  # pragma: no cover
    import msvcrt
else:
    import fcntl

SCHEMA_VERSION = 1
DEFAULT_MAX_BLOB_BYTES = 50 * 1024 * 1024
BLOB_OFFLOAD_THRESHOLD = 3072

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


def redact_secrets(obj: Any) -> Any:
    if isinstance(obj, str):
        out = obj
        for pat, repl in _SECRET_PATTERNS:
            out = pat.sub(repl, out)
        return out
    if isinstance(obj, dict):
        cleaned: dict[Any, Any] = {}
        for k, v in obj.items():
            if str(k).lower() in _SENSITIVE_KEYS and isinstance(v, str) and v:
                cleaned[k] = "[REDACTED]"
            else:
                cleaned[k] = redact_secrets(v)
        return cleaned
    if isinstance(obj, list):
        return [redact_secrets(i) for i in obj]
    if isinstance(obj, tuple):
        return [redact_secrets(i) for i in obj]
    return obj


def _atomic_write_bytes(target: Path, data: bytes) -> None:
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
            _chmod_0600(tmp_path)
            tmp.write(data)
            tmp.flush()
            os.fsync(tmp.fileno())
        _chmod_0600(tmp_path)
        os.replace(tmp_path, target)
        _chmod_0600(target)
        _fsync_dir(target.parent)
    except Exception:
        if tmp_path is not None and tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass
        raise


def _evict_blobs_lru(blobs_dir: Path, max_blob_bytes: int, keep_name: str | None = None) -> None:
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
        try:
            p.unlink()
            total -= size
        except OSError:
            pass


def _sanitize_jsonl_tail(jsonl_path: Path) -> None:
    if not jsonl_path.is_file():
        return
    size = jsonl_path.stat().st_size
    if size == 0:
        return
    with open(jsonl_path, "r+b") as f:
        f.seek(-1, os.SEEK_END)
        if f.read(1) == b"\n":
            return
        pos = size
        cut_at = 0
        while pos > 0:
            read_len = min(4096, pos)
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


class AsyncSessionJournal:
    """Async-safe, fail-safe ADR-003 session journal for the autonomous engine."""

    def __init__(
        self,
        root: str | Path = ".",
        *,
        enabled: bool = True,
        max_blob_mb: int = 50,
    ) -> None:
        self.root = Path(root).resolve()
        self.enabled = enabled
        self.max_blob_bytes = max(0, int(max_blob_mb)) * 1024 * 1024
        self._pending_tasks: set[asyncio.Task[Any]] = set()

    @property
    def journal_dir(self) -> Path:
        return self.root / ".yani" / "journal"

    def _ensure_dirs(self) -> Path:
        jdir = self.journal_dir
        jdir.parent.mkdir(parents=True, exist_ok=True)
        for d in (jdir, jdir / "blobs", jdir / "archive"):
            d.mkdir(parents=True, exist_ok=True)
            _chmod_0700(d)
        return jdir

    @contextlib.contextmanager
    def _lock(self) -> Iterator[Path]:
        jdir = self._ensure_dirs()
        lock_path = jdir / ".lock"
        fd = os.open(str(lock_path), os.O_CREAT | os.O_RDWR, 0o600)
        _chmod_0600(lock_path)
        try:
            if os.name == "nt":  # pragma: no cover
                msvcrt.locking(fd, msvcrt.LK_LOCK, 1)
            else:
                fcntl.flock(fd, fcntl.LOCK_EX)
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

    def _write_blob_unlocked(self, jdir: Path, payload: Any) -> str:
        blobs_dir = jdir / "blobs"
        sanitized = redact_secrets(payload)
        canonical = json.dumps(sanitized, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
        digest = hashlib.sha256(canonical).hexdigest()
        target = blobs_dir / f"{digest}.json"
        if not target.exists():
            _atomic_write_bytes(target, canonical + b"\n")
        else:
            _chmod_0600(target)
            try:
                now = time.time()
                os.utime(target, (now, now))
            except OSError:
                pass
        _evict_blobs_lru(blobs_dir, self.max_blob_bytes, keep_name=target.name)
        return digest

    def append_event_sync(
        self,
        session_id: str,
        event: str,
        data: dict[str, Any] | None = None,
        *,
        critical: bool = True,
        ts: str | None = None,
    ) -> dict[str, Any] | None:
        if not self.enabled:
            return None
        try:
            with self._lock() as jdir:
                jsonl_path = jdir / f"{session_id}.jsonl"
                _sanitize_jsonl_tail(jsonl_path)
                existing = _read_events_unlocked(jsonl_path)
                next_seq = (existing[-1].get("seq", 0) + 1) if existing else 1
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
                line_bytes = (json.dumps(record, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")
                if len(line_bytes) > BLOB_OFFLOAD_THRESHOLD:
                    blob_hash = self._write_blob_unlocked(jdir, clean_data)
                    record["data"] = {"offloaded": True, "bytes": len(line_bytes)}
                    record["blob_sha256"] = blob_hash
                    line_bytes = (json.dumps(record, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")

                fd = os.open(str(jsonl_path), os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
                try:
                    _chmod_0600(jsonl_path)
                    view = memoryview(line_bytes)
                    written = 0
                    while written < len(view):
                        n = os.write(fd, view[written:])
                        if n <= 0:
                            raise OSError("short write")
                        written += n
                    if critical:
                        os.fsync(fd)
                finally:
                    os.close(fd)
                return record
        except OSError as exc:
            print(f"[yani_engine.journal] warning: disk write failed: {exc}", file=sys.stderr)
            return None

    async def append_event(
        self,
        session_id: str,
        event: str,
        data: dict[str, Any] | None = None,
        *,
        critical: bool = True,
        ts: str | None = None,
    ) -> dict[str, Any] | None:
        return await asyncio.to_thread(
            self.append_event_sync,
            session_id,
            event,
            data,
            critical=critical,
            ts=ts,
        )

    def _rebuild_index_unlocked(self, jdir: Path) -> dict[str, Any]:
        index: dict[str, Any] = {"schema_version": SCHEMA_VERSION, "sessions": {}}
        for p in sorted(jdir.glob("*.jsonl")):
            sid = p.stem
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
                elif etype in ("interrupted", "session_interrupted"):
                    entry["status"] = "interrupted"
            index["sessions"][sid] = entry
        raw = (json.dumps(index, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
        _atomic_write_bytes(jdir / "index.json", raw)
        return index

    def update_index_sync(self, mutate: Callable[[dict[str, Any]], Any]) -> dict[str, Any] | None:
        if not self.enabled:
            return None
        try:
            with self._lock() as jdir:
                idx_path = jdir / "index.json"
                data: dict[str, Any] | None = None
                if idx_path.is_file() and idx_path.stat().st_size > 0:
                    try:
                        parsed = json.loads(idx_path.read_text(encoding="utf-8"))
                        if isinstance(parsed, dict) and isinstance(parsed.get("sessions"), dict):
                            data = parsed
                    except Exception:
                        data = None
                if data is None:
                    if list(jdir.glob("*.jsonl")):
                        data = self._rebuild_index_unlocked(jdir)
                    else:
                        data = {"schema_version": SCHEMA_VERSION, "sessions": {}}
                mutate(data)
                data["schema_version"] = SCHEMA_VERSION
                raw = (json.dumps(data, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
                _atomic_write_bytes(idx_path, raw)
                return data
        except OSError as exc:
            print(f"[yani_engine.journal] warning: index update failed: {exc}", file=sys.stderr)
            return None

    async def update_index(self, mutate: Callable[[dict[str, Any]], Any]) -> dict[str, Any] | None:
        return await asyncio.to_thread(self.update_index_sync, mutate)

    def read_index_sync(self) -> dict[str, Any]:
        jdir = self.journal_dir
        idx_path = jdir / "index.json"
        if idx_path.is_file() and idx_path.stat().st_size > 0:
            try:
                parsed = json.loads(idx_path.read_text(encoding="utf-8"))
                if isinstance(parsed, dict) and isinstance(parsed.get("sessions"), dict):
                    return parsed
            except Exception:
                pass
        if jdir.is_dir() and list(jdir.glob("*.jsonl")):
            try:
                with self._lock() as locked_dir:
                    return self._rebuild_index_unlocked(locked_dir)
            except OSError:
                pass
        return {"schema_version": SCHEMA_VERSION, "sessions": {}}

    async def read_index(self) -> dict[str, Any]:
        return await asyncio.to_thread(self.read_index_sync)

    async def read_events(self, session_id: str) -> list[dict[str, Any]]:
        return await asyncio.to_thread(_read_events_unlocked, self.journal_dir / f"{session_id}.jsonl")

    def enqueue_event(self, session_id: str, event: str, data: dict[str, Any] | None = None, *, critical: bool = False) -> None:
        if not self.enabled:
            return
        try:
            loop = asyncio.get_running_loop()
            task = loop.create_task(self.append_event(session_id, event, data, critical=critical))
            self._pending_tasks.add(task)
            task.add_done_callback(self._pending_tasks.discard)
        except RuntimeError:
            self.append_event_sync(session_id, event, data, critical=critical)

    async def flush(self) -> None:
        if self._pending_tasks:
            await asyncio.gather(*list(self._pending_tasks), return_exceptions=True)

    @staticmethod
    def detect_session_status(entry: dict[str, Any]) -> str:
        status = str(entry.get("status") or "unknown")
        if status != "active":
            return status
        pid = entry.get("pid")
        hostname = entry.get("hostname")
        if hostname and hostname == socket.gethostname() and isinstance(pid, int) and pid > 0:
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                return "interrupted"
            except PermissionError:
                return "active"
            except OSError:
                return "interrupted"
        return "active"
