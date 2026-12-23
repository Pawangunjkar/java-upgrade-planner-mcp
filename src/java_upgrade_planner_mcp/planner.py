"""
Ordered upgrade planner following official JDK, Spring Boot, and Jakarta EE migration guides (Section 10).

Author: Pawan Gunjkar (pawangunjkar@gmail.com)
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Optional

from java_upgrade_planner_mcp.estimate import EffortEstimate, estimate_from_scan
from java_upgrade_planner_mcp.project import ProjectModel
from java_upgrade_planner_mcp.rules.build import parse_version_tuple
from java_upgrade_planner_mcp.scanner import ScanResult

if TYPE_CHECKING:
    from java_upgrade_planner_mcp.context import UpgradeContext


@dataclass(frozen=True)
class PlanStep:
    number: int
    title: str
    goal: str
    modules: tuple[str, ...]
    recipes: tuple[str, ...]
    manual_rules: tuple[tuple[str, int], ...]  # (rule_id, hit_count)
    verify_check: str
    notes: tuple[str, ...] = ()


@dataclass
class UpgradePlan:
    repo_root: str
    target_java: int
    target_boot: str
    target_jakarta: bool
    module_order: tuple[str, ...]
    steps: list[PlanStep] = field(default_factory=list)
    unavailable_recipes: list[str] = field(default_factory=list)
    testgap_suggestions: list[str] = field(default_factory=list)


def topological_module_order(project: ProjectModel) -> list[str]:
    """Return modules ordered with dependencies before dependents (Kahn's algorithm)."""
    names = [m.name for m in project.modules]
    if not names:
        return []
    deps = {n: list(project.module_graph.get(n, ())) for n in names}
    ordered: list[str] = []
    remaining = list(names)
    while remaining:
        ready = [n for n in remaining if all(d in ordered or d not in remaining for d in deps.get(n, []))]
        if not ready:
            ready = [remaining[0]]
        for n in ready:
            ordered.append(n)
            remaining.remove(n)
    return ordered


def _filter_verified_recipes(
    candidates: list[str],
    ctx: "UpgradeContext",
    missing_out: list[str],
) -> tuple[str, ...]:
    """Only return recipe IDs verified in `ctx.recipe_index` (Section 11.1)."""
    if ctx.settings.disable_recipes:
        return ()
    if ctx.recipe_index is None:
        for c in candidates:
            if c not in missing_out:
                missing_out.append(c)
        return ()
    verified: list[str] = []
    for c in candidates:
        if c in ctx.recipe_index.recipes:
            verified.append(c)
        elif c not in missing_out:
            missing_out.append(c)
    return tuple(verified)


def _boot_recipe_candidate(target_boot: str, ctx: "UpgradeContext") -> list[str]:
    """Pick the matching or newest UpgradeSpringBoot_3_* recipe present in `ctx.recipe_index`."""
    if ctx.recipe_index is None:
        req = (target_boot or "3.4").strip()
        parts = req.split(".")
        if len(parts) >= 2 and parts[0] == "3" and parts[1].isdigit():
            return [f"org.openrewrite.java.spring.boot3.UpgradeSpringBoot_3_{parts[1]}"]
        return ["org.openrewrite.java.spring.boot3.UpgradeSpringBoot_3_4"]

    all_boot3 = [
        rid
        for rid in ctx.recipe_index.recipes
        if rid.startswith("org.openrewrite.java.spring.boot3.UpgradeSpringBoot_3_")
    ]
    req = (target_boot or "").strip()
    parts = req.split(".")
    if len(parts) >= 2 and parts[0] == "3" and parts[1].isdigit():
        exact = f"org.openrewrite.java.spring.boot3.UpgradeSpringBoot_3_{parts[1]}"
        if exact in all_boot3:
            return [exact]
    if all_boot3:
        all_boot3.sort(key=lambda r: parse_version_tuple(r.rsplit("_", 1)[-1]), reverse=True)
        return [all_boot3[0]]
    return ["org.openrewrite.java.spring.boot3.UpgradeSpringBoot_3_4"]


def build_upgrade_plan(
    scan: ScanResult,
    ctx: "UpgradeContext",
    *,
    estimate: Optional[EffortEstimate] = None,
) -> UpgradePlan:
    """Create the ordered upgrade plan for `scan` following Section 10."""
    proj = scan.project
    est = estimate or estimate_from_scan(scan, ctx)
    mod_order = topological_module_order(proj)
    unavailable: list[str] = []

    # Group rule hits by id and module
    rule_hits: dict[str, int] = {}
    rule_mods: dict[str, list[str]] = {}
    for f in scan.findings:
        rule_hits[f.rule_id] = rule_hits.get(f.rule_id, 0) + 1
        mods_l = rule_mods.setdefault(f.rule_id, [])
        if f.module not in mods_l:
            mods_l.append(f.module)

    def _collect_rules(*prefixes_or_ids: str) -> tuple[tuple[str, int], ...]:
        items: list[tuple[str, int]] = []
        for rid, cnt in sorted(rule_hits.items()):
            if any(rid == p or rid.startswith(p) for p in prefixes_or_ids):
                items.append((rid, cnt))
        return tuple(items)

    def _mods_for_rules(rids_counts: tuple[tuple[str, int], ...]) -> tuple[str, ...]:
        touched: list[str] = []
        for rid, _ in rids_counts:
            for m in rule_mods.get(rid, []):
                if m not in touched:
                    touched.append(m)
        if not touched:
            return tuple(mod_order)
        ordered = [m for m in (["(build)"] + mod_order) if m in touched]
        return tuple(ordered)

    # Suggest testgap_find_gaps once for modules with high effort (>= 20) and low test coverage
    testgap_suggestions: list[str] = []
    for me in est.modules:
        if me.module == "(build)" or me.not_enough_data:
            continue
        if me.points >= 20.0 and me.test_confidence_factor >= 1.25:
            testgap_suggestions.append(
                f"testgap_find_gaps(repo_path={str(proj.repo_root)!r}, module={me.module!r})"
            )

    steps: list[PlanStep] = []
    step_no = 1
    has_boot = bool(proj.boot_version) or bool(scan.target_boot)
    to_boot4 = "boot4" in scan.active_targets
    # An application on 2.x reaches Boot 4 through 3.5.
    boot3_target = ("3.5" if to_boot4 else scan.target_boot) if "boot3" in scan.active_targets else ""

    # Step 1: Baseline
    base_rules = _collect_rules("BLD-002", "BLD-006")
    base_notes: list[str] = []
    if proj.maven_wrapper_version:
        base_notes.append(f"Pin/verify Maven wrapper (current: {proj.maven_wrapper_version}; Boot 3 requires >= 3.6.3).")
    elif proj.gradle_wrapper_version:
        base_notes.append(f"Pin/verify Gradle wrapper (current: {proj.gradle_wrapper_version}).")
    if testgap_suggestions:
        base_notes.append("High effort with low tests — consider before starting: " + "; ".join(testgap_suggestions))
    steps.append(
        PlanStep(
            number=step_no,
            title="Baseline & library minimums",
            goal="Ensure tests pass on current JDK, pin wrapper, and upgrade libraries below BLD-002 minimums.",
            modules=tuple(["(build)"] + mod_order),
            recipes=(),
            manual_rules=base_rules,
            verify_check="mvn -B test (or ./gradlew test) green on current JDK before platform changes.",
            notes=tuple(base_notes),
        )
    )
    step_no += 1

    # Step 2: Latest Spring Boot 2.7.x (only when Boot is present and current Boot < 2.7)
    is_boot_below_27 = bool(proj.boot_version and proj.boot_version.startswith("2.") and not proj.boot_version.startswith("2.7."))
    has_security = any(d.artifact_id == "spring-boot-starter-security" for d in proj.all_deps) or "SB3-003" in rule_hits
    if has_boot and (is_boot_below_27 or (proj.boot_version.startswith("2.") and has_security)):
        sec_rules = _collect_rules("SB3-002", "SB3-003")
        sec_recipes = _filter_verified_recipes(
            ["org.openrewrite.java.spring.boot2.UpgradeSpringBoot_2_7"] if is_boot_below_27 else [],
            ctx,
            unavailable,
        )
        steps.append(
            PlanStep(
                number=step_no,
                title="Latest Spring Boot 2.7.x & Spring Security 5.8 preparation",
                goal="Move to Spring Boot 2.7.18 and adopt SecurityFilterChain / authorizeHttpRequests on Security 5.8 before Boot 3.",
                modules=_mods_for_rules(sec_rules) if sec_rules else tuple(mod_order),
                recipes=sec_recipes,
                manual_rules=sec_rules,
                verify_check="Full test suite green on Boot 2.7.18 with zero Security 5.8 deprecation warnings.",
            )
        )
        step_no += 1

    # Step 3: Java 17
    cur_j = int(proj.java_version) if proj.java_version.isdigit() else 8
    if cur_j < 17 or scan.target_java >= 17:
        j17_rules = _collect_rules("J11-", "J17-", "BLD-001", "BLD-004", "BLD-005", "FLG-")
        j17_recipes = _filter_verified_recipes(["org.openrewrite.java.migrate.UpgradeToJava17"], ctx, unavailable)
        steps.append(
            PlanStep(
                number=step_no,
                title="Upgrade to Java 17" + (" on Spring Boot 2.7" if has_boot and not proj.boot_version.startswith(("3.", "4.")) else ""),
                goal="Update compiler release/CI/Docker to JDK 17, fix removed JDK 11/17 APIs, and remove obsolete JVM flags.",
                modules=_mods_for_rules(j17_rules) if j17_rules else tuple(["(build)"] + mod_order),
                recipes=j17_recipes,
                manual_rules=j17_rules,
                verify_check="upgrade_verify(..., target_java=17) compiles and passes tests.",
            )
        )
        step_no += 1

    # Step 4: Spring Boot 3.x + Jakarta (or Jakarta standalone if no Boot and target_jakarta)
    if has_boot and boot3_target:
        b3_rules = _collect_rules("JKT-", "SB3-", "BLD-003")
        boot_cand = _boot_recipe_candidate(boot3_target, ctx)
        b3_recipes = _filter_verified_recipes(
            boot_cand + ["org.openrewrite.java.migrate.jakarta.JavaxMigrationToJakarta"],
            ctx,
            unavailable,
        )
        steps.append(
            PlanStep(
                number=step_no,
                title=f"Upgrade to Spring Boot {boot3_target} + Jakarta EE",
                goal="Move Boot/Cloud/Hibernate/Security/Batch to 3.x alongside javax.* -> jakarta.* and verify third-party JARs.",
                modules=_mods_for_rules(b3_rules) if b3_rules else tuple(mod_order),
                recipes=b3_recipes,
                manual_rules=b3_rules,
                verify_check="upgrade_check_properties + upgrade_check_dependencies clean; upgrade_verify compiles and loads ApplicationContext.",
            )
        )
        step_no += 1
    elif not has_boot and scan.target_jakarta:
        jkt_rules = _collect_rules("JKT-", "BLD-003")
        jkt_recipes = _filter_verified_recipes(["org.openrewrite.java.migrate.jakarta.JavaxMigrationToJakarta"], ctx, unavailable)
        steps.append(
            PlanStep(
                number=step_no,
                title="Migrate javax.* -> jakarta.*",
                goal="Update imports, XML schemas, SPI files, and dependency artifacts to Jakarta EE.",
                modules=_mods_for_rules(jkt_rules) if jkt_rules else tuple(mod_order),
                recipes=jkt_recipes,
                manual_rules=jkt_rules,
                verify_check="upgrade_check_dependencies reports zero javax-only dependencies.",
            )
        )
        step_no += 1

    # Step 5: Java 21 (only if target_java == 21)
    if scan.target_java == 21:
        j21_rules = _collect_rules("J21-")
        j21_recipes = _filter_verified_recipes(["org.openrewrite.java.migrate.UpgradeToJava21"], ctx, unavailable)
        j21_notes: list[str] = []
        if boot3_target or to_boot4:
            j21_notes.append("Spring Boot 3.2+ officially supports Java 21 (https://docs.spring.io/spring-boot/system-requirements.html).")
        steps.append(
            PlanStep(
                number=step_no,
                title="Upgrade to Java 21",
                goal="Compile with --release 21, resolve SequencedCollection method conflicts, UTF-8 defaults, and Mockito -javaagent.",
                modules=_mods_for_rules(j21_rules) if j21_rules else tuple(mod_order),
                recipes=j21_recipes,
                manual_rules=j21_rules,
                verify_check="upgrade_verify(..., target_java=21) compiles and passes all tests without JEP 451 warnings.",
                notes=tuple(j21_notes),
            )
        )
        step_no += 1

    # Step 6: Spring Boot 4.x, always from a green 3.5.x build
    if to_boot4:
        b4_rules = _collect_rules("SB4-")
        steps.append(
            PlanStep(
                number=step_no,
                title=f"Upgrade to Spring Boot {scan.target_boot}",
                goal="From the latest 3.5.x with no deprecation warnings: switch starters, move imports, rename properties, then migrate Jackson, Security and tests.",
                modules=_mods_for_rules(b4_rules) if b4_rules else tuple(mod_order),
                recipes=(),
                manual_rules=b4_rules,
                verify_check="Full test suite green on Boot 4; database migrations ran; JSON responses and access rules match the old version.",
                notes=("No OpenRewrite recipe is suggested for this step.",) if not ctx.settings.disable_recipes else (),
            )
        )
        step_no += 1

    # Step 7: Clean-up
    steps.append(
        PlanStep(
            number=step_no,
            title="Clean-up",
            goal="Remove temporary bridges (`spring-boot-properties-migrator`, `--add-opens`, `-Dfile.encoding=COMPAT`).",
            modules=("(build)",),
            recipes=(),
            manual_rules=(),
            verify_check="Final `upgrade_verify` passes with clean JVM args and zero migrator dependencies.",
        )
    )

    return UpgradePlan(
        repo_root=str(proj.repo_root),
        target_java=scan.target_java,
        target_boot=scan.target_boot,
        target_jakarta=scan.target_jakarta,
        module_order=tuple(mod_order),
        steps=steps,
        unavailable_recipes=unavailable,
        testgap_suggestions=testgap_suggestions,
    )
