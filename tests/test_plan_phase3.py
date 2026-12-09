"""
Phase 3 tests: calibrated effort model, ordered planner, plan tools, and upgrade://rules resource.

Author: Pawan Gunjkar (pawangunjkar@gmail.com)
"""

from __future__ import annotations

import asyncio
import sys
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from java_upgrade_planner_mcp import server  # noqa: E402
from java_upgrade_planner_mcp.context import Settings, UpgradeContext  # noqa: E402
from java_upgrade_planner_mcp.estimate import (  # noqa: E402
    AUTOMATED_DISCOUNT,
    confidence_multiplier,
    estimate_from_scan,
    size_bucket,
)
from java_upgrade_planner_mcp.jobs import JobRecord  # noqa: E402
from java_upgrade_planner_mcp.planner import build_upgrade_plan  # noqa: E402
from java_upgrade_planner_mcp.rules import render_rules_markdown  # noqa: E402
from java_upgrade_planner_mcp.scanner import scan_project  # noqa: E402

FIXTURES = ROOT / "tests" / "fixtures"
LEGACY_SHOP = FIXTURES / "projects" / "legacy-shop"


@dataclass
class _FakeRecipeIndex:
    recipes: dict[str, str]


def _make_ctx(tmp_path: Path, **kwargs) -> UpgradeContext:
    return UpgradeContext(
        settings=Settings(
            allowed_roots=(tmp_path.resolve(), FIXTURES.resolve()),
            work_dir=(tmp_path / "work").resolve(),
            report_dir=(tmp_path / "reports").resolve(),
            **kwargs,
        )
    )


def test_effort_formula_caps_factors_and_refinement(tmp_path: Path):
    assert size_bucket(7.9) == "S"
    assert size_bucket(8.0) == "M"
    assert size_bucket(20.0) == "L"
    assert size_bucket(40.0) == "XL"
    assert confidence_multiplier(10, 0) == 1.5
    assert confidence_multiplier(10, 1) == 1.25
    assert confidence_multiplier(10, 2) == 1.0
    assert confidence_multiplier(10, 0, is_build_row=True) == 1.0
    assert AUTOMATED_DISCOUNT == 0.25

    # Test hit cap (30 hits capped at 25) + hours_per_point + verify refinement
    proj = tmp_path / "cap-proj"
    pkg = proj / "src" / "main" / "java" / "com" / "acme"
    pkg.mkdir(parents=True)
    (proj / "pom.xml").write_text(
        "<project><modelVersion>4.0.0</modelVersion><groupId>a</groupId><artifactId>cap-mod</artifactId><version>1</version>"
        "<properties><java.version>1.8</java.version></properties></project>",
        encoding="utf-8",
    )
    imports = "\n".join(f"import javax.persistence.Attr{i};" for i in range(30))
    # Use single-line unique symbols so all 30 are counted as hits of JKT-persistence
    lines = "\n".join(f"import javax.persistence.Entity{i};" for i in range(30))
    (pkg / "ManyEntities.java").write_text("package com.acme;\n" + lines + "\nclass ManyEntities {}\n", encoding="utf-8")

    ctx = _make_ctx(tmp_path, hours_per_point=2.0)
    scan = scan_project(proj, ctx, target_java=21, target_boot="3.4")
    est = estimate_from_scan(scan, ctx)
    mod_est = next(m for m in est.modules if m.module == "cap-mod")
    jkt_drv = next(d for d in mod_est.drivers if d.rule_id == "JKT-persistence")
    assert jkt_drv.hits == 30
    # JKT-persistence effort=(0.5, 0.1), capped at 25 => 0.5 + 2.5 = 3.0
    assert jkt_drv.points == 3.0
    assert mod_est.test_confidence_factor == 1.5
    assert mod_est.hours_range is not None

    # Refine from a verify job
    verify_job = JobRecord(
        job_id="20261208-120000-test",
        kind="verify",
        repo_path=str(proj),
        workcopy_dir=str(tmp_path),
        command="mvn test",
        status="failed",
        result={
            "compile_groups": [{"rule_id": "JKT-persistence", "module": "cap-mod", "count": 2}],
            "test_groups": [],
        },
    )
    refined = estimate_from_scan(scan, ctx, verify_job=verify_job)
    assert refined.refined_from_job == "20261208-120000-test"
    ref_mod = next(m for m in refined.modules if m.module == "cap-mod")
    ref_drv = next(d for d in ref_mod.drivers if d.rule_id == "JKT-persistence")
    assert ref_drv.hits == 2 and ref_drv.source == "verify"


def test_effort_not_enough_data_for_empty_module(tmp_path: Path):
    proj = tmp_path / "empty-mod"
    (proj / "mod-a").mkdir(parents=True)
    (proj / "pom.xml").write_text(
        "<project><modelVersion>4.0.0</modelVersion><groupId>a</groupId><artifactId>root</artifactId><version>1</version>"
        "<packaging>pom</packaging><modules><module>mod-a</module></modules></project>",
        encoding="utf-8",
    )
    (proj / "mod-a" / "pom.xml").write_text(
        "<project><modelVersion>4.0.0</modelVersion><parent><groupId>a</groupId><artifactId>root</artifactId><version>1</version></parent>"
        "<artifactId>mod-a</artifactId></project>",
        encoding="utf-8",
    )
    ctx = _make_ctx(tmp_path)
    scan = scan_project(proj, ctx, target_java=17)
    est = estimate_from_scan(scan, ctx)
    mod_a = next(m for m in est.modules if m.module == "mod-a")
    assert mod_a.not_enough_data is True
    assert mod_a.bucket == "N/A"


def test_planner_order_boot26_to_boot3_java21_and_no_boot(tmp_path: Path):
    # Java 8 + Boot 2.6 + Security -> Java 21 + Boot 3.4
    proj = tmp_path / "boot26"
    (proj / "src" / "main" / "java" / "com" / "acme").mkdir(parents=True)
    (proj / "pom.xml").write_text(
        "<project><modelVersion>4.0.0</modelVersion>"
        "<parent><groupId>org.springframework.boot</groupId><artifactId>spring-boot-starter-parent</artifactId><version>2.6.15</version></parent>"
        "<groupId>com.acme</groupId><artifactId>boot26-app</artifactId><version>1.0</version>"
        "<properties><java.version>1.8</java.version></properties>"
        "<dependencies><dependency><groupId>org.springframework.boot</groupId><artifactId>spring-boot-starter-security</artifactId></dependency></dependencies>"
        "</project>",
        encoding="utf-8",
    )
    ctx = _make_ctx(tmp_path)
    ctx.recipe_index = _FakeRecipeIndex(
        recipes={
            "org.openrewrite.java.spring.boot2.UpgradeSpringBoot_2_7": "Boot 2.7",
            "org.openrewrite.java.migrate.UpgradeToJava17": "Java 17",
            "org.openrewrite.java.spring.boot3.UpgradeSpringBoot_3_4": "Boot 3.4",
            "org.openrewrite.java.migrate.jakarta.JavaxMigrationToJakarta": "Jakarta",
            "org.openrewrite.java.migrate.UpgradeToJava21": "Java 21",
        }
    )
    scan = scan_project(proj, ctx, target_java=21, target_boot="3.4")
    plan = build_upgrade_plan(scan, ctx)
    titles = [s.title for s in plan.steps]
    assert "Baseline" in titles[0]
    assert "2.7" in titles[1]
    assert "Java 17" in titles[2]
    assert "Spring Boot 3.4 + Jakarta" in titles[3]
    assert "Java 21" in titles[4]
    assert "Clean-up" in titles[5]
    # Every recipe in the plan exists in the recipe index
    for st in plan.steps:
        for rid in st.recipes:
            assert rid in ctx.recipe_index.recipes

    # Plain Java project (no Boot, no Jakarta) skips Boot/Jakarta steps
    plain = tmp_path / "plain-java"
    (plain / "src" / "main" / "java").mkdir(parents=True)
    (plain / "pom.xml").write_text(
        "<project><modelVersion>4.0.0</modelVersion><groupId>a</groupId><artifactId>plain</artifactId><version>1</version>"
        "<properties><java.version>1.8</java.version></properties></project>",
        encoding="utf-8",
    )
    pscan = scan_project(plain, ctx, target_java=17, target_boot="", target_jakarta="false")
    pplan = build_upgrade_plan(pscan, ctx)
    ptitles = " | ".join(s.title for s in pplan.steps)
    assert "Spring Boot" not in ptitles
    assert "Jakarta" not in ptitles
    assert "Java 17" in ptitles


def test_legacy_shop_plan_tools_and_rules_resource(tmp_path: Path):
    ctx = _make_ctx(tmp_path)
    orig = server.ctx.settings
    server.ctx.settings = ctx.settings
    server.ctx.last_scans.clear()
    try:
        plan_out = asyncio.run(server.mcp._tool_manager.get_tool("upgrade_plan").fn(
            repo_path=str(LEGACY_SHOP), target_java=21, target_boot="3.4"
        ))
        assert "Module order (dependencies first):" in plan_out
        order_line = next(ln for ln in plan_out.splitlines() if ln.startswith("Module order"))
        mods = [m.strip() for m in order_line.split(":", 1)[1].split("->")]
        assert mods.index("shop-common") < mods.index("shop-domain") < mods.index("shop-batch")
        assert "Step 1: Baseline" in plan_out

        est_out = asyncio.run(server.mcp._tool_manager.get_tool("upgrade_estimate").fn(
            repo_path=str(LEGACY_SHOP), target_java=21, target_boot="3.4"
        ))
        assert "Effort estimate — legacy-shop" in est_out
        assert "not a quote" in est_out
    finally:
        server.ctx.settings = orig

    md = render_rules_markdown()
    assert "## Target: `boot3`" in md
    assert "SB3-003" in md
    assert "JKT-servlet" in md
