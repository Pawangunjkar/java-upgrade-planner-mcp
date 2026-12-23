"""
Category 4 MCP tools: copy-based upgrade verification (`runNoFork` -> compile -> test),
standalone build-log parser, and surefire/failsafe XML test-report parser.

Author: Pawan Gunjkar (pawangunjkar@gmail.com)
"""

from __future__ import annotations

import difflib
import os
import re
from pathlib import Path
from typing import TYPE_CHECKING

import anyio
from mcp.types import ToolAnnotations

from java_upgrade_planner_mcp.buildlog import BuildLogAnalysis, parse_build_log
from java_upgrade_planner_mcp.evidence import load_evidence
from java_upgrade_planner_mcp.hints import call, clip, plural
from java_upgrade_planner_mcp.jobs import make_job_id
from java_upgrade_planner_mcp.project import inspect_project
from java_upgrade_planner_mcp.rewrite import (
    build_maven_rewrite_command,
    get_recipe_index,
    require_recipes_enabled,
    parse_recipe_list,
    parse_unified_patch,
)
from java_upgrade_planner_mcp.rewrite_tools import _find_jdk_home_for_maven
from java_upgrade_planner_mcp.rules.flags import select_java_binary
from java_upgrade_planner_mcp.safety import (
    SafetyError,
    _guarded,
    resolve_allowed,
    run_tool,
    validate_maven_args,
    validate_module_name,
)
from java_upgrade_planner_mcp.scan_tools import _validate_target_java
from java_upgrade_planner_mcp.surefire import TestReportSummary, parse_surefire_reports
from java_upgrade_planner_mcp.workcopy import create_workcopy

if TYPE_CHECKING:
    from mcp.server.fastmcp import FastMCP
    from java_upgrade_planner_mcp.context import UpgradeContext
    from java_upgrade_planner_mcp.jobs import JobManager, JobRecord

_READ_ONLY = ToolAnnotations(
    readOnlyHint=True,
    destructiveHint=False,
    idempotentHint=True,
    openWorldHint=False,
)
_BUILD_ANNOTATIONS = ToolAnnotations(
    readOnlyHint=False,
    destructiveHint=False,
    idempotentHint=False,
    openWorldHint=True,
)
_TEXT_EXTS = frozenset({
    ".java", ".kt", ".groovy", ".scala", ".xml", ".properties", ".yml", ".yaml",
    ".factories", ".imports", ".md", ".txt", ".sh", ".bat", ".cmd",
})


def _snapshot_repo_texts(repo_dir: Path) -> dict[str, str]:
    snap: dict[str, str] = {}
    for p in sorted(repo_dir.rglob("*")):
        if not p.is_file():
            continue
        rel = p.relative_to(repo_dir).as_posix()
        if "/target/" in "/" + rel or "/build/" in "/" + rel:
            continue
        if p.suffix.lower() in _TEXT_EXTS or p.name in ("Dockerfile", "Jenkinsfile"):
            try:
                snap[rel] = p.read_text(encoding="utf-8", errors="replace")
            except OSError:
                pass
    return snap


def _compute_applied_patch(before: dict[str, str], repo_dir: Path) -> str:
    after = _snapshot_repo_texts(repo_dir)
    all_paths = sorted(set(before.keys()) | set(after.keys()))
    chunks: list[str] = []
    for rel in all_paths:
        old_s = before.get(rel)
        new_s = after.get(rel)
        if old_s == new_s:
            continue
        old_lines = (old_s or "").splitlines(keepends=True)
        new_lines = (new_s or "").splitlines(keepends=True)
        if old_s is None:
            hdr = [f"diff --git a/{rel} b/{rel}\n", "new file mode 100644\n"]
            a_lbl, b_lbl = "/dev/null", f"b/{rel}"
        elif new_s is None:
            hdr = [f"diff --git a/{rel} b/{rel}\n", "deleted file mode 100644\n"]
            a_lbl, b_lbl = f"a/{rel}", "/dev/null"
        else:
            hdr = [f"diff --git a/{rel} b/{rel}\n"]
            a_lbl, b_lbl = f"a/{rel}", f"b/{rel}"
        diff = list(difflib.unified_diff(old_lines, new_lines, fromfile=a_lbl, tofile=b_lbl))
        if diff:
            chunks.append("".join(hdr + diff))
    return "\n".join(chunks)


def _detect_running_jdk_label(env: dict[str, str], target_java: int, ctx: "UpgradeContext") -> str:
    jhome = env.get("JAVA_HOME", "")
    java_exe = ""
    if jhome:
        cand = Path(jhome) / "bin" / ("java.exe" if os.name == "nt" else "java")
        if cand.is_file():
            java_exe = str(cand)
    if not java_exe:
        java_exe, lbl, _ = select_java_binary(target_java, ctx)
        if not java_exe:
            return f"unknown JDK (--release {target_java})"
    code, out, err = run_tool([java_exe, "-version"], cwd=Path.cwd(), timeout=10)
    combined = (out or "") + "\n" + (err or "")
    vm = re.search(r'version\s+"([^"]+)"', combined)
    ver = vm.group(1) if vm else "unknown"
    return f"JDK {ver} (--release {target_java})"


def format_verify_job_result(rec: "JobRecord") -> str:
    """Format a completed `verify` job's module table, compile error groups, and test failures."""
    res = rec.result or {}
    if not res:
        return rec.summary or f"Job {rec.job_id} ({rec.status})"

    if res.get("apply_failed"):
        return "\n".join([
            f"❌ OpenRewrite apply (`runNoFork`) failed in job {rec.job_id}:",
            f"  {res.get('apply_error', rec.error or 'see job log')}",
            "",
            "Next",
            f"  1. {call('upgrade_job_status', job_id=rec.job_id)}",
        ])

    jdk_used = res.get("jdk_used", "unknown")
    t_java = res.get("target_java", 21)
    mod_rows = res.get("module_table", [])
    c_groups = res.get("compile_groups", [])
    t_groups = res.get("test_groups", [])
    t_sum = res.get("test_summary", {})
    mockito_warns = int(res.get("mockito_agent_warnings", 0))

    lines = [
        f"🏗️ Verify results — job {rec.job_id} (ran on {jdk_used}, target Java {t_java})",
        f"  • Applied patch: {res.get('files_changed', 0)} file(s) changed by OpenRewrite",
        f"  • Tests total:   {t_sum.get('total_tests', 0)} "
        f"(passed {t_sum.get('passed', 0)}, failed {t_sum.get('failures', 0)}, "
        f"errors {t_sum.get('errors', 0)}, skipped {t_sum.get('skipped', 0)})",
        "",
        f"{'Module':<24} {'Compile':<8} {'Tests (P/F/E/S)':<17} Remaining error groups",
    ]
    for mr in mod_rows:
        comp_str = "✅ ok" if mr["compile_status"] == "SUCCESS" else ("⏭️ skip" if mr["compile_status"] == "SKIPPED" else "❌ fail")
        ts = f"{mr['passed']}/{mr['failures']}/{mr['errors']}/{mr['skipped']}"
        err_g = ", ".join(mr.get("error_rules", [])) or "-"
        lines.append(f"  {clip(mr['module'], 22):<22} {comp_str:<8} {ts:<17} {err_g}")

    if c_groups:
        lines.extend(["", f"Remaining compiler errors ({len(c_groups)} group(s)):"])
        for cg in c_groups:
            rid = cg["rule_id"]
            mods = ", ".join(cg["modules"])
            locs = ", ".join(cg["locations"])
            lines.append(f"  • [{rid}] {cg['template']} — {plural(cg['count'], 'error')} ({mods})")
            lines.append(f"      sample: {clip(cg['sample_detail'], 110)}")
            lines.append(f"      at:     {locs}")

    if t_groups:
        lines.extend(["", f"Test failures & errors ({len(t_groups)} group(s)):"])
        for tg in t_groups:
            rid = tg["rule_id"]
            lines.append(f"  • [{rid}] {tg['exc_type']} — {plural(tg['count'], 'failure')}")
            lines.append(f"      root cause: {clip(tg['root_cause'], 110)}")
            if tg.get("first_app_frame"):
                lines.append(f"      app frame:  {tg['first_app_frame']}")
            lines.append(f"      tests:      {', '.join(tg['tests'][:3])}")
            lines.append(f"      Triage:     {tg['triage_hint']}")

    if mockito_warns:
        lines.append("")
        lines.append(
            f"  ⚠️ J21-006: Mockito emitted {plural(mockito_warns, 'dynamic agent loading warning')} (JEP 451). "
            "Configure mockito-core as a -javaagent in surefire argLine."
        )

    lines.extend([
        "",
        "Next",
        f"  1. {call('upgrade_estimate', repo_path=rec.repo_path, target_java=t_java, job_id=rec.job_id)}",
        f"  2. {call('upgrade_show_diff', job_id=rec.job_id)}",
    ])
    return "\n".join(lines)


def _format_build_log_analysis(analysis: BuildLogAnalysis, source_note: str) -> str:
    lines = [
        f"🏗️ Build log analysis ({analysis.build_tool}) — {source_note}",
    ]
    if analysis.module_statuses:
        mods = ", ".join(f"{m}:{s}" for m, s in analysis.module_statuses.items())
        lines.append(f"  • Modules: {mods}")
    if analysis.failed_tasks:
        lines.append(f"  • Failed tasks: {', '.join(analysis.failed_tasks)}")

    if not analysis.groups and analysis.succeeded:
        lines.append("✅ Build succeeded with 0 compiler errors.")
    elif not analysis.groups:
        lines.append("⚠️ Build failed, but no structured javac/kotlinc error lines were matched.")
    else:
        lines.append(f"Found {plural(len(analysis.errors), 'compiler error')} across {plural(len(analysis.groups), 'group')}:")
        lines.append("")
        for grp in analysis.groups:
            lines.append(f"  • [{grp.rule_id}] {grp.template} ({plural(grp.count, 'error')}, modules: {', '.join(grp.modules)})")
            lines.append(f"      sample: {clip(grp.sample_detail, 110)}")
            lines.append(f"      at:     {', '.join(grp.locations)}")

    lines.extend([
        "",
        "Next",
        f"  1. {call('upgrade_explain', rule_id=analysis.groups[0].rule_id if analysis.groups else 'J21-005')}",
    ])
    return "\n".join(lines)


def _format_surefire_summary(summary: TestReportSummary, target_label: str) -> str:
    lines = [
        f"🧪 Test report — {target_label} ({summary.xml_files_read} XML file(s))",
        f"  • Total: {summary.total_tests} | Passed: {summary.passed} | Failures: {summary.failures} | Errors: {summary.errors} | Skipped: {summary.skipped}",
    ]
    if summary.by_module:
        lines.extend(["", f"{'Module':<24} {'Tests':>6} {'Pass':>6} {'Fail':>6} {'Err':>6} {'Skip':>6}"])
        for mod, st in summary.by_module.items():
            lines.append(
                f"  {clip(mod, 22):<22} {st['tests']:>6} {st['passed']:>6} {st['failures']:>6} {st['errors']:>6} {st['skipped']:>6}"
            )
    if summary.groups:
        lines.extend(["", "Grouped failures:"])
        for g in summary.groups:
            lines.append(f"  • [{g.rule_id}] {g.exc_type} ({plural(g.count, 'failure')})")
            lines.append(f"      root cause: {clip(g.root_cause, 110)}")
            if g.first_app_frame:
                lines.append(f"      app frame:  {g.first_app_frame}")
            lines.append(f"      tests:      {', '.join(g.tests[:3])}")
            lines.append(f"      Triage:     {g.triage_hint}")
    elif summary.total_tests > 0:
        lines.append("✅ All tests passed.")

    if summary.mockito_agent_warnings:
        lines.append(
            f"\n⚠️ J21-006: Mockito emitted {plural(summary.mockito_agent_warnings, 'dynamic agent loading warning')}."
        )

    lines.extend(["", "Next", f"  1. {call('upgrade_check_environment')}"])
    return "\n".join(lines)


def register_verify_tools(mcp: "FastMCP", ctx: "UpgradeContext") -> None:
    """Register `upgrade_verify`, `upgrade_parse_build_log`, and `upgrade_test_report`."""

    @mcp.tool(annotations=_BUILD_ANNOTATIONS)
    @_guarded
    async def upgrade_verify(
        repo_path: str,
        recipes: str,
        target_java: int = 17,
        run_tests: bool = True,
        module: str = "",
    ) -> str:
        """Apply OpenRewrite recipes on a COPY of `repo_path`, compile with target JDK, and run tests.

        Never modifies the user's repository. Requires `UPGRADE_ALLOW_BUILD=true` (Maven only).
        Background jobs do not survive a server restart; poll progress with `upgrade_job_status`.

        Args:
            repo_path: Path to the repository root inside UPGRADE_ALLOWED_ROOTS.
            recipes: Comma-separated OpenRewrite recipe IDs to apply (`runNoFork`).
            target_java: Target Java LTS version (17 or 21).
            run_tests: Also run `mvn -fae test` if at least one module compiles (default True).
            module: Optional relative module folder or artifactId (`-pl <module> -am`).
        """
        def _work() -> str:
            t_java = _validate_target_java(target_java)
            repo_root = resolve_allowed(repo_path, ctx.settings.allowed_roots)
            require_recipes_enabled(ctx)
            recipe_list = parse_recipe_list(recipes)
            mod_clean = validate_module_name(module)
            proj = inspect_project(repo_root, ctx)

            if proj.build_tool == "gradle":
                return "❌ Gradle builds are read statically and never executed by this server."

            if not ctx.settings.allow_build:
                return (
                    "ℹ️ Building is off. Set UPGRADE_ALLOW_BUILD=true to let this server run Maven "
                    "on a copy of the repository (runs the project's plugins and tests).\n\n"
                    "Next\n"
                    f"  1. {call('upgrade_plan', repo_path=str(repo_root), target_java=t_java, target_boot=proj.boot_version or None)}"
                )

            if ctx.settings.maven_offline:
                idx = get_recipe_index(ctx, refresh=True)
                pver = ctx.settings.rewrite_plugin_version
                pjar = ctx.settings.m2_repo / "org" / "openrewrite" / "maven" / "rewrite-maven-plugin" / pver / f"rewrite-maven-plugin-{pver}.jar"
                missing = []
                if not pjar.is_file():
                    missing.append(f"org.openrewrite.maven:rewrite-maven-plugin:{pver}")
                missing.extend(idx.missing_coords)
                if missing:
                    cmds = "\n".join(f"  mvn -B dependency:get -Dartifact={c}" for c in missing)
                    return f"❌ Offline mode is enabled and required artifacts are missing from ~/.m2:\n{cmds}"

            if ctx.job_manager is None:
                raise SafetyError("❌ JobManager not initialized.")

            apply_cmd = build_maven_rewrite_command(ctx, "runNoFork", recipe_list, module=mod_clean)
            extra_args = validate_maven_args(ctx.settings.maven_args, ctx.settings.allowed_roots)
            base_mvn = ["mvn", "-B", "--no-transfer-progress", "-Dstyle.color=never"]
            if ctx.settings.maven_offline:
                base_mvn.append("-o")
            base_mvn.extend(extra_args)
            if mod_clean:
                base_mvn.extend(["-pl", mod_clean, "-am"])
            compile_cmd = [*base_mvn, f"-Dmaven.compiler.release={t_java}", "-fae", "clean", "test-compile"]
            test_cmd = [*base_mvn, f"-Dmaven.compiler.release={t_java}", "-fae", "test", "-Dsurefire.printSummary=true"]

            jid = make_job_id()
            wc = create_workcopy(repo_root, jid, ctx)
            known_mods = tuple(m.name for m in proj.modules)

            def _runner(rec: "JobRecord", jm: "JobManager") -> None:
                env = _find_jdk_home_for_maven(ctx, target_java=t_java)
                jdk_used = _detect_running_jdk_label(env, t_java, ctx)
                before_snap = _snapshot_repo_texts(wc.repo_dir)

                # Step 1: Apply OpenRewrite recipes
                rc_apply = jm.run_subprocess_for_job(rec.job_id, apply_cmd, cwd=wc.repo_dir, env=env, append_log=False)
                patch_text = _compute_applied_patch(before_snap, wc.repo_dir)
                saved_patch = wc.job_dir / "applied.patch"
                saved_patch.write_text(patch_text, encoding="utf-8")
                rec.patch_path = str(saved_patch)
                parsed_patch = parse_unified_patch(patch_text)

                if jm.is_cancelled(rec.job_id) or jm.is_timed_out(rec.job_id):
                    rec.returncode = rc_apply
                    return

                if rc_apply != 0:
                    rec.returncode = rc_apply
                    rec.result = {
                        "apply_failed": True,
                        "apply_error": "OpenRewrite runNoFork returned non-zero exit code; check job log.",
                        "jdk_used": jdk_used,
                        "target_java": t_java,
                    }
                    rec.summary = f"verify failed during OpenRewrite apply (exit {rc_apply})"
                    return

                # Step 2: Compile with target release
                rc_comp = jm.run_subprocess_for_job(rec.job_id, compile_cmd, cwd=wc.repo_dir, env=env, append_log=True)
                full_log = Path(rec.log_path).read_text(encoding="utf-8", errors="replace") if Path(rec.log_path).exists() else ""
                # Slice compile segment (after apply) for clean error parsing
                comp_marker = "Scanning for projects..."
                parts = full_log.split(comp_marker)
                compile_seg = comp_marker + parts[-1] if len(parts) >= 2 else full_log
                comp_analysis = parse_build_log(compile_seg, repo_hint=str(wc.repo_dir), known_modules=known_mods)

                # Determine whether at least one non-pom module compiled
                any_compiled = any(
                    m.packaging != "pom" and comp_analysis.module_statuses.get(m.name) == "SUCCESS"
                    for m in proj.modules
                ) or any((m_dir / "target" / "classes").is_dir() for m_dir in [wc.repo_dir / m.rel_folder for m in proj.modules])

                # Step 3: Run tests if requested and at least one module compiled
                rc_test = 0
                test_summary = TestReportSummary()
                if run_tests and any_compiled and not (jm.is_cancelled(rec.job_id) or jm.is_timed_out(rec.job_id)):
                    rc_test = jm.run_subprocess_for_job(rec.job_id, test_cmd, cwd=wc.repo_dir, env=env, append_log=True)
                    xmls = list(wc.repo_dir.rglob("target/surefire-reports/TEST-*.xml")) + list(
                        wc.repo_dir.rglob("target/failsafe-reports/TEST-*.xml")
                    )
                    test_summary = parse_surefire_reports(xmls)

                # Build per-module result rows
                module_table = []
                for m in proj.modules:
                    c_stat = comp_analysis.module_statuses.get(m.name, "SUCCESS" if rc_comp == 0 else "FAILURE")
                    ts = test_summary.by_module.get(m.name, {"passed": 0, "failures": 0, "errors": 0, "skipped": 0})
                    m_rules = sorted({e.rule_id for e in comp_analysis.errors if e.module == m.name})
                    m_test_rules = sorted({
                        g.rule_id
                        for g in test_summary.groups
                        if any(m.name in g.sample_xml for _ in [1])
                    })
                    module_table.append({
                        "module": m.name,
                        "compile_status": c_stat,
                        "passed": ts["passed"],
                        "failures": ts["failures"],
                        "errors": ts["errors"],
                        "skipped": ts["skipped"],
                        "error_rules": sorted(set(m_rules + m_test_rules)),
                    })

                rec.returncode = 0 if (rc_comp == 0 and (not run_tests or rc_test == 0)) else 1
                rec.result = {
                    "jdk_used": jdk_used,
                    "target_java": t_java,
                    "files_changed": len(parsed_patch),
                    "files": [
                        {
                            "path": pf.path,
                            "status": pf.status,
                            "added": pf.added,
                            "deleted": pf.deleted,
                            "diff_text": pf.diff_text,
                        }
                        for pf in parsed_patch
                    ],
                    "module_table": module_table,
                    "compile_groups": [
                        {
                            "template": cg.template,
                            "rule_id": cg.rule_id,
                            "count": cg.count,
                            "modules": list(cg.modules),
                            "module": cg.modules[0] if cg.modules else "(build)",
                            "locations": list(cg.locations),
                            "sample_detail": cg.sample_detail,
                        }
                        for cg in comp_analysis.groups
                    ],
                    "test_groups": [
                        {
                            "exc_type": tg.exc_type,
                            "root_cause": tg.root_cause,
                            "first_app_frame": tg.first_app_frame,
                            "rule_id": tg.rule_id,
                            "count": tg.count,
                            "tests": list(tg.tests),
                            "sample_xml": tg.sample_xml,
                            "triage_hint": tg.triage_hint,
                            "module": next((m.name for m in proj.modules if m.name in tg.sample_xml), "(build)"),
                        }
                        for tg in test_summary.groups
                    ],
                    "test_summary": {
                        "total_tests": test_summary.total_tests,
                        "passed": test_summary.passed,
                        "failures": test_summary.failures,
                        "errors": test_summary.errors,
                        "skipped": test_summary.skipped,
                    },
                    "mockito_agent_warnings": test_summary.mockito_agent_warnings,
                }
                rec.summary = (
                    f"verify passed ({test_summary.passed}/{test_summary.total_tests} tests)"
                    if rec.returncode == 0
                    else f"verify: {len(comp_analysis.errors)} compile error(s), {test_summary.failures + test_summary.errors} test failure(s)"
                )

            rec = ctx.job_manager.submit(
                kind="verify",
                repo_path=str(repo_root),
                workcopy_dir=str(wc.repo_dir),
                command=" && ".join([" ".join(apply_cmd), " ".join(compile_cmd)]),
                runner=_runner,
                job_id=jid,
            )
            return "\n".join([
                f"⏳ Started job {rec.job_id} (verify, {proj.name} → Java {t_java}, copy: {wc.files_copied} files).",
                "Next",
                f"  1. {call('upgrade_job_status', job_id=rec.job_id)}",
            ])

        return await anyio.to_thread.run_sync(_work)

    @mcp.tool(annotations=_READ_ONLY)
    @_guarded
    async def upgrade_parse_build_log(evidence: str) -> str:
        """Parse a Maven (`javac`) or Gradle (`javac` / `kotlinc`) build log and group errors by template and rule ID.

        Args:
            evidence: Pasted build log text or file path inside UPGRADE_ALLOWED_ROOTS.
        """
        def _work() -> str:
            ev = load_evidence(evidence, ctx)
            analysis = parse_build_log(ev.text)
            return _format_build_log_analysis(analysis, ev.note)

        return await anyio.to_thread.run_sync(_work)

    @mcp.tool(annotations=_READ_ONLY)
    @_guarded
    async def upgrade_test_report(path: str) -> str:
        """Parse Surefire / Failsafe `TEST-*.xml` reports from a folder or single XML file.

        Groups failures by exception type, root cause (following Spring ApplicationContext chains),
        and first application frame, with `java-incident-triage-mcp` hand-off suggestions.

        Args:
            path: Path to a surefire-reports directory, module/repo folder, or `TEST-*.xml` file inside UPGRADE_ALLOWED_ROOTS.
        """
        def _work() -> str:
            target = resolve_allowed(path, ctx.settings.allowed_roots)
            if target.is_file():
                xmls = [target]
            elif target.is_dir():
                xmls = sorted(target.rglob("TEST-*.xml"))
            else:
                raise SafetyError(f"❌ Path not found: {target}")
            if not xmls:
                return f"ℹ️ No `TEST-*.xml` files found under {target}.\n\nNext\n  1. {call('upgrade_check_environment')}"

            summary = parse_surefire_reports(xmls)
            return _format_surefire_summary(summary, str(target))

        return await anyio.to_thread.run_sync(_work)
