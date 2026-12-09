"""Thin async facade for the ADR-003 Durable Session Journal in yani_engine.

Delegates all locking, redaction, atomic writes, tail sanitization, and blob
offloading to the single stdlib-only core in `yani_engine.core._journal_core`.
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path
from typing import Any, Callable

from yani_engine.core import _journal_core as _core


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
        return _core.journal_dir(self.root)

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
            return _core.append_event(
                self.root,
                session_id,
                event,
                data,
                critical=critical,
                ts=ts,
                max_blob_bytes=self.max_blob_bytes,
            )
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

    def update_index_sync(self, mutate: Callable[[dict[str, Any]], Any]) -> dict[str, Any] | None:
        if not self.enabled:
            return None
        try:
            return _core.update_index(self.root, mutate)
        except OSError as exc:
            print(f"[yani_engine.journal] warning: index update failed: {exc}", file=sys.stderr)
            return None

    async def update_index(self, mutate: Callable[[dict[str, Any]], Any]) -> dict[str, Any] | None:
        return await asyncio.to_thread(self.update_index_sync, mutate)

    def read_index_sync(self) -> dict[str, Any]:
        return _core.read_index(self.root)

    async def read_index(self) -> dict[str, Any]:
        return await asyncio.to_thread(self.read_index_sync)

    async def read_events(self, session_id: str) -> list[dict[str, Any]]:
        return await asyncio.to_thread(_core.read_events, self.root, session_id)

    def enqueue_event(
        self,
        session_id: str,
        event: str,
        data: dict[str, Any] | None = None,
        *,
        critical: bool = False,
    ) -> None:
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
    def detect_session_status(entry: dict[str, Any], *, heartbeat_seconds: int = _core.DEFAULT_HEARTBEAT_SECONDS) -> str:
        return _core.detect_session_status(entry, heartbeat_seconds=heartbeat_seconds)
