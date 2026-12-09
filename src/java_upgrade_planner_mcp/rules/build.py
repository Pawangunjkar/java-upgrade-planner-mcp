"""
Build, compiler, library minimum versions, annotation processors, Docker, CI, and wrapper rules.

Author: Pawan Gunjkar (pawangunjkar@gmail.com)
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from java_upgrade_planner_mcp.rules import CustomMatcher, Rule


@dataclass(frozen=True)
class LibMinVersion:
    group_id: str
    artifact_id: str
    display_name: str
    min_java17: str
    min_java21: str
    reference: str


# Every row verified against official release notes / documentation (recorded in DECISIONS.md).
LIB_MIN_VERSIONS: tuple[LibMinVersion, ...] = (
    LibMinVersion("org.projectlombok", "lombok", "Lombok", "1.18.22", "1.18.30", "https://projectlombok.org/changelog"),
    LibMinVersion("org.mockito", "mockito-core", "Mockito", "4.9.0", "5.11.0", "https://github.com/mockito/mockito/releases"),
    LibMinVersion("net.bytebuddy", "byte-buddy", "ByteBuddy", "1.12.0", "1.14.10", "https://bytebuddy.net/"),
    LibMinVersion("org.jacoco", "jacoco-maven-plugin", "JaCoCo", "0.8.8", "0.8.11", "https://www.jacoco.org/jacoco/trunk/doc/changes.html"),
    LibMinVersion("org.aspectj", "aspectjweaver", "AspectJ weaver", "1.9.8", "1.9.21", "https://eclipse.dev/aspectj/"),
    LibMinVersion("org.codehaus.groovy", "groovy", "Groovy (codehaus)", "4.0.0", "4.0.15", "https://groovy-lang.org/releasenotes/groovy-4.0.html"),
    LibMinVersion("org.apache.groovy", "groovy", "Groovy (apache)", "4.0.0", "4.0.15", "https://groovy-lang.org/releasenotes/groovy-4.0.html"),
    LibMinVersion("org.spockframework", "spock-core", "Spock", "2.2", "2.4", "https://spockframework.org/spock/docs/"),
    LibMinVersion("org.jetbrains.kotlin", "kotlin-stdlib", "Kotlin", "1.5.0", "1.9.20", "https://kotlinlang.org/docs/releases.html"),
    LibMinVersion("org.ow2.asm", "asm", "ASM", "9.2", "9.6", "https://asm.ow2.io/versions.html"),
    LibMinVersion("org.mapstruct", "mapstruct", "MapStruct", "1.5.3.Final", "1.6.0.Final", "https://mapstruct.org/news/"),
    LibMinVersion("org.apache.maven.plugins", "maven-surefire-plugin", "maven-surefire-plugin", "3.0.0", "3.2.0", "https://maven.apache.org/surefire/maven-surefire-plugin/"),
    LibMinVersion("org.apache.maven.plugins", "maven-compiler-plugin", "maven-compiler-plugin", "3.11.0", "3.11.0", "https://maven.apache.org/plugins/maven-compiler-plugin/"),
)


def parse_version_tuple(raw: str) -> tuple[int, ...]:
    """Extract numeric version segments from e.g. '1.6.0.Final' or '2.4-groovy-4.0'."""
    head = re.split(r"[-+](?:groovy|alpha|beta|rc|m|snapshot)", (raw or "").strip(), maxsplit=1, flags=re.IGNORECASE)[0]
    nums = [int(x) for x in re.findall(r"\d+", head)[:4]]
    while len(nums) < 3:
        nums.append(0)
    return tuple(nums)


def version_lt(found: str, minimum: str) -> bool:
    if not found or "${" in found:
        return False
    return parse_version_tuple(found) < parse_version_tuple(minimum)


RULES: tuple[Rule, ...] = (
    Rule(
        id="BLD-001",
        title="Maven compiler configuration uses source/target without <release>",
        targets=frozenset({"java11", "java17", "java21"}),
        severity="behaviour",
        matchers=(CustomMatcher(kind="compiler_release_config"),),
        explanation="Setting <source>/<target> without <release> (JEP 247) does not protect against using APIs added after the target JDK; old maven-compiler-plugin versions also lack full Java 17/21 support.",
        fix="Set `<maven.compiler.release>17</maven.compiler.release>` (or `21`) and use maven-compiler-plugin >= 3.11.0.",
        automated_by=("org.openrewrite.java.migrate.UpgradeJavaVersion",),
        effort=(0.5, 0.0),
        reference="https://maven.apache.org/plugins/maven-compiler-plugin/examples/set-compiler-release.html",
    ),
    Rule(
        id="BLD-002",
        title="Library or build plugin below minimum version for target JDK",
        targets=frozenset({"java17", "java21"}),
        severity="blocker",
        matchers=(CustomMatcher(kind="lib_min_versions"),),
        explanation="Bytecode/APT tools (Lombok, ByteBuddy, Mockito, JaCoCo, ASM, MapStruct, AspectJ, Groovy, Spock, Kotlin, Surefire) fail on newer classfile versions or JDK internals when too old.",
        fix="Upgrade each flagged library or plugin to at least the minimum version for your target JDK.",
        automated_by=(),
        effort=(1.0, 0.5),
        reference="https://maven.apache.org/plugins/maven-compiler-plugin/",
    ),
    Rule(
        id="BLD-003",
        title="Annotation processors needing Jakarta coordinates",
        targets=frozenset({"jakarta", "boot3"}),
        severity="blocker",
        matchers=(CustomMatcher(kind="jakarta_annotation_processors"),),
        explanation="QueryDSL requires the `:jakarta` classifier on querydsl-apt/querydsl-jpa, and Hibernate's metamodel generator moved from org.hibernate:hibernate-jpamodelgen to org.hibernate.orm:hibernate-jpamodelgen.",
        fix="Add `<classifier>jakarta</classifier>` to QueryDSL artifacts and switch hibernate-jpamodelgen to `org.hibernate.orm`.",
        automated_by=(),
        effort=(1.0, 0.5),
        reference="https://docs.jboss.org/hibernate/orm/6.4/userguide/html_single/Hibernate_User_Guide.html",
    ),
    Rule(
        id="BLD-004",
        title="Docker base image deprecated (openjdk:*) or below target JDK",
        targets=frozenset({"java11", "java17", "java21"}),
        severity="blocker",
        matchers=(CustomMatcher(kind="docker_base_image"),),
        explanation="Official `openjdk:*` Docker Hub images are deprecated, and a base image below the target JDK will fail with UnsupportedClassVersionError at runtime.",
        fix="Switch FROM to `eclipse-temurin:17-jre` or `eclipse-temurin:21-jre` (or another maintained JDK distribution).",
        automated_by=("org.openrewrite.java.migrate.UpgradeToJava17", "org.openrewrite.java.migrate.UpgradeToJava21"),
        effort=(0.5, 0.5),
        reference="https://hub.docker.com/_/openjdk",
    ),
    Rule(
        id="BLD-005",
        title="CI pipeline Java version below target",
        targets=frozenset({"java11", "java17", "java21"}),
        severity="blocker",
        matchers=(CustomMatcher(kind="ci_java_version"),),
        explanation="GitHub Actions, Jenkinsfile, or GitLab CI is still configured to build/test with an older JDK.",
        fix="Update CI workflow JDK configuration to the target Java version.",
        automated_by=("org.openrewrite.java.migrate.UpgradeToJava17", "org.openrewrite.java.migrate.UpgradeToJava21"),
        effort=(0.5, 0.25),
        reference="https://docs.spring.io/spring-boot/system-requirements.html",
    ),
    Rule(
        id="BLD-006",
        title="Maven/Gradle wrapper version below Spring Boot / target JDK requirement",
        targets=frozenset({"java17", "java21", "boot3"}),
        severity="blocker",
        matchers=(CustomMatcher(kind="wrapper_version"),),
        explanation="Spring Boot 3.x requires Apache Maven >= 3.6.3 or Gradle 7.5+ / 8.x; Gradle running on Java 21 requires Gradle >= 8.5.",
        fix="Upgrade `.mvn/wrapper/maven-wrapper.properties` (Maven >= 3.6.3 / 3.9.x) or `gradle-wrapper.properties` (Gradle >= 8.5 for Java 21).",
        automated_by=(),
        effort=(0.5, 0.0),
        reference="https://docs.spring.io/spring-boot/system-requirements.html",
    ),
)
