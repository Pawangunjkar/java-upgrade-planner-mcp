"""
Phase 1 tests: JobManager lifecycle, process-tree cancel, timeout, queueing, and restart recovery.

Author: Pawan Gunjkar (pawangunjkar@gmail.com)
"""

from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from java_upgrade_planner_mcp.context import Settings, UpgradeContext  # noqa: E402
from java_upgrade_planner_mcp.jobs import JobManager, JobRecord, read_log_tail  # noqa: E402


def _make_mgr(tmp_path: Path, *, max_jobs: int = 1, timeout: int = 30) -> tuple[UpgradeContext, JobManager]:
    settings = Settings(
        allowed_roots=(tmp_path.resolve(),),
        work_dir=(tmp_path / "work").resolve(),
        report_dir=(tmp_path / "reports").resolve(),
        max_jobs=max_jobs,
        build_timeout=timeout,
    )
    ctx = UpgradeContext(settings=settings)
    mgr = JobManager(ctx)
    ctx.job_manager = mgr
    return ctx, mgr


def _wait_for_status(mgr: JobManager, job_id: str, targets: set[str], timeout_s: float = 10.0) -> JobRecord:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        rec = mgr.get(job_id)
        if rec and rec.status in targets:
            return rec
        time.sleep(0.05)
    rec = mgr.get(job_id)
    raise AssertionError(f"Job {job_id} did not reach {targets}; last status={rec.status if rec else None}")


def test_job_start_status_and_completion(tmp_path: Path):
    _, mgr = _make_mgr(tmp_path)

    def runner(rec: JobRecord, jm: JobManager) -> None:
        rc = jm.run_subprocess_for_job(
            rec.job_id,
            [sys.executable, "-c", "print('hello from job'); print('password=secret123')"],
            cwd=tmp_path,
            env=os.environ.copy(),
        )
        rec.returncode = rc
        rec.summary = "done"

    rec = mgr.submit(
        kind="dry_run",
        repo_path=str(tmp_path),
        workcopy_dir=str(tmp_path),
        command="python test",
        runner=runner,
    )
    done = _wait_for_status(mgr, rec.job_id, {"succeeded", "failed"})
    assert done.status == "succeeded"
    assert done.returncode == 0
    tail = read_log_tail(Path(done.log_path), tail=10)
    assert any("hello from job" in ln for ln in tail)
    assert all("secret123" not in ln for ln in tail)


def test_job_cancel_kills_process_tree(tmp_path: Path):
    _, mgr = _make_mgr(tmp_path)
    pid_file = tmp_path / "child.pid"
    script = (
        "import subprocess, sys, time; "
        f"p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)']); "
        f"f = open({str(pid_file)!r}, 'w'); f.write(str(p.pid)); f.close(); "
        "time.sleep(60)"
    )

    def runner(rec: JobRecord, jm: JobManager) -> None:
        rec.returncode = jm.run_subprocess_for_job(
            rec.job_id,
            [sys.executable, "-c", script],
            cwd=tmp_path,
            env=os.environ.copy(),
        )

    rec = mgr.submit(
        kind="verify",
        repo_path=str(tmp_path),
        workcopy_dir=str(tmp_path),
        command="python sleep tree",
        runner=runner,
    )

    deadline = time.monotonic() + 5.0
    child_pid = None
    while time.monotonic() < deadline:
        if pid_file.exists():
            txt = pid_file.read_text(encoding="utf-8").strip()
            if txt.isdigit():
                child_pid = int(txt)
                break
        time.sleep(0.05)
    assert child_pid is not None, "Child process did not write PID file in time"

    mgr.cancel(rec.job_id)
    done = _wait_for_status(mgr, rec.job_id, {"cancelled"}, timeout_s=8.0)
    assert done.status == "cancelled"

    # Verify the grandchild process was also terminated
    time.sleep(0.3)
    if os.name == "nt":
        probe = os.popen(f'tasklist /FI "PID eq {child_pid}" /NH').read()
        assert str(child_pid) not in probe
    else:
        alive = True
        try:
            os.kill(child_pid, 0)
        except OSError:
            alive = False
        assert not alive


def test_job_timeout(tmp_path: Path):
    _, mgr = _make_mgr(tmp_path, timeout=1)

    def runner(rec: JobRecord, jm: JobManager) -> None:
        rec.returncode = jm.run_subprocess_for_job(
            rec.job_id,
            [sys.executable, "-c", "import time; print('starting', flush=True); time.sleep(10)"],
            cwd=tmp_path,
            env=os.environ.copy(),
            timeout=1,
        )

    rec = mgr.submit(
        kind="verify",
        repo_path=str(tmp_path),
        workcopy_dir=str(tmp_path),
        command="python timeout",
        runner=runner,
    )
    done = _wait_for_status(mgr, rec.job_id, {"timed_out", "failed"}, timeout_s=8.0)
    assert done.status == "timed_out"
    assert "starting" in read_log_tail(Path(done.log_path), tail=40)


def test_job_queueing_at_max_jobs_1(tmp_path: Path):
    _, mgr = _make_mgr(tmp_path, max_jobs=1)
    order: list[str] = []

    def slow_runner(rec: JobRecord, jm: JobManager) -> None:
        order.append(f"start:{rec.job_id}")
        rec.returncode = jm.run_subprocess_for_job(
            rec.job_id,
            [sys.executable, "-c", "import time; time.sleep(0.4)"],
            cwd=tmp_path,
            env=os.environ.copy(),
        )
        order.append(f"end:{rec.job_id}")

    j1 = mgr.submit(kind="dry_run", repo_path=str(tmp_path), workcopy_dir=str(tmp_path), command="1", runner=slow_runner)
    j2 = mgr.submit(kind="dry_run", repo_path=str(tmp_path), workcopy_dir=str(tmp_path), command="2", runner=slow_runner)

    # While j1 is running, j2 must remain queued
    assert mgr.get(j2.job_id).status == "queued"

    _wait_for_status(mgr, j1.job_id, {"succeeded"}, timeout_s=8.0)
    _wait_for_status(mgr, j2.job_id, {"succeeded"}, timeout_s=8.0)
    assert order == [f"start:{j1.job_id}", f"end:{j1.job_id}", f"start:{j2.job_id}", f"end:{j2.job_id}"]


def test_jobs_marked_lost_after_restart(tmp_path: Path):
    ctx, mgr = _make_mgr(tmp_path)
    ctx.settings.work_dir.mkdir(parents=True, exist_ok=True)
    stale = [
        {
            "job_id": "20261208-120000-dead",
            "kind": "verify",
            "repo_path": str(tmp_path),
            "workcopy_dir": str(tmp_path / "work" / "20261208-120000-dead"),
            "command": "mvn test",
            "status": "running",
            "created_utc": "2026-12-08T12:00:00Z",
        }
    ]
    mgr.jobs_file.write_text(json.dumps(stale), encoding="utf-8")

    restarted = JobManager(ctx)
    rec = restarted.get("20261208-120000-dead")
    assert rec is not None
    assert rec.status == "lost"
    assert "restarted" in rec.error.lower()
