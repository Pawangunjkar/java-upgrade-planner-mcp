"""
Spring Boot 3 -> 4 migration rules (SB4-*).

Class moves, removed properties and dropped dependency management come from `data/boot4_map.json`,
generated from the released Spring jars by `scripts/build_boot4_map.py`. The hand-written rules
below cover what a name comparison cannot see.

Author: Pawan Gunjkar (pawangunjkar@gmail.com)
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

from java_upgrade_planner_mcp.rules import (
    CodeRegexMatcher,
    CustomMatcher,
    DependencyMatcher,
    ImportMatcher,
    PropertyKeyMatcher,
    ResourceMatcher,
    Rule,
)

_GUIDE = "https://github.com/spring-projects/spring-boot/wiki/Spring-Boot-4.0-Migration-Guide"
_FRAMEWORK7 = "https://github.com/spring-projects/spring-framework/wiki/Spring-Framework-7.0-Release-Notes"
_MAP_FILE = Path(__file__).resolve().parents[1] / "data" / "boot4_map.json"

# Better advice than the bare name comparison gives.
REPLACEMENT_HINTS: dict[str, str] = {
    "org.springframework.boot.jackson.JsonComponent": "org.springframework.boot.jackson.JacksonComponent (Jackson 3)",
    "org.springframework.boot.jackson.JsonMixin": "org.springframework.boot.jackson.JacksonMixin (Jackson 3)",
    "org.springframework.security.web.util.matcher.AntPathRequestMatcher": "PathPatternRequestMatcher",
    "org.springframework.web.servlet.config.annotation.WebMvcConfigurerAdapter": "implement WebMvcConfigurer",
    "org.springframework.util.concurrent.ListenableFuture": "java.util.concurrent.CompletableFuture",
    "org.hibernate.annotations.Where": "org.hibernate.annotations.SQLRestriction",
}

# Starters kept as deprecated aliases in 4.x -> new name.
DEPRECATED_STARTERS: dict[str, str] = {
    "spring-boot-starter-web": "spring-boot-starter-webmvc",
    "spring-boot-starter-web-services": "spring-boot-starter-webservices",
    "spring-boot-starter-oauth2-authorization-server": "spring-boot-starter-security-oauth2-authorization-server",
    "spring-boot-starter-oauth2-client": "spring-boot-starter-security-oauth2-client",
    "spring-boot-starter-oauth2-resource-server": "spring-boot-starter-security-oauth2-resource-server",
}

# Dependencies that no longer get a version from the Boot BOM -> what to do.
UNMANAGED_HINTS: dict[str, str] = {
    "org.springframework.boot:spring-boot-starter-aop": "renamed to spring-boot-starter-aspectj",
    "org.springframework.boot:spring-boot-starter-undertow": "Undertow support was removed; use Tomcat or Jetty",
    "org.springframework.retry:spring-retry": "declare a version, or move to the retry support in Spring Framework 7",
}

# Library whose auto-configuration now needs its own starter -> that starter.
STARTER_FOR_LIBRARY: dict[str, str] = {
    "org.flywaydb:flyway-core": "spring-boot-starter-flyway",
    "org.liquibase:liquibase-core": "spring-boot-starter-liquibase",
}

# Spring Boot minor -> Spring Cloud train built against it (from the spring-cloud-build POMs).
SPRING_CLOUD_FOR_BOOT4: dict[str, str] = {"4.0": "2025.1", "4.1": "2025.1 or 2026.0 (confirm on spring.io)", "4.2": "2026.0"}


@dataclass(frozen=True)
class Boot4Map:
    """Differences between Boot 2.7/3.5 and one released Boot 4 version."""

    version: str
    classes: dict[str, str]
    ambiguous: dict[str, list[str]]
    properties: dict[str, str]
    unmanaged: dict[str, list[str]] = field(default_factory=dict)
    modules: dict[str, str] = field(default_factory=dict)


@lru_cache(maxsize=8)
def load_boot4_map(target_boot: str) -> Boot4Map:
    """The map whose version best matches `target_boot`; '4' and unknown minors use the newest one."""
    targets = json.loads(_MAP_FILE.read_text(encoding="utf-8"))["targets"]
    versions = sorted(targets, key=lambda v: tuple(int(x) for x in v.split(".")))
    minor = ".".join(target_boot.strip().split(".")[:2])
    version = next((v for v in versions if v.startswith(minor + ".")), "")
    if not version:
        # 4.0 has no map of its own: 4.1 is the closest release.
        version = versions[0] if minor == "4.0" else versions[-1]
    t = targets[version]
    return Boot4Map(version, t["classes"], t["ambiguous"], t["properties"], t["unmanaged"], t["modules"])


def _rule(id: str, title: str, severity: str, matchers: tuple, explanation: str, fix: str, effort: tuple[float, float], reference: str = _GUIDE) -> Rule:
    return Rule(id, title, frozenset({"boot4"}), severity, matchers, explanation, fix, (), effort, reference)


RULES: tuple[Rule, ...] = (
    _rule(
        "SB4-001",
        "Upgrade to the latest Spring Boot 3.5.x before Boot 4",
        "behaviour",
        (CustomMatcher("boot_not_35"),),
        "The migration guide asks for the latest 3.5.x first: everything 3.5 marks as deprecated is removed in 4.x.",
        "Upgrade to Spring Boot 3.5.x, clear all deprecation warnings, then move to 4.x.",
        (2.0, 0.0),
    ),
    _rule(
        "SB4-MOVED",
        "Spring class moved to a new package",
        "blocker",
        (CustomMatcher("boot4_class_map"),),
        "Boot 4 split its auto-configuration into one module per technology, and Spring Batch 6 and others moved packages too. Old imports do not compile.",
        "Change the import to the new package shown on the finding and add the module or starter that contains it.",
        (0.5, 0.05),
    ),
    _rule(
        "SB4-GONE",
        "Spring class removed",
        "blocker",
        (CustomMatcher("boot4_class_map"),),
        "The class no longer exists in the target release and no class with the same name replaces it.",
        "Use the replacement named in the deprecation note of the last release that still had the class.",
        (1.0, 0.5),
    ),
    _rule(
        "SB4-PROPS",
        "Removed or renamed configuration property",
        "behaviour",
        (CustomMatcher("boot4_properties"),),
        "Spring Boot ignores removed properties without an error, so the application starts with default settings instead of yours.",
        "Rename the key as shown on the finding. Run once with `spring-boot-properties-migrator` to confirm.",
        (0.5, 0.1),
    ),
    _rule(
        "SB4-BOM",
        "Dependency version no longer managed by Spring Boot",
        "blocker",
        (CustomMatcher("boot4_unmanaged"),),
        "The dependency is declared without a version and the target Boot BOM no longer supplies one, so the build cannot resolve it.",
        "Follow the note on the finding: rename the dependency, replace it or declare an explicit version.",
        (0.5, 0.5),
    ),
    _rule(
        "SB4-002",
        "Database migrations need their own starter",
        "behaviour",
        (CustomMatcher("boot4_library_starter"),),
        "With only the Flyway or Liquibase library on the classpath, Boot 4 no longer auto-configures it. The application can start without running its database migrations.",
        "Replace the plain library with `spring-boot-starter-flyway` or `spring-boot-starter-liquibase` and check that migrations run at startup.",
        (0.5, 0.25),
    ),
    _rule(
        "SB4-003",
        "Starter renamed (old name is deprecated)",
        "deprecation",
        (DependencyMatcher("org.springframework.boot", re.compile("^(?:" + "|".join(map(re.escape, DEPRECATED_STARTERS)) + ")$")),),
        "Boot 4 renamed these starters and keeps the old names only as deprecated aliases: "
        + ", ".join(f"{a} -> {b}" for a, b in DEPRECATED_STARTERS.items()) + ".",
        "Switch to the new starter name.",
        (0.25, 0.1),
    ),
    _rule(
        "SB4-004",
        "@MockBean / @SpyBean removed",
        "blocker",
        (ImportMatcher(prefixes=("org.springframework.boot.test.mock.mockito",)),),
        "Boot 4 removed @MockBean, @SpyBean and MockitoTestExecutionListener.",
        "Use @MockitoBean / @MockitoSpyBean from `org.springframework.test.context.bean.override.mockito`. They work on test-class fields, not inside @Configuration classes.",
        (0.5, 0.1),
    ),
    _rule(
        "SB4-005",
        "@SpringBootTest no longer provides TestRestTemplate",
        "blocker",
        (CustomMatcher("boot4_test_rest_template"),),
        "TestRestTemplate moved to its own module and is no longer registered by @SpringBootTest.",
        "Add @AutoConfigureTestRestTemplate and the test dependency `spring-boot-resttestclient` (plus `spring-boot-restclient`), or move to RestTestClient.",
        (0.5, 0.25),
    ),
    _rule(
        "SB4-006",
        "Jackson 2 -> Jackson 3",
        "blocker",
        (
            ImportMatcher(prefixes=("com.fasterxml.jackson",), exclude_prefixes=("com.fasterxml.jackson.annotation",)),
            DependencyMatcher("com.fasterxml.jackson.core", re.compile(r"^jackson-(?:core|databind)$")),
            DependencyMatcher("com.fasterxml.jackson.datatype"),
            DependencyMatcher("com.fasterxml.jackson.dataformat"),
            DependencyMatcher("com.fasterxml.jackson.module"),
        ),
        "Boot 4 uses Jackson 3: packages and groupIds moved from com.fasterxml.jackson to tools.jackson (annotations stay), mappers are immutable, exceptions are unchecked and some output defaults changed.",
        "Move to `tools.jackson` and JsonMapper, and compare real JSON responses before and after. `spring-boot-jackson2` is a deprecated stop-gap.",
        (2.0, 0.25),
    ),
    _rule(
        "SB4-007",
        "Jackson read/write properties moved",
        "behaviour",
        (PropertyKeyMatcher(prefixes=("spring.jackson.read.", "spring.jackson.write.", "spring.jackson.parser.", "spring.jackson.generator.")),),
        "Boot 4 moved format-specific Jackson settings under `spring.jackson.json.*`; the old keys have no effect.",
        "Use `spring.jackson.json.read.*` / `spring.jackson.json.write.*` with the Jackson 3 feature names.",
        (0.25, 0.1),
    ),
    _rule(
        "SB4-008",
        "Spring Batch metadata is in memory by default",
        "behaviour",
        (DependencyMatcher("org.springframework.boot", re.compile(r"^spring-boot-starter-batch$")),),
        "`spring-boot-starter-batch` no longer stores job metadata in the database, so restart and run history are lost.",
        "Use `spring-boot-starter-batch-jdbc` to keep metadata in the database.",
        (1.0, 0.25),
    ),
    _rule(
        "SB4-009",
        "Hibernate 7: hibernate-jpamodelgen renamed",
        "blocker",
        (DependencyMatcher("", re.compile(r"^hibernate-jpamodelgen$")),),
        "The JPA metamodel generator is now published as hibernate-processor.",
        "Replace `hibernate-jpamodelgen` with `org.hibernate.orm:hibernate-processor`.",
        (0.25, 0.1),
    ),
    _rule(
        "SB4-010",
        "Spring Security 7: chained configuration removed",
        "blocker",
        (CustomMatcher("security7_dsl"),),
        "Spring Security 7 removed `.and()` chaining and `authorizeRequests()`; only the lambda style remains.",
        "Rewrite the filter chain with lambdas, e.g. `http.authorizeHttpRequests(a -> a.anyRequest().authenticated())`, and re-test every access rule.",
        (2.0, 0.25),
        "https://docs.spring.io/spring-security/reference/migration/index.html",
    ),
    _rule(
        "SB4-011",
        "Security test annotations need their starter",
        "behaviour",
        (DependencyMatcher("org.springframework.security", re.compile(r"^spring-security-test$")),),
        "In Boot 4, @WithMockUser and @WithUserDetails need `spring-boot-starter-security-test` to be wired into MockMvc tests.",
        "Replace `spring-security-test` with `spring-boot-starter-security-test`.",
        (0.25, 0.1),
    ),
    _rule(
        "SB4-012",
        "Spring Framework 7 removed URL matching options",
        "blocker",
        (CodeRegexMatcher(re.compile(r"\b(?:setUseTrailingSlashMatch|setUseSuffixPatternMatch|setUseRegisteredSuffixPatternMatch|favorPathExtension|setMatchOptionalTrailingSeparator)\s*\(")),),
        "Trailing-slash, suffix-pattern and path-extension matching were deprecated in 6.x and are now removed.",
        "Declare explicit routes or use UrlHandlerFilter for trailing slashes.",
        (0.5, 0.5),
        _FRAMEWORK7,
    ),
    _rule(
        "SB4-013",
        "Spring Framework 7 ignores javax.annotation and javax.inject",
        "blocker",
        (ImportMatcher(prefixes=("javax.inject",), exact_classes=("javax.annotation.Resource", "javax.annotation.PostConstruct", "javax.annotation.PreDestroy")),),
        "@javax.annotation.PostConstruct, @Resource and @javax.inject.Inject are no longer processed. Code can compile while initialisation methods never run.",
        "Use the same annotations from `jakarta.annotation` and `jakarta.inject`.",
        (0.25, 0.1),
        _FRAMEWORK7,
    ),
    _rule(
        "SB4-014",
        "JUnit 4 test support is deprecated",
        "deprecation",
        (ImportMatcher(prefixes=("org.springframework.test.context.junit4", "org.junit.runner"), exact_classes=("org.junit.Test", "org.junit.Before", "org.junit.After")),),
        "Spring Framework 7 deprecates its JUnit 4 support and Boot 4 is built on JUnit 6.",
        "Move tests to JUnit Jupiter.",
        (0.5, 0.1),
        _FRAMEWORK7,
    ),
    _rule(
        "SB4-015",
        "PropertyMapper.alwaysApplyingWhenNonNull() removed",
        "blocker",
        (CodeRegexMatcher(re.compile(r"\balwaysApplyingWhenNonNull\s*\(")),),
        "The method was removed; null values are skipped by default.",
        "Delete the call, and use `always()` where nulls must be applied.",
        (0.25, 0.1),
    ),
    _rule(
        "SB4-016",
        "Executable launch script removed",
        "blocker",
        (
            ResourceMatcher(re.compile(r"(?:^|/)pom\.xml$"), re.compile(r"<executable>\s*true\s*</executable>|<embeddedLaunchScript")),
            CodeRegexMatcher(re.compile(r"\blaunchScript\s*(?:\(|\{)")),
        ),
        "Boot 4 no longer embeds a launch script, so the jar cannot be run directly as a Linux service.",
        "Start the application with `java -jar` from systemd or a container.",
        (0.5, 0.25),
    ),
    _rule(
        "SB4-017",
        "spring.factories keys moved",
        "blocker",
        (
            ResourceMatcher(
                re.compile(r"META-INF/spring\.factories$"),
                re.compile(r"org\.springframework\.boot\.(?:env\.EnvironmentPostProcessor|BootstrapRegistryInitializer)\b"),
            ),
        ),
        "EnvironmentPostProcessor moved to org.springframework.boot and BootstrapRegistryInitializer to org.springframework.boot.bootstrap.",
        "Update both the key in spring.factories and the import in the class.",
        (0.25, 0.1),
    ),
    _rule(
        "SB4-018",
        "Spring Cloud release train does not match Boot 4",
        "blocker",
        (CustomMatcher("boot4_spring_cloud"),),
        "Each Spring Cloud train supports specific Boot versions; 2025.0 and older do not support Boot 4.",
        "Use Spring Cloud 2025.1 for Boot 4.0 or 2026.0 for Boot 4.2.",
        (1.5, 0.0),
        "https://spring.io/projects/spring-cloud",
    ),
    _rule(
        "SB4-019",
        "Third-party Spring Boot starter needs a Boot 4 release",
        "blocker",
        (CustomMatcher("boot4_third_party_starter"),),
        "Starters from other projects are built against Spring Boot internals that moved in Boot 4, so a version made for Boot 2 or 3 usually fails at startup.",
        "Find the release of each starter that supports the target Boot version before starting; a missing one blocks the upgrade.",
        (0.5, 0.75),
    ),
)
