"""A scan with an empty Maven cache must say what it could not check instead of looking clean."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from java_upgrade_planner_mcp import server
from java_upgrade_planner_mcp.context import Settings
from java_upgrade_planner_mcp.project import inspect_project
from tests.fake_m2 import build_fake_m2

FIXTURES = Path(__file__).parent / "fixtures"
LEGACY_SHOP = FIXTURES / "projects" / "legacy-shop"


@pytest.fixture
def use_m2(tmp_path: Path):
    orig = server.ctx.settings

    def _use(m2: Path) -> None:
        server.ctx.settings = Settings(
            allowed_roots=(tmp_path.resolve(), FIXTURES.resolve()),
            work_dir=tmp_path / "work",
            report_dir=tmp_path / "reports",
            m2_repo=m2,
        )
        for cache in (server.ctx.last_scans, server.ctx.last_plans, server.ctx.last_estimates):
            cache.clear()

    yield _use
    server.ctx.settings = orig
    for cache in (server.ctx.last_scans, server.ctx.last_plans, server.ctx.last_estimates):
        cache.clear()


def _run(tool: str, **kw) -> str:
    return asyncio.run(server.mcp._tool_manager.get_tool(tool).fn(repo_path=str(LEGACY_SHOP), **kw))


def test_empty_cache_is_reported_by_every_tool(tmp_path: Path, use_m2):
    use_m2(tmp_path / "empty")
    for tool in ("upgrade_scan_project", "upgrade_check_dependencies", "upgrade_estimate", "upgrade_plan"):
        out = _run(tool, target_java=21, target_boot="3.4")
        assert "Not checked" in out, tool
        assert "spring-boot-starter-parent:2.7.18" in out, tool
        assert "mvn -B validate" in out, tool
    assert "metadata jar(s) of Boot 3.4" in _run("upgrade_scan_project", target_java=21, target_boot="3.4")
    assert "not a full check" in _run("upgrade_check_properties", target_boot="3.4")
    report = _run("upgrade_report")
    assert "## Not Checked" in report and "spring-boot-starter-parent:2.7.18" in report


def test_boot2_container_is_known_without_the_cache(tmp_path: Path, use_m2):
    use_m2(tmp_path / "empty")
    proj = inspect_project(LEGACY_SHOP, server.ctx)
    assert proj.container_info == "embedded Tomcat (javax), from Spring Boot 2.7.18"
    assert "JKT-CONTAINER" in _run("upgrade_check_dependencies", target_java=21, target_boot="3.4")


def test_half_filled_cache_names_the_missing_bom(tmp_path: Path, use_m2):
    m2 = build_fake_m2(tmp_path / "m2")
    (m2 / "org/springframework/boot/spring-boot-dependencies/2.7.18/spring-boot-dependencies-2.7.18.pom").unlink()
    use_m2(m2)
    proj = inspect_project(LEGACY_SHOP, server.ctx)
    assert "spring-boot-dependencies:2.7.18" in proj.unchecked[0]
    assert "starter-parent" not in proj.unchecked[0]


def test_filled_cache_has_no_library_warning(tmp_path: Path, use_m2):
    use_m2(build_fake_m2(tmp_path / "m2"))
    assert inspect_project(LEGACY_SHOP, server.ctx).unchecked == []
    assert "BLD-002" in _run("upgrade_scan_project", target_java=21, target_boot="3.4")
