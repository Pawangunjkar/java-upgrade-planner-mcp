"""
Background job manager for Maven dry-run, verify, and recipe-fetch jobs.

Author: Pawan Gunjkar (pawangunjkar@gmail.com)

Executes jobs asynchronously in worker threads with concurrency queueing,
timeout enforcement, whole-process-tree cancellation, and JSON persistence.
"""

from __future__ import annotations

import json
import os
import shutil
import signal
import subprocess
import threading
import time
import uuid
from collections import deque
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable, Optional

from java_upgrade_planner_mcp.redact import redact_text
from java_upgrade_planner_mcp.safety import SafetyError

if TYPE_CHECKING:
    from java_upgrade_planner_mcp.context import UpgradeContext

VALID_KINDS = frozenset({"dry_run", "verify", "fetch"})
TERMINAL_STATUSES = frozenset({"succeeded", "failed", "cancelled", "timed_out", "lost"})


def _utc_now_iso() -> str:
    return datetime.now(tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def make_job_id() -> str:
    ts = datetime.now(tz=timezone.utc).strftime("%Y%m%d-%H%M%S")
    return f"{ts}-{uuid.uuid4().hex[:4]}"


@dataclass
class JobRecord:
    job_id: str
    kind: str  # "dry_run" | "verify" | "fetch"
    repo_path: str
    workcopy_dir: str
    command: str
    status: str = "queued"  # queued | running | succeeded | failed | cancelled | timed_out | lost
    created_utc: str = field(default_factory=_utc_now_iso)
    started_utc: str = ""
    ended_utc: str = ""
    log_path: str = ""
    patch_path: str = ""
    returncode: Optional[int] = None
    error: str = ""
    summary: str = ""
    result: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "JobRecord":
        return cls(
            job_id=str(data.get("job_id", "")),
            kind=str(data.get("kind", "verify")),
            repo_path=str(data.get("repo_path", "")),
            workcopy_dir=str(data.get("workcopy_dir", "")),
            command=str(data.get("command", "")),
            status=str(data.get("status", "lost")),
            created_utc=str(data.get("created_utc", "")),
            started_utc=str(data.get("started_utc", "")),
            ended_utc=str(data.get("ended_utc", "")),
            log_path=str(data.get("log_path", "")),
            patch_path=str(data.get("patch_path", "")),
            returncode=data.get("returncode"),
            error=str(data.get("error", "")),
            summary=str(data.get("summary", "")),
            result=dict(data.get("result") or {}),
        )


def kill_process_tree(proc: subprocess.Popen[Any]) -> None:
    """Terminate `proc` and all of its child processes on Windows or POSIX."""
    if proc.poll() is not None:
        return
    pid = proc.pid
    if os.name == "nt":
        try:
            subprocess.run(
                ["taskkill", "/T", "/F", "/PID", str(pid)],
                capture_output=True,
                timeout=15,
                check=False,
            )
        except OSError:
            try:
                proc.kill()
            except OSError:
                pass
    else:
        try:
            os.killpg(pid, signal.SIGKILL)
        except OSError:
            try:
                proc.kill()
            except OSError:
                pass


def read_log_tail(log_path: Path, tail: int = 40) -> list[str]:
    """Return the last `tail` lines from a job log file."""
    if not log_path.exists():
        return []
    lines = log_path.read_text(encoding="utf-8", errors="replace").splitlines()
    if tail <= 0:
        return []
    return lines[-tail:]


class JobManager:
    """Thread-safe queue and process manager for background upgrade jobs."""

    def __init__(self, ctx: "UpgradeContext") -> None:
        self.ctx = ctx
        self._lock = threading.RLock()
        self._jobs: dict[str, JobRecord] = {}
        self._queue: deque[str] = deque()
        self._runners: dict[str, Callable[[JobRecord, "JobManager"], None]] = {}
        self._active_procs: dict[str, subprocess.Popen[Any]] = {}
        self._cancel_events: dict[str, threading.Event] = {}
        self._timeout_events: dict[str, threading.Event] = {}
        self._running_count = 0
        self._load_persisted()

    @property
    def jobs_file(self) -> Path:
        return self.ctx.settings.work_dir / "jobs.json"

    def _load_persisted(self) -> None:
        if not self.jobs_file.exists():
            return
        try:
            raw = json.loads(self.jobs_file.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return
        changed = False
        for item in raw if isinstance(raw, list) else []:
            if not isinstance(item, dict) or not item.get("job_id"):
                continue
            rec = JobRecord.from_dict(item)
            if rec.status in ("queued", "running"):
                rec.status = "lost"
                rec.ended_utc = rec.ended_utc or _utc_now_iso()
                rec.error = rec.error or "Server restarted while job was in progress."
                changed = True
            self._jobs[rec.job_id] = rec
        if changed:
            self._save_persisted()

    def _save_persisted(self) -> None:
        try:
            self.ctx.settings.work_dir.mkdir(parents=True, exist_ok=True)
            ordered = sorted(self._jobs.values(), key=lambda j: j.created_utc)
            payload = [j.to_dict() for j in ordered[-100:]]
            tmp = self.jobs_file.with_suffix(".json.tmp")
            tmp.write_text(json.dumps(payload, indent=2), encoding="utf-8")
            tmp.replace(self.jobs_file)
        except OSError:
            pass

    def submit(
        self,
        *,
        kind: str,
        repo_path: str,
        workcopy_dir: str,
        command: str,
        runner: Callable[[JobRecord, "JobManager"], None],
        job_id: Optional[str] = None,
        log_path: Optional[Path] = None,
        patch_path: str = "",
        summary: str = "",
    ) -> JobRecord:
        """Queue a new background job and start it immediately if a worker slot is free."""
        if kind not in VALID_KINDS:
            raise SafetyError(f"❌ Unknown job kind {kind!r}.")

        jid = job_id or make_job_id()
        work_dir = self.ctx.settings.work_dir
        work_dir.mkdir(parents=True, exist_ok=True)
        resolved_log = log_path or (work_dir / jid / "job.log")
        resolved_log.parent.mkdir(parents=True, exist_ok=True)

        rec = JobRecord(
            job_id=jid,
            kind=kind,
            repo_path=repo_path,
            workcopy_dir=workcopy_dir,
            command=redact_text(command),
            status="queued",
            log_path=str(resolved_log),
            patch_path=patch_path,
            summary=summary,
        )

        with self._lock:
            self._jobs[jid] = rec
            self._runners[jid] = runner
            self._cancel_events[jid] = threading.Event()
            self._timeout_events[jid] = threading.Event()
            self._queue.append(jid)
            self._save_persisted()
            self._dispatch_locked()
        return rec

    def _dispatch_locked(self) -> None:
        max_jobs = max(1, int(self.ctx.settings.max_jobs))
        while self._running_count < max_jobs and self._queue:
            jid = self._queue.popleft()
            rec = self._jobs.get(jid)
            runner = self._runners.get(jid)
            if rec is None or runner is None or rec.status == "cancelled":
                continue
            rec.status = "running"
            rec.started_utc = _utc_now_iso()
            self._running_count += 1
            self._save_persisted()
            t = threading.Thread(target=self._run_worker, args=(jid, runner), daemon=True, name=f"job-{jid}")
            t.start()

    def _run_worker(self, jid: str, runner: Callable[[JobRecord, "JobManager"], None]) -> None:
        rec = self._jobs[jid]
        cancel_ev = self._cancel_events[jid]
        timeout_ev = self._timeout_events[jid]
        try:
            runner(rec, self)
            with self._lock:
                if cancel_ev.is_set():
                    rec.status = "cancelled"
                    rec.error = rec.error or "Cancelled by user."
                elif timeout_ev.is_set():
                    rec.status = "timed_out"
                    rec.error = rec.error or f"Timed out after {self.ctx.settings.build_timeout}s."
                elif rec.status == "running":
                    rec.status = "succeeded" if (rec.returncode in (None, 0)) else "failed"
        except Exception as exc:
            with self._lock:
                if cancel_ev.is_set():
                    rec.status = "cancelled"
                elif timeout_ev.is_set():
                    rec.status = "timed_out"
                else:
                    rec.status = "failed"
                    rec.error = f"{type(exc).__name__}: {exc}"
        finally:
            with self._lock:
                rec.ended_utc = rec.ended_utc or _utc_now_iso()
                self._active_procs.pop(jid, None)
                self._runners.pop(jid, None)
                self._running_count = max(0, self._running_count - 1)
                self._save_persisted()
                self._dispatch_locked()

    def is_cancelled(self, job_id: str) -> bool:
        ev = self._cancel_events.get(job_id)
        return bool(ev and ev.is_set())

    def is_timed_out(self, job_id: str) -> bool:
        ev = self._timeout_events.get(job_id)
        return bool(ev and ev.is_set())

    def run_subprocess_for_job(
        self,
        job_id: str,
        args: list[str],
        cwd: Path,
        env: dict[str, str],
        *,
        timeout: Optional[int] = None,
        append_log: bool = True,
    ) -> int:
        """Spawn a subprocess attached to `job_id`, streaming output to its log with tree kill on cancel/timeout."""
        rec = self._jobs[job_id]
        log_file = Path(rec.log_path)
        log_file.parent.mkdir(parents=True, exist_ok=True)
        mode = "a" if append_log else "w"
        limit_sec = max(1, int(timeout if timeout is not None else self.ctx.settings.build_timeout))

        popen_kwargs: dict[str, Any] = {
            "cwd": str(cwd),
            "stdin": subprocess.DEVNULL,
            "stdout": subprocess.PIPE,
            "stderr": subprocess.STDOUT,
            "env": env,
            "shell": False,
        }
        if os.name == "nt":
            popen_kwargs["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP
        else:
            popen_kwargs["start_new_session"] = True

        resolved_args = list(args)
        exe_raw = resolved_args[0]
        if not Path(exe_raw).is_absolute() and os.sep not in exe_raw and "/" not in exe_raw:
            found_exe = shutil.which(exe_raw)
            if not found_exe and exe_raw.lower() == "mvn":
                found_exe = shutil.which("mvn.cmd")
            if found_exe:
                resolved_args[0] = found_exe

        proc = subprocess.Popen(resolved_args, **popen_kwargs)
        with self._lock:
            if self.is_cancelled(job_id):
                kill_process_tree(proc)
                return 130
            self._active_procs[job_id] = proc

        deadline = time.monotonic() + limit_sec

        def _watchdog() -> None:
            while proc.poll() is None:
                if self.is_cancelled(job_id):
                    kill_process_tree(proc)
                    return
                if time.monotonic() >= deadline:
                    ev = self._timeout_events.get(job_id)
                    if ev:
                        ev.set()
                    kill_process_tree(proc)
                    return
                time.sleep(0.1)

        watcher = threading.Thread(target=_watchdog, daemon=True, name=f"watch-{job_id}")
        watcher.start()

        try:
            with log_file.open(mode, encoding="utf-8", errors="replace") as lf:
                if proc.stdout is not None:
                    while True:
                        raw_line = proc.stdout.readline()
                        if not raw_line:
                            break
                        text_line = raw_line.decode("utf-8", errors="replace")
                        lf.write(redact_text(text_line.rstrip("\r\n")) + "\n")
                        lf.flush()
            rc = proc.wait()
        finally:
            watcher.join(timeout=2)
            with self._lock:
                self._active_procs.pop(job_id, None)

        return rc

    def cancel(self, job_id: str) -> Optional[JobRecord]:
        """Cancel a queued or running job and kill its subprocess tree."""
        with self._lock:
            rec = self._jobs.get(job_id)
            if rec is None:
                return None
            if rec.status in TERMINAL_STATUSES:
                return rec
            ev = self._cancel_events.get(job_id)
            if ev:
                ev.set()
            if rec.status == "queued":
                try:
                    self._queue.remove(job_id)
                except ValueError:
                    pass
                rec.status = "cancelled"
                rec.ended_utc = _utc_now_iso()
                rec.error = "Cancelled while queued."
                self._save_persisted()
                return rec
            proc = self._active_procs.get(job_id)
        if proc is not None:
            kill_process_tree(proc)
        return rec

    def get(self, job_id: str) -> Optional[JobRecord]:
        with self._lock:
            return self._jobs.get(job_id)

    def list_jobs(self) -> list[JobRecord]:
        with self._lock:
            return sorted(self._jobs.values(), key=lambda j: j.created_utc, reverse=True)
