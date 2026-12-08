"""
Calibrated per-module and build-level effort estimation model (Section 9).

Author: Pawan Gunjkar (pawangunjkar@gmail.com)
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Optional

from java_upgrade_planner_mcp.rules import get_rule
from java_upgrade_planner_mcp.scanner import ScanResult

if TYPE_CHECKING:
    from java_upgrade_planner_mcp.context import UpgradeContext
    from java_upgrade_planner_mcp.jobs import JobRecord

DEFAULT_HIT_CAP = 25
AUTOMATED_DISCOUNT = 0.25


@dataclass(frozen=True)
class RuleEffortDriver:
    rule_id: str
    hits: int
    points: float
    automated: bool
    source: str = "static"  # "static" | "verify"


@dataclass(frozen=True)
class ModuleEffort:
    module: str
    points: float
    bucket: str  # "S" | "M" | "L" | "XL" | "N/A"
    test_confidence_factor: float
    drivers: tuple[RuleEffortDriver, ...] = ()
    not_enough_data: bool = False
    hours_range: Optional[tuple[float, float]] = None


@dataclass
class EffortEstimate:
    repo_root: str
    modules: list[ModuleEffort] = field(default_factory=list)
    total_points: float = 0.0
    total_bucket: str = "S"
    total_hours_range: Optional[tuple[float, float]] = None
    refined_from_job: str = ""


def size_bucket(points: float) -> str:
    if points < 8.0:
        return "S"
    if points < 20.0:
        return "M"
    if points < 40.0:
        return "L"
    return "XL"


def confidence_multiplier(main_files: int, test_files: int, is_build_row: bool = False) -> float:
    if is_build_row:
        return 1.0
    if test_files == 0:
        return 1.5
    if main_files > 0 and (test_files / main_files) < 0.2:
        return 1.25
    return 1.0


def _hours_for_points(points: float, hpp: Optional[float]) -> Optional[tuple[float, float]]:
    if not hpp or hpp <= 0:
        return None
    mid = points * hpp
    return (round(mid * 0.6, 1), round(mid * 1.4, 1))


def estimate_from_scan(
    scan: ScanResult,
    ctx: "UpgradeContext",
    *,
    planned_recipes: Optional[set[str]] = None,
    verify_job: Optional["JobRecord"] = None,
    hit_cap: int = DEFAULT_HIT_CAP,
) -> EffortEstimate:
    """Compute effort per module and `(build)` from `ScanResult`, optionally refined by a verify job."""
    mod_map = {m.name: m for m in scan.project.modules}
    mod_order = ["(build)"] + [m.name for m in scan.project.modules]

    # Group findings: module -> rule_id -> count
    grouped: dict[str, dict[str, int]] = {m: {} for m in mod_order}
    for f in scan.findings:
        m_dict = grouped.setdefault(f.module, {})
        m_dict[f.rule_id] = m_dict.get(f.rule_id, 0) + 1

    # Collect verify overrides when a verify job is supplied
    verify_overrides: dict[str, dict[str, int]] = {}
    refined_id = ""
    if verify_job is not None and verify_job.kind == "verify" and verify_job.result:
        refined_id = verify_job.job_id
        for cg in verify_job.result.get("compile_groups", []):
            rid = cg.get("rule_id")
            mod = cg.get("module") or "(build)"
            cnt = int(cg.get("count", 1))
            if rid and rid != "unclassified":
                verify_overrides.setdefault(mod, {})[rid] = verify_overrides.get(mod, {}).get(rid, 0) + cnt
        for tg in verify_job.result.get("test_groups", []):
            rid = tg.get("rule_id")
            mod = tg.get("module") or "(build)"
            cnt = int(tg.get("count", 1))
            if rid and rid != "unclassified":
                verify_overrides.setdefault(mod, {})[rid] = verify_overrides.get(mod, {}).get(rid, 0) + cnt

    active_recipes = planned_recipes
    if active_recipes is None and ctx.recipe_index is not None:
        active_recipes = set(ctx.recipe_index.recipes.keys())

    hpp = ctx.settings.hours_per_point
    module_efforts: list[ModuleEffort] = []
    total_pts = 0.0

    for mname in mod_order:
        is_build = mname == "(build)"
        if not is_build and mname in scan.not_enough_data_modules and not grouped.get(mname):
            module_efforts.append(
                ModuleEffort(
                    module=mname,
                    points=0.0,
                    bucket="N/A",
                    test_confidence_factor=1.0,
                    not_enough_data=True,
                )
            )
            continue

        rule_counts = dict(grouped.get(mname, {}))
        ov = verify_overrides.get(mname, {})
        # If verify succeeded on automated rules, replace static counts for rules in verify_overrides
        drivers: list[RuleEffortDriver] = []
        raw_sum = 0.0

        all_rids = sorted(set(rule_counts.keys()) | set(ov.keys()))
        for rid in all_rids:
            r_obj = get_rule(rid)
            fixed, per_hit = r_obj.effort if r_obj else (1.0, 0.25)
            is_from_verify = rid in ov
            hits = ov[rid] if is_from_verify else rule_counts.get(rid, 0)
            if hits <= 0:
                continue

            base_pts = fixed + per_hit * min(hits, hit_cap)
            is_auto = False
            if not is_from_verify and r_obj and r_obj.automated_by and active_recipes is not None:
                is_auto = any(rec_id in active_recipes for rec_id in r_obj.automated_by)
            if is_auto:
                base_pts *= AUTOMATED_DISCOUNT

            raw_sum += base_pts
            drivers.append(
                RuleEffortDriver(
                    rule_id=rid,
                    hits=hits,
                    points=round(base_pts, 2),
                    automated=is_auto,
                    source=("verify" if is_from_verify else "static"),
                )
            )

        mod_obj = mod_map.get(mname)
        tcf = confidence_multiplier(
            mod_obj.main_file_count if mod_obj else 0,
            mod_obj.test_file_count if mod_obj else 0,
            is_build_row=is_build,
        )
        mod_pts = round(raw_sum * tcf, 1)
        drivers.sort(key=lambda d: (-d.points, -d.hits, d.rule_id))
        total_pts += mod_pts

        module_efforts.append(
            ModuleEffort(
                module=mname,
                points=mod_pts,
                bucket=size_bucket(mod_pts),
                test_confidence_factor=tcf,
                drivers=tuple(drivers[:5]),
                not_enough_data=False,
                hours_range=_hours_for_points(mod_pts, hpp),
            )
        )

    total_pts = round(total_pts, 1)
    return EffortEstimate(
        repo_root=str(scan.project.repo_root),
        modules=module_efforts,
        total_points=total_pts,
        total_bucket=size_bucket(total_pts),
        total_hours_range=_hours_for_points(total_pts, hpp),
        refined_from_job=refined_id,
    )
