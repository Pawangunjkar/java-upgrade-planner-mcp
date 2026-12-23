"""
Spring Boot 4 target: routing of rules by current version, the generated map, and behaviour found on real projects.

Author: Pawan Gunjkar (pawangunjkar@gmail.com)
"""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from java_upgrade_planner_mcp import server
from java_upgrade_planner_mcp.context import Settings, UpgradeContext
from java_upgrade_planner_mcp.planner import build_upgrade_plan
from java_upgrade_planner_mcp.rewrite import get_recipe_index
from java_upgrade_planner_mcp.rules import compute_active_targets
from java_upgrade_planner_mcp.rules.boot4 import load_boot4_map
from java_upgrade_planner_mcp.scanner import scan_project


def _scan(tmp_path: Path, files: dict[str, str], boot: str = "3.5.16", target: str = "4.2", **settings):
    root = tmp_path / "app"
    files = {"build.gradle": f"plugins {{\n    id 'org.springframework.boot' version '{boot}'\n}}\n", **files}
    for rel, text in files.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(text, encoding="utf-8")
    ctx = UpgradeContext(settings=Settings(allowed_roots=(tmp_path.resolve(),), work_dir=tmp_path / "w", **settings))
    return scan_project(root, ctx, target_java=21, target_boot=target), ctx


def _hits(scan, rule_id: str) -> list[str]:
    return [f.snippet for f in scan.findings if f.rule_id == rule_id]


def test_only_older_applications_get_the_boot3_rules():
    assert {"boot3", "jakarta", "boot4"} <= compute_active_targets("8", 21, "4.2", "auto", "2.7.18")
    from_35 = compute_active_targets("17", 21, "4.2", "auto", "3.5.16")
    assert "boot4" in from_35 and not from_35 & {"boot3", "jakarta"}
    assert "boot4" not in compute_active_targets("8", 21, "3.5", "auto", "2.7.18")


@pytest.mark.parametrize(
    ("old", "new"),
    [
        # Pairs the Spring team changed themselves when moving spring-petclinic from 3.5.6 to 4.0.0.
        ("test.autoconfigure.web.servlet.WebMvcTest", "webmvc.test.autoconfigure.WebMvcTest"),
        ("web.client.RestTemplateBuilder", "restclient.RestTemplateBuilder"),
        ("test.web.client.TestRestTemplate", "resttestclient.TestRestTemplate"),
        ("test.autoconfigure.orm.jpa.DataJpaTest", "data.jpa.test.autoconfigure.DataJpaTest"),
        ("test.autoconfigure.jdbc.AutoConfigureTestDatabase", "jdbc.test.autoconfigure.AutoConfigureTestDatabase"),
        ("autoconfigure.orm.jpa.HibernateJpaAutoConfiguration", "hibernate.autoconfigure.HibernateJpaAutoConfiguration"),
        ("autoconfigure.jdbc.DataSourceAutoConfiguration", "jdbc.autoconfigure.DataSourceAutoConfiguration"),
        ("autoconfigure.cache.JCacheManagerCustomizer", "cache.autoconfigure.JCacheManagerCustomizer"),
    ],
)
def test_map_matches_the_spring_teams_own_upgrade(old: str, new: str):
    for target in ("4", "4.0", "4.1", "4.2.1"):
        assert load_boot4_map(target).classes[f"org.springframework.boot.{old}"] == f"org.springframework.boot.{new}"


def test_nested_static_and_wildcard_imports(tmp_path: Path):
    scan, _ = _scan(tmp_path, {"src/test/java/ATest.java": (
        "import org.springframework.boot.test.autoconfigure.jdbc.AutoConfigureTestDatabase.Replace;\n"
        "import org.springframework.boot.test.autoconfigure.orm.jpa.*;\n"
        "import org.springframework.boot.SpringApplication;\n"
        "@DataJpaTest class ATest {}\n"
    )})
    moved = _hits(scan, "SB4-MOVED")
    assert len(moved) == 2
    assert any("DataJpaTest (in spring-boot-data-jpa-test)" in m for m in moved)


def test_gradle_dependencies_without_a_version_are_read(tmp_path: Path):
    scan, _ = _scan(tmp_path, {"build.gradle": (
        "plugins {\n    id 'org.springframework.boot' version '3.5.16'\n}\n"
        "dependencies {\n    implementation 'org.flywaydb:flyway-core'\n"
        "    testImplementation 'org.testcontainers:mysql'\n}\n"
    )})
    assert _hits(scan, "SB4-002") == ["org.flywaydb:flyway-core -> spring-boot-starter-flyway"]
    assert "testcontainers-mysql" in _hits(scan, "SB4-BOM")[0]


def test_flyway_with_its_starter_is_clean(tmp_path: Path):
    scan, _ = _scan(tmp_path, {"build.gradle": (
        "plugins {\n    id 'org.springframework.boot' version '3.5.16'\n}\n"
        "dependencies {\n    implementation 'org.springframework.boot:spring-boot-starter-flyway'\n"
        "    implementation 'org.flywaydb:flyway-core'\n}\n"
    )})
    assert not _hits(scan, "SB4-002")


def test_removed_properties_in_files_and_annotations(tmp_path: Path):
    scan, _ = _scan(tmp_path, {
        "src/main/resources/application.yml": "server:\n  error:\n    include-message: always\nspring:\n  application:\n    name: shop\n",
        "src/main/java/A.java": 'class A { @Value("${spring.data.mongodb.uri:none}") String uri; String s = "spring.application.name"; }\n',
        "src/test/java/ATest.java": '@SpringBootTest(properties = { "server.error.include-message=ALWAYS" })\nclass ATest {}\n',
    })
    assert sorted(_hits(scan, "SB4-PROPS")) == [
        "server.error.include-message -> spring.web.error.include-message",
        "server.error.include-message -> spring.web.error.include-message",
        "spring.data.mongodb.uri -> spring.mongodb.uri",
    ]


def test_entity_getid_is_not_a_thread_call(tmp_path: Path):
    scan, _ = _scan(tmp_path, {"src/main/java/A.java": (
        "class A {\n  Object a(User user) { return user.getId(); }\n  long b() { return Thread.currentThread().getId(); }\n"
        "  long c(Thread workerThread) { return workerThread.getId(); }\n}\n"
    )})
    assert [f.line for f in scan.findings if f.rule_id == "J21-007"] == [3, 4]


def test_plan_goes_through_35_only_when_needed(tmp_path: Path):
    old, ctx = _scan(tmp_path / "old", {}, boot="2.7.18")
    titles = [s.title for s in build_upgrade_plan(old, ctx).steps]
    assert titles.index("Upgrade to Spring Boot 3.5 + Jakarta EE") < titles.index("Upgrade to Spring Boot 4.2")
    new, ctx = _scan(tmp_path / "new", {})
    titles = [s.title for s in build_upgrade_plan(new, ctx).steps]
    assert "Upgrade to Spring Boot 4.2" in titles
    assert not any("Jakarta" in t or "2.7" in t for t in titles)


def test_disable_recipes_refuses_and_suggests_none(tmp_path: Path):
    scan, ctx = _scan(tmp_path, {}, boot="2.7.18", disable_recipes=True)
    get_recipe_index(ctx)
    plan = build_upgrade_plan(scan, ctx)
    assert not any(s.recipes for s in plan.steps) and not plan.unavailable_recipes
    orig = server.ctx.settings
    server.ctx.settings = ctx.settings
    try:
        for tool in ("upgrade_rewrite_dry_run", "upgrade_verify"):
            out = asyncio.run(server.mcp._tool_manager.get_tool(tool).fn(
                repo_path=str(tmp_path / "app"), recipes="org.openrewrite.java.migrate.UpgradeToJava17"
            ))
            assert "Moderne Source Available License" in out
    finally:
        server.ctx.settings = orig
