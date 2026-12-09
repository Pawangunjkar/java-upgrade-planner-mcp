# Changelog

## [1.0.0] - 2026-12-09

### Fixed (review before first release)
- Mockito and Tomcat versions managed by the Spring Boot BOM now point at the starter that brings them in, and `BLD-002` says the Boot upgrade moves them, instead of reporting a line with no version on it.
- `jdeps` and the Maven JDK are taken from `UPGRADE_JDKS`, then from the JDK of the `java` on `PATH`; before, a JDK 8 `JAVA_HOME` could be picked for a Java 21 target. `upgrade_check_environment` shows the `jdeps` that will be used.
- `upgrade_show_diff` / dry-run summaries list only the recipes you asked for, and the dry-run log parser no longer stops at blank lines.
- Job logs no longer get doubled line endings on Windows.
- The dry-run "Next" hint uses a real `target_boot` value instead of a placeholder.

### Added
- **Environment & Safety Core:** `upgrade_check_environment`, path guard (`UPGRADE_ALLOWED_ROOTS`, symlink/junction/UNC/device/NUL checks), copy-only build isolation under `UPGRADE_WORK_DIR` with `.java-upgrade-planner-workcopy` marker and 50k-file / 2 GB limits, `UPGRADE_ALLOW_BUILD` opt-in gate, allowlisted subprocesses with validated recipe/coordinate/module/`UPGRADE_MAVEN_ARGS`, centralized secret redaction + 40 KB cap in `@_guarded`, and background `JobManager` with Windows/POSIX process-tree cancellation and `jobs.json` persistence.
- **Project Model & Rule Catalogue (`upgrade://rules`):** Static multi-module Maven (`pom.xml` properties, parents, BOMs, profile modules, inter-module graph) and static Gradle (`settings.gradle(.kts)`, `build.gradle(.kts)`, `libs.versions.toml`, `gradle-wrapper.properties`) readers; 85-rule catalogue covering Java 8->11 (`J11-*`), Java 11->17 (`J17-*`), Java 17->21 (`J21-*`), Build/Libraries/Docker/CI/Wrappers (`BLD-*` with verified `LIB_MIN_VERSIONS`), JVM flags (`FLG-001` verified via real JDK runs), `javax.* -> jakarta.*` (`JKT-*` across 28 namespaces + XML + keys + JAR constant pools + containers, with `JKT_STAY_PACKAGES` & JSR-305 negative guards), Spring Boot 2->3 (`SB3-001..017`), and `SB3-PROPS` reading target Boot's `spring-configuration-metadata.json` directly from `~/.m2` jars.
- **Scan, Estimate & Plan (9 tools):** `upgrade_scan_project`, `upgrade_findings`, `upgrade_explain`, `upgrade_check_properties`, `upgrade_check_dependencies`, `upgrade_check_jvm_flags`, `upgrade_jdeps`, `upgrade_estimate` (capped hits, automation discount, test-confidence multiplier, verify refinement), and `upgrade_plan` (dependency-ordered 6-step plan with verified OpenRewrite recipes and `testgap_find_gaps` suggestions).
- **OpenRewrite Dry-Run, Verify & Jobs (8 tools):** Pinned `rewrite-maven-plugin:6.46.1`, `rewrite-migrate-java:3.42.1`, and `rewrite-spring:6.37.1`; `upgrade_list_recipes`, `upgrade_rewrite_dry_run`, `upgrade_show_diff`, `upgrade_verify` (`runNoFork` -> `test-compile` -> `test` on a copy), `upgrade_parse_build_log`, `upgrade_test_report` (with `java-incident-triage-mcp` hand-offs), `upgrade_job_status`, and `upgrade_cancel_job`.
- **Report & Prompts:** `upgrade_report` (Markdown plan with optional save under `UPGRADE_REPORT_DIR`) and 5 MCP workflow prompts (`upgrade_java_8_to_17`, `upgrade_java_17_to_21`, `upgrade_spring_boot_3`, `upgrade_javax_to_jakarta`, `upgrade_fix_broken_build`).
