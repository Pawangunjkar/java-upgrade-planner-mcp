"""
Category 3 MCP tools: OpenRewrite recipe discovery, dry-run job submission, and diff inspection.

Author: Pawan Gunjkar (pawangunjkar@gmail.com)
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import TYPE_CHECKING

import anyio
from mcp.types import ToolAnnotations

from java_upgrade_planner_mcp.hints import call, clip, plural
from java_upgrade_planner_mcp.project import inspect_project
from java_upgrade_planner_mcp.rewrite import (
    analyze_dry_run,
    build_maven_rewrite_command,
    format_gradle_rewrite_instructions,
    get_recipe_index,
    require_recipes_enabled,
    parse_recipe_list,
)
from java_upgrade_planner_mcp.safety import SafetyError, _clamp, _guarded, resolve_allowed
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


def _find_jdk_home_for_maven(ctx: "UpgradeContext", target_java: int = 21) -> dict[str, str]:
    env = os.environ.copy()
    env["MAVEN_OPTS"] = "-Duser.language=en -Duser.country=US -Xmx1536m"
    jdk_home = ctx.settings.jdks.get(str(target_java))
    if jdk_home and jdk_home.is_dir():
        env["JAVA_HOME"] = str(jdk_home)
        return env
    # JAVA_HOME (which Maven uses) often still points at an old JDK while PATH has a modern one:
    # run Maven on the JDK of the `java` on PATH (UPGRADE_JDKS overrides this above).
    from java_upgrade_planner_mcp.scanner import _path_java_home

    home = _path_java_home()
    if home is not None and (home / "bin" / ("javac.exe" if os.name == "nt" else "javac")).is_file():
        env["JAVA_HOME"] = str(home)
    return env


def _format_dryrun_summary(job: "JobRecord") -> str:
    res = job.result or {}
    if not res.get("succeeded"):
        err = res.get("error_block") or job.error or "(no error output)"
        cause = res.get("likely_cause") or "OpenRewrite dry run failed."
        return "\n".join([
            f"❌ OpenRewrite dry run failed (job {job.job_id}):",
            f"  Likely cause: {cause}",
            "",
            "First [ERROR] block:",
            err,
        ])

    files = res.get("files", [])
    by_mod = res.get("by_module", {})
    # OpenRewrite lists every recipe in the chain for a file; show the ones that were asked for.
    active = set(res.get("active_recipes", []))

    def _asked(recipes: list) -> list:
        picked = [r for r in recipes if r in active]
        return picked or list(recipes)[:1]

    by_rec: dict = {}
    for f in files:
        for rid in _asked(f.get("recipes", [])):
            by_rec[rid] = by_rec.get(rid, 0) + 1
    added_files = [f["path"] for f in files if f.get("status") == "added"]
    deleted_files = [f["path"] for f in files if f.get("status") == "deleted"]

    lines = [
        f"🔧 OpenRewrite dry-run summary — job {job.job_id} ({plural(len(files), 'file')} would change)",
    ]
    if res.get("estimated_time_saved"):
        lines.append(f"ℹ️ OpenRewrite estimated time saved: {res['estimated_time_saved']}")
    if added_files:
        lines.append(f"  + Added files ({len(added_files)}): {', '.join(added_files)}")
    if deleted_files:
        lines.append(f"  - Deleted files ({len(deleted_files)}): {', '.join(deleted_files)}")

    if by_mod:
        lines.extend(["", "Files by module:"])
        for m, cnt in sorted(by_mod.items(), key=lambda kv: (-kv[1], kv[0])):
            lines.append(f"  • {m:<24} {plural(cnt, 'file')}")

    if by_rec:
        lines.extend(["", "Files by requested recipe:"])
        for rid, cnt in sorted(by_rec.items(), key=lambda kv: (-kv[1], kv[0]))[:15]:
            lines.append(f"  • {rid:<60} {plural(cnt, 'file')}")

    lines.extend(["", f"{'File':<58} {'Status':<9} {'+':>5} {'-':>5}  Recipes"])
    for f in files:
        recs = ", ".join(r.rsplit(".", 1)[-1] for r in _asked(f.get("recipes", [])))
        lines.append(
            f"  {clip(f['path'], 56):<56} {f['status']:<9} {f['added']:>5} {f['deleted']:>5}  {recs}"
        )

    lines.extend([
        "",
        "Next",
        f"  1. {call('upgrade_show_diff', job_id=job.job_id, file=files[0]['path'] if files else None)}",
        f"  2. {call('upgrade_verify', repo_path=job.repo_path, recipes=','.join(res.get('active_recipes', [])), target_java=21)}",
    ])
    return "\n".join(lines)


def register_rewrite_tools(mcp: "FastMCP", ctx: "UpgradeContext") -> None:
    """Register `upgrade_list_recipes`, `upgrade_rewrite_dry_run`, and `upgrade_show_diff`."""

    @mcp.tool(annotations=_READ_ONLY)
    @_guarded
    async def upgrade_list_recipes(filter: str = "") -> str:
        """List OpenRewrite recipes indexed from pinned recipe jars in `~/.m2/repository`.

        Args:
            filter: Optional substring filter matched against recipe ID, display name, or description.
        """
        def _work() -> str:
            idx = get_recipe_index(ctx, refresh=True)
            if not idx.recipes:
                missing_cmds = "\n".join(
                    f"  mvn -B dependency:get -Dartifact={c}" for c in (idx.missing_coords or ctx.settings.rewrite_recipes)
                )
                return (
                    f"⚠️ No OpenRewrite recipe jars found in {ctx.settings.m2_repo}.\n"
                    f"Download the pinned artifacts with:\n{missing_cmds}\n\n"
                    f"Next\n  1. {call('upgrade_check_environment')}"
                )

            q = (filter or "").strip().lower()
            items = [
                r
                for r in idx.recipes.values()
                if not q or q in r.id.lower() or q in r.display_name.lower() or q in r.description.lower()
            ]
            items.sort(key=lambda r: (r.imperative, r.id))
            shown = items[:80]

            lines = [
                f"🔧 OpenRewrite recipe index — {plural(len(items), 'recipe')} matched "
                f"(from {len(idx.jars_scanned)} jar(s); showing {len(shown)})",
                "",
                f"{'Recipe ID':<64} {'Display Name':<34} Jar",
            ]
            for r in shown:
                lines.append(
                    f"  {clip(r.id, 62):<62} {clip(r.display_name, 32):<32} {r.jar}"
                )
            if len(items) > len(shown):
                lines.append(f"\nℹ️ Narrow results with `filter=...` ({len(items) - len(shown)} more).")

            lines.extend([
                "",
                "Next",
                f"  1. {call('upgrade_plan', repo_path=None, target_java=21, target_boot='3.4')}",
            ])
            return "\n".join(lines)

        return await anyio.to_thread.run_sync(_work)

    @mcp.tool(annotations=_BUILD_ANNOTATIONS)
    @_guarded
    async def upgrade_rewrite_dry_run(
        repo_path: str,
        recipes: str,
        module: str = "",
    ) -> str:
        """Run OpenRewrite `dryRunNoFork` on a filtered COPY of `repo_path` in a background job.

        Requires `UPGRADE_ALLOW_BUILD=true` for Maven projects (runs Maven plugins on the copy,
        never the original repository). Gradle projects receive copy-pasteable plugin instructions.
        Background jobs do not survive a server restart; poll progress with `upgrade_job_status`.

        Args:
            repo_path: Path to the repository root inside UPGRADE_ALLOWED_ROOTS.
            recipes: Comma-separated OpenRewrite recipe IDs to dry-run.
            module: Optional relative module folder or artifactId to scope (`-pl <module> -am`).
        """
        def _work() -> str:
            repo_root = resolve_allowed(repo_path, ctx.settings.allowed_roots)
            require_recipes_enabled(ctx)
            recipe_list = parse_recipe_list(recipes)
            proj = inspect_project(repo_root, ctx)

            if proj.build_tool == "gradle":
                return format_gradle_rewrite_instructions(ctx, recipe_list)

            if not ctx.settings.allow_build:
                return (
                    "ℹ️ Building is off. Set UPGRADE_ALLOW_BUILD=true to let this server run Maven "
                    "on a copy of the repository (runs the project's plugins and tests).\n\n"
                    "Next\n"
                    f"  1. {call('upgrade_plan', repo_path=str(repo_root), target_java=21, target_boot='3.4' if proj.boot_version else None)}"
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

            cmd = build_maven_rewrite_command(ctx, "dryRunNoFork", recipe_list, module=module)
            if ctx.job_manager is None:
                raise SafetyError("❌ JobManager not initialized.")

            from java_upgrade_planner_mcp.jobs import make_job_id
            jid = make_job_id()
            wc = create_workcopy(repo_root, jid, ctx)

            def _runner(rec: "JobRecord", jm: "JobManager") -> None:
                env = _find_jdk_home_for_maven(ctx, target_java=21)
                rc = jm.run_subprocess_for_job(rec.job_id, cmd, cwd=wc.repo_dir, env=env)
                rec.returncode = rc
                log_text = Path(rec.log_path).read_text(encoding="utf-8", errors="replace") if Path(rec.log_path).exists() else ""
                default_patch = wc.repo_dir / "target" / "rewrite" / "rewrite.patch"
                patch_path = default_patch if default_patch.is_file() else None
                patch_text = patch_path.read_text(encoding="utf-8", errors="replace") if patch_path else ""
                if patch_path:
                    # Copy patch next to job log so it survives workcopy pruning if needed
                    saved_patch = wc.job_dir / "rewrite.patch"
                    saved_patch.write_text(patch_text, encoding="utf-8")
                    rec.patch_path = str(saved_patch)

                analysis = analyze_dry_run(log_text, patch_text, rc, project=proj)
                rec.result = {
                    "succeeded": analysis.succeeded,
                    "active_recipes": recipe_list,
                    "files": [
                        {
                            "path": pf.path,
                            "status": pf.status,
                            "added": pf.added,
                            "deleted": pf.deleted,
                            "recipes": list(pf.recipes),
                            "diff_text": pf.diff_text,
                        }
                        for pf in analysis.files
                    ],
                    "by_recipe": analysis.by_recipe,
                    "by_module": analysis.by_module,
                    "estimated_time_saved": analysis.estimated_time_saved,
                    "error_block": analysis.error_block,
                    "likely_cause": analysis.likely_cause,
                }
                rec.summary = (
                    f"dryRun succeeded: {plural(len(analysis.files), 'file')} would change"
                    if analysis.succeeded
                    else f"dryRun failed: {analysis.likely_cause}"
                )

            rec = ctx.job_manager.submit(
                kind="dry_run",
                repo_path=str(repo_root),
                workcopy_dir=str(wc.repo_dir),
                command=" ".join(cmd),
                runner=_runner,
                job_id=jid,
            )
            return "\n".join([
                f"⏳ Started job {rec.job_id} (dry_run, {proj.name} copy: {wc.files_copied} files).",
                "Next",
                f"  1. {call('upgrade_job_status', job_id=rec.job_id)}",
            ])

        return await anyio.to_thread.run_sync(_work)

    @mcp.tool(annotations=_READ_ONLY)
    @_guarded
    async def upgrade_show_diff(
        job_id: str,
        file: str = "",
        offset: int = 0,
        max_lines: int = 400,
    ) -> str:
        """Show the OpenRewrite dry-run or verify diff summary, or paged unified hunks for a specific file.

        Args:
            job_id: Completed `dry_run` or `verify` job ID.
            file: Optional relative file path inside the repository to view its diff hunks.
            offset: Line offset when paging a file diff or patch (default 0).
            max_lines: Maximum lines to return (1..800, default 400).
        """
        def _work() -> str:
            if ctx.job_manager is None:
                raise SafetyError("❌ JobManager not initialized.")
            rec = ctx.job_manager.get(job_id.strip())
            if rec is None:
                raise SafetyError(f"❌ Unknown job_id {job_id!r}.")
            if rec.status in ("queued", "running"):
                return f"⏳ Job {rec.job_id} is still {rec.status}.\n\nNext\n  1. {call('upgrade_job_status', job_id=rec.job_id)}"

            res = rec.result or {}
            if rec.kind == "dry_run" and not res.get("succeeded"):
                return _format_dryrun_summary(rec)

            files = res.get("files", [])
            if not file.strip():
                if rec.kind == "dry_run":
                    return _format_dryrun_summary(rec)
                # Verify patch summary
                if not files and rec.patch_path and Path(rec.patch_path).is_file():
                    from java_upgrade_planner_mcp.rewrite import parse_unified_patch
                    pfs = parse_unified_patch(Path(rec.patch_path).read_text(encoding="utf-8", errors="replace"))
                    files = [
                        {"path": pf.path, "status": pf.status, "added": pf.added, "deleted": pf.deleted, "diff_text": pf.diff_text}
                        for pf in pfs
                    ]
                if not files:
                    return f"ℹ️ No diff recorded for job {rec.job_id}."
                lines = [f"🔧 Applied diff summary — job {rec.job_id} ({plural(len(files), 'file')} changed)", ""]
                for f in files:
                    lines.append(f"  {clip(f['path'], 58):<58} {f['status']:<9} +{f['added']} -{f['deleted']}")
                lines.extend(["", "Next", f"  1. {call('upgrade_show_diff', job_id=rec.job_id, file=files[0]['path'])}"])
                return "\n".join(lines)

            target_f = file.strip().replace("\\", "/")
            match = next((f for f in files if f["path"].replace("\\", "/") == target_f), None)
            if match is None:
                raise SafetyError(f"❌ File {file!r} not found in diff of job {rec.job_id}.")

            diff_lines = (match.get("diff_text") or "").splitlines()
            total = len(diff_lines)
            lim = _clamp(max_lines, 1, 800, 400)
            off = _clamp(offset, 0, max(0, total), 0)
            slice_lines = diff_lines[off : off + lim]
            header = f"🔧 Diff for {match['path']} (job {rec.job_id}, lines {off + 1}–{off + len(slice_lines)} of {total})"
            out = [header, "", *slice_lines, "", "Next"]
            if off + len(slice_lines) < total:
                out.append(f"  1. {call('upgrade_show_diff', job_id=rec.job_id, file=match['path'], offset=off + lim)}")
            else:
                out.append(f"  1. {call('upgrade_show_diff', job_id=rec.job_id)}")
            return "\n".join(out)

        return await anyio.to_thread.run_sync(_work)
