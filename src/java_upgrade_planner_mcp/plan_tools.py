"""
Category 2 MCP tools: calibrated effort estimation and ordered migration planning.

Author: Pawan Gunjkar (pawangunjkar@gmail.com)
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import anyio
from mcp.types import ToolAnnotations

from java_upgrade_planner_mcp.estimate import estimate_from_scan
from java_upgrade_planner_mcp.hints import call, clip
from java_upgrade_planner_mcp.planner import build_upgrade_plan
from java_upgrade_planner_mcp.safety import SafetyError, _guarded, resolve_allowed
from java_upgrade_planner_mcp.scan_tools import _validate_target_java
from java_upgrade_planner_mcp.scanner import scan_project

if TYPE_CHECKING:
    from mcp.server.fastmcp import FastMCP
    from java_upgrade_planner_mcp.context import UpgradeContext

_READ_ONLY = ToolAnnotations(
    readOnlyHint=True,
    destructiveHint=False,
    idempotentHint=True,
    openWorldHint=False,
)


def register_plan_tools(mcp: "FastMCP", ctx: "UpgradeContext") -> None:
    """Register `upgrade_estimate` and `upgrade_plan`."""

    @mcp.tool(annotations=_READ_ONLY)
    @_guarded
    async def upgrade_estimate(
        repo_path: str,
        target_java: int = 17,
        target_boot: str = "",
        job_id: str = "",
    ) -> str:
        """Compute a transparent per-module effort estimate from scan findings (optionally refined from a verify job).

        Uses capped hit counts (max 25/rule), a 0.25 automation discount when verified recipes cover all hits,
        and a test-confidence multiplier (1.5x with 0 tests, 1.25x when test/main < 0.2).

        Args:
            repo_path: Path to the repository root.
            target_java: Target Java LTS version (17 or 21).
            target_boot: Target Spring Boot version (e.g. '' or '3.4').
            job_id: Optional verify job ID to refine estimates from real compile/test errors.
        """
        def _work() -> str:
            t_java = _validate_target_java(target_java)
            repo_root = resolve_allowed(repo_path, ctx.settings.allowed_roots)

            scan = ctx.last_scans.get(str(repo_root))
            if scan is None or scan.target_java != t_java or scan.target_boot != target_boot:
                scan = scan_project(repo_root, ctx, target_java=t_java, target_boot=target_boot)
                ctx.last_scans[str(repo_root)] = scan

            verify_job = None
            if job_id.strip() and ctx.job_manager is not None:
                verify_job = ctx.job_manager.get(job_id.strip())
                if verify_job is None:
                    raise SafetyError(f"❌ Unknown job_id {job_id!r}.")
                if verify_job.kind != "verify":
                    raise SafetyError(f"❌ Job {job_id!r} is kind={verify_job.kind!r}; expected 'verify'.")

            est = estimate_from_scan(scan, ctx, verify_job=verify_job)
            ctx.last_estimates[str(repo_root)] = est

            hdr = f"🧭 Effort estimate — {scan.project.name} → Java {t_java}" + (f" + Boot {target_boot}" if target_boot else "")
            if est.refined_from_job:
                hdr += f" (refined from verify job {est.refined_from_job})"

            lines = [
                hdr,
                "",
                f"{'Module':<28} {'Size':<4} {'Points':>7}  {'Test factor':>11}  Top drivers",
            ]
            for me in est.modules:
                if me.not_enough_data:
                    lines.append(f"  {clip(me.module, 26):<26} {'N/A':<4} {'-':>7}  {'-':>11}  not enough data (0 readable sources)")
                    continue
                drv_str = ", ".join(
                    f"{d.rule_id}({d.hits}:{d.points:.1f}{'*' if d.automated else ''})"
                    for d in me.drivers
                ) or "none"
                hrs = f" [{me.hours_range[0]:.0f}–{me.hours_range[1]:.0f}h]" if me.hours_range else ""
                lines.append(
                    f"  {clip(me.module, 26):<26} {me.bucket:<4} {me.points:>7.1f}  {me.test_confidence_factor:>10.2f}x  {drv_str}{hrs}"
                )

            if scan.unchecked:
                lines.extend(["", "⚠️ Not checked"])
                lines.extend(f"  • {u}" for u in scan.unchecked)

            tot_hrs = f" ({est.total_hours_range[0]:.0f}–{est.total_hours_range[1]:.0f} hours ±40%)" if est.total_hours_range else ""
            lines.extend([
                "",
                f"Total: {est.total_bucket} ({est.total_points:.1f} points){tot_hrs}",
                "Effort is a planning estimate from the findings above, not a quote (* = discounted by verified OpenRewrite recipe).",
                "",
                "Next",
                f"  1. {call('upgrade_plan', repo_path=str(repo_root), target_java=t_java, target_boot=target_boot)}",
            ])
            return "\n".join(lines)

        return await anyio.to_thread.run_sync(_work)

    @mcp.tool(annotations=_READ_ONLY)
    @_guarded
    async def upgrade_plan(
        repo_path: str,
        target_java: int = 17,
        target_boot: str = "",
        target_jakarta: str = "auto",
    ) -> str:
        """Build an ordered, dependency-aware migration plan with OpenRewrite recipe IDs and manual work.

        Args:
            repo_path: Path to the repository root.
            target_java: Target Java LTS version (17 or 21).
            target_boot: Target Spring Boot version (e.g. '' for none, '3', or '3.4').
            target_jakarta: 'auto' (enabled for Boot 3), 'true', or 'false'.
        """
        def _work() -> str:
            t_java = _validate_target_java(target_java)
            scan = scan_project(
                repo_path,
                ctx,
                target_java=t_java,
                target_boot=target_boot,
                target_jakarta=target_jakarta,
            )
            ctx.last_scans[str(scan.project.repo_root)] = scan
            est = estimate_from_scan(scan, ctx)
            ctx.last_estimates[str(scan.project.repo_root)] = est

            plan = build_upgrade_plan(scan, ctx, estimate=est)
            ctx.last_plans[str(scan.project.repo_root)] = plan

            lines = [
                f"🧭 Upgrade plan — {scan.project.name} → Java {t_java}"
                + (f" + Spring Boot {target_boot}" if target_boot else "")
                + (" + jakarta" if plan.target_jakarta else ""),
                f"Module order (dependencies first): {' -> '.join(plan.module_order) or '(root)'}",
                "",
            ]
            for st in plan.steps:
                lines.append(f"Step {st.number}: {st.title}")
                lines.append(f"  Goal:    {st.goal}")
                lines.append(f"  Touches: {', '.join(st.modules)}")
                if st.recipes:
                    lines.append(f"  Recipes: {', '.join(st.recipes)}")
                else:
                    lines.append("  Recipes: none (manual / not in recipe index)")
                if st.manual_rules:
                    m_str = ", ".join(f"{rid} ({cnt})" for rid, cnt in st.manual_rules)
                    lines.append(f"  Rules:   {m_str}")
                for n in st.notes:
                    lines.append(f"  Note:    {n}")
                lines.append(f"  Check:   {st.verify_check}")
                lines.append("")

            if scan.unchecked:
                lines.extend(["⚠️ Not checked"])
                lines.extend(f"  • {u}" for u in scan.unchecked)
                lines.append("")

            if plan.unavailable_recipes:
                lines.append(
                    "ℹ️ Recipe jars not yet loaded into index for: "
                    + ", ".join(plan.unavailable_recipes)
                    + ". Run `upgrade_list_recipes()` or configure UPGRADE_REWRITE_RECIPES."
                )
                lines.append("")

            all_recipes = [r for st in plan.steps for r in st.recipes]
            lines.append("Next")
            if all_recipes:
                lines.append(
                    f"  1. {call('upgrade_rewrite_dry_run', repo_path=str(scan.project.repo_root), recipes=','.join(dict.fromkeys(all_recipes)))}"
                )
            else:
                lines.append(f"  1. {call('upgrade_list_recipes')}")
            lines.append(f"  2. {call('upgrade_estimate', repo_path=str(scan.project.repo_root), target_java=t_java, target_boot=target_boot)}")
            return "\n".join(lines)

        return await anyio.to_thread.run_sync(_work)
