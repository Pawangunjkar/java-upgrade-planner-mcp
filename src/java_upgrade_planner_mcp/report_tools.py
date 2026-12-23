"""
Category 6 MCP tool: Markdown upgrade report generator (`upgrade_report`).

Author: Pawan Gunjkar (pawangunjkar@gmail.com)
"""

from __future__ import annotations

import re
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Optional

import anyio
from mcp.types import ToolAnnotations

from java_upgrade_planner_mcp.estimate import estimate_from_scan
from java_upgrade_planner_mcp.hints import call, plural
from java_upgrade_planner_mcp.planner import build_upgrade_plan
from java_upgrade_planner_mcp.redact import redact_text
from java_upgrade_planner_mcp.rules import get_rule
from java_upgrade_planner_mcp.safety import SafetyError, _guarded, resolve_allowed
from java_upgrade_planner_mcp.scanner import scan_project

if TYPE_CHECKING:
    from mcp.server.fastmcp import FastMCP
    from java_upgrade_planner_mcp.context import UpgradeContext
    from java_upgrade_planner_mcp.jobs import JobRecord

_REPORT_ANNOTATIONS = ToolAnnotations(
    readOnlyHint=False,
    destructiveHint=False,
    idempotentHint=False,
    openWorldHint=False,
)


def _slugify(text: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", (text or "upgrade").lower()).strip("-")
    return s[:48] or "upgrade"


def _find_latest_job(ctx: "UpgradeContext", repo_str: str, kind: str, job_id: str = "") -> Optional["JobRecord"]:
    if ctx.job_manager is None:
        return None
    if job_id and kind == "verify":
        rec = ctx.job_manager.get(job_id)
        if rec is None:
            raise SafetyError(f"❌ Unknown job_id {job_id!r}.")
        return rec
    for j in ctx.job_manager.list_jobs():
        if j.kind == kind and j.repo_path == repo_str and j.status in ("succeeded", "failed"):
            return j
    return None


def register_report_tools(mcp: "FastMCP", ctx: "UpgradeContext") -> None:
    """Register `upgrade_report`."""

    @mcp.tool(annotations=_REPORT_ANNOTATIONS)
    @_guarded
    async def upgrade_report(
        repo_path: str,
        job_id: str = "",
        title: str = "",
        save: bool = False,
    ) -> str:
        """Render a complete Markdown upgrade plan with scan findings, effort, dry-run diff, and verify results.

        Optionally writes the Markdown report under `UPGRADE_REPORT_DIR` when `save=True`.

        Args:
            repo_path: Path to the repository root inside UPGRADE_ALLOWED_ROOTS.
            job_id: Optional `verify` (or `dry_run`) job ID to include in the report.
            title: Optional custom report heading.
            save: When True, save the report to `UPGRADE_REPORT_DIR/<UTC>-<slug>.md`.
        """
        def _work() -> str:
            repo_root = resolve_allowed(repo_path, ctx.settings.allowed_roots)
            repo_str = str(repo_root)

            scan = ctx.last_scans.get(repo_str)
            if scan is None:
                scan = scan_project(repo_root, ctx, target_java=21, target_boot="3.4")
                ctx.last_scans[repo_str] = scan

            verify_job = _find_latest_job(ctx, repo_str, "verify", job_id.strip())
            if verify_job and verify_job.kind == "dry_run":
                dry_job = verify_job
                verify_job = _find_latest_job(ctx, repo_str, "verify")
            else:
                dry_job = _find_latest_job(ctx, repo_str, "dry_run")

            est = estimate_from_scan(
                scan,
                ctx,
                verify_job=(verify_job if verify_job and verify_job.kind == "verify" else None),
            )
            plan = ctx.last_plans.get(repo_str) or build_upgrade_plan(scan, ctx, estimate=est)
            proj = scan.project
            heading = title.strip() or f"Java Upgrade Plan — {proj.name}"

            md: list[str] = [
                f"# {heading}",
                "",
                "## Current State",
                f"- **Repository:** `{proj.name}` (`{proj.build_tool}`, {plural(len(proj.modules), 'module')})",
                f"- **Java:** `{proj.java_version}` ({proj.java_evidence or 'not declared'})",
                f"- **Spring Boot:** `{proj.boot_version or 'none'}`" + (f" ({proj.boot_evidence})" if proj.boot_evidence else ""),
                f"- **Spring Cloud:** `{proj.spring_cloud_version or 'none'}`",
                f"- **Container:** {proj.container_info}",
                f"- **Test stack:** {proj.test_stack}",
                "",
                "## Targets",
                f"- **Java LTS:** `{scan.target_java}`",
                f"- **Spring Boot:** `{scan.target_boot or 'unchanged'}`",
                f"- **Jakarta EE:** `{'yes' if scan.target_jakarta else 'no'}`",
                "",
                "## Effort Table",
                "",
                "| Module | Size | Points | Test Factor | Top Drivers |",
                "| --- | --- | ---: | ---: | --- |",
            ]
            for me in est.modules:
                if me.not_enough_data:
                    md.append(f"| `{me.module}` | N/A | - | - | not enough data (0 readable sources) |")
                else:
                    drv = ", ".join(f"`{d.rule_id}` ({d.hits})" for d in me.drivers) or "-"
                    md.append(f"| `{me.module}` | {me.bucket} | {me.points:.1f} | {me.test_confidence_factor:.2f}x | {drv} |")
            md.append(f"| **Total** | **{est.total_bucket}** | **{est.total_points:.1f}** | - | *Planning estimate, not a quote* |")

            if scan.unchecked:
                md.extend(["", "## Not Checked", ""])
                md.extend(f"- {u}" for u in scan.unchecked)

            md.extend(["", "## Plan", ""])
            for st in plan.steps:
                rec_str = ", ".join(f"`{r}`" for r in st.recipes) if st.recipes else "manual"
                md.append(f"### Step {st.number}: {st.title}")
                md.append(f"- **Goal:** {st.goal}")
                md.append(f"- **Modules:** {', '.join(f'`{m}`' for m in st.modules)}")
                md.append(f"- **Recipes:** {rec_str}")
                if st.manual_rules:
                    md.append("- **Rules:** " + ", ".join(f"`{rid}` ({cnt})" for rid, cnt in st.manual_rules))
                md.append(f"- **Check:** {st.verify_check}")
                md.append("")

            md.extend(["## Dry-Run Summary", ""])
            if dry_job and dry_job.result:
                dres = dry_job.result
                if dres.get("succeeded"):
                    dfiles = dres.get("files", [])
                    md.append(f"- **Job:** `{dry_job.job_id}` — {plural(len(dfiles), 'file')} would change")
                    for df in dfiles[:20]:
                        md.append(f"  - `{df['path']}` ({df['status']}, +{df['added']} -{df['deleted']})")
                else:
                    md.append(f"- **Job:** `{dry_job.job_id}` failed — {dres.get('likely_cause', dry_job.error)}")
            else:
                md.append("- OpenRewrite recipes are switched off." if ctx.settings.disable_recipes else "- No OpenRewrite dry-run job recorded yet.")

            md.extend(["", "## Verify Results", ""])
            if verify_job and verify_job.result:
                vres = verify_job.result
                ts = vres.get("test_summary", {})
                md.append(f"- **Job:** `{verify_job.job_id}` ({vres.get('jdk_used', 'JDK')})")
                md.append(
                    f"- **Tests:** {ts.get('total_tests', 0)} total "
                    f"({ts.get('passed', 0)} passed, {ts.get('failures', 0)} failed, {ts.get('errors', 0)} errors)"
                )
                md.append("")
                md.append("| Module | Compile | Tests (P/F/E/S) | Error Rules |")
                md.append("| --- | --- | --- | --- |")
                for mr in vres.get("module_table", []):
                    er = ", ".join(mr.get("error_rules", [])) or "-"
                    md.append(
                        f"| `{mr['module']}` | {mr['compile_status']} | "
                        f"{mr['passed']}/{mr['failures']}/{mr['errors']}/{mr['skipped']} | {er} |"
                    )
            else:
                md.append("- No `upgrade_verify` job recorded yet.")

            md.extend(["", "## Remaining Work by Rule", ""])
            by_rule: dict[str, list] = {}
            for f in scan.findings:
                by_rule.setdefault(f.rule_id, []).append(f)
            for rid, flist in sorted(by_rule.items()):
                r_obj = get_rule(rid)
                title_r = r_obj.title if r_obj else flist[0].title
                auto = ", ".join(r_obj.automated_by) if (r_obj and r_obj.automated_by and not ctx.settings.disable_recipes) else "manual"
                md.append(f"- **`{rid}`** ({flist[0].severity}, {plural(len(flist), 'hit')}): {title_r} — *{auto}*")

            md.extend(["", "## Open Questions", ""])
            beh_rules = sorted({f.rule_id for f in scan.findings if f.severity == "behaviour"})
            if beh_rules:
                for rid in beh_rules:
                    r_obj = get_rule(rid)
                    if r_obj:
                        md.append(f"- **`{rid}` ({r_obj.title}):** {r_obj.explanation} Decision needed: confirm {r_obj.fix}")
            else:
                md.append("- None identified.")

            report_text = redact_text("\n".join(md))

            if save:
                out_dir = ctx.settings.report_dir
                out_dir.mkdir(parents=True, exist_ok=True)
                stamp = datetime.now(tz=timezone.utc).strftime("%Y%m%d-%H%M%SZ")
                out_file = out_dir / f"{stamp}-{_slugify(proj.name)}.md"
                out_file.write_text(report_text + "\n", encoding="utf-8")
                return (
                    f"✅ Saved upgrade report to {out_file}\n\n"
                    f"{report_text}\n\n"
                    f"Next\n  1. {call('upgrade_plan', repo_path=repo_str, target_java=scan.target_java, target_boot=scan.target_boot)}"
                )

            return (
                f"{report_text}\n\n"
                f"Next\n  1. {call('upgrade_report', repo_path=repo_str, save=True)}"
            )

        return await anyio.to_thread.run_sync(_work)
