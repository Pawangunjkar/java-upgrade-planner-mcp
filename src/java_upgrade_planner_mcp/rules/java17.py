"""
Java 11 -> 17 upgrade rules (strong encapsulation, Nashorn, RMI Activation, Pack200, SecurityManager, TLS, Applet).

Author: Pawan Gunjkar (pawangunjkar@gmail.com)
"""

from __future__ import annotations

import re

from java_upgrade_planner_mcp.rules import (
    CodeRegexMatcher,
    ImportMatcher,
    JvmFlagMatcher,
    ResourceMatcher,
    Rule,
    StringLiteralMatcher,
)

RULES: tuple[Rule, ...] = (
    Rule(
        id="J17-001",
        title="Strong encapsulation of JDK internals (JEP 403) / --illegal-access removed",
        targets=frozenset({"java17", "java21"}),
        severity="blocker",
        matchers=(
            JvmFlagMatcher(re.compile(r"^--illegal-access(?:=|$)")),
            CodeRegexMatcher(
                re.compile(
                    r"(?:java\.|sun\.|jdk\.)[^;\n]{0,80}\.setAccessible\s*\(\s*true\s*\)"
                    r"|setAccessible\s*\(\s*true\s*\)[^;\n]{0,60}(?:java\.|sun\.)"
                )
            ),
        ),
        explanation="JEP 403 strongly encapsulates all JDK internals by default and removes --illegal-access; reflective setAccessible(true) on JDK classes throws InaccessibleObjectException.",
        fix="Upgrade reflection-heavy libraries first; use `--add-opens <module>/<package>=ALL-UNNAMED` only as an explicit stop-gap.",
        automated_by=(),
        effort=(2.0, 1.0),
        reference="https://openjdk.org/jeps/403",
    ),
    Rule(
        id="J17-002",
        title="Nashorn JavaScript engine removed (JEP 372)",
        targets=frozenset({"java17", "java21"}),
        severity="blocker",
        matchers=(
            ImportMatcher(prefixes=("jdk.nashorn",)),
            CodeRegexMatcher(
                re.compile(r'\bgetEngineByName\s*\(\s*["\'](?:nashorn|javascript|js|JavaScript)["\']\s*\)')
            ),
            StringLiteralMatcher(
                re.compile(r'^(?:nashorn|jdk\.nashorn\..*)$')
            ),
        ),
        explanation="JEP 372 removed the Nashorn engine in JDK 15; ScriptEngineManager.getEngineByName(\"nashorn\"/\"javascript\") returns null at runtime.",
        fix="Add the standalone `org.openjdk.nashorn:nashorn-core` dependency or migrate scripts to GraalJS / Java.",
        automated_by=(),
        effort=(2.0, 0.5),
        reference="https://openjdk.org/jeps/372",
    ),
    Rule(
        id="J17-003",
        title="RMI Activation removed (JEP 407)",
        targets=frozenset({"java17", "java21"}),
        severity="blocker",
        matchers=(ImportMatcher(prefixes=("java.rmi.activation",)),),
        explanation="JEP 407 removed the java.rmi.activation package in JDK 17.",
        fix="Remove java.rmi.activation usage and migrate to standard RMI or modern RPC.",
        automated_by=(),
        effort=(3.0, 1.0),
        reference="https://openjdk.org/jeps/407",
    ),
    Rule(
        id="J17-004",
        title="Pack200 API removed (JEP 367)",
        targets=frozenset({"java17", "java21"}),
        severity="blocker",
        matchers=(
            ImportMatcher(prefixes=(), exact_classes=("java.util.jar.Pack200",)),
            CodeRegexMatcher(re.compile(r"\bPack200\b")),
        ),
        explanation="JEP 367 removed java.util.jar.Pack200 and the pack200/unpack200 tools in JDK 14.",
        fix="Replace Pack200 compression with standard JAR/ZIP/gzip or jlink images.",
        automated_by=(),
        effort=(2.0, 1.0),
        reference="https://openjdk.org/jeps/367",
    ),
    Rule(
        id="J17-005",
        title="Security Manager deprecated for removal (JEP 411; disabled in JDK 24)",
        targets=frozenset({"java17", "java21"}),
        severity="deprecation",
        matchers=(
            CodeRegexMatcher(re.compile(r"\bSystem\.setSecurityManager\s*\(")),
            JvmFlagMatcher(re.compile(r"^-Djava\.security\.manager(?:=|$)")),
        ),
        explanation="JEP 411 deprecated SecurityManager in JDK 17; on JDK 18-23 setSecurityManager throws UnsupportedOperationException unless -Djava.security.manager=allow is passed, and JDK 24 removed it.",
        fix="Remove System.setSecurityManager calls and policy files; enforce isolation at OS/container/IAM boundaries.",
        automated_by=(),
        effort=(2.0, 1.0),
        reference="https://openjdk.org/jeps/411",
    ),
    Rule(
        id="J17-006",
        title="TLS 1.0 and 1.1 disabled by default",
        targets=frozenset({"java17", "java21"}),
        severity="behaviour",
        matchers=(
            StringLiteralMatcher(re.compile(r"(?:TLSv1(?:\.1)?\b|enabledTLSProtocols=TLSv1(?:\.1)?|sslProtocol=TLSv1\b)")),
            ResourceMatcher(
                content_pattern=re.compile(r"(?:sslProtocol\s*=\s*['\"]?TLSv1(?:\.1)?['\"]?|enabledTLSProtocols=TLSv1(?:\.1)?|TLSv1\.1\b)")
            ),
        ),
        explanation="Modern JDK 11/17+ security properties disable TLSv1 and TLSv1.1 in `jdk.tls.disabledAlgorithms`; clients or DB drivers forcing them fail TLS handshakes.",
        fix="Upgrade endpoints and JDBC URLs to TLSv1.2 or TLSv1.3.",
        automated_by=(),
        effort=(1.0, 0.5),
        reference="https://docs.oracle.com/en/java/javase/17/security/java-secure-socket-extension-jsse-reference-guide.html",
    ),
    Rule(
        id="J17-007",
        title="Applet API deprecated for removal (JEP 398)",
        targets=frozenset({"java17", "java21"}),
        severity="deprecation",
        matchers=(ImportMatcher(prefixes=("java.applet",)),),
        explanation="JEP 398 deprecated java.applet for removal in JDK 17.",
        fix="Remove java.applet classes or replace browser-hosted UIs.",
        automated_by=(),
        effort=(1.0, 0.5),
        reference="https://openjdk.org/jeps/398",
    ),
)
