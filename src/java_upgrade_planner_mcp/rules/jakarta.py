"""
javax.* -> jakarta.* migration rules, JDK stay-packages guard, XML schemas, keys, jars, and containers.

Author: Pawan Gunjkar (pawangunjkar@gmail.com)
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from java_upgrade_planner_mcp.jars import JSR305_CLASSES
from java_upgrade_planner_mcp.rules import (
    CustomMatcher,
    ImportMatcher,
    JarRefMatcher,
    PropertyKeyMatcher,
    ResourceMatcher,
    Rule,
    StringLiteralMatcher,
)

# JDK packages that NEVER move to jakarta.* (Section 8.7 JKT-STAY)
JKT_STAY_PACKAGES: tuple[str, ...] = (
    "javax.sql",
    "javax.crypto",
    "javax.net",
    "javax.naming",
    "javax.management",
    "javax.swing",
    "javax.imageio",
    "javax.print",
    "javax.sound",
    "javax.accessibility",
    "javax.xml.parsers",
    "javax.xml.transform",
    "javax.xml.stream",
    "javax.xml.validation",
    "javax.xml.xpath",
    "javax.xml.datatype",
    "javax.xml.namespace",
    "javax.xml.catalog",
    "javax.xml.crypto",
    "javax.script",
    "javax.annotation.processing",
    "javax.lang.model",
    "javax.tools",
    "javax.security.auth",
    "javax.security.cert",
    "javax.security.sasl",
    "javax.transaction.xa",
    "javax.smartcardio",
    "javax.rmi.ssl",
)


@dataclass(frozen=True)
class NamespaceSpec:
    rule_id: str
    javax_pkg: str
    jakarta_pkg: str
    old_coords: str
    new_coords: str
    exclude_prefixes: tuple[str, ...] = ()
    exclude_classes: tuple[str, ...] = ()


NAMESPACE_SPECS: tuple[NamespaceSpec, ...] = (
    NamespaceSpec("JKT-servlet", "javax.servlet", "jakarta.servlet", "javax.servlet:javax.servlet-api", "jakarta.servlet:jakarta.servlet-api"),
    NamespaceSpec("JKT-persistence", "javax.persistence", "jakarta.persistence", "javax.persistence:javax.persistence-api", "jakarta.persistence:jakarta.persistence-api"),
    NamespaceSpec("JKT-validation", "javax.validation", "jakarta.validation", "javax.validation:validation-api", "jakarta.validation:jakarta.validation-api"),
    NamespaceSpec(
        "JKT-annotation",
        "javax.annotation",
        "jakarta.annotation",
        "javax.annotation:javax.annotation-api",
        "jakarta.annotation:jakarta.annotation-api",
        exclude_prefixes=("javax.annotation.processing", "javax.annotation.meta", "javax.annotation.concurrent"),
        exclude_classes=tuple(sorted(JSR305_CLASSES)),
    ),
    NamespaceSpec(
        "JKT-transaction",
        "javax.transaction",
        "jakarta.transaction",
        "javax.transaction:javax.transaction-api",
        "jakarta.transaction:jakarta.transaction-api",
        exclude_prefixes=("javax.transaction.xa",),
    ),
    NamespaceSpec("JKT-ws-rs", "javax.ws.rs", "jakarta.ws.rs", "javax.ws.rs:javax.ws.rs-api", "jakarta.ws.rs:jakarta.ws.rs-api"),
    NamespaceSpec("JKT-inject", "javax.inject", "jakarta.inject", "javax.inject:javax.inject", "jakarta.inject:jakarta.inject-api"),
    NamespaceSpec("JKT-enterprise", "javax.enterprise", "jakarta.enterprise", "javax.enterprise:cdi-api", "jakarta.enterprise:jakarta.enterprise.cdi-api"),
    NamespaceSpec("JKT-ejb", "javax.ejb", "jakarta.ejb", "javax.ejb:javax.ejb-api", "jakarta.ejb:jakarta.ejb-api"),
    NamespaceSpec("JKT-jms", "javax.jms", "jakarta.jms", "javax.jms:javax.jms-api", "jakarta.jms:jakarta.jms-api"),
    NamespaceSpec("JKT-mail", "javax.mail", "jakarta.mail", "com.sun.mail:javax.mail", "com.sun.mail:jakarta.mail"),
    NamespaceSpec("JKT-xml-bind", "javax.xml.bind", "jakarta.xml.bind", "javax.xml.bind:jaxb-api", "jakarta.xml.bind:jakarta.xml.bind-api"),
    NamespaceSpec("JKT-json-bind", "javax.json.bind", "jakarta.json.bind", "javax.json.bind:javax.json.bind-api", "jakarta.json.bind:jakarta.json.bind-api"),
    NamespaceSpec(
        "JKT-json",
        "javax.json",
        "jakarta.json",
        "javax.json:javax.json-api",
        "jakarta.json:jakarta.json-api",
        exclude_prefixes=("javax.json.bind",),
    ),
    NamespaceSpec("JKT-websocket", "javax.websocket", "jakarta.websocket", "javax.websocket:javax.websocket-api", "jakarta.websocket:jakarta.websocket-api"),
    NamespaceSpec("JKT-activation", "javax.activation", "jakarta.activation", "javax.activation:javax.activation-api", "jakarta.activation:jakarta.activation-api"),
    NamespaceSpec("JKT-el", "javax.el", "jakarta.el", "javax.el:javax.el-api", "jakarta.el:jakarta.el-api"),
    NamespaceSpec("JKT-faces", "javax.faces", "jakarta.faces", "javax.faces:javax.faces-api", "jakarta.faces:jakarta.faces-api"),
    NamespaceSpec("JKT-batch", "javax.batch", "jakarta.batch", "javax.batch:javax.batch-api", "jakarta.batch:jakarta.batch-api"),
    NamespaceSpec("JKT-interceptor", "javax.interceptor", "jakarta.interceptor", "javax.interceptor:javax.interceptor-api", "jakarta.interceptor:jakarta.interceptor-api"),
    NamespaceSpec("JKT-decorator", "javax.decorator", "jakarta.decorator", "javax.enterprise:cdi-api", "jakarta.enterprise:jakarta.enterprise.cdi-api"),
    NamespaceSpec("JKT-resource", "javax.resource", "jakarta.resource", "javax.resource:javax.resource-api", "jakarta.resource:jakarta.resource-api"),
    NamespaceSpec("JKT-security-enterprise", "javax.security.enterprise", "jakarta.security.enterprise", "javax.security.enterprise:javax.security.enterprise-api", "jakarta.security.enterprise:jakarta.security.enterprise-api"),
    NamespaceSpec("JKT-security-auth-message", "javax.security.auth.message", "jakarta.security.auth.message", "javax.security.auth.message:javax.security.auth.message-api", "jakarta.security.auth.message:jakarta.security.auth.message-api"),
    NamespaceSpec("JKT-security-jacc", "javax.security.jacc", "jakarta.security.jacc", "javax.security.jacc:javax.security.jacc-api", "jakarta.security.jacc:jakarta.security.jacc-api"),
    NamespaceSpec("JKT-xml-soap", "javax.xml.soap", "jakarta.xml.soap", "javax.xml.soap:javax.xml.soap-api", "jakarta.xml.soap:jakarta.xml.soap-api"),
    NamespaceSpec("JKT-xml-ws", "javax.xml.ws", "jakarta.xml.ws", "javax.xml.ws:jaxws-api", "jakarta.xml.ws:jakarta.xml.ws-api"),
    NamespaceSpec("JKT-jws", "javax.jws", "jakarta.jws", "javax.jws:javax.jws-api", "jakarta.jws:jakarta.jws-api"),
)

_MOVED_LITERAL_RE = re.compile(
    r"^(?:" + "|".join(re.escape(s.javax_pkg) for s in NAMESPACE_SPECS) + r")\."
)


def _make_namespace_rule(spec: NamespaceSpec) -> Rule:
    return Rule(
        id=spec.rule_id,
        title=f"{spec.javax_pkg} -> {spec.jakarta_pkg}",
        targets=frozenset({"jakarta", "boot3"}),
        severity="blocker",
        matchers=(
            ImportMatcher(
                prefixes=(spec.javax_pkg,),
                exclude_prefixes=spec.exclude_prefixes,
                exclude_classes=spec.exclude_classes,
            ),
        ),
        explanation=f"Jakarta EE 9+ moved {spec.javax_pkg}.* to {spec.jakarta_pkg}.* ({spec.old_coords} -> {spec.new_coords}).",
        fix=f"Replace {spec.javax_pkg}.* imports/usages with {spec.jakarta_pkg}.* and update coordinates {spec.old_coords} -> {spec.new_coords}.",
        automated_by=("org.openrewrite.java.migrate.jakarta.JavaxMigrationToJakarta",),
        effort=(0.5, 0.1),
        reference="https://jakarta.ee/specifications/",
    )


RULES: tuple[Rule, ...] = tuple(_make_namespace_rule(s) for s in NAMESPACE_SPECS) + (
    Rule(
        id="JKT-XML",
        title="Legacy Java EE XML descriptor namespaces (xmlns.jcp.org / java.sun.com)",
        targets=frozenset({"jakarta", "boot3"}),
        severity="blocker",
        matchers=(
            ResourceMatcher(
                filename_pattern=re.compile(r"(?:^|/)(?:persistence|web|beans|orm|validation)\.xml$"),
                content_pattern=re.compile(r"http://(?:xmlns\.jcp\.org|java\.sun\.com)/xml/ns/"),
            ),
        ),
        explanation="Jakarta EE descriptors (persistence.xml, web.xml, beans.xml, orm.xml, validation.xml) moved to https://jakarta.ee/xml/ns/* schemas.",
        fix="Update XML xmlns/schemaLocation/version to https://jakarta.ee/xml/ns/persistence (3.0/3.1), https://jakarta.ee/xml/ns/jakartaee (web.xml/beans.xml), or https://jakarta.ee/xml/ns/validation/configuration.",
        automated_by=("org.openrewrite.java.migrate.jakarta.JavaxMigrationToJakarta",),
        effort=(0.5, 0.5),
        reference="https://jakarta.ee/xml/ns/",
    ),
    Rule(
        id="JKT-KEYS",
        title="javax.* keys, SPI service files, or reflection string literals",
        targets=frozenset({"jakarta", "boot3"}),
        severity="blocker",
        matchers=(
            PropertyKeyMatcher(prefixes=("javax.persistence.", "spring.jpa.properties.javax.persistence.")),
            ResourceMatcher(filename_pattern=re.compile(r"META-INF/services/javax\.")),
            StringLiteralMatcher(_MOVED_LITERAL_RE),
        ),
        explanation="JPA property prefixes (javax.persistence.*), META-INF/services/javax.* files, and Class.forName(\"javax.*\") literals are not rewritten by simple import replacement alone.",
        fix="Rename javax.persistence.* keys to jakarta.persistence.*, rename META-INF/services/javax.* files to jakarta.*, and update string literals.",
        automated_by=(),
        effort=(0.5, 0.5),
        reference="https://jakarta.ee/specifications/persistence/",
    ),
    Rule(
        id="JKT-JARS",
        title="Dependency JARs still reference javax.* in bytecode",
        targets=frozenset({"jakarta", "boot3"}),
        severity="blocker",
        matchers=(JarRefMatcher(namespace="javax"),),
        explanation="Third-party JARs whose class constant pools reference moved javax.* APIs will fail with ClassNotFoundException / NoClassDefFoundError on Jakarta EE 9+/Boot 3.",
        fix="Upgrade each flagged dependency to a Jakarta-compatible version or add its `:jakarta` classifier.",
        automated_by=(),
        effort=(1.5, 0.5),
        reference="https://spring.io/blog/2022/05/24/preparing-for-spring-boot-3-0",
    ),
    Rule(
        id="JKT-CONTAINER",
        title="Servlet container generation requires upgrade for Jakarta EE",
        targets=frozenset({"jakarta", "boot3"}),
        severity="blocker",
        matchers=(CustomMatcher(kind="servlet_container_jakarta"),),
        explanation="Tomcat 9 and Jetty 9/10 implement javax.servlet; Jakarta EE requires Tomcat 10.1+ (Servlet 6.0 / EE 10) or Jetty 11+/12+.",
        fix="Upgrade external/embedded servlet container to Tomcat 10.1+ or Jetty 12 (EE10).",
        automated_by=(),
        effort=(2.0, 0.0),
        reference="https://tomcat.apache.org/whichversion.html",
    ),
)
