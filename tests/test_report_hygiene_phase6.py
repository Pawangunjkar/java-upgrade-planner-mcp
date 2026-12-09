"""
Phase 6 tests: output hygiene (no placeholder Next lines, plural forms, aligned columns),
server registration (19 tools, 5 prompts, upgrade://rules, Args docstrings & annotations),
and upgrade_report generation/save.

Author: Pawan Gunjkar (pawangunjkar@gmail.com)
"""

from __future__ import annotations

import asyncio
import re
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from java_upgrade_planner_mcp import server  # noqa: E402
from java_upgrade_planner_mcp.context import Settings  # noqa: E402
from java_upgrade_planner_mcp.hints import clip, plural  # noqa: E402
from java_upgrade_planner_mcp.jobs import JobManager  # noqa: E402
from tests.helpers import snapshot_tree_hashes  # noqa: E402

FIXTURES = ROOT / "tests" / "fixtures"
LEGACY_SHOP = FIXTURES / "projects" / "legacy-shop"
REAL_DIR = FIXTURES / "real"

PLACEHOLDER = re.compile(r"=\.\.\.|='\.\.\.'|evidence='evidence'")


@pytest.fixture
def tools_env(tmp_path: Path):
    orig_s = server.ctx.settings
    orig_jm = server.ctx.job_manager
    server.ctx.settings = Settings(
        allowed_roots=(tmp_path.resolve(), FIXTURES.resolve()),
        work_dir=(tmp_path / "work").resolve(),
        report_dir=(tmp_path / "reports").resolve(),
    )
    server.ctx.job_manager = JobManager(server.ctx)
    server.ctx.last_scans.clear()
    server.ctx.last_plans.clear()
    server.ctx.last_estimates.clear()

    def run(name: str, **args) -> str:
        return asyncio.run(server.mcp._tool_manager.get_tool(name).fn(**args))

    try:
        yield run, tmp_path
    finally:
        server.ctx.settings = orig_s
        server.ctx.job_manager = orig_jm


def test_server_registration_counts_docstrings_and_annotations():
    tools = server.mcp._tool_manager.list_tools()
    assert len(tools) == 19, f"Expected 19 tools, got {len(tools)}: {[t.name for t in tools]}"

    expected_names = {
        "upgrade_check_environment",
        "upgrade_scan_project",
        "upgrade_findings",
        "upgrade_explain",
        "upgrade_check_properties",
        "upgrade_check_dependencies",
        "upgrade_check_jvm_flags",
        "upgrade_jdeps",
        "upgrade_estimate",
        "upgrade_plan",
        "upgrade_list_recipes",
        "upgrade_rewrite_dry_run",
        "upgrade_show_diff",
        "upgrade_verify",
        "upgrade_parse_build_log",
        "upgrade_test_report",
        "upgrade_job_status",
        "upgrade_cancel_job",
        "upgrade_report",
    }
    assert {t.name for t in tools} == expected_names

    for t in tools:
        assert t.description and "Args:" in t.description, f"Tool {t.name} missing Args: in docstring"
        assert t.annotations is not None, f"Tool {t.name} missing ToolAnnotations"

    prompts = server.mcp._prompt_manager.list_prompts()
    assert {p.name for p in prompts} == {
        "upgrade_java_8_to_17",
        "upgrade_java_17_to_21",
        "upgrade_spring_boot_3",
        "upgrade_javax_to_jakarta",
        "upgrade_fix_broken_build",
    }

    resources = server.mcp._resource_manager.list_resources()
    assert any(str(r.uri) == "upgrade://rules" for r in resources)


@pytest.mark.parametrize(
    "tool,args_fn",
    [
        ("upgrade_check_environment", lambda _t: {}),
        ("upgrade_scan_project", lambda _t: {"repo_path": str(LEGACY_SHOP), "target_java": 21, "target_boot": "3.4"}),
        ("upgrade_findings", lambda _t: {"repo_path": str(LEGACY_SHOP), "rule_id": "J21-005"}),
        ("upgrade_explain", lambda _t: {"rule_id": "J17-002"}),
        ("upgrade_check_properties", lambda _t: {"repo_path": str(LEGACY_SHOP), "target_boot": "3.4"}),
        ("upgrade_check_dependencies", lambda _t: {"repo_path": str(LEGACY_SHOP), "target_java": 21, "target_boot": "3.4"}),
        ("upgrade_check_jvm_flags", lambda _t: {"repo_path": str(LEGACY_SHOP), "target_java": 21}),
        ("upgrade_estimate", lambda _t: {"repo_path": str(LEGACY_SHOP), "target_java": 21, "target_boot": "3.4"}),
        ("upgrade_plan", lambda _t: {"repo_path": str(LEGACY_SHOP), "target_java": 21, "target_boot": "3.4"}),
        ("upgrade_list_recipes", lambda _t: {"filter": "UpgradeToJava21"}),
        ("upgrade_parse_build_log", lambda _t: {"evidence": str(REAL_DIR / "verify_compile.log")}),
        ("upgrade_test_report", lambda _t: {"path": str(REAL_DIR / "surefire-reports")}),
        ("upgrade_job_status", lambda _t: {}),
        ("upgrade_report", lambda _t: {"repo_path": str(LEGACY_SHOP)}),
    ],
)
def test_output_hygiene_no_placeholders_in_next_lines(tools_env, tool, args_fn):
    run, tmp = tools_env
    out = run(tool, **args_fn(tmp))
    assert "Next" in out, f"{tool} missing Next section:\n{out}"
    next_part = out.split("\nNext", 1)[1]
    assert not PLACEHOLDER.search(next_part), f"{tool} emitted placeholder in Next:\n{out}"


def test_long_module_name_table_alignment_and_plurals(tools_env):
    run, tmp = tools_env
    proj = tmp / "long-mod-proj"
    mod = proj / "very-long-ecommerce-order-fulfillment-service-module"
    (mod / "src" / "main" / "java" / "com" / "acme").mkdir(parents=True)
    (proj / "pom.xml").write_text(
        "<project><modelVersion>4.0.0</modelVersion><groupId>a</groupId><artifactId>root</artifactId><version>1</version>"
        "<packaging>pom</packaging><properties><java.version>1.8</java.version></properties>"
        "<modules><module>very-long-ecommerce-order-fulfillment-service-module</module></modules></project>",
        encoding="utf-8",
    )
    (mod / "pom.xml").write_text(
        "<project><modelVersion>4.0.0</modelVersion><parent><groupId>a</groupId><artifactId>root</artifactId><version>1</version></parent>"
        "<artifactId>very-long-ecommerce-order-fulfillment-service-module</artifactId></project>",
        encoding="utf-8",
    )
    (mod / "src" / "main" / "java" / "com" / "acme" / "Svc.java").write_text(
        "package com.acme;\nimport javax.servlet.Filter;\nclass Svc {}\n",
        encoding="utf-8",
    )

    out = run("upgrade_scan_project", repo_path=str(proj), target_java=21, target_boot="3.4")
    # Every row in Findings by module keeps aligned columns via clip(..., 30)
    body = out.split("\nNext", 1)[0]
    rows = [ln for ln in body.splitlines() if "very-long-ecommerce" in ln or "(build)" in ln]
    assert len(rows) == 2
    assert "…" in rows[0] or "…" in rows[1]
    assert plural(1, "module") == "1 module"
    assert plural(2, "module") == "2 modules"
    assert clip("abcdefghij", 6) == "abcde…"


def test_upgrade_report_sections_and_save(tools_env):
    run, tmp = tools_env
    before = snapshot_tree_hashes(LEGACY_SHOP)
    out = run("upgrade_report", repo_path=str(LEGACY_SHOP), title="Legacy Shop Migration", save=True)
    assert "✅ Saved upgrade report to" in out
    for heading in (
        "# Legacy Shop Migration",
        "## Current State",
        "## Targets",
        "## Effort Table",
        "## Plan",
        "## Dry-Run Summary",
        "## Verify Results",
        "## Remaining Work by Rule",
        "## Open Questions",
    ):
        assert heading in out, f"Missing section {heading}"

    saved_files = list((tmp / "reports").glob("*-legacy-shop.md"))
    assert len(saved_files) == 1
    assert "Spring Boot" in saved_files[0].read_text(encoding="utf-8")
    assert snapshot_tree_hashes(LEGACY_SHOP) == before


def test_redact_preserves_job_ids():
    from java_upgrade_planner_mcp.redact import redact_text
    assert redact_text("Started job 20261209-150311-bd8a") == "Started job 20261209-150311-bd8a"
