"""
Phase 4 tests: OpenRewrite recipe discovery, automated_by validation, real dryrun log/patch parsing,
failed-run handling, Gradle instructions, and Maven dry-run integration test.

Author: Pawan Gunjkar (pawangunjkar@gmail.com)
"""

from __future__ import annotations

import asyncio
import os
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from java_upgrade_planner_mcp import server  # noqa: E402
from java_upgrade_planner_mcp.context import Settings, UpgradeContext  # noqa: E402
from java_upgrade_planner_mcp.jobs import JobManager, JobRecord  # noqa: E402
from java_upgrade_planner_mcp.project import inspect_project  # noqa: E402
from java_upgrade_planner_mcp.rewrite import analyze_dry_run, build_recipe_index  # noqa: E402
from java_upgrade_planner_mcp.rewrite_tools import _format_dryrun_summary  # noqa: E402
from java_upgrade_planner_mcp.rules import get_rules  # noqa: E402
from tests.helpers import snapshot_tree_hashes  # noqa: E402

FIXTURES = ROOT / "tests" / "fixtures"
LEGACY_SHOP = FIXTURES / "projects" / "legacy-shop"
GRADLE_SAMPLE = FIXTURES / "projects" / "gradle-sample"
REAL_DIR = FIXTURES / "real"


def _make_ctx(tmp_path: Path, *, allow_build: bool = False, offline: bool = True) -> UpgradeContext:
    settings = Settings(
        allowed_roots=(tmp_path.resolve(), FIXTURES.resolve()),
        work_dir=(tmp_path / "work").resolve(),
        report_dir=(tmp_path / "reports").resolve(),
        allow_build=allow_build,
        maven_offline=offline,
    )
    ctx = UpgradeContext(settings=settings)
    ctx.job_manager = JobManager(ctx)
    return ctx


def test_recipe_index_and_every_rule_automated_by_verified(tmp_path: Path):
    ctx = _make_ctx(tmp_path)
    idx = build_recipe_index(ctx.settings)
    if not idx.recipes:
        pytest.skip("OpenRewrite recipe jars not cached in ~/.m2")

    for expected in (
        "org.openrewrite.java.migrate.UpgradeToJava17",
        "org.openrewrite.java.migrate.UpgradeToJava21",
        "org.openrewrite.java.migrate.jakarta.JavaxMigrationToJakarta",
        "org.openrewrite.java.spring.boot3.UpgradeSpringBoot_3_4",
        "org.openrewrite.java.spring.security6.UpgradeSpringSecurity_6_0",
        "org.openrewrite.java.spring.batch.SpringBatch4To5Migration",
        "org.openrewrite.hibernate.MigrateToHibernate60",
    ):
        assert expected in idx.recipes, f"Missing expected recipe {expected}"

    for rule in get_rules():
        for rec_id in rule.automated_by:
            assert rec_id in idx.recipes, f"Rule {rule.id} references unverified recipe {rec_id!r}"


def test_real_dryrun_log_and_patch_parsing(tmp_path: Path):
    log_text = (REAL_DIR / "dryrun.log").read_text(encoding="utf-8")
    patch_text = (REAL_DIR / "dryrun.patch").read_text(encoding="utf-8")
    ctx = _make_ctx(tmp_path)
    proj = inspect_project(LEGACY_SHOP, ctx)

    analysis = analyze_dry_run(log_text, patch_text, 0, project=proj)
    assert analysis.succeeded is True
    assert len(analysis.files) >= 13
    assert "3h 35m" in analysis.estimated_time_saved

    by_path = {f.path: f for f in analysis.files}
    auto_imp = "shop-web/src/main/resources/META-INF/spring/org.springframework.boot.autoconfigure.AutoConfiguration.imports"
    assert auto_imp in by_path
    assert by_path[auto_imp].status == "added"
    assert by_path[auto_imp].added >= 1

    sec_path = "shop-web/src/main/java/com/acme/shop/web/SecurityConfig.java"
    assert sec_path in by_path
    assert by_path[sec_path].added > 0 and by_path[sec_path].deleted > 0
    assert "org.openrewrite.java.spring.boot3.UpgradeSpringBoot_3_4" in by_path[sec_path].recipes

    assert analysis.by_module.get("shop-web", 0) >= 4
    assert analysis.by_module.get("shop-domain", 0) >= 3
    assert analysis.by_module.get("shop-common", 0) >= 2


def test_failed_dryrun_reports_error_and_never_claims_complete():
    failed_log = (
        "[INFO] Scanning for projects...\n"
        "[ERROR] Failed to execute goal org.openrewrite.maven:rewrite-maven-plugin:6.46.1:dryRunNoFork: "
        "java.lang.OutOfMemoryError: Java heap space -> [Help 1]\n"
        "[INFO] BUILD FAILURE\n"
    )
    analysis = analyze_dry_run(failed_log, "diff --git a/x b/x\n--- a/x\n+++ b/x\n@@ -1 +1 @@\n-a\n+b\n", 1)
    assert analysis.succeeded is False
    assert analysis.files == []
    assert "OutOfMemoryError" in analysis.likely_cause
    assert "MAVEN_OPTS=-Xmx" in analysis.likely_cause

    rec = JobRecord(
        job_id="20261209-000001-fail",
        kind="dry_run",
        repo_path="r",
        workcopy_dir="w",
        command="mvn ...",
        status="failed",
        result={
            "succeeded": False,
            "error_block": analysis.error_block,
            "likely_cause": analysis.likely_cause,
        },
    )
    msg = _format_dryrun_summary(rec)
    assert msg.startswith("❌")
    assert "OutOfMemoryError" in msg
    assert "would change" not in msg


def test_dryrun_gates_and_gradle_instructions(tmp_path: Path):
    ctx = _make_ctx(tmp_path, allow_build=False)
    orig_ctx = server.ctx.settings
    orig_jm = server.ctx.job_manager
    server.ctx.settings = ctx.settings
    server.ctx.job_manager = ctx.job_manager
    try:
        # Gradle returns plugin instructions without executing anything
        gr_out = asyncio.run(server.mcp._tool_manager.get_tool("upgrade_rewrite_dry_run").fn(
            repo_path=str(GRADLE_SAMPLE),
            recipes="org.openrewrite.java.migrate.UpgradeToJava17",
        ))
        assert 'id("org.openrewrite.rewrite")' in gr_out
        assert "./gradlew rewriteDryRun" in gr_out

        # Maven with UPGRADE_ALLOW_BUILD=false refuses cleanly
        mv_out = asyncio.run(server.mcp._tool_manager.get_tool("upgrade_rewrite_dry_run").fn(
            repo_path=str(LEGACY_SHOP),
            recipes="org.openrewrite.java.migrate.UpgradeToJava17",
        ))
        assert "Building is off" in mv_out

        # upgrade_list_recipes works read-only
        lst = asyncio.run(server.mcp._tool_manager.get_tool("upgrade_list_recipes").fn(filter="UpgradeSpringBoot_3_4"))
        if (Path.home() / ".m2/repository/org/openrewrite/recipe/rewrite-spring/6.37.1/rewrite-spring-6.37.1.jar").is_file():
            assert "UpgradeSpringBoot_3_4" in lst
    finally:
        server.ctx.settings = orig_ctx
        server.ctx.job_manager = orig_jm


@pytest.mark.integration
def test_integration_maven_dry_run_on_legacy_shop(tmp_path: Path):
    if os.environ.get("UPGRADE_IT_MAVEN") != "1":
        pytest.skip("Set UPGRADE_IT_MAVEN=1 to run Maven integration tests")

    before = snapshot_tree_hashes(LEGACY_SHOP)
    ctx = _make_ctx(tmp_path, allow_build=True, offline=True)
    orig_ctx = server.ctx.settings
    orig_jm = server.ctx.job_manager
    server.ctx.settings = ctx.settings
    server.ctx.job_manager = ctx.job_manager
    try:
        start_out = asyncio.run(server.mcp._tool_manager.get_tool("upgrade_rewrite_dry_run").fn(
            repo_path=str(LEGACY_SHOP),
            recipes="org.openrewrite.java.migrate.UpgradeToJava21,org.openrewrite.java.spring.boot3.UpgradeSpringBoot_3_4,org.openrewrite.java.migrate.jakarta.JavaxMigrationToJakarta",
        ))
        assert "Started job" in start_out
        job_id = start_out.split("Started job ", 1)[1].split(" ", 1)[0]

        deadline = time.monotonic() + 180.0
        rec = None
        while time.monotonic() < deadline:
            rec = ctx.job_manager.get(job_id)
            if rec and rec.status in ("succeeded", "failed", "timed_out", "cancelled"):
                break
            time.sleep(0.5)
        assert rec is not None and rec.status == "succeeded", f"Dry run status={rec.status if rec else None}, err={rec.error if rec else ''}"

        diff_summary = asyncio.run(server.mcp._tool_manager.get_tool("upgrade_show_diff").fn(job_id=job_id))
        assert "OpenRewrite dry-run summary" in diff_summary
        assert "AutoConfiguration.imports" in diff_summary

        file_diff = asyncio.run(server.mcp._tool_manager.get_tool("upgrade_show_diff").fn(
            job_id=job_id,
            file="shop-web/src/main/java/com/acme/shop/web/SecurityConfig.java",
        ))
        assert "SecurityFilterChain" in file_diff
    finally:
        server.ctx.settings = orig_ctx
        server.ctx.job_manager = orig_jm

    assert snapshot_tree_hashes(LEGACY_SHOP) == before
