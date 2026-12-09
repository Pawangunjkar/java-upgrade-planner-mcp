"""
Category 5 MCP tools: background job status polling and process-tree cancellation.

Author: Pawan Gunjkar (pawangunjkar@gmail.com)
"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

import anyio
from mcp.types import ToolAnnotations

from java_upgrade_planner_mcp.hints import call, clip
from java_upgrade_planner_mcp.jobs import read_log_tail
from java_upgrade_planner_mcp.rewrite_tools import _format_dryrun_summary
from java_upgrade_planner_mcp.safety import SafetyError, _clamp, _guarded

if TYPE_CHECKING:
    from mcp.server.fastmcp import FastMCP
    from java_upgrade_planner_mcp.context import UpgradeContext

_READ_ONLY = ToolAnnotations(
    readOnlyHint=True,
    destructiveHint=False,
    idempotentHint=True,
    openWorldHint=False,
)
_CANCEL_ANNOTATIONS = ToolAnnotations(
    readOnlyHint=False,
    destructiveHint=False,
    idempotentHint=True,
    openWorldHint=False,
)


def _format_verify_summary(rec) -> str:
    try:
        from java_upgrade_planner_mcp.verify_tools import format_verify_job_result  # type: ignore
        return format_verify_job_result(rec)
    except ImportError:
        return rec.summary or f"Job {rec.job_id} status={rec.status}"


def register_job_tools(mcp: "FastMCP", ctx: "UpgradeContext") -> None:
    """Register `upgrade_job_status` and `upgrade_cancel_job`."""

    @mcp.tool(annotations=_READ_ONLY)
    @_guarded
    async def upgrade_job_status(job_id: str = "", tail: int = 40) -> str:
        """Check status, trailing log lines, and parsed results for a background job, or list all jobs.

        Background jobs do not survive a server restart; interrupted jobs are marked `lost`.

        Args:
            job_id: Optional job ID. Omit to list recent jobs.
            tail: Number of trailing log lines to show (0..200, default 40).
        """
        def _work() -> str:
            if ctx.job_manager is None:
                raise SafetyError("❌ JobManager not initialized.")

            jid = job_id.strip()
            if not jid:
                jobs = ctx.job_manager.list_jobs()
                if not jobs:
                    return f"ℹ️ No background jobs recorded yet.\n\nNext\n  1. {call('upgrade_scan_project', repo_path=None)}"
                lines = [
                    f"⏳ Background jobs ({len(jobs)} total)",
                    "",
                    f"{'Job ID':<22} {'Kind':<8} {'Status':<10} {'Created (UTC)':<21} Summary",
                ]
                for j in jobs[:25]:
                    lines.append(
                        f"  {j.job_id:<20} {j.kind:<8} {j.status:<10} {j.created_utc:<21} {clip(j.summary or j.error or '-', 50)}"
                    )
                lines.extend(["", "Next", f"  1. {call('upgrade_job_status', job_id=jobs[0].job_id)}"])
                return "\n".join(lines)

            rec = ctx.job_manager.get(jid)
            if rec is None:
                raise SafetyError(f"❌ Unknown job_id {job_id!r}.")

            icon = {
                "queued": "⏳",
                "running": "⏳",
                "succeeded": "✅",
                "failed": "❌",
                "cancelled": "⚠️",
                "timed_out": "❌",
                "lost": "⚠️",
            }.get(rec.status, "ℹ️")

            lines = [
                f"{icon} Job {rec.job_id} — {rec.kind} ({rec.status})",
                f"  • Repo:      {rec.repo_path}",
                f"  • Work copy: {rec.workcopy_dir}",
                f"  • Created:   {rec.created_utc}" + (f" | Started: {rec.started_utc}" if rec.started_utc else "") + (f" | Ended: {rec.ended_utc}" if rec.ended_utc else ""),
                f"  • Command:   {clip(rec.command, 140)}",
            ]
            if rec.error:
                lines.append(f"  • Error:     {rec.error}")

            tail_n = _clamp(tail, 0, 200, 40)
            if tail_n > 0 and rec.log_path:
                tail_lines = read_log_tail(Path(rec.log_path), tail=tail_n)
                if tail_lines:
                    lines.extend(["", f"Last {len(tail_lines)} log lines:"])
                    lines.extend(f"  {ln}" for ln in tail_lines)

            if rec.status in ("succeeded", "failed") and rec.result:
                lines.append("")
                if rec.kind == "dry_run":
                    lines.append(_format_dryrun_summary(rec))
                elif rec.kind == "verify":
                    lines.append(_format_verify_summary(rec))
            elif rec.status in ("queued", "running"):
                lines.extend(["", "Next", f"  1. {call('upgrade_job_status', job_id=rec.job_id)}"])
            else:
                lines.extend(["", "Next", f"  1. {call('upgrade_job_status')}"])
            return "\n".join(lines)

        return await anyio.to_thread.run_sync(_work)

    @mcp.tool(annotations=_CANCEL_ANNOTATIONS)
    @_guarded
    async def upgrade_cancel_job(job_id: str) -> str:
        """Cancel a queued or running background job and kill its entire subprocess tree.

        Args:
            job_id: Job ID to cancel.
        """
        def _work() -> str:
            if ctx.job_manager is None:
                raise SafetyError("❌ JobManager not initialized.")
            rec = ctx.job_manager.cancel(job_id.strip())
            if rec is None:
                raise SafetyError(f"❌ Unknown job_id {job_id!r}.")
            return (
                f"⚠️ Job {rec.job_id} status is now `{rec.status}`.\n\n"
                f"Next\n  1. {call('upgrade_job_status', job_id=rec.job_id)}"
            )

        return await anyio.to_thread.run_sync(_work)
