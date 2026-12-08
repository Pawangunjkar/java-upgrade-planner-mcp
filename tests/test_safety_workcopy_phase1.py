"""
Phase 1 tests: path guard, safety validators, redaction, work-copy isolation, and git hardening.

Author: Pawan Gunjkar (pawangunjkar@gmail.com)
"""

from __future__ import annotations

import asyncio
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from java_upgrade_planner_mcp import server  # noqa: E402
from java_upgrade_planner_mcp.context import Settings, UpgradeContext  # noqa: E402
from java_upgrade_planner_mcp.evidence import load_evidence  # noqa: E402
from java_upgrade_planner_mcp.redact import redact_text  # noqa: E402
from java_upgrade_planner_mcp.safety import (  # noqa: E402
    PathGuardError,
    SafetyError,
    _guarded,
    resolve_allowed,
    run_git,
    run_tool,
    validate_maven_args,
    validate_maven_coords,
    validate_module_name,
    validate_recipe_id,
)
from java_upgrade_planner_mcp.workcopy import (  # noqa: E402
    MARKER_FILENAME,
    cleanup_old_workcopies,
    create_workcopy,
)
from tests.helpers import snapshot_tree_hashes  # noqa: E402


def _make_ctx(tmp_path: Path, allowed: tuple[Path, ...] | None = None, **kwargs) -> UpgradeContext:
    settings = Settings(
        allowed_roots=allowed or (tmp_path.resolve(),),
        work_dir=(tmp_path / "work").resolve(),
        report_dir=(tmp_path / "reports").resolve(),
        **kwargs,
    )
    return UpgradeContext(settings=settings)


def test_path_guard_rejects_outside_device_unc_nul_traversal(tmp_path: Path):
    allowed = (tmp_path / "allowed").resolve()
    allowed.mkdir()
    outside = (tmp_path / "outside").resolve()
    outside.mkdir()

    inside_file = allowed / "pom.xml"
    inside_file.write_text("<project/>", encoding="utf-8")
    assert resolve_allowed(inside_file, (allowed,)) == inside_file.resolve()

    with pytest.raises(PathGuardError):
        resolve_allowed(outside, (allowed,))
    with pytest.raises(PathGuardError):
        resolve_allowed(allowed / ".." / "outside", (allowed,))
    with pytest.raises(PathGuardError):
        resolve_allowed("\\\\.\\PhysicalDrive0", (allowed,))
    with pytest.raises(PathGuardError):
        resolve_allowed("\\\\fileserver\\share\\repo", (allowed,))
    with pytest.raises(PathGuardError):
        resolve_allowed(f"{allowed}\\bad\x00path", (allowed,))


def test_validators_reject_unsafe_inputs(tmp_path: Path):
    assert validate_recipe_id("org.openrewrite.java.migrate.UpgradeToJava17")
    with pytest.raises(SafetyError):
        validate_recipe_id("bad;rm -rf /")
    with pytest.raises(SafetyError):
        validate_recipe_id("")

    assert validate_maven_coords("org.openrewrite.recipe:rewrite-spring:5.24.0")
    with pytest.raises(SafetyError):
        validate_maven_coords("bad coords with spaces")

    assert validate_module_name("shop-web/sub") == "shop-web/sub"
    with pytest.raises(SafetyError):
        validate_module_name("../escape")

    allowed = (tmp_path.resolve(),)
    assert validate_maven_args("-P ci -s settings.xml", allowed) == ["-P", "ci", "-s", "settings.xml"]
    with pytest.raises(SafetyError):
        validate_maven_args("-Dexec.executable=calc.exe", allowed)
    with pytest.raises(SafetyError):
        validate_maven_args(f"-Dmaven.repo.local={tmp_path.parent / 'other'}", allowed)
    with pytest.raises(SafetyError):
        validate_maven_args("-P ci; whoami", allowed)


def test_mvnw_refused_unless_allow_build(tmp_path: Path):
    with pytest.raises(SafetyError, match="UPGRADE_ALLOW_BUILD=true"):
        run_tool(["./mvnw", "--version"], cwd=tmp_path, allow_build=False)


def test_git_hardened_and_read_only(tmp_path: Path):
    repo = tmp_path / "gitrepo"
    repo.mkdir()
    subprocess.run(["git", "init", "-b", "main"], cwd=str(repo), check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "Tester"], cwd=str(repo), check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "t@example.com"], cwd=str(repo), check=True, capture_output=True)
    (repo / "pom.xml").write_text("<project/>", encoding="utf-8")
    subprocess.run(["git", "add", "-A"], cwd=str(repo), check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=str(repo), check=True, capture_output=True)

    ctx = _make_ctx(tmp_path, allowed=(repo.resolve(),))
    code, out, err = run_git(["rev-parse", "--show-toplevel"], repo, ctx)
    assert code == 0, err
    assert Path(out.strip()).resolve() == repo.resolve()
    assert (ctx.settings.work_dir / "empty_hooks").is_dir()

    with pytest.raises(SafetyError, match="disabled"):
        run_git(["checkout", "main"], repo, ctx)


def test_workcopy_creates_clean_filtered_copy_and_preserves_source(tmp_path: Path):
    repo = tmp_path / "sample-repo"
    (repo / ".git").mkdir(parents=True)
    (repo / ".git" / "HEAD").write_text("ref: refs/heads/main", encoding="utf-8")
    (repo / "target" / "classes").mkdir(parents=True)
    (repo / "target" / "classes" / "Foo.class").write_bytes(b"\xca\xfe\xba\xbe")
    (repo / "lib").mkdir()
    (repo / "lib" / "dep.jar").write_bytes(b"jar")
    (repo / ".mvn" / "wrapper").mkdir(parents=True)
    (repo / ".mvn" / "wrapper" / "maven-wrapper.jar").write_bytes(b"wrapper")
    (repo / "src" / "main" / "java").mkdir(parents=True)
    (repo / "src" / "main" / "java" / "App.java").write_text("class App {}", encoding="utf-8")
    (repo / "pom.xml").write_text("<project/>", encoding="utf-8")

    before = snapshot_tree_hashes(repo)
    ctx = _make_ctx(tmp_path, allowed=(repo.resolve(),))
    wc = create_workcopy(repo, "job-001", ctx)

    assert wc.marker_file.is_file()
    assert wc.marker_file.name == MARKER_FILENAME
    assert (wc.repo_dir / "pom.xml").is_file()
    assert (wc.repo_dir / "src" / "main" / "java" / "App.java").is_file()
    assert (wc.repo_dir / ".mvn" / "wrapper" / "maven-wrapper.jar").is_file()
    assert not (wc.repo_dir / ".git").exists()
    assert not (wc.repo_dir / "target").exists()
    assert not (wc.repo_dir / "lib" / "dep.jar").exists()
    assert snapshot_tree_hashes(repo) == before


def test_workcopy_limit_and_marked_only_cleanup(tmp_path: Path):
    repo = tmp_path / "big-repo"
    (repo / "mod-a").mkdir(parents=True)
    for i in range(6):
        (repo / "mod-a" / f"F{i}.java").write_text("class F {}", encoding="utf-8")

    ctx = _make_ctx(tmp_path, allowed=(repo.resolve(),), keep_workcopies=2)
    with pytest.raises(SafetyError, match="file count exceeded"):
        create_workcopy(repo, "too-many", ctx, max_files=3)
    with pytest.raises(SafetyError, match="size exceeded"):
        create_workcopy(repo, "too-big", ctx, max_bytes=10)

    unmarked = ctx.settings.work_dir / "keep-me-unmarked"
    unmarked.mkdir(parents=True)
    (unmarked / "notes.txt").write_text("user data", encoding="utf-8")

    for idx in range(4):
        wc = create_workcopy(repo, f"20261208-00000{idx}-aaaa", ctx)
        os.utime(wc.marker_file, (1000 + idx * 10, 1000 + idx * 10))

    cleanup_old_workcopies(ctx, keep=2)
    assert unmarked.exists()
    remaining_marked = [
        p.name for p in ctx.settings.work_dir.iterdir()
        if p.is_dir() and (p / MARKER_FILENAME).is_file()
    ]
    assert len(remaining_marked) == 2
    assert "20261208-000003-aaaa" in remaining_marked


def test_guarded_redacts_secrets_and_preserves_java_frames(tmp_path: Path):
    @_guarded
    async def _fake_tool() -> str:
        return (
            "jdbc:postgresql://db.internal:5432/app?user=admin&password=SuperSecret123\n"
            "Authorization: Bearer eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxIn0.sig12345\n"
            "at com.acme.OrderService.save(OrderService.java:42)\n"
        )

    out = asyncio.run(_fake_tool())
    assert "SuperSecret123" not in out
    assert "user=***" in out
    assert "password=***" in out
    assert "eyJhbGci" not in out
    assert "OrderService.java:42" in out
    assert redact_text("company=Acme") == "company=Acme"


def test_evidence_load_and_check_environment(tmp_path: Path):
    log_f = tmp_path / "build.log"
    log_f.write_bytes(b"\x1b[31m[ERROR]\x1b[0m failed\r\n")
    ctx = _make_ctx(tmp_path)
    ev = load_evidence(str(log_f), ctx)
    assert ev.text == "[ERROR] failed\n"

    orig = server.ctx.settings
    server.ctx.settings = ctx.settings
    try:
        res = asyncio.run(server.upgrade_check_environment())
        assert "java-upgrade-planner-mcp" in res
        assert "UPGRADE_ALLOW_BUILD: false" in res
    finally:
        server.ctx.settings = orig
