"""
MCP workflow prompts for Java 8 -> 17, 17 -> 21, Spring Boot 3, javax -> jakarta,
and broken-build triage.

Author: Pawan Gunjkar (pawangunjkar@gmail.com)
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from mcp.server.fastmcp import FastMCP
    from java_upgrade_planner_mcp.context import UpgradeContext


def register_prompts(mcp: "FastMCP", ctx: "UpgradeContext") -> None:
    """Register the 5 upgrade workflow MCP prompts."""
    _ = ctx

    @mcp.prompt(
        name="upgrade_java_8_to_17",
        description="Step-by-step workflow to upgrade a Java 8/11 repository to Java 17.",
    )
    def upgrade_java_8_to_17(repo_path: str = "<repository folder>") -> str:
        return (
            "Follow this numbered Java 8/11 -> 17 upgrade workflow:\n"
            f"1. Run `upgrade_scan_project(repo_path={repo_path!r}, target_java=17)` to inspect JEP 320/372/403 blockers and effort.\n"
            f"2. Run `upgrade_check_dependencies(repo_path={repo_path!r}, target_java=17)` and `upgrade_check_jvm_flags(repo_path={repo_path!r}, target_java=17)`.\n"
            f"3. Run `upgrade_plan(repo_path={repo_path!r}, target_java=17)` to review module order and verified OpenRewrite recipes.\n"
            f"4. Preview automated edits with `upgrade_rewrite_dry_run(repo_path={repo_path!r}, recipes='org.openrewrite.java.migrate.UpgradeToJava17')` (requires UPGRADE_ALLOW_BUILD=true).\n"
            f"5. Verify compilation and tests on a copy with `upgrade_verify(repo_path={repo_path!r}, recipes='org.openrewrite.java.migrate.UpgradeToJava17', target_java=17)` and poll `upgrade_job_status`.\n"
            "6. If `upgrade_verify` reports runtime linkage or startup failures, hand off to `java-incident-triage-mcp` (`triage_classify` / `triage_incident`)."
        )

    @mcp.prompt(
        name="upgrade_java_17_to_21",
        description="Workflow for upgrading a Java 17 repository to Java 21 (JEP 400, 431, 451).",
    )
    def upgrade_java_17_to_21(repo_path: str = "<repository folder>") -> str:
        return (
            "Follow this numbered Java 17 -> 21 upgrade workflow:\n"
            f"1. Run `upgrade_scan_project(repo_path={repo_path!r}, target_java=21)` to find JEP 431 SequencedCollection conflicts (`J21-005`), JEP 400 charset defaults (`J21-001`), and Mockito JEP 451 (`J21-006`).\n"
            f"2. Run `upgrade_check_dependencies(repo_path={repo_path!r}, target_java=21)` to verify Lombok, Mockito, ByteBuddy, JaCoCo, and Surefire minimums.\n"
            f"3. Run `upgrade_plan(repo_path={repo_path!r}, target_java=21)` and dry-run `org.openrewrite.java.migrate.UpgradeToJava21`.\n"
            f"4. Run `upgrade_verify(repo_path={repo_path!r}, recipes='org.openrewrite.java.migrate.UpgradeToJava21', target_java=21)` to catch remaining compiler/test issues.\n"
            "5. Hand off any runtime test failures to `java-incident-triage-mcp` (`triage_classify` on the failing `TEST-*.xml`)."
        )

    @mcp.prompt(
        name="upgrade_spring_boot_3",
        description="Workflow for migrating a Spring Boot 2.x application to Spring Boot 3.x + Java 17/21.",
    )
    def upgrade_spring_boot_3(
        repo_path: str = "<repository folder>",
        target_java: int = 21,
        target_boot: str = "3.4",
    ) -> str:
        return (
            "Follow this numbered Spring Boot 2 -> 3 upgrade workflow:\n"
            f"1. Run `upgrade_scan_project(repo_path={repo_path!r}, target_java={target_java}, target_boot={target_boot!r})`.\n"
            f"2. Run `upgrade_check_properties(repo_path={repo_path!r}, target_boot={target_boot!r})` for `SB3-PROPS` and `upgrade_check_dependencies` for `JKT-JARS` + Spring Cloud.\n"
            f"3. Run `upgrade_plan(repo_path={repo_path!r}, target_java={target_java}, target_boot={target_boot!r})` (Baseline -> Boot 2.7/Security 5.8 -> Java 17 -> Boot 3 + Jakarta -> Java 21 -> Clean-up).\n"
            f"4. Dry-run with `upgrade_rewrite_dry_run` and inspect `upgrade_show_diff` before running `upgrade_verify`.\n"
            "5. If Spring `ApplicationContext` fails to start in tests, use `java-incident-triage-mcp` (`triage_classify`, `triage_which_jar`, `triage_dependency_path`) and finish with `upgrade_report(save=True)`."
        )

    @mcp.prompt(
        name="upgrade_javax_to_jakarta",
        description="Workflow for migrating javax.* namespaces, descriptors, and dependencies to jakarta.*.",
    )
    def upgrade_javax_to_jakarta(repo_path: str = "<repository folder>") -> str:
        return (
            "Follow this numbered javax.* -> jakarta.* migration workflow:\n"
            f"1. Run `upgrade_scan_project(repo_path={repo_path!r}, target_java=17, target_jakarta='true')` to find moved `JKT-*` imports, XML namespaces (`JKT-XML`), and property keys (`JKT-KEYS`).\n"
            f"2. Run `upgrade_check_dependencies(repo_path={repo_path!r}, target_java=17, target_boot='3.4')` to inspect `~/.m2` JAR constant pools (`JKT-JARS`) and servlet container compatibility (`JKT-CONTAINER`).\n"
            f"3. Dry-run `org.openrewrite.java.migrate.jakarta.JavaxMigrationToJakarta` via `upgrade_rewrite_dry_run` and review `upgrade_show_diff`.\n"
            f"4. Run `upgrade_verify(..., recipes='org.openrewrite.java.migrate.jakarta.JavaxMigrationToJakarta', target_java=17)` and hand off any `ClassNotFoundException`/`NoSuchMethodError` to `java-incident-triage-mcp` (`triage_incident`)."
        )

    @mcp.prompt(
        name="upgrade_fix_broken_build",
        description="Diagnose and fix compile errors or test failures left after an upgrade.",
    )
    def upgrade_fix_broken_build(
        evidence: str = "<build log text or file>",
        surefire_dir: str = "<surefire-reports folder>",
        repo_path: str = "<repository folder>",
    ) -> str:
        return (
            "Follow this numbered post-upgrade build triage workflow:\n"
            f"1. Parse compiler errors with `upgrade_parse_build_log(evidence={evidence!r})` to group errors by template and rule ID.\n"
            f"2. Parse test failures with `upgrade_test_report(path={surefire_dir!r})` to group failures and extract Spring `ApplicationContext` root causes.\n"
            "3. Call `upgrade_explain(rule_id=...)` on any matched rule ID (`J21-005`, `SB3-003`, `SB3-005`, `J11-001a`, etc.).\n"
            f"4. For runtime `NoSuchMethodError` / `ClassNotFoundException` / startup failures, run the suggested `java-incident-triage-mcp` calls (`triage_classify`, `triage_which_jar`, `triage_member_check`).\n"
            f"5. Re-run `upgrade_verify(repo_path={repo_path!r}, ...)` and `upgrade_estimate(repo_path={repo_path!r}, job_id=...)` to track remaining effort."
        )
