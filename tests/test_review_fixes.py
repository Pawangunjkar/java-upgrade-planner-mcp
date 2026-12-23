"""
Regression tests for the fixes made in the Claude Code review of the Antigravity build.

Author: Pawan Gunjkar (pawangunjkar@gmail.com)
"""

from __future__ import annotations

import shutil
import sys
from dataclasses import asdict
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from java_upgrade_planner_mcp.context import Settings, UpgradeContext  # noqa: E402
from java_upgrade_planner_mcp.jobs import JobRecord  # noqa: E402
from java_upgrade_planner_mcp.project import inspect_project  # noqa: E402
from java_upgrade_planner_mcp.rewrite import analyze_dry_run  # noqa: E402
from java_upgrade_planner_mcp.rewrite_tools import _format_dryrun_summary  # noqa: E402
from java_upgrade_planner_mcp.scanner import find_jdeps_binary  # noqa: E402
from tests.fake_m2 import m2_for_tests  # noqa: E402

FIXTURES = ROOT / "tests" / "fixtures"
LEGACY_SHOP = FIXTURES / "projects" / "legacy-shop"
REAL_DIR = FIXTURES / "real"


def _ctx(tmp_path: Path) -> UpgradeContext:
    return UpgradeContext(
        settings=Settings(
            allowed_roots=(tmp_path.resolve(), FIXTURES.resolve()),
            work_dir=(tmp_path / "work").resolve(),
            report_dir=(tmp_path / "reports").resolve(),
            m2_repo=m2_for_tests(tmp_path),
        )
    )


def test_boot_managed_mockito_points_at_the_starter_line(tmp_path: Path):
    """A version managed by the Boot BOM is reported at the starter that pulls it in, not at line 1."""
    proj = inspect_project(LEGACY_SHOP, _ctx(tmp_path))
    mockito = [d for d in proj.all_deps if d.artifact_id == "mockito-core"]
    assert mockito
    for dep in mockito:
        pom_lines = (LEGACY_SHOP / dep.pom_rel).read_text(encoding="utf-8").splitlines()
        assert dep.line > 1
        assert "spring-boot-starter-test" in " ".join(pom_lines[dep.line - 1 : dep.line + 3])
        assert "spring-boot-starter-test" in dep.note


def _dryrun_with_blank_lines() -> str:
    """The real dry-run log as the old job writer stored it on Windows: a blank line after every line."""
    text = (REAL_DIR / "dryrun.log").read_text(encoding="utf-8")
    return "\n\n".join(text.splitlines())


def test_recipes_per_file_survive_blank_lines_and_show_requested_recipes():
    log = _dryrun_with_blank_lines()
    patch = (REAL_DIR / "dryrun.patch").read_text(encoding="utf-8")
    analysis = analyze_dry_run(log, patch, 0)
    sec = next(f for f in analysis.files if f.path.endswith("SecurityConfig.java"))
    assert "org.openrewrite.java.spring.boot3.UpgradeSpringBoot_3_4" in sec.recipes

    active = [
        "org.openrewrite.java.migrate.UpgradeToJava21",
        "org.openrewrite.java.spring.boot3.UpgradeSpringBoot_3_4",
        "org.openrewrite.java.migrate.jakarta.JavaxMigrationToJakarta",
    ]
    rec = JobRecord(
        job_id="20261209-000002-recp",
        kind="dry_run",
        repo_path="r",
        workcopy_dir="w",
        command="mvn ...",
        status="succeeded",
        result={
            "succeeded": True,
            "files": [asdict(f) for f in analysis.files],
            "by_module": analysis.by_module,
            "active_recipes": active,
        },
    )
    msg = _format_dryrun_summary(rec)
    by_recipe = msg.split("Files by requested recipe:")[1].split("\n\n")[0]
    # Only the recipes that were asked for, never the recipes they include.
    assert "UpgradeJavaVersion" not in by_recipe
    assert "Java8toJava11" not in by_recipe
    assert "UpgradeToJava21" in by_recipe


@pytest.mark.skipif(shutil.which("java") is None, reason="no java on PATH")
def test_jdeps_comes_from_the_jdk_of_java_on_path(tmp_path: Path):
    exe, label = find_jdeps_binary(0, _ctx(tmp_path))
    assert exe is not None
    assert "1.8" not in label.split("(")[0], f"picked a JDK 8 jdeps: {exe} {label}"
