"""
Spring Boot 2 -> 3 migration rules (SB3-001 through SB3-017 + SB3-PROPS metadata entry).

Author: Pawan Gunjkar (pawangunjkar@gmail.com)
"""

from __future__ import annotations

import re

from java_upgrade_planner_mcp.rules import (
    CodeRegexMatcher,
    CustomMatcher,
    DependencyMatcher,
    ImportMatcher,
    PropertyKeyMatcher,
    ResourceMatcher,
    Rule,
)

# Verified Spring Cloud release train -> compatible Spring Boot versions
# Source: https://spring.io/projects/spring-cloud
SPRING_CLOUD_COMPAT: dict[str, str] = {
    "2024.0": "3.4.x",
    "2023.0": "3.2.x / 3.3.x",
    "2022.0": "3.0.x / 3.1.x",
    "2021.0": "2.6.x / 2.7.x",
    "2020.0": "2.4.x / 2.5.x",
}

RULES: tuple[Rule, ...] = (
    Rule(
        id="SB3-001",
        title="Spring Boot 3 requires Java 17 baseline",
        targets=frozenset({"boot3"}),
        severity="blocker",
        matchers=(CustomMatcher(kind="boot3_java17_baseline"),),
        explanation="Spring Boot 3.0+ requires JDK 17 or newer as its minimum Java baseline.",
        fix="Set target_java to 17 or 21 and upgrade the build JDK before migrating to Spring Boot 3.",
        automated_by=(),
        effort=(1.0, 0.0),
        reference="https://github.com/spring-projects/spring-boot/wiki/Spring-Boot-3.0-Migration-Guide",
    ),
    Rule(
        id="SB3-002",
        title="Upgrade to latest Spring Boot 2.7.x before Boot 3",
        targets=frozenset({"boot3"}),
        severity="behaviour",
        matchers=(CustomMatcher(kind="boot_not_27"),),
        explanation="The official Spring Boot 3.0 migration guide recommends upgrading to the latest 2.7.x first and resolving all 2.7 deprecations.",
        fix="Upgrade to Spring Boot 2.7.18 first, fix deprecation warnings, then move to 3.x.",
        automated_by=("org.openrewrite.java.spring.boot2.UpgradeSpringBoot_2_7",),
        effort=(2.0, 0.0),
        reference="https://github.com/spring-projects/spring-boot/wiki/Spring-Boot-3.0-Migration-Guide",
    ),
    Rule(
        id="SB3-003",
        title="Spring Security 6 configuration breaking changes",
        targets=frozenset({"boot3"}),
        severity="blocker",
        matchers=(
            ImportMatcher(
                prefixes=(),
                exact_classes=(
                    "org.springframework.security.config.annotation.web.configuration.WebSecurityConfigurerAdapter",
                    "org.springframework.security.config.annotation.method.configuration.EnableGlobalMethodSecurity",
                ),
            ),
            CodeRegexMatcher(
                re.compile(
                    r"\b(?:WebSecurityConfigurerAdapter|EnableGlobalMethodSecurity|"
                    r"authorizeRequests\s*\(|antMatchers\s*\(|mvcMatchers\s*\(|regexMatchers\s*\()"
                )
            ),
        ),
        explanation="Spring Security 6 removed WebSecurityConfigurerAdapter, authorizeRequests(), antMatchers()/mvcMatchers()/regexMatchers(), and @EnableGlobalMethodSecurity.",
        fix="Prepare on Spring Security 5.8 first: publish a SecurityFilterChain @Bean, use authorizeHttpRequests() with requestMatchers(), and replace @EnableGlobalMethodSecurity with @EnableMethodSecurity.",
        automated_by=("org.openrewrite.java.spring.security6.UpgradeSpringSecurity_6_0",),
        effort=(2.0, 0.5),
        reference="https://docs.spring.io/spring-security/reference/5.8/migration/servlet/config.html",
    ),
    Rule(
        id="SB3-004",
        title="Auto-configuration moved out of META-INF/spring.factories",
        targets=frozenset({"boot3"}),
        severity="blocker",
        matchers=(
            ResourceMatcher(
                filename_pattern=re.compile(r"META-INF/spring\.factories$"),
                content_pattern=re.compile(r"org\.springframework\.boot\.autoconfigure\.EnableAutoConfiguration"),
            ),
        ),
        explanation="Spring Boot 3.0 stopped reading EnableAutoConfiguration from META-INF/spring.factories.",
        fix="Move entries to `META-INF/spring/org.springframework.boot.autoconfigure.AutoConfiguration.imports` and annotate classes with `@AutoConfiguration`.",
        automated_by=("org.openrewrite.java.spring.boot2.MoveAutoConfigurationToImportsFile",),
        effort=(1.0, 0.5),
        reference="https://github.com/spring-projects/spring-boot/wiki/Spring-Boot-3.0-Migration-Guide#auto-configuration-files",
    ),
    Rule(
        id="SB3-005",
        title="Spring MVC / WebFlux trailing-slash matching disabled by default",
        targets=frozenset({"boot3"}),
        severity="behaviour",
        matchers=(CustomMatcher(kind="boot3_trailing_slash"),),
        explanation="Spring Framework 6 / Boot 3 changed trailing-slash matching to false by default; `/orders/` no longer matches `/orders`.",
        fix="Declare explicit routes (e.g. `{\"/orders\", \"/orders/\"}`) or normalize callers; temporary `setUseTrailingSlashMatch(true)` is deprecated.",
        automated_by=(),
        effort=(1.0, 0.5),
        reference="https://github.com/spring-projects/spring-boot/wiki/Spring-Boot-3.0-Migration-Guide#spring-mvc-and-webflux-url-matching-changes",
    ),
    Rule(
        id="SB3-006",
        title="Hibernate 6 migration (groupId, @Type/@TypeDef, sequence naming, dialects)",
        targets=frozenset({"boot3"}),
        severity="blocker",
        matchers=(
            DependencyMatcher(group_id="org.hibernate", artifact_pattern=re.compile(r"^hibernate-")),
            DependencyMatcher(group_id="com.vladmihalcea", artifact_pattern=re.compile(r"^hibernate-types")),
            ImportMatcher(
                prefixes=(),
                exact_classes=(
                    "org.hibernate.annotations.Type",
                    "org.hibernate.annotations.TypeDef",
                    "org.hibernate.annotations.TypeDefs",
                    "org.hibernate.type.YesNoType",
                ),
            ),
            CodeRegexMatcher(re.compile(r"@TypeDef\b|@Type\s*\(\s*type\s*=")),
            PropertyKeyMatcher(
                exact_keys=(
                    "spring.jpa.database-platform",
                    "spring.jpa.properties.hibernate.dialect",
                    "hibernate.dialect",
                ),
                value_pattern=re.compile(r"(?:MySQL5|MySQL57|MySQL8|PostgreSQL9|PostgreSQL10|Oracle10g|Oracle12c|SQLServer2012)Dialect"),
            ),
        ),
        explanation="Boot 3 upgrades to Hibernate 6: groupId moved to org.hibernate.orm, @Type(type=...) / @TypeDef were replaced, hibernate-types moved to io.hypersistence:hypersistence-utils-hibernate-63, implicit sequences changed to `<entity>_SEQ` (use hibernate.id.db_structure_naming_strategy=legacy if needed), and versioned Dialects were deprecated/removed.",
        fix="Switch org.hibernate -> org.hibernate.orm, migrate @Type/@TypeDef to Hibernate 6 UserType or hypersistence-utils-hibernate-63, and review sequence naming / dialects.",
        automated_by=("org.openrewrite.hibernate.MigrateToHibernate60",),
        effort=(2.0, 0.5),
        reference="https://github.com/hibernate/hibernate-orm/blob/6.0/migration-guide.adoc",
    ),
    Rule(
        id="SB3-007",
        title="Spring Cloud Sleuth removed -> Micrometer Tracing",
        targets=frozenset({"boot3"}),
        severity="blocker",
        matchers=(
            DependencyMatcher(group_id="org.springframework.cloud", artifact_pattern=re.compile(r"^spring-cloud-(?:starter-)?sleuth")),
            ImportMatcher(prefixes=("org.springframework.cloud.sleuth", "brave.")),
            PropertyKeyMatcher(prefixes=("spring.sleuth.",)),
        ),
        explanation="Spring Cloud Sleuth is not compatible with Spring Boot 3; distributed tracing moved to Micrometer Tracing.",
        fix="Replace spring-cloud-starter-sleuth with `io.micrometer:micrometer-tracing-bridge-brave` (or OpenTelemetry) and `management.tracing.*` properties.",
        automated_by=(),
        effort=(2.0, 0.5),
        reference="https://github.com/spring-projects/spring-boot/wiki/Spring-Boot-3.0-Migration-Guide#micrometer-tracing",
    ),
    Rule(
        id="SB3-008",
        title="Apache HttpClient 4 -> HttpClient 5",
        targets=frozenset({"boot3"}),
        severity="blocker",
        matchers=(
            DependencyMatcher(group_id="org.apache.httpcomponents", artifact_pattern=re.compile(r"^httpclient$")),
            ImportMatcher(prefixes=("org.apache.http.",)),
            CodeRegexMatcher(re.compile(r"\bHttpComponentsClientHttpRequestFactory\b")),
        ),
        explanation="Spring Framework 6 dropped support for Apache HttpClient 4 in HttpComponentsClientHttpRequestFactory.",
        fix="Migrate from `org.apache.httpcomponents:httpclient` (org.apache.http.*) to `org.apache.httpcomponents.client5:httpclient5` (org.apache.hc.client5.*).",
        automated_by=(),
        effort=(1.5, 0.3),
        reference="https://github.com/spring-projects/spring-boot/wiki/Spring-Boot-3.0-Migration-Guide#apache-httpclient-in-resttemplate",
    ),
    Rule(
        id="SB3-009",
        title="SpringFox does not support Spring Boot 3 -> springdoc-openapi 2.x",
        targets=frozenset({"boot3"}),
        severity="blocker",
        matchers=(
            DependencyMatcher(group_id="io.springfox"),
            ImportMatcher(prefixes=("springfox.",)),
        ),
        explanation="SpringFox (io.springfox) relies on javax.servlet and internal Spring MVC APIs removed in Boot 3.",
        fix="Replace io.springfox with `org.springdoc:springdoc-openapi-starter-webmvc-ui` (2.x) and OpenAPI 3 annotations.",
        automated_by=(),
        effort=(2.0, 0.3),
        reference="https://springdoc.org/",
    ),
    Rule(
        id="SB3-010",
        title="Ehcache 2 removed -> Ehcache 3 (:jakarta) or JCache",
        targets=frozenset({"boot3"}),
        severity="blocker",
        matchers=(
            DependencyMatcher(group_id="net.sf.ehcache"),
            ImportMatcher(prefixes=("net.sf.ehcache",)),
            PropertyKeyMatcher(prefixes=("spring.cache.ehcache.",)),
        ),
        explanation="Spring Boot 3 removed Ehcache 2 auto-configuration (`net.sf.ehcache`).",
        fix="Migrate to `org.ehcache:ehcache` 3.10+ with `<classifier>jakarta</classifier>` via JCache (`spring.cache.jcache.*`).",
        automated_by=(),
        effort=(2.0, 0.5),
        reference="https://github.com/spring-projects/spring-boot/wiki/Spring-Boot-3.0-Migration-Guide#ehcache-2",
    ),
    Rule(
        id="SB3-011",
        title="Spring Data 3: PagingAndSortingRepository no longer extends CrudRepository",
        targets=frozenset({"boot3"}),
        severity="blocker",
        matchers=(
            CodeRegexMatcher(
                re.compile(r"\bextends\s+[^{]*\bPagingAndSortingRepository\b"),
                exclude_pattern=re.compile(r"\bCrudRepository\b|\bListCrudRepository\b|\bJpaRepository\b"),
            ),
        ),
        explanation="In Spring Data 3.0, PagingAndSortingRepository no longer extends CrudRepository; callers invoking save()/findById()/delete() fail to compile.",
        fix="Also extend `CrudRepository` or `ListCrudRepository` (or switch to `JpaRepository` / `ListPagingAndSortingRepository`).",
        automated_by=(),
        effort=(1.0, 0.5),
        reference="https://github.com/spring-projects/spring-data-commons/wiki/Spring-Data-2022.0-Release-Notes",
    ),
    Rule(
        id="SB3-012",
        title="Spring Batch 5: JobBuilderFactory / StepBuilderFactory removed & metadata schema migration",
        targets=frozenset({"boot3"}),
        severity="blocker",
        matchers=(
            ImportMatcher(
                prefixes=(),
                exact_classes=(
                    "org.springframework.batch.core.configuration.annotation.JobBuilderFactory",
                    "org.springframework.batch.core.configuration.annotation.StepBuilderFactory",
                ),
            ),
            CodeRegexMatcher(re.compile(r"\b(?:JobBuilderFactory|StepBuilderFactory)\b")),
        ),
        explanation="Spring Batch 5 removed JobBuilderFactory and StepBuilderFactory and changed batch metadata tables (requiring `org/springframework/batch/core/migration/5.0/migration-<db>.sql` inside spring-batch-core.jar).",
        fix="Use `new JobBuilder(name, jobRepository)` and `new StepBuilder(name, jobRepository)`, and apply the `org/springframework/batch/core/migration/5.0/migration-<db>.sql` script.",
        automated_by=("org.openrewrite.java.spring.batch.SpringBatch4To5Migration",),
        effort=(2.0, 0.5),
        reference="https://github.com/spring-projects/spring-batch/wiki/Spring-Batch-5.0-Migration-Guide",
    ),
    Rule(
        id="SB3-013",
        title="Actuator changes: httptrace -> httpexchanges; env/configprops masked by default",
        targets=frozenset({"boot3"}),
        severity="behaviour",
        matchers=(
            PropertyKeyMatcher(prefixes=("management.endpoint.httptrace.", "management.trace.http.")),
            ResourceMatcher(
                filename_pattern=re.compile(r"(?:application|bootstrap).*\.(?:properties|yml|yaml)$"),
                content_pattern=re.compile(r"\bhttptrace\b|management\.endpoint\.(?:env|configprops)\.show-values"),
            ),
        ),
        explanation="Boot 3 renamed the `httptrace` actuator endpoint to `httpexchanges` and masks `/actuator/env` and `/actuator/configprops` values by default.",
        fix="Switch `httptrace` references to `httpexchanges`, and configure `management.endpoint.env.show-values` only where appropriate.",
        automated_by=(),
        effort=(0.5, 0.2),
        reference="https://github.com/spring-projects/spring-boot/wiki/Spring-Boot-3.0-Migration-Guide#actuator-endpoints",
    ),
    Rule(
        id="SB3-014",
        title="@ConstructorBinding moved and unnecessary on single constructor",
        targets=frozenset({"boot3"}),
        severity="blocker",
        matchers=(
            ImportMatcher(
                prefixes=(),
                exact_classes=("org.springframework.boot.context.properties.ConstructorBinding",),
            ),
        ),
        explanation="org.springframework.boot.context.properties.ConstructorBinding moved to `.bind.ConstructorBinding` and is no longer needed on classes with a single constructor.",
        fix="Remove `@ConstructorBinding` on single-constructor `@ConfigurationProperties` classes or import from `org.springframework.boot.context.properties.bind.ConstructorBinding`.",
        automated_by=("org.openrewrite.java.spring.boot3.UpgradeSpringBoot_3_0",),
        effort=(0.5, 0.2),
        reference="https://github.com/spring-projects/spring-boot/wiki/Spring-Boot-3.0-Migration-Guide#constructorbinding-no-longer-needed-at-the-type-level",
    ),
    Rule(
        id="SB3-015",
        title="Thymeleaf Spring Security extras 5 -> 6",
        targets=frozenset({"boot3"}),
        severity="blocker",
        matchers=(
            DependencyMatcher(group_id="org.thymeleaf.extras", artifact_pattern=re.compile(r"^thymeleaf-extras-springsecurity5$")),
        ),
        explanation="thymeleaf-extras-springsecurity5 depends on Spring Security 5 / javax.servlet.",
        fix="Upgrade to `org.thymeleaf.extras:thymeleaf-extras-springsecurity6`.",
        automated_by=(),
        effort=(0.5, 0.2),
        reference="https://github.com/thymeleaf/thymeleaf-extras-springsecurity",
    ),
    Rule(
        id="SB3-016",
        title="Spring Cloud release train incompatible with Spring Boot 3",
        targets=frozenset({"boot3"}),
        severity="blocker",
        matchers=(CustomMatcher(kind="spring_cloud_compat"),),
        explanation="Spring Cloud 2020.x/2021.x only supports Boot 2.x; Boot 3.0/3.1 requires 2022.0.x, Boot 3.2/3.3 requires 2023.0.x, and Boot 3.4 requires 2024.0.x.",
        fix="Upgrade `spring-cloud-dependencies` BOM to the train matching your target Spring Boot minor version.",
        automated_by=(),
        effort=(1.5, 0.0),
        reference="https://spring.io/projects/spring-cloud",
    ),
    Rule(
        id="SB3-017",
        title="Default log timestamp format changed to ISO-8601",
        targets=frozenset({"boot3"}),
        severity="behaviour",
        matchers=(
            PropertyKeyMatcher(exact_keys=("logging.pattern.dateformat",)),
            ResourceMatcher(
                filename_pattern=re.compile(r"logback.*\.xml$"),
                content_pattern=re.compile(r"%d\{yyyy-MM-dd HH:mm:ss"),
            ),
        ),
        explanation="Spring Boot 3 changed the default log date format from `yyyy-MM-dd HH:mm:ss.SSS` to ISO-8601 (`yyyy-MM-dd'T'HH:mm:ss.SSSXXX`); downstream log parsers may break.",
        fix="Update log parsers/grok patterns for ISO-8601 timestamps or temporarily set `logging.pattern.dateformat=yyyy-MM-dd HH:mm:ss.SSS`.",
        automated_by=(),
        effort=(0.5, 0.2),
        reference="https://github.com/spring-projects/spring-boot/wiki/Spring-Boot-3.0-Migration-Guide#logging-date-format",
    ),
    Rule(
        id="SB3-PROPS",
        title="Removed or renamed Spring Boot 2 configuration properties",
        targets=frozenset({"boot3"}),
        severity="blocker",
        matchers=(),
        explanation="Properties marked `deprecation.level=error` in target Spring Boot's `spring-configuration-metadata.json` fail startup or are ignored.",
        fix="Rename each property to its replacement from `upgrade_check_properties` (or temporarily check with `spring-boot-properties-migrator` during migration).",
        automated_by=("org.openrewrite.java.spring.boot3.SpringBootProperties_3_0",),
        effort=(0.5, 0.25),
        reference="https://docs.spring.io/spring-boot/appendix/application-properties/index.html",
    ),
)
