# Real Tool Output Fixtures

Every file in this directory was captured from real tool executions on this machine (never hand-written), except where explicitly noted.

| File | Command / Source | Tool Versions / JDK | Date (UTC) |
| --- | --- | --- | --- |
| `jdk25_flags.txt` | `java.exe <flag> -version 2>&1` across 12 JVM flags | JDK 25.0.1+8-LTS-27 | 2026-12-08 |
| `jdeps_jdk25.txt` | `javac -d classes UnsafeHolder.java && jdeps --jdk-internals --multi-release 21 -q classes` (using `sun.misc.Unsafe` because `sun.misc.BASE64Encoder` does not compile on JDK 25) | JDK 25.0.1+8-LTS-27 | 2026-12-08 |
| `dryrun.log` | `mvn -B --no-transfer-progress -Dstyle.color=never test-compile -Dmaven.compiler.failOnError=false org.openrewrite.maven:rewrite-maven-plugin:6.46.1:dryRunNoFork -Drewrite.recipeArtifactCoordinates=org.openrewrite.recipe:rewrite-migrate-java:3.42.1,org.openrewrite.recipe:rewrite-spring:6.37.1 -Drewrite.activeRecipes=org.openrewrite.java.migrate.UpgradeToJava21,org.openrewrite.java.spring.boot3.UpgradeSpringBoot_3_4,org.openrewrite.java.migrate.jakarta.JavaxMigrationToJakarta -Drewrite.exportDatatables=false` | Maven 3.9.11, JDK 25.0.1, rewrite-maven-plugin 6.46.1 | 2026-12-09 |
| `dryrun.patch` | `target/rewrite/rewrite.patch` produced by the same `dryRunNoFork` run above on `legacy-shop` copy | rewrite-maven-plugin 6.46.1, rewrite-migrate-java 3.42.1, rewrite-spring 6.37.1 | 2026-12-09 |
| `verify_compile.log` | `mvn -B --no-transfer-progress -Dstyle.color=never -Dmaven.compiler.release=21 -fae clean test-compile` after `rewrite:runNoFork` on `legacy-shop` copy | Maven 3.9.11, JDK 25.0.1 (`--release 21`) | 2026-12-09 |
| `verify_test.log` | `mvn -B --no-transfer-progress -Dstyle.color=never -Dmaven.compiler.release=21 -fae test -Dsurefire.printSummary=true` on `legacy-shop` copy | Maven 3.9.11, JDK 25.0.1 (`--release 21`), Surefire 3.5.4 | 2026-12-09 |
| `surefire-reports/TEST-*.xml` | Surefire XML reports produced by `verify_test.log` run in `shop-web/target/surefire-reports/` | Surefire 3.5.4, Spring Boot 3.4.13, JUnit 5.11.4 | 2026-12-09 |
| `gradle_build_doc_sample.log` | **From Gradle documentation, not generated** (Gradle is not installed on this machine) | Gradle Java/Kotlin compiler error format | 2026-12-09 |
