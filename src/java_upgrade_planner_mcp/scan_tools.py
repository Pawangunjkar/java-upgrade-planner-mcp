"""
Category 1 MCP tools: repository upgrade scanning, findings drill-down, rule explanation,
Spring Boot configuration metadata check, dependency readiness, JVM flag verification, and jdeps.

Author: Pawan Gunjkar (pawangunjkar@gmail.com)
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Optional

import anyio
from mcp.types import ToolAnnotations

from java_upgrade_planner_mcp.hints import call, clip, plural
from java_upgrade_planner_mcp.jars import inspect_project_jars
from java_upgrade_planner_mcp.project import inspect_project
from java_upgrade_planner_mcp.properties import check_spring_properties
from java_upgrade_planner_mcp.rules import get_rule, suggest_rule_ids
from java_upgrade_planner_mcp.rules.build import LIB_MIN_VERSIONS, version_lt
from java_upgrade_planner_mcp.rules.flags import check_flag_on_jdk, extract_jvm_flags, select_java_binary
from java_upgrade_planner_mcp.safety import SafetyError, _clamp, _guarded, resolve_allowed
from java_upgrade_planner_mcp.scanner import ScanResult, run_jdeps_check, scan_project

if TYPE_CHECKING:
    from mcp.server.fastmcp import FastMCP
    from java_upgrade_planner_mcp.context import UpgradeContext

_READ_ONLY = ToolAnnotations(
    readOnlyHint=True,
    destructiveHint=False,
    idempotentHint=True,
    openWorldHint=False,
)


def _validate_target_java(target_java: int) -> int:
    if target_java not in (17, 21):
        raise SafetyError(f"❌ Unsupported target_java={target_java}. Supported 1.0 targets are 17 and 21.")
    return target_java


def _format_target_header(target_java: int, target_boot: str, jakarta: bool) -> str:
    parts = [f"Java {target_java}"]
    if target_boot:
        parts.append(f"Spring Boot {target_boot}")
    if jakarta:
        parts.append("jakarta")
    return " + ".join(parts)


def _try_estimate(scan: ScanResult, ctx: "UpgradeContext"):
    try:
        from java_upgrade_planner_mcp.estimate import estimate_from_scan  # type: ignore
        return estimate_from_scan(scan, ctx)
    except ImportError:
        return None


def register_scan_tools(mcp: "FastMCP", ctx: "UpgradeContext") -> None:
    """Register the 7 repository scan & static check tools."""

    @mcp.tool(annotations=_READ_ONLY)
    @_guarded
    async def upgrade_scan_project(
        repo_path: str,
        target_java: int = 17,
        target_boot: str = "",
        target_jakarta: str = "auto",
    ) -> str:
        """Scan a Java Maven or Gradle repository for breaking changes, runtime hints, and upgrade effort.

        Reads source, resource, and build files statically (never modifies the repository or runs Gradle/Maven).
        Requires `repo_path` inside UPGRADE_ALLOWED_ROOTS. Supported `target_java`: 17 or 21.

        Args:
            repo_path: Path to the Java repository root.
            target_java: Target Java LTS version (17 or 21).
            target_boot: Target Spring Boot version (e.g. '' for none, '3', or '3.4').
            target_jakarta: 'auto' (enabled for Boot 3), 'true', or 'false'.
        """
        def _work() -> str:
            t_java = _validate_target_java(target_java)
            scan = scan_project(
                repo_path,
                ctx,
                target_java=t_java,
                target_boot=target_boot,
                target_jakarta=target_jakarta,
            )
            proj = scan.project
            ctx.last_scans[str(proj.repo_root)] = scan

            est = _try_estimate(scan, ctx)
            if est is not None:
                ctx.last_estimates[str(proj.repo_root)] = est

            hdr_target = _format_target_header(t_java, target_boot, scan.target_jakarta)
            mod_word = plural(len(proj.modules), "module")
            counts = proj.scan_counts

            lines = [
                f"🧭 Upgrade scan — {proj.name} ({proj.build_tool.title()}, {mod_word}) → {hdr_target}",
                f"ℹ️ Read {plural(counts.source_files, 'source file')}, "
                f"{plural(counts.resource_files, 'resource file')}, "
                f"{plural(counts.build_files, 'build file')} "
                f"(skipped {counts.skipped_generated_files} generated {'file' if counts.skipped_generated_files == 1 else 'files'})",
                "",
                "Current state",
                f"  Java       {proj.java_version:<6} {proj.java_evidence or 'not declared'}",
            ]
            if proj.boot_version:
                lines.append(f"  Boot       {proj.boot_version:<6} {proj.boot_evidence}")
            if proj.spring_cloud_version:
                lines.append(f"  Cloud      {proj.spring_cloud_version:<6} {proj.spring_cloud_evidence}")
            lines.append(f"  Container  {proj.container_info}  {proj.container_evidence}".rstrip())
            lines.append(f"  Tests      {proj.test_stack}")
            if proj.runtime_hints:
                hint_summary = ", ".join(f"{h.summary} ({h.file_rel}:{h.line})" for h in proj.runtime_hints[:4])
                lines.append(f"  Runtime    {hint_summary}")
            if proj.java_conflicts:
                for c in proj.java_conflicts:
                    lines.append(f"  ⚠️ {c}")
            for note in proj.notes:
                lines.append(f"  ℹ️ {note}")

            if scan.unchecked:
                lines.extend(["", "⚠️ Not checked"])
                lines.extend(f"  • {u}" for u in scan.unchecked)

            # Findings by module table
            mod_order = ["(build)"] + [m.name for m in proj.modules]
            by_mod: dict[str, dict[str, int]] = {m: {"blocker": 0, "behaviour": 0, "deprecation": 0} for m in mod_order}
            for f in scan.findings:
                bucket = by_mod.setdefault(f.module, {"blocker": 0, "behaviour": 0, "deprecation": 0})
                bucket[f.severity] = bucket.get(f.severity, 0) + 1

            est_map = {me.module: me for me in est.modules} if est is not None else {}
            lines.extend([
                "",
                f"{'Findings by module':<32} {'blocker':>7}  {'behaviour':>9}  {'deprecation':>11}   effort",
            ])
            for mname in mod_order:
                c_map = by_mod.get(mname, {"blocker": 0, "behaviour": 0, "deprecation": 0})
                if mname != "(build)" and mname in scan.not_enough_data_modules and sum(c_map.values()) == 0:
                    eff_str = "not enough data (0 readable sources)"
                elif mname in est_map:
                    me = est_map[mname]
                    eff_str = f"{me.bucket:<2} ({me.points:.1f})"
                else:
                    eff_str = f"{sum(c_map.values())} findings"
                lines.append(
                    f"  {clip(mname, 30):<30} {c_map['blocker']:>7}  {c_map['behaviour']:>9}  {c_map['deprecation']:>11}   {eff_str}"
                )

            # Top rules
            by_rule: dict[str, list] = {}
            for f in scan.findings:
                by_rule.setdefault(f.rule_id, []).append(f)

            if by_rule:
                lines.extend(["", "Top rules"])
                ranked_rules = sorted(
                    by_rule.items(),
                    key=lambda kv: (
                        0 if any(x.severity == "blocker" for x in kv[1]) else 1,
                        -len(kv[1]),
                        kv[0],
                    ),
                )[:10]
                for rid, flist in ranked_rules:
                    r_obj = get_rule(rid)
                    title = r_obj.title if r_obj else flist[0].title
                    file_count = len({x.file for x in flist})
                    auto = ", ".join(r_obj.automated_by) if (r_obj and r_obj.automated_by) else "manual"
                    lines.append(
                        f"  {rid:<16} {clip(title, 42):<42} {plural(len(flist), 'hit'):>8}  "
                        f"{plural(file_count, 'file'):>8}  automated: {auto}"
                    )
            else:
                lines.extend(["", "✅ No upgrade blockers or behaviour changes detected for these targets" + (", apart from what was not checked." if scan.unchecked else ".")])

            if est is not None:
                lines.extend(["", "Effort is a planning estimate from the findings above, not a quote."])

            repo_str = str(proj.repo_root)
            lines.extend([
                "",
                "Next",
                f"  1. {call('upgrade_plan', repo_path=repo_str, target_java=t_java, target_boot=target_boot)}",
                f"  2. {call('upgrade_findings', repo_path=repo_str, module=proj.modules[0].name if proj.modules else None)}",
                f"  3. {call('upgrade_check_dependencies', repo_path=repo_str, target_java=t_java, target_boot=target_boot)}",
            ])
            return "\n".join(lines)

        return await anyio.to_thread.run_sync(_work)

    @mcp.tool(annotations=_READ_ONLY)
    @_guarded
    async def upgrade_findings(
        repo_path: str,
        rule_id: str = "",
        module: str = "",
        severity: str = "",
        include_tests: bool = True,
        max_items: int = 50,
        offset: int = 0,
    ) -> str:
        """List individual upgrade findings with file:line and 1-line snippets, grouped by rule.

        Reuses the last scan for `repo_path` if available, or runs a full scan (Java 21 + Boot 3 + Jakarta).

        Args:
            repo_path: Path to the Java repository root.
            rule_id: Optional rule ID filter (e.g. 'JKT-persistence' or 'J21-005').
            module: Optional module name filter.
            severity: Optional severity filter ('blocker', 'behaviour', 'deprecation').
            include_tests: Include findings from `src/test/**` (default True).
            max_items: Maximum findings to display (1..200, default 50).
            offset: Offset for paging through findings (default 0).
        """
        def _work() -> str:
            repo_root = resolve_allowed(repo_path, ctx.settings.allowed_roots)
            scan = ctx.last_scans.get(str(repo_root))
            if scan is None:
                scan = scan_project(repo_root, ctx, target_java=21, target_boot="3", target_jakarta="auto")
                ctx.last_scans[str(repo_root)] = scan

            items = list(scan.findings)
            if rule_id.strip():
                rid_l = rule_id.strip().lower()
                items = [f for f in items if f.rule_id.lower() == rid_l]
            if module.strip():
                mod_l = module.strip().lower()
                items = [f for f in items if f.module.lower() == mod_l]
            if severity.strip():
                sev_l = severity.strip().lower()
                items = [f for f in items if f.severity.lower() == sev_l]
            if not include_tests:
                items = [f for f in items if f.scope != "test"]

            total = len(items)
            limit = _clamp(max_items, 1, 200, 50)
            off = _clamp(offset, 0, max(0, total), 0)
            page = items[off : off + limit]

            if total == 0:
                return (
                    f"ℹ️ No findings matched in {scan.project.name} "
                    f"(filters: rule_id={rule_id or 'any'}, module={module or 'any'}, severity={severity or 'any'}).\n\n"
                    f"Next\n  1. {call('upgrade_scan_project', repo_path=str(repo_root), target_java=scan.target_java, target_boot=scan.target_boot)}"
                )

            grouped: dict[str, list] = {}
            for f in page:
                grouped.setdefault(f.rule_id, []).append(f)

            lines = [
                f"🧭 Upgrade findings — {scan.project.name} (showing {off + 1}–{off + len(page)} of {plural(total, 'finding')})",
                "",
            ]
            for rid, flist in grouped.items():
                r_obj = get_rule(rid)
                sev = flist[0].severity
                title = r_obj.title if r_obj else flist[0].title
                lines.append(f"[{rid}] {title} ({sev}, {plural(len(flist), 'hit')})")
                for f in flist:
                    tag = f" [{f.scope}]" if f.scope == "test" else ""
                    lines.append(f"  • {f.module}  {f.file}:{f.line}{tag}  {clip(f.snippet, 100)}")
                lines.append("")

            lines.append("Next")
            first_rid = page[0].rule_id
            lines.append(f"  1. {call('upgrade_explain', rule_id=first_rid)}")
            if off + len(page) < total:
                lines.append(
                    f"  2. {call('upgrade_findings', repo_path=str(repo_root), rule_id=rule_id or None, module=module or None, offset=off + limit)}"
                )
            else:
                lines.append(f"  2. {call('upgrade_plan', repo_path=str(repo_root), target_java=scan.target_java, target_boot=scan.target_boot)}")
            return "\n".join(lines)

        return await anyio.to_thread.run_sync(_work)

    @mcp.tool(annotations=_READ_ONLY)
    @_guarded
    async def upgrade_explain(rule_id: str) -> str:
        """Show the full rule reference card (explanation, fix, OpenRewrite recipes, and official link).

        Args:
            rule_id: Catalogue rule ID (e.g. 'J17-002', 'JKT-servlet', 'SB3-003').
        """
        def _work() -> str:
            r = get_rule(rule_id)
            if r is None:
                suggestions = suggest_rule_ids(rule_id, limit=5)
                lines = [
                    f"❌ Unknown rule ID {rule_id!r}. Closest matches:",
                    *[f"  • {s}" for s in suggestions],
                    "",
                    "Next",
                    f"  1. {call('upgrade_explain', rule_id=suggestions[0].split(' — ', 1)[0])}",
                ]
                return "\n".join(lines)

            auto = ", ".join(r.automated_by) if r.automated_by else "none (manual change)"
            targets = ", ".join(sorted(r.targets))
            return "\n".join([
                f"🧭 {r.id} — {r.title}",
                f"  • Severity:    {r.severity}",
                f"  • Targets:     {targets}",
                f"  • Automated:   {auto}",
                f"  • Effort:      fixed {r.effort[0]} + {r.effort[1]}/hit",
                f"  • Explanation: {r.explanation}",
                f"  • Fix:         {r.fix}",
                f"  • Reference:   {r.reference}",
                "",
                "Next",
                f"  1. {call('upgrade_findings', repo_path=None, rule_id=r.id)}",
            ])

        return await anyio.to_thread.run_sync(_work)

    @mcp.tool(annotations=_READ_ONLY)
    @_guarded
    async def upgrade_check_properties(repo_path: str, target_boot: str = "3.4") -> str:
        """Check application*.properties and application*.yml/.yaml against target Spring Boot metadata (SB3-PROPS).

        Reads `META-INF/spring-configuration-metadata.json` and `additional-spring-configuration-metadata.json`
        from the target Spring Boot jars in `~/.m2/repository`.

        Args:
            repo_path: Path to the repository root.
            target_boot: Target Spring Boot version (e.g. '3.4' or '3.4.1').
        """
        def _work() -> str:
            repo_root = resolve_allowed(repo_path, ctx.settings.allowed_roots)
            rep = check_spring_properties(repo_root, target_boot, ctx)
            lines = [
                f"🧭 Spring Boot property check ({'SB4' if target_boot.startswith('4') else 'SB3'}-PROPS) — target Boot {rep.target_boot_version}",
                f"ℹ️ Scanned {plural(rep.files_scanned, 'config file')} against {len(rep.jars_used)} metadata jar(s): {', '.join(rep.jars_used) or 'none'}",
            ]
            if rep.missing_jars:
                lines.append("⚠️ Missing Spring Boot metadata jar(s) in ~/.m2:")
                for coord in rep.missing_jars:
                    lines.append(f"  • {coord} -> fetch with: mvn -B dependency:get -Dartifact={coord} -Dtransitive=false")

            if not rep.matches:
                if rep.missing_jars:
                    lines.append("⚠️ Nothing found in the metadata that is available. This is not a full check until the jars above are downloaded.")
                else:
                    lines.append("✅ No removed or deprecated Spring Boot properties found.")
            else:
                errors = [m for m in rep.matches if m.level == "error"]
                warns = [m for m in rep.matches if m.level != "error"]
                lines.append(f"Found {plural(len(errors), 'removed key')} and {plural(len(warns), 'deprecated key')}:")
                lines.append("")
                for m in rep.matches:
                    tag = "❌ removed" if m.level == "error" else "⚠️ deprecated"
                    repl = f" -> {m.replacement}" if m.replacement else " (no direct replacement)"
                    lines.append(f"  • {tag}  {m.file_rel}:{m.line}  {m.key}{repl}")
                    if m.reason:
                        lines.append(f"      reason: {m.reason}")

            lines.extend([
                "",
                "Next",
                f"  1. {call('upgrade_scan_project', repo_path=str(repo_root), target_java=21, target_boot=rep.target_boot_version)}",
            ])
            return "\n".join(lines)

        return await anyio.to_thread.run_sync(_work)

    @mcp.tool(annotations=_READ_ONLY)
    @_guarded
    async def upgrade_check_dependencies(
        repo_path: str,
        target_java: int = 17,
        target_boot: str = "",
    ) -> str:
        """Check library minimum versions (BLD-002), JAR javax/jakarta bytecode (JKT-JARS), Spring Cloud, and container generation.

        Args:
            repo_path: Path to the repository root.
            target_java: Target Java version (17 or 21).
            target_boot: Target Spring Boot version (e.g. '3.4' or '').
        """
        def _work() -> str:
            t_java = _validate_target_java(target_java)
            proj = inspect_project(repo_path, ctx)
            lines = [
                f"📦 Dependency & container check — {proj.name} → {_format_target_header(t_java, target_boot, target_boot.startswith(('3', '4')))}",
                "",
                "Library minimum versions (BLD-002)",
            ]

            bld_hits: list[str] = []
            seen_items: set[tuple[str, str, str, str]] = set()
            for d in proj.all_deps:
                key = (d.pom_rel, d.group_id, d.artifact_id, d.resolved_version)
                if key in seen_items or not d.resolved_version or "${" in d.resolved_version:
                    continue
                seen_items.add(key)
                for spec in LIB_MIN_VERSIONS:
                    if d.group_id == spec.group_id and d.artifact_id == spec.artifact_id:
                        req = spec.min_java21 if t_java >= 21 else spec.min_java17
                        if version_lt(d.resolved_version, req):
                            bld_hits.append(f"  ❌ {d.pom_rel}:{d.line}  {spec.display_name} {d.resolved_version} < {req} (Java {t_java})"
                                            + (f" — {d.note}" if d.note else ""))
            for pl in proj.all_plugins:
                key = (pl.pom_rel, pl.group_id, pl.artifact_id, pl.resolved_version)
                if key in seen_items or not pl.resolved_version or "${" in pl.resolved_version:
                    continue
                seen_items.add(key)
                for spec in LIB_MIN_VERSIONS:
                    if pl.group_id == spec.group_id and pl.artifact_id == spec.artifact_id:
                        req = spec.min_java21 if t_java >= 21 else spec.min_java17
                        if version_lt(pl.resolved_version, req):
                            bld_hits.append(f"  ❌ {pl.pom_rel}:{pl.line}  {spec.display_name} {pl.resolved_version} < {req} (Java {t_java})")

            if bld_hits:
                lines.extend(bld_hits)
            else:
                lines.append("  ✅ All libraries/plugins with a known version meet verified minimum versions.")
            lines.extend(f"  ⚠️ Not checked: {u}" for u in proj.unchecked)

            lines.extend(["", "Servlet container & Spring Cloud"])
            lines.append(f"  • Container: {proj.container_info} ({proj.container_evidence or 'n/a'})")
            if target_boot.startswith(("3", "4")) and ("(javax)" in proj.container_info or "WAR" in proj.container_info):
                lines.append("    ❌ JKT-CONTAINER: Jakarta EE / Boot 3 requires Tomcat 10.1+ or Jetty 11+/12+ (Boot 4: Tomcat 11 or Jetty 12.1).")
            if proj.spring_cloud_version:
                lines.append(f"  • Spring Cloud: {proj.spring_cloud_version} ({proj.spring_cloud_evidence})")
                if target_boot.startswith("3") and proj.spring_cloud_version.startswith(("2020.", "2021.", "Hoxton", "Greenwich")):
                    lines.append("    ❌ SB3-016: Spring Cloud 2020.x/2021.x does not support Spring Boot 3.x (use 2022.0+ / 2023.0+ / 2024.0+).")

            # JKT-JARS constant-pool scan of ~/.m2 jars (skipping in-repo sibling modules)
            in_repo_mods = {(m.group_id, m.artifact_id) for m in proj.modules if m.artifact_id}
            dep_coords = [
                (d.group_id, d.artifact_id, d.resolved_version)
                for d in proj.all_deps
                if (d.group_id, d.artifact_id) not in in_repo_mods
            ]
            jar_reps, missing_jars = inspect_project_jars(dep_coords, ctx)
            lines.extend(["", f"Dependency JAR bytecode scan (JKT-JARS, {len(jar_reps)} cached ~/.m2 jar(s) inspected)"])
            javax_jars = [jr for jr in jar_reps if jr.status in ("javax_only", "both")]
            if javax_jars:
                for jr in javax_jars[:20]:
                    top_pkgs = ", ".join(f"{k} ({v} classes)" for k, v in sorted(jr.javax_packages.items(), key=lambda kv: -kv[1])[:3])
                    kind_lbl = "both javax & jakarta" if jr.status == "both" else "not Jakarta-ready in this version"
                    lines.append(f"  • {jr.coordinates}: references {top_pkgs} — {kind_lbl}. Look for a newer version or a `jakarta` classifier.")
            elif jar_reps:
                lines.append("  ✅ Inspected JARs in ~/.m2 have no moved javax.* bytecode references.")
            else:
                lines.append("  ℹ️ No resolved dependency JARs found in ~/.m2 to inspect.")
            if missing_jars:
                lines.append(
                    f"  ℹ️ {plural(len(missing_jars), 'declared dependency', 'declared dependencies')} not yet in ~/.m2 "
                    f"(first 5: {', '.join(missing_jars[:5])})."
                )

            lines.extend([
                "",
                "Next",
                f"  1. {call('upgrade_plan', repo_path=str(proj.repo_root), target_java=t_java, target_boot=target_boot)}",
                f"  2. {call('upgrade_check_properties', repo_path=str(proj.repo_root), target_boot=target_boot or '3.4')}",
            ])
            return "\n".join(lines)

        return await anyio.to_thread.run_sync(_work)

    @mcp.tool(annotations=_READ_ONLY)
    @_guarded
    async def upgrade_check_jvm_flags(repo_path: str, target_java: int = 17) -> str:
        """Extract JVM flags from Dockerfiles, scripts, .mvn/jvm.config, K8s YAML, and surefire argLine, and test them on the target JDK.

        Args:
            repo_path: Path to the repository root.
            target_java: Target Java version (17 or 21).
        """
        def _work() -> str:
            t_java = _validate_target_java(target_java)
            proj = inspect_project(repo_path, ctx)
            found = extract_jvm_flags(proj, ctx)
            if not found:
                return (
                    f"ℹ️ No JVM flags found in Dockerfiles, scripts, .mvn/jvm.config, K8s YAML, or surefire argLine in {proj.name}.\n\n"
                    f"Next\n  1. {call('upgrade_scan_project', repo_path=str(proj.repo_root), target_java=t_java)}"
                )

            java_exe, jdk_label, exact_match = select_java_binary(t_java, ctx)
            distinct_flags = list(dict.fromkeys(f.flag for f in found))
            results = {}
            if java_exe:
                for fl in distinct_flags:
                    results[fl] = check_flag_on_jdk(fl, java_exe, jdk_label, exact_match)

            note_hdr = f"{jdk_label}" if exact_match else f"{jdk_label} (not on {t_java}; UPGRADE_JDKS unset)"
            lines = [
                f"🧭 JVM flag check — {proj.name} (target Java {t_java}, checked on {note_hdr})",
                "",
            ]
            for ff in found:
                res = results.get(ff.flag)
                if res is None:
                    lines.append(f"  • ⚠️ {ff.file_rel}:{ff.line}  {ff.flag} — unchecked (no java binary)")
                    continue
                icon = "✅" if res.status == "ok" else ("⚠️" if res.status in ("ignored with warning", "not run") else "❌")
                lines.append(f"  • {icon} {ff.file_rel}:{ff.line}  {ff.flag} — {res.status} [{res.checked_on}]")
                if res.message:
                    lines.append(f"      output: {res.message}")
                if res.known_replacement:
                    lines.append(f"      note:   {res.known_replacement}")

            lines.extend([
                "",
                "Next",
                f"  1. {call('upgrade_scan_project', repo_path=str(proj.repo_root), target_java=t_java)}",
            ])
            return "\n".join(lines)

        return await anyio.to_thread.run_sync(_work)

    @mcp.tool(annotations=_READ_ONLY)
    @_guarded
    async def upgrade_jdeps(repo_path: str, module: str = "", target_java: int = 17) -> str:
        """Run `jdeps --jdk-internals` on compiled classes (`target/classes`) to prove J11-003 / J17-001 internal API usage.

        Never triggers a build if compiled classes are missing.

        Args:
            repo_path: Path to the repository root.
            module: Optional module name to inspect.
            target_java: Multi-release target version (17 or 21).
        """
        def _work() -> str:
            t_java = _validate_target_java(target_java)
            proj = inspect_project(repo_path, ctx)
            ok, msg, entries = run_jdeps_check(proj, module, t_java, ctx)
            if not ok:
                return f"{msg}\n\nNext\n  1. {call('upgrade_scan_project', repo_path=str(proj.repo_root), target_java=t_java)}"

            lines = [
                f"🧭 jdeps --jdk-internals (--multi-release {t_java}) — {proj.name}",
                "",
            ]
            if entries:
                lines.append(f"Found {plural(len(entries), 'JDK internal API reference')} (links to J11-003 / J17-001):")
                for src_cls, api, repl in entries[:30]:
                    lines.append(f"  • {src_cls} -> {api}  ({repl})")
                lines.append("")
            lines.append(msg)
            lines.extend([
                "",
                "Next",
                f"  1. {call('upgrade_findings', repo_path=str(proj.repo_root), rule_id='J11-003')}",
            ])
            return "\n".join(lines)

        return await anyio.to_thread.run_sync(_work)
