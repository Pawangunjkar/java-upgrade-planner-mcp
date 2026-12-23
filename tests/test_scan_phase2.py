"""
Phase 2 tests: project model, rule catalogue coverage, false-positive guards,
parent-POM deduplication, SB3-PROPS on real 3.4.1 jars, JKT-JARS, and real JDK 25 flag checks.

Author: Pawan Gunjkar (pawangunjkar@gmail.com)
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from java_upgrade_planner_mcp import server  # noqa: E402
from java_upgrade_planner_mcp.context import Settings, UpgradeContext  # noqa: E402
from java_upgrade_planner_mcp.jars import inspect_jar_namespaces  # noqa: E402
from java_upgrade_planner_mcp.project import inspect_project  # noqa: E402
from java_upgrade_planner_mcp.properties import check_spring_properties  # noqa: E402
from java_upgrade_planner_mcp.rules import get_rules  # noqa: E402
from java_upgrade_planner_mcp.rules.flags import check_flag_on_jdk, extract_jvm_flags, select_java_binary  # noqa: E402
from java_upgrade_planner_mcp.rules.jakarta import JKT_STAY_PACKAGES  # noqa: E402
from java_upgrade_planner_mcp.scanner import scan_project  # noqa: E402
from tests.fake_m2 import m2_for_tests  # noqa: E402
from tests.helpers import snapshot_tree_hashes  # noqa: E402

FIXTURES = ROOT / "tests" / "fixtures"
LEGACY_SHOP = FIXTURES / "projects" / "legacy-shop"
GRADLE_SAMPLE = FIXTURES / "projects" / "gradle-sample"
REAL_DIR = FIXTURES / "real"


def _make_ctx(tmp_path: Path, *extra_roots: Path) -> UpgradeContext:
    roots = (tmp_path.resolve(), FIXTURES.resolve(), *(r.resolve() for r in extra_roots))
    return UpgradeContext(
        settings=Settings(
            allowed_roots=roots,
            work_dir=(tmp_path / "work").resolve(),
            report_dir=(tmp_path / "reports").resolve(),
            m2_repo=m2_for_tests(tmp_path),
        )
    )


# ---------------------------------------------------------------- 1. Project model
def test_legacy_shop_project_model_and_graph(tmp_path: Path):
    ctx = _make_ctx(tmp_path)
    proj = inspect_project(LEGACY_SHOP, ctx)
    assert proj.build_tool == "maven"
    assert [m.name for m in proj.modules] == ["shop-common", "shop-domain", "shop-web", "shop-batch"]
    assert proj.module_graph["shop-common"] == ()
    assert proj.module_graph["shop-domain"] == ("shop-common",)
    assert proj.module_graph["shop-web"] == ()
    assert proj.module_graph["shop-batch"] == ("shop-domain",)
    assert proj.java_version == "8"
    assert "pom.xml" in proj.java_evidence
    assert proj.boot_version == "2.7.18"
    assert "spring-boot-starter-parent" in proj.boot_evidence
    assert "Tomcat 9.0.83 (javax)" in proj.container_info or "embedded Tomcat" in proj.container_info

    hint_kinds = {h.kind: h for h in proj.runtime_hints}
    assert hint_kinds["docker"].file_rel == "Dockerfile" and hint_kinds["docker"].line == 1
    assert hint_kinds["github_actions"].file_rel == ".github/workflows/ci.yml"
    assert hint_kinds["jenkins"].file_rel == "Jenkinsfile"
    assert proj.maven_wrapper_version == "3.5.4"


def test_gradle_static_reading(tmp_path: Path):
    ctx = _make_ctx(tmp_path)
    proj = inspect_project(GRADLE_SAMPLE, ctx)
    assert proj.build_tool == "gradle"
    assert len(proj.modules) == 1
    assert proj.modules[0].name == "app"
    assert proj.java_version == "11"
    assert proj.boot_version == "2.7.18"
    assert proj.gradle_wrapper_version == "7.4"
    assert any(d.artifact_id == "lombok" and d.resolved_version == "1.18.20" for d in proj.all_deps)
    assert any("convention plugins" in n for n in proj.notes)


# ---------------------------------------------------------------- 2. Every rule has a positive fixture
# Maps rule_id -> (target_java, target_boot, target_jakarta, relative_file, content)
# Rules already present in legacy-shop use "legacy-shop" sentinel.
DEDICATED_RULE_FIXTURES: dict[str, tuple[int, str, str, str, str]] = {
    "J11-001a": (17, "", "false", "legacy-shop", ""),
    "J11-001b": (17, "", "false", "src/main/java/A.java", "import javax.xml.ws.WebServiceRef;\nclass A {}\n"),
    "J11-001c": (17, "", "false", "src/main/java/A.java", "import javax.activation.DataHandler;\nclass A {}\n"),
    "J11-001d": (17, "", "false", "src/main/java/A.java", "import javax.annotation.PostConstruct;\nclass A {}\n"),
    "J11-001e": (17, "", "false", "src/main/java/A.java", "import javax.transaction.Transactional;\nclass A {}\n"),
    "J11-001f": (17, "", "false", "src/main/java/A.java", "import org.omg.CORBA.ORB;\nclass A {}\n"),
    "J11-002": (17, "", "false", "legacy-shop", ""),
    "J11-003": (17, "", "false", "src/main/java/A.java", "import sun.security.x509.X500Name;\nclass A {}\n"),
    "J11-004": (17, "", "false", "src/main/java/A.java", "import java.net.URLClassLoader;\nclass A { void f() { URLClassLoader cl = (URLClassLoader) ClassLoader.getSystemClassLoader(); } }\n"),
    "J11-005": (17, "", "false", "legacy-shop", ""),
    "J11-006": (17, "", "false", "src/main/java/A.java", "class A { void f() { System.runFinalizersOnExit(true); } }\n"),
    "J11-007": (17, "", "false", "src/main/java/A.java", "import javafx.application.Application;\nclass A {}\n"),
    "J11-008": (17, "", "false", "src/main/java/A.java", "import java.text.SimpleDateFormat;\nclass A { SimpleDateFormat f = new SimpleDateFormat(\"yyyy-MM-dd\"); }\n"),
    "J11-009": (17, "", "false", "src/main/java/A.java", "class A {}\n"),
    "J17-001": (17, "", "false", ".mvn/jvm.config", "--illegal-access=permit\n"),
    "J17-002": (17, "", "false", "legacy-shop", ""),
    "J17-003": (17, "", "false", "src/main/java/A.java", "import java.rmi.activation.Activatable;\nclass A {}\n"),
    "J17-004": (17, "", "false", "src/main/java/A.java", "import java.util.jar.Pack200;\nclass A {}\n"),
    "J17-005": (17, "", "false", "src/main/java/A.java", "class A { void f() { System.setSecurityManager(null); } }\n"),
    "J17-006": (17, "", "false", "src/main/java/A.java", "class A { String p = \"TLSv1.1\"; }\n"),
    "J17-007": (17, "", "false", "src/main/java/A.java", "import java.applet.Applet;\nclass A {}\n"),
    "J21-001": (21, "", "false", "legacy-shop", ""),
    "J21-002": (21, "", "false", "legacy-shop", ""),
    "J21-003": (21, "", "false", "src/main/java/A.java", "class A { void f(Thread t) { t.stop(); } }\n"),
    "J21-004": (21, "", "false", "src/main/java/A.java", "class A { void f() { java.lang.Compiler.enable(); } }\n"),
    "J21-005": (21, "", "false", "legacy-shop", ""),
    "J21-006": (21, "", "false", "legacy-shop", ""),
    "J21-007": (21, "", "false", "src/main/java/A.java", "import java.net.URL;\nclass A { URL u() throws Exception { return new URL(\"https://example.com\"); } }\n"),
    "BLD-001": (21, "", "false", "legacy-shop", ""),
    "BLD-002": (21, "", "false", "legacy-shop", ""),
    "BLD-003": (21, "3.4", "true", "pom.xml", "<project><modelVersion>4.0.0</modelVersion><groupId>a</groupId><artifactId>b</artifactId><version>1</version><dependencies><dependency><groupId>org.hibernate</groupId><artifactId>hibernate-jpamodelgen</artifactId><version>5.6.15.Final</version></dependency></dependencies></project>\n"),
    "BLD-004": (21, "", "false", "legacy-shop", ""),
    "BLD-005": (21, "", "false", "legacy-shop", ""),
    "BLD-006": (21, "3.4", "true", "legacy-shop", ""),
    "FLG-001": (21, "", "false", "legacy-shop", ""),
    "JKT-servlet": (21, "3.4", "true", "legacy-shop", ""),
    "JKT-persistence": (21, "3.4", "true", "legacy-shop", ""),
    "JKT-validation": (21, "3.4", "true", "legacy-shop", ""),
    "JKT-annotation": (21, "3.4", "true", "src/main/java/A.java", "import javax.annotation.PostConstruct;\nclass A {}\n"),
    "JKT-transaction": (21, "3.4", "true", "src/main/java/A.java", "import javax.transaction.Transactional;\nclass A {}\n"),
    "JKT-ws-rs": (21, "3.4", "true", "src/main/java/A.java", "import javax.ws.rs.GET;\nclass A {}\n"),
    "JKT-inject": (21, "3.4", "true", "src/main/java/A.java", "import javax.inject.Inject;\nclass A {}\n"),
    "JKT-enterprise": (21, "3.4", "true", "src/main/java/A.java", "import javax.enterprise.context.RequestScoped;\nclass A {}\n"),
    "JKT-ejb": (21, "3.4", "true", "src/main/java/A.java", "import javax.ejb.Stateless;\nclass A {}\n"),
    "JKT-jms": (21, "3.4", "true", "src/main/java/A.java", "import javax.jms.Message;\nclass A {}\n"),
    "JKT-mail": (21, "3.4", "true", "src/main/java/A.java", "import javax.mail.Session;\nclass A {}\n"),
    "JKT-xml-bind": (21, "3.4", "true", "legacy-shop", ""),
    "JKT-json": (21, "3.4", "true", "src/main/java/A.java", "import javax.json.Json;\nclass A {}\n"),
    "JKT-json-bind": (21, "3.4", "true", "src/main/java/A.java", "import javax.json.bind.Jsonb;\nclass A {}\n"),
    "JKT-websocket": (21, "3.4", "true", "src/main/java/A.java", "import javax.websocket.Session;\nclass A {}\n"),
    "JKT-activation": (21, "3.4", "true", "src/main/java/A.java", "import javax.activation.DataSource;\nclass A {}\n"),
    "JKT-el": (21, "3.4", "true", "src/main/java/A.java", "import javax.el.ELContext;\nclass A {}\n"),
    "JKT-faces": (21, "3.4", "true", "src/main/java/A.java", "import javax.faces.context.FacesContext;\nclass A {}\n"),
    "JKT-batch": (21, "3.4", "true", "src/main/java/A.java", "import javax.batch.runtime.BatchRuntime;\nclass A {}\n"),
    "JKT-interceptor": (21, "3.4", "true", "src/main/java/A.java", "import javax.interceptor.Interceptor;\nclass A {}\n"),
    "JKT-decorator": (21, "3.4", "true", "src/main/java/A.java", "import javax.decorator.Decorator;\nclass A {}\n"),
    "JKT-resource": (21, "3.4", "true", "src/main/java/A.java", "import javax.resource.ResourceException;\nclass A {}\n"),
    "JKT-security-enterprise": (21, "3.4", "true", "src/main/java/A.java", "import javax.security.enterprise.SecurityContext;\nclass A {}\n"),
    "JKT-security-auth-message": (21, "3.4", "true", "src/main/java/A.java", "import javax.security.auth.message.AuthException;\nclass A {}\n"),
    "JKT-security-jacc": (21, "3.4", "true", "src/main/java/A.java", "import javax.security.jacc.PolicyContext;\nclass A {}\n"),
    "JKT-xml-soap": (21, "3.4", "true", "src/main/java/A.java", "import javax.xml.soap.SOAPMessage;\nclass A {}\n"),
    "JKT-xml-ws": (21, "3.4", "true", "src/main/java/A.java", "import javax.xml.ws.Service;\nclass A {}\n"),
    "JKT-jws": (21, "3.4", "true", "src/main/java/A.java", "import javax.jws.WebService;\nclass A {}\n"),
    "JKT-XML": (21, "3.4", "true", "legacy-shop", ""),
    "JKT-KEYS": (21, "3.4", "true", "src/main/resources/application.properties", "spring.jpa.properties.javax.persistence.query.timeout=5000\n"),
    "JKT-JARS": (21, "3.4", "true", "jar-meta", ""),
    "JKT-CONTAINER": (21, "3.4", "true", "legacy-shop", ""),
    "SB3-001": (17, "3.4", "true", "boot3-java8-target", ""),
    "SB3-002": (21, "3.4", "true", "pom.xml", "<project><modelVersion>4.0.0</modelVersion><parent><groupId>org.springframework.boot</groupId><artifactId>spring-boot-starter-parent</artifactId><version>2.6.15</version></parent><artifactId>app</artifactId></project>\n"),
    "SB3-003": (21, "3.4", "true", "legacy-shop", ""),
    "SB3-004": (21, "3.4", "true", "legacy-shop", ""),
    "SB3-005": (21, "3.4", "true", "legacy-shop", ""),
    "SB3-006": (21, "3.4", "true", "legacy-shop", ""),
    "SB3-007": (21, "3.4", "true", "src/main/resources/application.properties", "spring.sleuth.sampler.probability=1.0\n"),
    "SB3-008": (21, "3.4", "true", "src/main/java/A.java", "import org.apache.http.impl.client.CloseableHttpClient;\nclass A {}\n"),
    "SB3-009": (21, "3.4", "true", "src/main/java/A.java", "import springfox.documentation.spring.web.plugins.Docket;\nclass A {}\n"),
    "SB3-010": (21, "3.4", "true", "src/main/java/A.java", "import net.sf.ehcache.CacheManager;\nclass A {}\n"),
    "SB3-011": (21, "3.4", "true", "legacy-shop", ""),
    "SB3-012": (21, "3.4", "true", "legacy-shop", ""),
    "SB3-013": (21, "3.4", "true", "src/main/resources/application.properties", "management.endpoint.httptrace.enabled=true\n"),
    "SB3-014": (21, "3.4", "true", "src/main/java/A.java", "import org.springframework.boot.context.properties.ConstructorBinding;\nclass A {}\n"),
    "SB3-015": (21, "3.4", "true", "pom.xml", "<project><modelVersion>4.0.0</modelVersion><groupId>a</groupId><artifactId>b</artifactId><version>1</version><dependencies><dependency><groupId>org.thymeleaf.extras</groupId><artifactId>thymeleaf-extras-springsecurity5</artifactId><version>3.0.4.RELEASE</version></dependency></dependencies></project>\n"),
    "SB3-016": (21, "3.4", "true", "pom.xml", "<project><modelVersion>4.0.0</modelVersion><groupId>a</groupId><artifactId>b</artifactId><version>1</version><dependencyManagement><dependencies><dependency><groupId>org.springframework.cloud</groupId><artifactId>spring-cloud-dependencies</artifactId><version>2021.0.8</version><type>pom</type><scope>import</scope></dependency></dependencies></dependencyManagement></project>\n"),
    "SB3-017": (21, "3.4", "true", "src/main/resources/application.properties", "logging.pattern.dateformat=yyyy-MM-dd HH:mm:ss.SSS\n"),
    "SB3-018": (21, "3.4", "true", "src/main/java/A.java", "import org.springframework.security.config.annotation.web.builders.HttpSecurity;\nclass A { void f(HttpSecurity http) { http.authorizeRequests()\n.anyRequest()\n.authenticated(); } }\n"),
    "SB3-019": (21, "3.4", "true", "dgs-app", ""),
    "SB3-PROPS": (21, "3.4", "true", "legacy-shop", ""),
    "SB4-001": (21, "4.2", "auto", "pom.xml", "<project><modelVersion>4.0.0</modelVersion><parent><groupId>org.springframework.boot</groupId><artifactId>spring-boot-starter-parent</artifactId><version>3.4.1</version></parent><artifactId>app</artifactId><dependencies></dependencies></project>\n"),
    "SB4-MOVED": (21, "4.2", "auto", "src/main/java/A.java", "import org.springframework.boot.autoconfigure.domain.EntityScan;\nclass A {}\n"),
    "SB4-GONE": (21, "4.2", "auto", "src/main/java/A.java", "import org.springframework.security.web.util.matcher.AntPathRequestMatcher;\nclass A {}\n"),
    "SB4-PROPS": (21, "4.2", "auto", "src/main/resources/application.properties", "spring.data.mongodb.uri=mongodb://db/app\n"),
    "SB4-BOM": (21, "4.2", "auto", "pom.xml", "<project><modelVersion>4.0.0</modelVersion><parent><groupId>org.springframework.boot</groupId><artifactId>spring-boot-starter-parent</artifactId><version>3.5.16</version></parent><artifactId>app</artifactId><dependencies><dependency><groupId>org.springframework.retry</groupId><artifactId>spring-retry</artifactId></dependency></dependencies></project>\n"),
    "SB4-002": (21, "4.2", "auto", "pom.xml", "<project><modelVersion>4.0.0</modelVersion><parent><groupId>org.springframework.boot</groupId><artifactId>spring-boot-starter-parent</artifactId><version>3.5.16</version></parent><artifactId>app</artifactId><dependencies><dependency><groupId>org.flywaydb</groupId><artifactId>flyway-core</artifactId></dependency></dependencies></project>\n"),
    "SB4-003": (21, "4.2", "auto", "pom.xml", "<project><modelVersion>4.0.0</modelVersion><parent><groupId>org.springframework.boot</groupId><artifactId>spring-boot-starter-parent</artifactId><version>3.5.16</version></parent><artifactId>app</artifactId><dependencies><dependency><groupId>org.springframework.boot</groupId><artifactId>spring-boot-starter-web</artifactId></dependency></dependencies></project>\n"),
    "SB4-004": (21, "4.2", "auto", "src/test/java/ATest.java", "import org.springframework.boot.test.mock.mockito.MockBean;\nclass ATest {}\n"),
    "SB4-005": (21, "4.2", "auto", "src/test/java/ATest.java", "import org.springframework.boot.test.web.client.TestRestTemplate;\n@SpringBootTest\nclass ATest { TestRestTemplate rest; }\n"),
    "SB4-006": (21, "4.2", "auto", "src/main/java/A.java", "import com.fasterxml.jackson.databind.ObjectMapper;\nclass A {}\n"),
    "SB4-007": (21, "4.2", "auto", "src/main/resources/application.properties", "spring.jackson.read.allow-single-quotes=true\n"),
    "SB4-008": (21, "4.2", "auto", "pom.xml", "<project><modelVersion>4.0.0</modelVersion><parent><groupId>org.springframework.boot</groupId><artifactId>spring-boot-starter-parent</artifactId><version>3.5.16</version></parent><artifactId>app</artifactId><dependencies><dependency><groupId>org.springframework.boot</groupId><artifactId>spring-boot-starter-batch</artifactId></dependency></dependencies></project>\n"),
    "SB4-009": (21, "4.2", "auto", "pom.xml", "<project><modelVersion>4.0.0</modelVersion><parent><groupId>org.springframework.boot</groupId><artifactId>spring-boot-starter-parent</artifactId><version>3.5.16</version></parent><artifactId>app</artifactId><dependencies><dependency><groupId>org.hibernate.orm</groupId><artifactId>hibernate-jpamodelgen</artifactId></dependency></dependencies></project>\n"),
    "SB4-010": (21, "4.2", "auto", "src/main/java/A.java", "import org.springframework.security.config.annotation.web.builders.HttpSecurity;\nclass A { void f(HttpSecurity http) { http.csrf().disable().and(); } }\n"),
    "SB4-011": (21, "4.2", "auto", "pom.xml", "<project><modelVersion>4.0.0</modelVersion><parent><groupId>org.springframework.boot</groupId><artifactId>spring-boot-starter-parent</artifactId><version>3.5.16</version></parent><artifactId>app</artifactId><dependencies><dependency><groupId>org.springframework.security</groupId><artifactId>spring-security-test</artifactId></dependency></dependencies></project>\n"),
    "SB4-012": (21, "4.2", "auto", "src/main/java/A.java", "class A { void f(PathMatchConfigurer c) { c.setUseTrailingSlashMatch(true); } }\n"),
    "SB4-013": (21, "4.2", "auto", "src/main/java/A.java", "import javax.annotation.PostConstruct;\nclass A {}\n"),
    "SB4-014": (21, "4.2", "auto", "src/test/java/ATest.java", "import org.junit.Test;\nclass ATest {}\n"),
    "SB4-015": (21, "4.2", "auto", "src/main/java/A.java", "class A { void f() { PropertyMapper.get().alwaysApplyingWhenNonNull(); } }\n"),
    "SB4-016": (21, "4.2", "auto", "pom.xml", "<project><modelVersion>4.0.0</modelVersion><parent><groupId>org.springframework.boot</groupId><artifactId>spring-boot-starter-parent</artifactId><version>3.5.16</version></parent><artifactId>app</artifactId><build><plugins><plugin><groupId>org.springframework.boot</groupId><artifactId>spring-boot-maven-plugin</artifactId><configuration>\n<executable>true</executable>\n</configuration></plugin></plugins></build><dependencies></dependencies></project>\n"),
    "SB4-017": (21, "4.2", "auto", "src/main/resources/META-INF/spring.factories", "org.springframework.boot.env.EnvironmentPostProcessor=com.acme.Env\n"),
    "SB4-018": (21, "4.2", "auto", "pom.xml", "<project><modelVersion>4.0.0</modelVersion><parent><groupId>org.springframework.boot</groupId><artifactId>spring-boot-starter-parent</artifactId><version>3.5.16</version></parent><artifactId>app</artifactId><dependencyManagement><dependencies><dependency><groupId>org.springframework.cloud</groupId><artifactId>spring-cloud-dependencies</artifactId><version>2025.0.0</version><type>pom</type><scope>import</scope></dependency></dependencies></dependencyManagement><dependencies></dependencies></project>\n"),
    "SB4-019": (21, "4.2", "auto", "pom.xml", "<project><modelVersion>4.0.0</modelVersion><parent><groupId>org.springframework.boot</groupId><artifactId>spring-boot-starter-parent</artifactId><version>3.5.16</version></parent><artifactId>app</artifactId><dependencies><dependency><groupId>org.mybatis.spring.boot</groupId><artifactId>mybatis-spring-boot-starter</artifactId><version>3.0.4</version></dependency></dependencies></project>\n"),
}


def test_meta_every_rule_has_a_fixture():
    registered_ids = {r.id for r in get_rules()}
    missing = registered_ids - set(DEDICATED_RULE_FIXTURES.keys())
    assert not missing, f"Rules missing fixtures: {sorted(missing)}"


@pytest.mark.parametrize("rule_id", sorted(DEDICATED_RULE_FIXTURES.keys()))
def test_rule_positive_occurrence(tmp_path: Path, rule_id: str):
    t_java, t_boot, t_jak, rel_file, content = DEDICATED_RULE_FIXTURES[rule_id]
    ctx = _make_ctx(tmp_path)

    if rel_file == "jar-meta":
        jar = Path.home() / ".m2/repository/org/apache/tomcat/embed/tomcat-embed-core/9.0.83/tomcat-embed-core-9.0.83.jar"
        if not jar.is_file():
            pytest.skip("tomcat-embed-core:9.0.83 not in ~/.m2")
        rep = inspect_jar_namespaces(jar, "org.apache.tomcat.embed:tomcat-embed-core:9.0.83", ctx)
        assert rep.status == "javax_only" and "javax.servlet" in rep.javax_packages
        return

    if rel_file == "boot3-java8-target":
        from java_upgrade_planner_mcp.rules import compute_active_targets
        from java_upgrade_planner_mcp.rules.boot3 import RULES as BOOT3_RULES
        from java_upgrade_planner_mcp.scanner import _run_custom_build_rules
        proj = inspect_project(LEGACY_SHOP, ctx)
        hits = []
        r0 = next(r for r in BOOT3_RULES if r.id == "SB3-001")
        _run_custom_build_rules(proj, {"boot3_java17_baseline": r0}, 8, "3.4", [], hits.append)
        assert any(h.rule_id == "SB3-001" for h in hits)
        return

    if rel_file == "legacy-shop":
        res = scan_project(LEGACY_SHOP, ctx, target_java=t_java, target_boot=t_boot, target_jakarta=t_jak)
    elif rel_file == "dgs-app":
        (tmp_path / "dgs/src/main/resources").mkdir(parents=True)
        (tmp_path / "dgs/build.gradle").write_text("dependencies {\n    implementation 'com.netflix.graphql.dgs:graphql-dgs-spring-boot-starter:4.9.21'\n}\n", encoding="utf-8")
        (tmp_path / "dgs/src/main/resources/application.properties").write_text("spring.jackson.deserialization.UNWRAP_ROOT_VALUE=true\n", encoding="utf-8")
        res = scan_project(tmp_path / "dgs", ctx, target_java=t_java, target_boot=t_boot, target_jakarta=t_jak)
    else:
        proj_dir = tmp_path / f"fx_{rule_id}"
        (proj_dir / "src" / "main" / "java").mkdir(parents=True, exist_ok=True)
        if rel_file != "pom.xml":
            (proj_dir / "pom.xml").write_text(
                "<project><modelVersion>4.0.0</modelVersion><groupId>a</groupId><artifactId>fx</artifactId><version>1</version>"
                "<properties><java.version>1.8</java.version></properties></project>",
                encoding="utf-8",
            )
        target_f = proj_dir / rel_file
        target_f.parent.mkdir(parents=True, exist_ok=True)
        target_f.write_text(content, encoding="utf-8")
        res = scan_project(proj_dir, ctx, target_java=t_java, target_boot=t_boot, target_jakarta=t_jak)

    matched_ids = {f.rule_id for f in res.findings}
    assert rule_id in matched_ids, f"Rule {rule_id} did not fire; got {sorted(matched_ids)}"


# ---------------------------------------------------------------- 3. False positives & exclusions
def test_jkt_stay_packages_and_jsr305_produce_zero_findings(tmp_path: Path):
    proj = tmp_path / "stay-test"
    src_dir = proj / "src" / "main" / "java" / "com" / "acme"
    src_dir.mkdir(parents=True)
    (proj / "pom.xml").write_text(
        "<project><modelVersion>4.0.0</modelVersion><groupId>a</groupId><artifactId>stay</artifactId><version>1</version>"
        "<properties><java.version>1.8</java.version></properties></project>",
        encoding="utf-8",
    )
    imports = "\n".join(f"import {pkg}.*;" for pkg in JKT_STAY_PACKAGES)
    jsr305 = (
        "import javax.annotation.Nonnull;\n"
        "import javax.annotation.Nullable;\n"
        "import javax.annotation.CheckForNull;\n"
        "import java.nio.file.Files;\n"
        "import java.nio.file.Path;\n"
    )
    code = (
        "package com.acme;\n"
        + imports + "\n" + jsr305 + "\n"
        "public class StaySafe {\n"
        "    // import javax.servlet.Filter; new FileReader(\"x\"); System.setSecurityManager(null);\n"
        "    private String comment = \"import javax.persistence.Entity; new FileReader(f)\";\n"
        "    public void ok(Path p) throws Exception { Files.newBufferedReader(p); }\n"
        "}\n"
    )
    (src_dir / "StaySafe.java").write_text(code, encoding="utf-8")
    # Generated file should be excluded from findings and counted separately
    gen_dir = proj / "target" / "generated-sources" / "annotations" / "com" / "acme"
    gen_dir.mkdir(parents=True)
    (gen_dir / "GenEntity.java").write_text("package com.acme;\nimport javax.persistence.Entity;\nclass GenEntity {}\n", encoding="utf-8")

    ctx = _make_ctx(tmp_path)
    res = scan_project(proj, ctx, target_java=21, target_boot="3.4", target_jakarta="true")
    code_findings = [f for f in res.findings if f.file.endswith(".java")]
    assert code_findings == [], f"Unexpected false positives: {code_findings}"
    assert res.project.scan_counts.skipped_generated_files == 1


# ---------------------------------------------------------------- 4. Parent POM deduplication
def test_parent_pom_findings_deduplicated_in_build_row(tmp_path: Path):
    ctx = _make_ctx(tmp_path)
    res = scan_project(LEGACY_SHOP, ctx, target_java=21, target_boot="3.4", target_jakarta="true")
    bld001 = [f for f in res.findings if f.rule_id == "BLD-001"]
    assert len(bld001) == 1
    assert bld001[0].module == "(build)"
    assert all(f.module == "(build)" for f in res.findings if f.file in ("Dockerfile", ".github/workflows/ci.yml", "Jenkinsfile"))


# ---------------------------------------------------------------- 5. SB3-PROPS on real 3.4.1 jars
def test_sb3_props_against_real_boot_341_jars(tmp_path: Path):
    m2 = Path.home() / ".m2" / "repository"
    auto_jar = m2 / "org/springframework/boot/spring-boot-autoconfigure/3.4.1/spring-boot-autoconfigure-3.4.1.jar"
    if not auto_jar.is_file():
        pytest.skip("spring-boot-autoconfigure-3.4.1.jar not in ~/.m2")
    ctx = _make_ctx(tmp_path)
    rep = check_spring_properties(LEGACY_SHOP, "3.4.1", ctx)
    by_key = {m.key: m for m in rep.matches}
    assert by_key["spring.redis.host"].replacement == "spring.data.redis.host"
    assert by_key["spring.redis.host"].file_rel == "shop-web/src/main/resources/application.properties"
    assert by_key["spring.redis.host"].line == 1
    assert by_key["server.max-http-header-size"].replacement == "server.max-http-request-header-size"
    assert by_key["server.max-http-header-size"].line == 2
    assert by_key["management.metrics.export.prometheus.enabled"].replacement == "management.prometheus.metrics.export.enabled"
    assert by_key["management.metrics.export.prometheus.enabled"].line == 3


# ---------------------------------------------------------------- 6. JKT-JARS on real ~/.m2 jars
def test_jkt_jars_real_javax_and_jakarta_jars(tmp_path: Path):
    m2 = Path.home() / ".m2" / "repository"
    t9 = m2 / "org/apache/tomcat/embed/tomcat-embed-core/9.0.83/tomcat-embed-core-9.0.83.jar"
    t10 = m2 / "org/apache/tomcat/embed/tomcat-embed-core/10.1.34/tomcat-embed-core-10.1.34.jar"
    if not (t9.is_file() and t10.is_file()):
        pytest.skip("tomcat-embed-core 9.0.83 / 10.1.34 not in ~/.m2")
    ctx = _make_ctx(tmp_path)
    r9 = inspect_jar_namespaces(t9, "org.apache.tomcat.embed:tomcat-embed-core:9.0.83", ctx)
    r10 = inspect_jar_namespaces(t10, "org.apache.tomcat.embed:tomcat-embed-core:10.1.34", ctx)
    assert r9.status == "javax_only"
    assert r9.javax_packages.get("javax.servlet", 0) > 100
    assert r10.status == "jakarta_only"
    assert r10.javax_packages == {}
    assert r10.jakarta_packages.get("jakarta.servlet", 0) > 100
    assert (ctx.settings.work_dir / "jarcache.json").is_file()


# ---------------------------------------------------------------- 7. Real JDK 25 flag checks
def test_real_jdk25_flag_classification(tmp_path: Path):
    flags_capture = REAL_DIR / "jdk25_flags.txt"
    assert flags_capture.is_file()
    txt = flags_capture.read_text(encoding="utf-8")
    assert "Unrecognized VM option 'MaxPermSize=256m'" in txt
    assert "Unrecognized VM option 'UseConcMarkSweepGC'" in txt
    assert "Unrecognized VM option 'PrintGCDateStamps'" in txt

    ctx = _make_ctx(tmp_path)
    proj = inspect_project(LEGACY_SHOP, ctx)
    found = extract_jvm_flags(proj, ctx)
    assert {f.flag for f in found} >= {"-XX:MaxPermSize=256m", "-XX:+UseConcMarkSweepGC", "-XX:+PrintGCDateStamps"}

    java_exe, jdk_lbl, exact = select_java_binary(21, ctx)
    if java_exe:
        for fl in ("-XX:MaxPermSize=256m", "-XX:+UseConcMarkSweepGC", "-XX:+PrintGCDateStamps"):
            res = check_flag_on_jdk(fl, java_exe, jdk_lbl, exact)
            assert res.status == "fails to start", res


def test_flags_that_name_files_or_commands_are_never_run(tmp_path: Path, monkeypatch):
    from java_upgrade_planner_mcp.rules import flags

    ran: list[list[str]] = []
    monkeypatch.setattr(flags, "run_tool", lambda args, **kw: (ran.append(args), (0, "", ""))[1])
    for fl in ("-XX:VMOptionsFile=opts.txt", "-XX:Flags=x", "-XX:OnError=calc", "-XX:OnOutOfMemoryError=calc", "-Xrunevil",
               "-Xbootclasspath/a:evil.jar", "-Xloggc:gc.log", "-Xlog:gc:gc.log", "-Xlog:gc:file=gc.log", "-XX:+ReadVMOptionsFile",
               "-XX:HeapDumpPath=/x", "-XX:StartFlightRecording=filename=x", "-Djava.security.manager=evil.Manager",
               "-Djdk.module.path=x", "-XX:MaxHeapSize=1g -javaagent:evil.jar"):
        assert check_flag_on_jdk(fl, "java", "JDK", True).status == "not run", fl
    assert ran == []
    for fl in ("-XX:+UseG1GC", "-XX:MaxPermSize=256m", "-Xmx2g", "-Xlog:gc*", "-Dfile.encoding=UTF-8", "--illegal-access=permit",
               "--add-opens java.base/java.lang=ALL-UNNAMED", "-Djava.security.manager=allow", "-XX:MaxRAMPercentage=75.0"):
        assert check_flag_on_jdk(fl, "java", "JDK", True).status == "ok", fl
    assert len(ran) == 9


# ---------------------------------------------------------------- Tool execution & repo immutability
def test_scan_tools_preserve_repo_hashes(tmp_path: Path):
    before = snapshot_tree_hashes(LEGACY_SHOP)
    ctx = _make_ctx(tmp_path)
    orig = server.ctx.settings
    server.ctx.settings = ctx.settings
    server.ctx.last_scans.clear()
    try:
        out_scan = asyncio.run(server.mcp._tool_manager.get_tool("upgrade_scan_project").fn(
            repo_path=str(LEGACY_SHOP), target_java=21, target_boot="3.4"
        ))
        assert "Upgrade scan — legacy-shop" in out_scan
        assert "shop-web" in out_scan

        out_props = asyncio.run(server.mcp._tool_manager.get_tool("upgrade_check_properties").fn(
            repo_path=str(LEGACY_SHOP), target_boot="3.4"
        ))
        assert "spring.data.redis.host" in out_props

        out_deps = asyncio.run(server.mcp._tool_manager.get_tool("upgrade_check_dependencies").fn(
            repo_path=str(LEGACY_SHOP), target_java=21, target_boot="3.4"
        ))
        assert "tomcat-embed-core" in out_deps

        out_flags = asyncio.run(server.mcp._tool_manager.get_tool("upgrade_check_jvm_flags").fn(
            repo_path=str(LEGACY_SHOP), target_java=21
        ))
        assert "MaxPermSize=256m" in out_flags

        unbuilt = tmp_path / "unbuilt-mod"
        (unbuilt / "src" / "main" / "java").mkdir(parents=True)
        (unbuilt / "pom.xml").write_text(
            "<project><modelVersion>4.0.0</modelVersion><groupId>a</groupId><artifactId>unbuilt</artifactId><version>1</version></project>",
            encoding="utf-8",
        )
        out_jdeps = asyncio.run(server.mcp._tool_manager.get_tool("upgrade_jdeps").fn(
            repo_path=str(unbuilt), module="unbuilt", target_java=21
        ))
        assert "No compiled classes" in out_jdeps
        assert "UnsafeHolder" in (REAL_DIR / "jdeps_jdk25.txt").read_text(encoding="utf-8")

        out_find = asyncio.run(server.mcp._tool_manager.get_tool("upgrade_findings").fn(
            repo_path=str(LEGACY_SHOP), rule_id="J21-005"
        ))
        assert "CustomItemList.java" in out_find

        out_exp = asyncio.run(server.mcp._tool_manager.get_tool("upgrade_explain").fn(
            rule_id="J21-005"
        ))
        assert "Sequenced Collections" in out_exp

        out_unk = asyncio.run(server.mcp._tool_manager.get_tool("upgrade_explain").fn(
            rule_id="J99-999"
        ))
        assert "Closest matches" in out_unk
    finally:
        server.ctx.settings = orig
    assert snapshot_tree_hashes(LEGACY_SHOP) == before
