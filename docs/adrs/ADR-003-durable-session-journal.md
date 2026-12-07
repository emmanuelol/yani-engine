# ADR-003: Durable Session Journal & Cross-Host Resume

## Status
**Accepted**

## Date
2026-12-06

## Context
`yani-engine` operates across two execution planes:
1. **Autonomous Python Engine** (`yani_engine/core/`), which persists task registry state in `memory.md` (`ADR-001`), checkpoints in `.yani/checkpoints/`, and structured logs via `structlog`/OpenTelemetry (`telemetry.py`).
2. **Multi-Host Lite Plane** (`skills/yani-skill/scripts/hook_bridge.py`, `validate_plan.py`, `diff_audit.py`, synced to `claude-plugin/` per `ADR-002`), where each hook invocation runs as an ephemeral CLI subprocess across Antigravity (`agy`), Gemini CLI, or Claude Code.

Prior to this ADR, the engine lacked a crash-safe, append-only execution trace (LLM turns, tool calls, hook decisions, and raw evidence), while `yani-skill` had no cross-session or cross-host persistence/resume capability.

## Decision
We introduce a shared, versioned local persistence layer under `.yani/journal/` (`schema_version: 1`) governed by the following contracts:

### 1. Storage Layout & Schema (`schema_version: 1`)
All runtime artifacts live under `.yani/journal/` (gitignored via `.yani/`):
- `.yani/journal/.lock`: Cooperative OS-level lock file.
- `.yani/journal/index.json`: Atomic pointer & session catalog (`schema_version: 1`, `sessions: {<session_id>: {status, host, mode, pid, hostname, started_at, last_ts, last_seq, last_task, last_phase, next_scope, plan_hash, git_head, branch}}`).
- `.yani/journal/plan.json`: Atomic copy/snapshot of active `plan.json` (when managed via `save_plan.py`).
- `.yani/journal/<session_id>.jsonl`: Append-only event log (`{schema_version, seq, ts, session_id, event, critical, data, blob_sha256?}`).
- `.yani/journal/blobs/<sha256>.json`: Content-addressed payloads offloaded when serialized event size exceeds 3 KB.
- `.yani/journal/archive/`: Rotated closed/stale session `.jsonl` files.

### 2. Single Core Mirror & Cooperative OS-Level Locking
Both the autonomous engine (`yani_engine/core/journal.py`, thin async facade) and the lite plane (`skills/yani-skill/scripts/journal.py` and `claude-plugin/skills/yani-skill/scripts/journal.py`) share a single stdlib-only core (`yani_engine/core/_journal_core.py`, enforced byte-exact via three-way SHA-256 parity in `scripts/check_deps_parity.py`, `tests/test_adr_contracts.py`, and `scripts/build_claude_bundle.py --check`). Both planes MUST acquire an exclusive lock on `.yani/journal/.lock` before mutating `index.json`, `plan.json`, or appending to `<session_id>.jsonl`:
- **POSIX**: `fcntl.flock(fd, fcntl.LOCK_EX)`
- **Windows fallback**: `msvcrt.locking(fd, msvcrt.LK_LOCK, 1)`
- No split-brain lock files or RAM-only mutexes may substitute for `.yani/journal/.lock`.

### 3. Durability, Tail Sanitization & Ephemeral Hook Policy
- **No RAM Buffering in Hooks**: Each hook CLI invocation is an ephemeral Python process with no shared memory across turns. Buffering `allow` decisions in RAM until `post_turn` is explicitly forbidden.
- **Selective `fsync` Policy**:
  - **Critical events** (`deny`, `plan_created`, `checkpoint`, `pause`, `handoff`, `task_started`, `task_completed`, `task_failed`) and atomic pointer updates (`index.json`, `plan.json`, `blobs/<sha256>.json`): write to temporary file, `flush()`, `os.fsync(fd)`, `os.replace(tmp, target)`, and `os.fsync(dir_fd)`, cleaning up `.tmp` on exception.
  - **High-frequency `allow` events**: write directly via `os.write` loop in `O_APPEND` mode under `.lock` without `os.fsync()` (relying on OS page cache to avoid latency spikes).
- **Mid-Line Crash Tail Sanitization**: Before appending to `<session_id>.jsonl`, the writer checks the trailing byte under `.lock`. If the file is non-empty and does not end with `\n`, the truncated partial tail is truncated back to the last `\n` and the next event records `recovered_truncated_bytes` so subsequent appends never concatenate onto a corrupt line. Creating a new critical `.jsonl` also executes `_fsync_dir` on `.yani/journal/`.
- **Monotonic `seq` & `PIPE_BUF` Bound**: Every append assigns a strictly monotonic `seq` per session and offloads payloads > 3 KB to `blobs/<sha256>.json` so each JSONL line remains safely below `PIPE_BUF` (4 KB).
- **Index Recovery**: `read_events` ignores a malformed/truncated trailing line. If `index.json` is missing, 0 bytes, or corrupt JSON, `rebuild_index()` reconstructs it deterministically by scanning `<session_id>.jsonl`.

### 4. Authority & Reconciliation with `ADR-001`
- **`memory.md` remains the Single Source of Truth (SSOT)** for the Task Registry in the autonomous engine (`ADR-001`).
- `.yani/journal/` is an auditable execution trace and cross-host handoff layer; it does not replace `memory.md`.
- On `resume`, both `resume_handler.py` (engine) and `resume_session.py` (lite) reconcile journal state against `memory.md` (if present) and live Git state (`git rev-parse HEAD`, current branch, `git status --porcelain`), surfacing explicit `git_drift` and `dirty_files` vs `tasks[*].files_touched`.
- **Fail-Closed `git_drift` & Journal I/O Gate**: When branch or `HEAD` drift is detected, `resume_session.py` returns `"action": "hold"`, `"requires_confirmation": true`, and exits `2` unless `--force` is passed after human confirmation; `resume_handler.py` aborts headless resumes (`return None`) on either `git_drift` or unreadable `.yani/journal/` I/O errors unless `--force` is passed via strict `argparse` flag parsing (rejecting positional `--force` after `--`), and prompts for confirmation in verbose mode.

### 5. Liveness Detection (`active` vs `interrupted`)
A session is NEVER marked `interrupted` solely because `last_ts` is old (which breaks paused or long-running concurrent sessions):
- Sessions with `status` in `{"completed", "paused", "interrupted"}` retain their explicit state.
- For `status == "active"`, `detect_session_status(entry)` compares `entry["hostname"]` with `socket.gethostname()`. If local and `pid > 0`, it probes `os.kill(pid, 0)` on POSIX (or `OpenProcess` on Windows): if the process is dead, the session is classified as `interrupted`. Even when the local PID is alive (PID reuse guard), `last_ts` older than `journal_heartbeat_seconds` (default `900`, exceeding the `600s` LLM rate-limit backoff cap; `AgentRunner._send_message_with_backoff` emits `heartbeat` events before sleeping) classifies the session as `interrupted`. For cross-host or missing-PID entries, `last_ts` older than `journal_heartbeat_seconds` (`900`) likewise classifies the session as `interrupted`.

### 6. Security & Secret Redaction
- **Pre-Disk Redaction**: All event `data` and `blobs/` payloads pass through recursive `redact_secrets()` before serialization, scrubbing `GEMINI_API_KEY`, `ANTHROPIC_API_KEY`, `AIza...`, `sk-ant-...`, `Bearer ...`, `*_API_KEY=...`, `*_SECRET=...`, and URL `user:pass@` credentials.
- **Strict Permissions**: `.yani/journal/` and subdirectories are created with `0o700`; journal files, locks, indexes, `.yani/journal/plan.json`, and blobs are created/chmodded to `0o600`. The workspace `plan.json` written by `save_plan.py` uses `0o644` so repository tools and non-privileged readers can inspect it.

### 7. Retention & Reference-Aware Blob Cap
- Only `completed` sessions and ephemeral `S-hook-*.jsonl` logs older than `journal_retention_days` (default `30`) are rotated to `.yani/journal/archive/` (`interrupted`, `paused`, and `active` sessions are never archived by retention).
- Total size of `.yani/journal/blobs/` is bounded by an LRU cap (`journal_max_blob_mb`, default `50 MB`), protecting all blobs referenced by unarchived `.jsonl` logs via `referenced_blobs()` (cached by `(mtime_ns, size)` in `.blob_refs_cache.json`) and evicting oldest unreferenced blobs first; if all remaining blobs are protected above cap, `evict_blobs_lru` emits a `stderr` soft-cap warning.

### 8. Best-Effort Non-Blocking Observability in Hooks
Hook journaling is strictly **best-effort** and **non-blocking** (`journal_lock(..., nonblocking=True)` via `LOCK_NB`/`LK_NBLCK`): any lock contention (`BlockingIOError`), `OSError`, `ENOSPC`, or serialization error is logged to `stderr` and MUST NEVER stall or alter fail-closed `allow`/`deny` decisions in `hook_bridge.py` (`ADR-002`) or crash the autonomous engine.

## Consequences
- Both engine (`yani pause` / `yani resume` / `SIGTERM`) and lite (`save_plan.py` / `resume_session.py` / `hook_bridge.py`) share a single durable protocol across `agy`, Gemini CLI, and Claude Code.
- Zero external dependencies are added to `skills/yani-skill/scripts/` (stdlib-only).
