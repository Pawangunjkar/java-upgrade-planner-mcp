# 🧭 Java Upgrade Planner MCP Server (`java-upgrade-planner-mcp`)

> A Python **Model Context Protocol (MCP)** server that plans and verifies **Java 8/11 → 17/21**, **Spring Boot 2 → 3 → 4**, and **`javax.*` → `jakarta.*`** platform upgrades on the developer's machine — producing per-module findings, calibrated effort estimates, dependency-ordered migration steps, OpenRewrite dry-run diffs, and post-automation compile/test verification on a copy of the repository.

[![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-blue.svg)](https://www.python.org/downloads/)
[![MCP Protocol](https://img.shields.io/badge/protocol-MCP-green.svg)](https://modelcontextprotocol.io/)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)

**Want the upgrade done for you?** I upgrade Spring Boot applications at a fixed price and compare the real responses before and after: [see what I offer](https://payhip.com/pgdevtools/spring-boot-upgrades).

---

## 🛡️ Safety First

- **Your repository stays byte-for-byte unchanged:** Static scans read files only. Dry-run and verify builds always run on a filtered copy under `UPGRADE_WORK_DIR/<job-id>/repo` (marked with `.java-upgrade-planner-workcopy`, capped at 50,000 files / 2 GB, never following symlinks or junctions outside the repo).
- **Building is opt-in:** `UPGRADE_ALLOW_BUILD` defaults to `false`. Running OpenRewrite or Maven executes project build plugins and tests on the copy, so it refuses to run until you set `UPGRADE_ALLOW_BUILD=true`.
- **What is downloaded and from where:** Zero LLM or telemetry calls. When `UPGRADE_ALLOW_BUILD=true` and `UPGRADE_MAVEN_OFFLINE=false`, Maven resolves OpenRewrite (`org.openrewrite.maven:rewrite-maven-plugin:6.46.1`, `org.openrewrite.recipe:rewrite-migrate-java:3.42.1`, `org.openrewrite.recipe:rewrite-spring:6.37.1`) and project dependencies from the repositories configured in your own Maven settings (default: Maven Central). Once cached in `~/.m2/repository`, set `UPGRADE_MAVEN_OFFLINE=true` to work offline.
- **Allowed roots & redaction:** Every path must reside inside `UPGRADE_ALLOWED_ROOTS`. Credentials, tokens, JDBC URLs, JWTs, PEM blocks, and Luhn card numbers are masked centrally on every tool output.

---

## 📋 Requirements

- **Python 3.10+** and [`uv`](https://docs.astral.sh/uv/) (or `pip`).
- **Static tools** (scan, findings, properties, dependencies, estimate, plan, build-log and test-report parsing) need nothing else.
- **`upgrade_rewrite_dry_run` and `upgrade_verify`** need **Maven 3.6+** and a JDK at least as new as the target Java (JDK 21+ for `target_java=21`), plus `UPGRADE_ALLOW_BUILD=true`.
  Maven is started with the JDK from `UPGRADE_JDKS` for the target version; if none is configured and `JAVA_HOME` is older than the target, the server uses the JDK of the `java` on `PATH` and says so in the job output.
- **`upgrade_jdeps` and `upgrade_check_jvm_flags`** use `jdeps`/`java` from `UPGRADE_JDKS`, then the JDK of the `java` on `PATH`.
- `upgrade_check_environment` shows which JDK, Maven and `jdeps` each tool will use.

---

## 📥 Installation & Client Configuration

This package is not on PyPI. Install it straight from GitHub.

### Run with `uvx` (recommended)

```bash
uvx --from git+https://github.com/Pawangunjkar/java-upgrade-planner-mcp java-upgrade-planner-mcp
```

**Windows says "An Application Control policy has blocked this file"?** Smart App Control blocks the small `.exe` that
`uvx` creates. Start the server through Python instead:

```bash
uvx --from git+https://github.com/Pawangunjkar/java-upgrade-planner-mcp python -m java_upgrade_planner_mcp
```

In a JSON config, use `"args": ["--from", "git+https://github.com/Pawangunjkar/java-upgrade-planner-mcp", "python", "-m", "java_upgrade_planner_mcp"]`.

### Or install with `pip`

```bash
pip install git+https://github.com/Pawangunjkar/java-upgrade-planner-mcp
java-upgrade-planner-mcp
```

### Claude Code

```bash
claude mcp add java-upgrade -e UPGRADE_ALLOWED_ROOTS=C:/src/my-java-repos -e UPGRADE_ALLOW_BUILD=false -- uvx --from git+https://github.com/Pawangunjkar/java-upgrade-planner-mcp java-upgrade-planner-mcp
```

### Claude Desktop / Cursor / Antigravity (`mcpServers` JSON)

```json
{
  "mcpServers": {
    "java-upgrade": {
      "command": "uvx",
      "args": ["--from", "git+https://github.com/Pawangunjkar/java-upgrade-planner-mcp", "java-upgrade-planner-mcp"],
      "env": {
        "UPGRADE_ALLOWED_ROOTS": "C:/src/my-java-repos",
        "UPGRADE_ALLOW_BUILD": "false"
      }
    }
  }
}
```

> On Windows, separate path lists (`*_ALLOWED_ROOTS`) with `;`; on macOS/Linux use `:`. The server speaks stdio by default; set `HOST`/`PORT` (and a token for non-loopback hosts) to serve Streamable HTTP instead.

---

## 🛠 Tools (19 tools + `upgrade://rules` resource)

### Environment (1 tool)
- `upgrade_check_environment`: Check server/Python/MCP versions, `PATH` and `UPGRADE_JDKS` toolchains, Maven, build/offline flags, cached OpenRewrite jars in `~/.m2`, allowed roots, and free disk space.

### Scan & Static Checks (7 tools)
- `upgrade_scan_project`: Scan a Maven or Gradle repo (modules, Java/Boot/Cloud/container/test versions, runtime hints, findings by module, top rules, and effort table).
- `upgrade_findings`: Drill down into individual findings with `file:line` and 1-line snippets, filterable by `rule_id`, `module`, `severity`, and `include_tests` with paging.
- `upgrade_explain`: Show the full reference card for any rule ID (or closest 5 matches).
- `upgrade_check_properties`: Check `application*.properties` and `application*.yml`/`.yaml` against target Spring Boot's `spring-configuration-metadata.json` (`SB3-PROPS`).
- `upgrade_check_dependencies`: Check verified library minimum versions (`BLD-002`), JAR constant-pool `javax.*` vs `jakarta.*` readiness (`JKT-JARS`), Spring Cloud compatibility (`SB3-016`), and servlet container generation (`JKT-CONTAINER`).
- `upgrade_check_jvm_flags`: Extract JVM flags across Dockerfiles, scripts, `.mvn/jvm.config`, K8s/Helm YAML, and surefire `argLine`, and test each harmless flag on the target (or available) JDK. Flags that can name a file or command are listed but never run.
- `upgrade_jdeps`: Run `jdeps --jdk-internals` on already-compiled `target/classes` (never triggers a build if classes are absent).

### Estimate & Plan (2 tools)
- `upgrade_estimate`: Compute transparent per-module effort points (`S`/`M`/`L`/`XL`) with 25-hit caps, `0.25x` OpenRewrite automation discount, test-confidence multiplier, and optional refinement from an `upgrade_verify` job.
- `upgrade_plan`: Produce a dependency-ordered migration plan (Baseline → Boot 2.7/Security 5.8 → Java 17 → Boot 3 + Jakarta → Java 21 → Clean-up) using only verified recipes from the index.

### OpenRewrite (3 tools)
- `upgrade_list_recipes`: Browse OpenRewrite recipes indexed from pinned recipe jars in `~/.m2/repository`.
- `upgrade_rewrite_dry_run`: Run `rewrite-maven-plugin:6.46.1:dryRunNoFork` on a work copy in a background job (returns copy-pasteable `./gradlew rewriteDryRun` instructions for Gradle).
- `upgrade_show_diff`: Summarize a dry-run or verify patch by file/module/recipe, or page a single file's unified diff hunks.

### Verify & Log Analysis (3 tools)
- `upgrade_verify`: Apply OpenRewrite (`runNoFork`) on a copy, compile with `--release <target_java>`, run tests (`-fae`), group remaining compiler errors and test failures, and map them back to rules.
- `upgrade_parse_build_log`: Parse any Maven (`javac`) or Gradle (`javac`/`kotlinc`) build log into deduplicated template groups and rule IDs.
- `upgrade_test_report`: Parse Surefire/Failsafe `TEST-*.xml` reports, follow Spring `ApplicationContext` cause chains, and emit `java-incident-triage-mcp` hand-off calls.

### Jobs & Report (3 tools)
- `upgrade_job_status`: Poll a background `dry_run` / `verify` job's status, trailing log lines, and parsed results (or list all jobs).
- `upgrade_cancel_job`: Cancel a queued or running job and kill its entire subprocess tree.
- `upgrade_report`: Generate (and optionally save to `UPGRADE_REPORT_DIR`) a complete Markdown upgrade plan.

---

## 💬 MCP Prompts (5 prompts)

- `upgrade_java_8_to_17`
- `upgrade_java_17_to_21`
- `upgrade_spring_boot_3`
- `upgrade_javax_to_jakarta`
- `upgrade_fix_broken_build`

---

## ⚙️ Configuration

| Variable | Default | Meaning |
| --- | --- | --- |
| `UPGRADE_ALLOWED_ROOTS` | Current working directory | `os.pathsep`-separated folders (`;` Windows, `:` POSIX) the server may read |
| `UPGRADE_WORK_DIR` | `~/.java-upgrade-planner-mcp/work` | Where repo copies, job logs, patches, and `jarcache.json` go |
| `UPGRADE_ALLOW_BUILD` | `false` | Set `true` to allow running Maven on a copy (`upgrade_rewrite_dry_run`, `upgrade_verify`) |
| `UPGRADE_MAVEN_OFFLINE` | `false` | Pass `-o` to Maven invocations once OpenRewrite and dependencies are cached |
| `UPGRADE_MAVEN_ARGS` | Empty | Extra Maven CLI args (`-s settings.xml`, `-P ci`); `-Dexec.*` and outside `-Dmaven.repo.local` are blocked |
| `UPGRADE_JDKS` | Empty | Map of target JDKs, e.g. `17=C:\jdks\jdk-17;21=C:\jdks\jdk-21` |
| `UPGRADE_REWRITE_PLUGIN_VERSION` | `6.46.1` | Pinned `org.openrewrite.maven:rewrite-maven-plugin` version |
| `UPGRADE_REWRITE_RECIPES` | `org.openrewrite.recipe:rewrite-migrate-java:3.42.1,org.openrewrite.recipe:rewrite-spring:6.37.1` | Comma-separated recipe coordinates |
| `UPGRADE_DISABLE_RECIPES` | `false` | Set `true` to switch off all OpenRewrite recipes. Needed for paid work on other companies' code: `rewrite-spring` and `rewrite-migrate-java` use the [Moderne Source Available License](https://docs.openrewrite.org/licensing/openrewrite-licensing) |
| `UPGRADE_BUILD_TIMEOUT` | `1800` | Seconds per Maven job |
| `UPGRADE_MAX_JOBS` | `1` | Concurrent Maven jobs |
| `UPGRADE_KEEP_WORKCOPIES` | `5` | Maximum marked work copies retained in `UPGRADE_WORK_DIR` |
| `UPGRADE_REPORT_DIR` | `~/.java-upgrade-planner-mcp/reports` | Output folder for `upgrade_report(save=True)` |
| `UPGRADE_HOURS_PER_POINT` | Unset | Optional multiplier to display ±40% hour ranges alongside effort points |
| `HOST` / `PORT` / `UPGRADE_HTTP_TOKEN` | `127.0.0.1` / `8000` / empty | Streamable-HTTP mode settings; non-loopback `HOST` requires `UPGRADE_HTTP_TOKEN` |

---

## 📖 Worked Example (`legacy-shop`: Java 8 + Boot 2.7.18 → Java 21 + Boot 3.4)

1. **Scan:** `upgrade_scan_project(repo_path=".../legacy-shop", target_java=21, target_boot="3.4")`

```text
🧭 Upgrade scan — legacy-shop (Maven, 4 modules) → Java 21 + Spring Boot 3.4 + jakarta
ℹ️ Read 20 source files, 4 resource files, 6 build files (skipped 0 generated files)

Current state
  Java       8      java.version=1.8 (pom.xml:20)
  Boot       2.7.18 spring-boot-starter-parent (pom.xml:7)
  Container  embedded Tomcat 9.0.83 (javax)  shop-web/pom.xml:16
  Tests      JUnit 5, Mockito 4.5.1; 5 test files
  Runtime    Docker openjdk:8-jre (Dockerfile:1), Jenkins jdk jdk8 (Jenkinsfile:4), CI java-version 8 (.github/workflows/ci.yml:11), Maven wrapper 3.5.4 (.mvn/wrapper/maven-wrapper.properties:1)

Findings by module               blocker  behaviour  deprecation   effort
  (build)                              8          2            0   S  (4.9)
  shop-common                          9          3            1   M  (19.3)
  shop-domain                         13          0            0   S  (4.8)
  shop-web                            16          1            0   S  (5.2)
  shop-batch                           8          0            0   S  (2.9)
```

2. **Plan & Dry-Run:** `upgrade_plan` orders `shop-common -> shop-web -> shop-domain -> shop-batch` and selects verified recipes (`UpgradeToJava17`, `UpgradeSpringBoot_3_4`, `JavaxMigrationToJakarta`, `UpgradeToJava21`). `upgrade_rewrite_dry_run` runs the recipes on a copy and `upgrade_show_diff` lists the changed files per requested recipe (`pom.xml`, `SecurityConfig`, `OrderRepository`, `persistence.xml`, `application.properties`, …); `legacy-shop` itself is never touched.
3. **Verify:** `upgrade_verify` applies the recipes to a work copy, compiles with `--release 21`, runs tests, and `upgrade_job_status` reports what still needs manual fixes:

```text
🏗️ Verify results — job 20261209-150513-ed8b (ran on JDK 25.0.1 (--release 21), target Java 21)
  • Applied patch: 14 file(s) changed by OpenRewrite
  • Tests total:   2 (passed 1, failed 1, errors 0, skipped 0)

Module                   Compile  Tests (P/F/E/S)   Remaining error groups
  shop-common            ❌ fail   0/0/0/0           J11-001a, J11-002, J21-005
  shop-domain            ⏭️ skip  0/0/0/0           -
  shop-web               ✅ ok     1/1/0/0           SB3-005
  shop-batch             ⏭️ skip  0/0/0/0           -

Remaining compiler errors (4 group(s)):
  • [J11-001a] package {pkg} does not exist — 2 errors (shop-common)
      sample: package jakarta.xml.bind.annotation does not exist
      at:     shop-common/src/main/java/com/acme/shop/common/LegacyDto.java:5, shop-common/src/main/java/com/acme/shop/common/LegacyDto.java:6
  • [J11-002] cannot find symbol: class {sym} — 2 errors (shop-common)
      sample: cannot find symbol (symbol: class BASE64Encoder; location: package sun.misc)
      at:     shop-common/src/main/java/com/acme/shop/common/Base64Codec.java:3, shop-common/src/main/java/com/acme/shop/common/Base64Codec.java:7
  • [J21-005] {m}() in {cls} cannot implement {m}() in {iface} — 1 error (shop-common)
      sample: getFirst() in com.acme.shop.common.CustomItemList cannot implement getFirst() in java.util.List (return type …
      at:     shop-common/src/main/java/com/acme/shop/common/CustomItemList.java:6

Test failures & errors (1 group(s)):
  • [SB3-005] java.lang.AssertionError — 1 failure
      root cause: java.lang.AssertionError: Status expected:<200> but was:<404>
      app frame:  com.acme.shop.web.OrderControllerTest.trailingSlashRouteWorks(OrderControllerTest.java:21)
      tests:      com.acme.shop.web.OrderControllerTest.trailingSlashRouteWorks
      Triage:     triage_classify(evidence='...\\TEST-com.acme.shop.web.OrderControllerTest.xml')
```

---

## 🧪 Development

```bash
git clone https://github.com/Pawangunjkar/java-upgrade-planner-mcp
cd java-upgrade-planner-mcp
uv sync --extra dev          # or: python -m venv .venv && pip install -e ".[dev]"
uv run pytest -q
```

The tests that run real Maven/OpenRewrite jobs on `tests/fixtures/legacy-shop` are skipped unless you set `UPGRADE_IT_MAVEN=1` (they need Maven, a JDK 21+, and network access or a warm `~/.m2`).

`scripts/smoke_stdio.py` starts the server over stdio the way an MCP client does, lists its tools and calls a few of them on the sample fixtures.

---

## 🤝 Works with `java-incident-triage-mcp` and `test-gap-mcp`

- **`java-incident-triage-mcp`:** When `upgrade_verify` or `upgrade_test_report` encounters a runtime failure (`NoSuchMethodError`, `ClassNotFoundException`, or a Spring `ApplicationContext` startup crash), it outputs exact `triage_classify`, `triage_incident`, `triage_which_jar`, `triage_member_check`, `triage_dependency_path`, or `triage_parse_stack` hand-off calls.
- **`test-gap-mcp`:** When `upgrade_plan` sees a module with high effort (`>= 20` points) and low test coverage (`test/main < 0.2` or 0 test files), it suggests `testgap_find_gaps(repo_path=..., module=...)` once as a pre-migration step.

---

## ⚠️ Limitations (1.0)

- **Gradle static only:** Reads `settings.gradle(.kts)`, `build.gradle(.kts)`, `gradle/libs.versions.toml`, and `gradle-wrapper.properties` statically; never executes Gradle, convention plugins, or `buildSrc`.
- **JDK availability:** Flag checks and `upgrade_verify` use `UPGRADE_JDKS` when configured; otherwise they run on the JDK of the `java` on `PATH` using `--release` and label which JDK ran.
- **Scope:** Targets Java `17` and `21`, Spring Boot `3.x` and `4.x`, and Jakarta EE. For Boot 4, method-level changes (for example `HttpHeaders`, or Jackson 3 output defaults) are not detected, and no OpenRewrite recipe is suggested.
- **Estimates are estimates:** Effort points are a transparent planning heuristic derived from static findings (or verify errors), not a contractual quote.

---

## 📄 License

MIT — see [LICENSE](LICENSE).
