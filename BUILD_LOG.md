# Build Log (`java-upgrade-planner-mcp`)

Continuous autonomous build log across Phases 1 → 6.

## Phase 1 — Core Scaffold, Safety, Work-Copy & Jobs — 2026-12-08 17:38 UTC
Gate: PASSED
Done:
- Created `java-upgrade-planner-mcp` project scaffold (`pyproject.toml`, `LICENSE`, `.gitignore`, `.env.example`, `DECISIONS.md`, `BUILD_LOG.md`, `uv.lock` pinned to App-Control-allowed native wheels `mcp==1.28.1`, `pydantic==2.13.4`, `pydantic-core==2.46.4`, `anyio==4.16.0`).
- Implemented `context.py` (`Settings` env vars + `UpgradeContext`), `redact.py`, `hints.py`, `evidence.py`, and `safety.py` (path guard, bounded walk, zip-entry checks, recipe/coordinate/module/maven-args validators, allowlisted executables including `mvnw` gated on `UPGRADE_ALLOW_BUILD`, hardened read-only git, centralized `@_guarded` redaction + 40 KB cap).
- Implemented `workcopy.py` (filtered repo copy into `UPGRADE_WORK_DIR/<job-id>/repo`, `.java-upgrade-planner-workcopy` marker, 50,000-file / 2 GB caps with biggest-folders report, marked-only pruning) and `jobs.py` (`JobManager` queue, concurrency limit, timeout, Windows/POSIX process-tree kill, `jobs.json` persistence with `lost` recovery on restart).
- Implemented `server.py` (`FastMCP("java-upgrade")`, `upgrade_check_environment`, `/health`, loopback-guarded HTTP/Bearer + stdio) and `scripts/smoke_stdio.py`.
Tests: 13/13 passed (0 skipped)
Real captures: none
Decisions: DEC-001, DEC-002, DEC-003, DEC-004, DEC-005, DEC-006
Known gaps: none
Next: Phase 2 — Project model, static Maven/Gradle reading, classfile/jar scanner, rules (J11/J17/J21/BLD/JKT/flags), properties check, jdeps, sample project `legacy-shop`, real JDK 25 captures, and Scan tools (`scan_tools.py`).

## Phase 2 — Project Model, Static Rules, Properties, JARs, Flags & Scan Tools — 2026-12-08 17:48 UTC
Gate: PASSED
Done:
- Implemented `classfile.py` (constant-pool class/descriptor reference extractor), `jars.py` (`JKT-JARS` with `jarcache.json` SHA-1 caching), `build_files.py` (Maven recursive `<modules>` + profile modules + parent/BOM resolution, static Gradle `settings.gradle.kts`/`build.gradle(.kts)`/`libs.versions.toml`/`gradle-wrapper.properties`), and `project.py` (versions, inter-module graph, runtime hints, test stack, generated-file counts).
- Implemented `rules/__init__.py` and rules `java11.py` (J11-001a..f, J11-002..J11-009), `java17.py` (J17-001..J17-007), `java21.py` (J21-001..J21-007), `build.py` (BLD-001..BLD-006 + verified `LIB_MIN_VERSIONS`), `jakarta.py` (28 moved namespaces + `JKT-XML`, `JKT-KEYS`, `JKT-JARS`, `JKT-CONTAINER`, `JKT_STAY_PACKAGES`), and `flags.py` (flag extraction + real JDK check).
- Implemented `properties.py` (`SB3-PROPS` reading Boot 3.4.1 metadata jars with pure-stdlib properties & YAML flatteners), `scanner.py` (comment/string blanking, `JKT_STAY_PACKAGES` + JSR-305 negative guards, `(build)` deduplication, `jdeps` runner), and `scan_tools.py` (7 Scan tools registered in `server.py`).
- Created `tests/fixtures/projects/legacy-shop/` (4 modules + root configs/tests) and `tests/fixtures/projects/gradle-sample/`, plus real JDK 25 captures under `tests/fixtures/real/`.
Tests: 89/89 passed (0 skipped)
Real captures: `tests/fixtures/real/jdk25_flags.txt`, `tests/fixtures/real/jdeps_jdk25.txt` (plus `tests/fixtures/real/README.md`)
Decisions: DEC-007, DEC-008, DEC-009, DEC-010
Known gaps: none
Next: Phase 3 — Spring Boot 3 rules (`rules/boot3.py`), calibrated `estimate.py`, `planner.py`, Plan tools (`plan_tools.py`), and `upgrade://rules` resource.

## Phase 3 — Spring Boot 3 Rules, Calibrated Estimator, Planner & Resource — 2026-12-08 17:51 UTC
Gate: PASSED
Done:
- Implemented `rules/boot3.py` (`SB3-001..SB3-017` + `SB3-PROPS` metadata entry) and `boot3_trailing_slash` detection in `scanner.py`.
- Implemented `estimate.py` (25-hit cap, 0.25 automation discount, 1.5x/1.25x/1.0x test-confidence multiplier, S/M/L/XL buckets, `not enough data` guard, optional `UPGRADE_HOURS_PER_POINT`, verify-job refinement) calibrated on `legacy-shop`.
- Implemented `planner.py` (dependency-ordered module sequence, 6-step migration plan skipping Boot steps for plain-Java projects, `testgap_find_gaps` suggestion for high-effort/low-test modules, recipe index verification) and `plan_tools.py` (`upgrade_estimate`, `upgrade_plan`).
- Registered `plan_tools` and `upgrade://rules` Markdown resource in `server.py`.
Tests: 111/111 passed (0 skipped)
Real captures: none
Decisions: DEC-011, DEC-012
Known gaps: none
Next: Phase 4 — `rewrite.py` (recipe jar discovery, pinned versions, dry-run job, patch/log parsing, Gradle instructions), `rewrite_tools.py`, and real OpenRewrite dry-run capture on `legacy-shop`.

## Phase 4 — OpenRewrite Integration, Recipe Discovery & Real Dry-Run — 2026-12-09 14:54 UTC
Gate: PASSED
Done:
- Implemented `rewrite.py` (YAML recipe indexer across pinned `~/.m2` jars + transitive `rewrite-*` jars + imperative `recipeList` sub-recipes, validated `dryRunNoFork`/`runNoFork` Maven command builder, real log & unified patch parsers with failure diagnosis, Gradle OpenRewrite instructions).
- Implemented `rewrite_tools.py` (`upgrade_list_recipes`, `upgrade_rewrite_dry_run`, `upgrade_show_diff`) and `job_tools.py` (`upgrade_job_status`, `upgrade_cancel_job`), wired into `server.py`.
- Pinned OpenRewrite `rewrite-maven-plugin:6.46.1`, `rewrite-migrate-java:3.42.1`, and `rewrite-spring:6.37.1` in `context.py` and verified all rule `automated_by` IDs against the real recipe index.
- Fixed Windows `mvn.cmd` resolution in `JobManager.run_subprocess_for_job` and captured real dry-run log & patch on `legacy-shop`.
Tests: 116/116 passed (0 skipped; `UPGRADE_IT_MAVEN=1` integration dry-run passed)
Real captures: `tests/fixtures/real/dryrun.log`, `tests/fixtures/real/dryrun.patch`
Decisions: DEC-013
Known gaps: none
Next: Phase 5 — `buildlog.py`, `surefire.py`, `verify_tools.py` (`upgrade_verify`, `upgrade_parse_build_log`, `upgrade_test_report`), refined estimates, and real verify capture on `legacy-shop`.

## Phase 5 — Verify Pipeline, Build-Log & Surefire Parsers — 2026-12-09 15:02 UTC
Gate: PASSED
Done:
- Implemented `buildlog.py` (deduplicated Maven `javac` + reactor parser, Gradle `javac`/`kotlinc` + task parser, template normalization, catalogue rule mapping, unclassified grouping).
- Implemented `surefire.py` (`TEST-*.xml` parser, failure/error grouping, Spring `ApplicationContext` nested cause-chain walking, `SB3-005` / `J21-006` / `JKT-*` mapping, `java-incident-triage-mcp` hand-off suggestions).
- Implemented `verify_tools.py` (`upgrade_verify`, `upgrade_parse_build_log`, `upgrade_test_report`), registered in `server.py`, and wired verify formatting into `job_tools.py`.
- Captured real verify `compile.log`, `test.log`, and `surefire-reports/TEST-*.xml` on `legacy-shop`, plus documented Gradle doc sample.
Tests: 121/121 passed (0 skipped; `UPGRADE_IT_MAVEN=1` dry-run and verify integration tests passed)
Real captures: `tests/fixtures/real/verify_compile.log`, `tests/fixtures/real/verify_test.log`, `tests/fixtures/real/surefire-reports/TEST-com.acme.shop.web.OrderControllerTest.xml`, `tests/fixtures/real/surefire-reports/TEST-com.acme.shop.web.ShopHealthTest.xml` (plus doc sample `gradle_build_doc_sample.log`)
Decisions: DEC-014
Known gaps: none
Next: Phase 6 — `report_tools.py`, `prompts.py`, `README.md`, `CHANGELOG.md`, tests 16–17, `uv build` + wheel smoke install, and mandatory self-review.

## Phase 6 — Report, Prompts, Docs, Packaging & Mandatory Self-Review — 2026-12-09 15:12 UTC
Gate: PASSED
Done:
- Implemented `report_tools.py` (`upgrade_report` with all 8 Markdown sections and `save=True` under `UPGRADE_REPORT_DIR`) and `prompts.py` (5 MCP prompts), registered in `server.py`.
- Completed `README.md` (Safety First box, install/client configs, 19 tools, 5 prompts, env table, real worked example on `legacy-shop`, `java-incident-triage-mcp`/`test-gap-mcp` integration, limitations) and `CHANGELOG.md`.
- Added `tests/test_report_hygiene_phase6.py` verifying 19 tools, 5 prompts, `upgrade://rules`, `Args:` docstrings, `ToolAnnotations`, zero placeholder Next lines, table alignment, plurals, and `upgrade_report(save=True)`.
- Built `dist/java_upgrade_planner_mcp-1.0.0-py3-none-any.whl` and `.tar.gz` via `uv build`, installed into a fresh `.venv-wheel` with Section 2 wheel pins, and passed `scripts/smoke_stdio.py` (`SMOKE OK (19 tools, 5 prompts, rules OK)`).

### Self-Review Checklist (Sections 6, 8, 11, 12, and 14)
- **Section 6 (Safety model):** ✅ Original repository untouched (verified via SHA-256 tree snapshots before/after every tool); Maven runs only in `UPGRADE_WORK_DIR/<job-id>/repo` with `.java-upgrade-planner-workcopy` marker, 50,000-file / 2 GB limits, and marked-only cleanup; path guard rejects escapes/UNC/device/NUL; `UPGRADE_ALLOW_BUILD=false` blocks Maven & `mvnw`; allowlisted executables + recipe/coord/module/`UPGRADE_MAVEN_ARGS` validators; centralized `@_guarded` redaction + 40 KB clamp; read-only hardened git.
- **Section 8 (Rule catalogue, properties, JARs, flags, jdeps):** ✅ 85 rules (`J11-`: 14, `J17-`: 7, `J21-`: 7, `BLD-`: 6, `FLG-`: 1, `JKT-`: 32, `SB3-`: 18) with 100% positive fixture coverage + `JKT_STAY_PACKAGES`/JSR-305 negative guards; `SB3-PROPS` reads real Boot 3.4.1/3.4.13 metadata jars; `JKT-JARS` inspects class constant pools; `FLG-001` tests flags on real JDK; `jdeps --jdk-internals` runs only on existing compiled classes; `upgrade://rules` resource generated from catalogue.
- **Section 11 (OpenRewrite):** ✅ Discovered & verified from real `~/.m2` jars (`rewrite-maven-plugin:6.46.1`, `rewrite-migrate-java:3.42.1`, `rewrite-spring:6.37.1`); every `automated_by` ID verified against index; `dryRunNoFork` runs on copy, parses real log + `rewrite.patch`, refuses partial patches on failed runs; Gradle returns plugin instructions.
- **Section 12 (Verify & parsers):** ✅ `upgrade_verify` applies recipes on copy (`runNoFork`), diffs applied patch via `difflib`, compiles with `--release`, runs tests (`-fae`), deduplicates/groups compiler errors and maps to rules, parses surefire XML with Spring `ApplicationContext` cause chains and `java-incident-triage-mcp` hand-offs; standalone `upgrade_parse_build_log` and `upgrade_test_report` cover Maven & Gradle logs.
- **Section 14 (Tools, sample project, prompts, output format):** ✅ 19 tools + 5 prompts + `upgrade://rules`; live stdio run of all 19 tools on `legacy-shop` caught and fixed 4 bugs before final commit:
  1. `redact.py`: Luhn regex was masking `YYYYMMDD-HHMMSS` job IDs whose timestamp digits passed Luhn (`****0311-bd8a`) — added `^\d{8}-\d{6}$` guard.
  2. `jars.py` & `scan_tools.py`: `jsr305` non-JEP-320 annotations and in-repo sibling modules were listed in `JKT-JARS` / missing jars (with `"dependencys"` typo) — restricted `javax.annotation` check to Jakarta Annotations classes, skipped sibling modules, and fixed pluralization.
  3. `safety.py` & `rules/flags.py`: setting `JDK_JAVA_OPTIONS=""` caused JDK 25 to print `NOTE: Picked up JDK_JAVA_OPTIONS:` instead of the real VM flag error — changed `extra_env` `None` to pop/unset the variable cleanly and removed `...` from `-Xlog:gc*:file=<path>:time,uptime`.
  4. `tests/test_report_hygiene_phase6.py`: verified aligned tables, plurals, and zero placeholders.

Tests: 139/139 passed with `UPGRADE_IT_MAVEN=1` (137 unit + 2 Maven integration); 137/139 passed (2 integration skipped when `UPGRADE_IT_MAVEN` unset); wheel stdio smoke `SMOKE OK (19 tools, 5 prompts, rules OK)`.
Real captures: `tests/fixtures/real/{jdk25_flags.txt,jdeps_jdk25.txt,dryrun.log,dryrun.patch,verify_compile.log,verify_test.log,surefire-reports/TEST-*.xml}` (plus doc sample `gradle_build_doc_sample.log`).
Decisions: DEC-001 through DEC-014 recorded in `DECISIONS.md`
Known gaps: none
Next: Complete — ready to publish.
