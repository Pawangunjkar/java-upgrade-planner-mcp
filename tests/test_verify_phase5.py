"""
Phase 5 tests: build log parsing (real Maven + doc Gradle), surefire XML parsing (real + ApplicationContext),
refined estimates, and real Maven `upgrade_verify` integration test on `legacy-shop`.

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
from java_upgrade_planner_mcp.buildlog import parse_build_log  # noqa: E402
from java_upgrade_planner_mcp.context import Settings, UpgradeContext  # noqa: E402
from java_upgrade_planner_mcp.jobs import JobManager  # noqa: E402
from java_upgrade_planner_mcp.surefire import parse_surefire_reports  # noqa: E402
from tests.helpers import snapshot_tree_hashes  # noqa: E402

FIXTURES = ROOT / "tests" / "fixtures"
LEGACY_SHOP = FIXTURES / "projects" / "legacy-shop"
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


def test_real_maven_build_log_parsing_and_rule_mapping():
    log_text = (REAL_DIR / "verify_compile.log").read_text(encoding="utf-8")
    analysis = parse_build_log(log_text, known_modules=("shop-common", "shop-domain", "shop-web", "shop-batch"))
    assert analysis.build_tool == "maven"
    assert analysis.succeeded is False
    assert analysis.module_statuses["shop-common"] == "FAILURE"
    assert analysis.module_statuses["shop-web"] == "SUCCESS"
    assert analysis.module_statuses["shop-domain"] == "SKIPPED"
    # Deduplicated: 7 unique javac errors in verify_compile.log (repeated twice in Maven output)
    assert len(analysis.errors) == 7

    rules_found = {g.rule_id for g in analysis.groups}
    assert "J11-002" in rules_found   # BASE64Encoder
    assert "J11-001a" in rules_found  # jakarta.xml.bind
    assert "J21-005" in rules_found   # getFirst() SequencedCollections conflict


def test_gradle_and_unclassified_build_log_parsing(tmp_path: Path):
    gradle_log = (REAL_DIR / "gradle_build_doc_sample.log").read_text(encoding="utf-8")
    ga = parse_build_log(gradle_log, known_modules=("shop-common",))
    assert ga.build_tool == "gradle"
    assert ga.succeeded is False
    assert ":shop-common:compileJava" in ga.failed_tasks
    assert {g.rule_id for g in ga.groups} >= {"JKT-servlet", "SB3-003"}

    # Unclassified group check
    unclass = "[ERROR] /repo/mod/Foo.java:[10,5] incompatible types: int cannot be converted to String\n[INFO] BUILD FAILURE\n"
    ua = parse_build_log(unclass)
    assert ua.groups[0].rule_id == "unclassified"
    assert ua.groups[0].locations == ("mod/Foo.java:10",)


def test_real_surefire_parsing_and_app_context_chain(tmp_path: Path):
    xmls = sorted((REAL_DIR / "surefire-reports").glob("TEST-*.xml"))
    assert len(xmls) == 2
    rep = parse_surefire_reports(xmls)
    assert rep.total_tests == 2
    assert rep.passed == 1
    assert rep.failures == 1
    assert rep.mockito_agent_warnings >= 1
    assert len(rep.groups) == 1
    grp = rep.groups[0]
    assert grp.rule_id == "SB3-005"
    assert "OrderControllerTest.java:21" in grp.first_app_frame
    assert "triage_classify(evidence=" in grp.triage_hint
    assert "TEST-com.acme.shop.web.OrderControllerTest.xml" in grp.triage_hint

    # Also test Spring ApplicationContext nested cause chain
    ctx_xml = tmp_path / "TEST-AppCtxTest.xml"
    ctx_xml.write_text(
        '<testsuite name="com.acme.AppCtxTest" tests="1" failures="0" errors="1" skipped="0">\n'
        '  <testcase name="contextLoads" classname="com.acme.AppCtxTest" time="0.5">\n'
        '    <error message="Failed to load ApplicationContext" type="java.lang.IllegalStateException">'
        'java.lang.IllegalStateException: Failed to load ApplicationContext\n'
        '\tat org.springframework.test.context.cache.DefaultCacheAwareContextLoaderDelegate.loadContext(DefaultCacheAwareContextLoaderDelegate.java:180)\n'
        'Caused by: org.springframework.beans.factory.BeanCreationException: Error creating bean\n'
        'Caused by: java.lang.NoClassDefFoundError: javax/servlet/Filter\n'
        '\tat com.acme.shop.web.SecurityConfig.filterChain(SecurityConfig.java:18)\n'
        '</error>\n'
        '  </testcase>\n'
        '</testsuite>\n',
        encoding="utf-8",
    )
    ctx_rep = parse_surefire_reports([ctx_xml])
    assert ctx_rep.groups[0].rule_id == "JKT-servlet"
    assert "NoClassDefFoundError: javax/servlet/Filter" in ctx_rep.groups[0].root_cause
    assert "triage_incident(evidence=" in ctx_rep.groups[0].triage_hint


def test_parse_tools_via_mcp(tmp_path: Path):
    ctx = _make_ctx(tmp_path)
    orig = server.ctx.settings
    server.ctx.settings = ctx.settings
    try:
        log_out = asyncio.run(server.mcp._tool_manager.get_tool("upgrade_parse_build_log").fn(
            evidence=str(REAL_DIR / "verify_compile.log")
        ))
        assert "J21-005" in log_out and "J11-002" in log_out

        test_out = asyncio.run(server.mcp._tool_manager.get_tool("upgrade_test_report").fn(
            path=str(REAL_DIR / "surefire-reports")
        ))
        assert "SB3-005" in test_out
        assert "triage_classify" in test_out
    finally:
        server.ctx.settings = orig


@pytest.mark.integration
def test_integration_maven_verify_and_refined_estimate(tmp_path: Path):
    if os.environ.get("UPGRADE_IT_MAVEN") != "1":
        pytest.skip("Set UPGRADE_IT_MAVEN=1 to run Maven integration tests")

    before = snapshot_tree_hashes(LEGACY_SHOP)
    ctx = _make_ctx(tmp_path, allow_build=True, offline=True)
    orig_s = server.ctx.settings
    orig_jm = server.ctx.job_manager
    server.ctx.settings = ctx.settings
    server.ctx.job_manager = ctx.job_manager
    try:
        start_out = asyncio.run(server.mcp._tool_manager.get_tool("upgrade_verify").fn(
            repo_path=str(LEGACY_SHOP),
            recipes="org.openrewrite.java.migrate.UpgradeToJava21,org.openrewrite.java.spring.boot3.UpgradeSpringBoot_3_4,org.openrewrite.java.migrate.jakarta.JavaxMigrationToJakarta",
            target_java=21,
            run_tests=True,
        ))
        assert "Started job" in start_out
        job_id = start_out.split("Started job ", 1)[1].split(" ", 1)[0]

        deadline = time.monotonic() + 240.0
        rec = None
        while time.monotonic() < deadline:
            rec = ctx.job_manager.get(job_id)
            if rec and rec.status in ("succeeded", "failed", "timed_out", "cancelled"):
                break
            time.sleep(0.5)
        assert rec is not None and rec.status in ("succeeded", "failed"), f"status={rec.status if rec else None}, err={rec.error if rec else ''}"

        status_out = asyncio.run(server.mcp._tool_manager.get_tool("upgrade_job_status").fn(job_id=job_id))
        assert "Verify results" in status_out
        assert "J21-005" in status_out
        assert "SB3-005" in status_out
        assert "triage_classify" in status_out

        # Refine effort estimate from this verify job
        est_out = asyncio.run(server.mcp._tool_manager.get_tool("upgrade_estimate").fn(
            repo_path=str(LEGACY_SHOP), target_java=21, target_boot="3.4", job_id=job_id
        ))
        assert f"refined from verify job {job_id}" in est_out
    finally:
        server.ctx.settings = orig_s
        server.ctx.job_manager = orig_jm

    assert snapshot_tree_hashes(LEGACY_SHOP) == before
