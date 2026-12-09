"""
Java 8 -> 11 upgrade rules (JEP 320, JDK internals, classloader cast, version parsing, CLDR, GC).

Author: Pawan Gunjkar (pawangunjkar@gmail.com)
"""

from __future__ import annotations

import re

from java_upgrade_planner_mcp.rules import (
    CodeRegexMatcher,
    CustomMatcher,
    ImportMatcher,
    Rule,
)

# JSR-305 annotations that live in javax.annotation.* but are NOT part of JEP 320 java.xml.ws.annotation
_JSR305_EXCLUDES = (
    "javax.annotation.Nonnull",
    "javax.annotation.Nullable",
    "javax.annotation.CheckForNull",
    "javax.annotation.CheckReturnValue",
    "javax.annotation.OverridingMethodsMustInvokeSuper",
    "javax.annotation.ParametersAreNonnullByDefault",
    "javax.annotation.ParametersAreNullableByDefault",
    "javax.annotation.RegEx",
    "javax.annotation.Syntax",
    "javax.annotation.Tainted",
    "javax.annotation.Untainted",
    "javax.annotation.WillClose",
    "javax.annotation.WillCloseWhenClosed",
    "javax.annotation.WillNotClose",
    "javax.annotation.meta",
    "javax.annotation.concurrent",
)

RULES: tuple[Rule, ...] = (
    Rule(
        id="J11-001a",
        title="Removed JDK module: JAXB (javax.xml.bind)",
        targets=frozenset({"java11", "java17", "java21"}),
        severity="blocker",
        matchers=(ImportMatcher(prefixes=("javax.xml.bind",)),),
        explanation="JEP 320 removed the java.xml.bind module from the JDK in Java 11.",
        fix="Add jakarta.xml.bind:jakarta.xml.bind-api and org.glassfish.jaxb:jaxb-runtime (or javax.xml.bind:jaxb-api on Java 11 before Jakarta migration).",
        automated_by=("org.openrewrite.java.migrate.javax.AddJaxbDependenciesWithRuntime",),
        effort=(1.0, 0.25),
        reference="https://openjdk.org/jeps/320",
    ),
    Rule(
        id="J11-001b",
        title="Removed JDK module: JAX-WS (javax.xml.ws / javax.jws)",
        targets=frozenset({"java11", "java17", "java21"}),
        severity="blocker",
        matchers=(ImportMatcher(prefixes=("javax.xml.ws", "javax.jws")),),
        explanation="JEP 320 removed the java.xml.ws module from the JDK in Java 11.",
        fix="Add jakarta.xml.ws:jakarta.xml.ws-api and a JAX-WS runtime (e.g. com.sun.xml.ws:jaxws-rt), or jaxws-api for pre-Jakarta builds.",
        automated_by=("org.openrewrite.java.migrate.javax.AddJaxwsDependencies",),
        effort=(1.5, 0.25),
        reference="https://openjdk.org/jeps/320",
    ),
    Rule(
        id="J11-001c",
        title="Removed JDK module: JAF (javax.activation)",
        targets=frozenset({"java11", "java17", "java21"}),
        severity="blocker",
        matchers=(ImportMatcher(prefixes=("javax.activation",)),),
        explanation="JEP 320 removed the java.activation module from the JDK in Java 11.",
        fix="Add jakarta.activation:jakarta.activation-api (or com.sun.activation:jakarta.activation).",
        automated_by=(),
        effort=(1.0, 0.25),
        reference="https://openjdk.org/jeps/320",
    ),
    Rule(
        id="J11-001d",
        title="Removed JDK module: Common Annotations (javax.annotation)",
        targets=frozenset({"java11", "java17", "java21"}),
        severity="blocker",
        matchers=(
            ImportMatcher(
                prefixes=("javax.annotation",),
                exact_classes=(
                    "javax.annotation.PostConstruct",
                    "javax.annotation.PreDestroy",
                    "javax.annotation.Resource",
                    "javax.annotation.Resources",
                    "javax.annotation.Generated",
                    "javax.annotation.Priority",
                    "javax.annotation.ManagedBean",
                    "javax.annotation.sql.DataSourceDefinition",
                    "javax.annotation.sql.DataSourceDefinitions",
                ),
                exclude_prefixes=("javax.annotation.processing",) + _JSR305_EXCLUDES,
                exclude_classes=_JSR305_EXCLUDES,
            ),
        ),
        explanation="JEP 320 removed java.xml.ws.annotation (PostConstruct/PreDestroy/Resource/Generated/Priority) from JDK 11; javax.annotation.processing and JSR-305 are unaffected.",
        fix="Add jakarta.annotation:jakarta.annotation-api (or javax.annotation:javax.annotation-api before Jakarta migration).",
        automated_by=("org.openrewrite.java.migrate.javax.AddCommonAnnotationsDependencies",),
        effort=(1.0, 0.2),
        reference="https://openjdk.org/jeps/320",
    ),
    Rule(
        id="J11-001e",
        title="Removed JDK module: JTA (javax.transaction)",
        targets=frozenset({"java11", "java17", "java21"}),
        severity="blocker",
        matchers=(
            ImportMatcher(
                prefixes=("javax.transaction",),
                exclude_prefixes=("javax.transaction.xa",),
            ),
        ),
        explanation="JEP 320 removed java.transaction from JDK 11; javax.transaction.xa remains in java.sql.",
        fix="Add jakarta.transaction:jakarta.transaction-api (or javax.transaction:javax.transaction-api).",
        automated_by=(),
        effort=(1.0, 0.2),
        reference="https://openjdk.org/jeps/320",
    ),
    Rule(
        id="J11-001f",
        title="Removed JDK module: CORBA (org.omg.* / javax.rmi.CORBA / javax.activity)",
        targets=frozenset({"java11", "java17", "java21"}),
        severity="blocker",
        matchers=(ImportMatcher(prefixes=("org.omg", "javax.rmi.CORBA", "javax.activity")),),
        explanation="JEP 320 removed java.corba permanently in Java 11 with no standard JDK replacement.",
        fix="Remove CORBA usage or migrate to GlassFish CORBA / REST / gRPC.",
        automated_by=(),
        effort=(4.0, 1.0),
        reference="https://openjdk.org/jeps/320",
    ),
    Rule(
        id="J11-002",
        title="Removed sun.misc.BASE64Encoder / BASE64Decoder",
        targets=frozenset({"java11", "java17", "java21"}),
        severity="blocker",
        matchers=(
            ImportMatcher(
                prefixes=(),
                exact_classes=("sun.misc.BASE64Encoder", "sun.misc.BASE64Decoder"),
            ),
            CodeRegexMatcher(re.compile(r"\b(?:BASE64Encoder|BASE64Decoder)\b")),
        ),
        explanation="sun.misc.BASE64Encoder and BASE64Decoder were removed in JDK 9+.",
        fix="Replace with java.util.Base64.getEncoder() / getDecoder() (or getMimeEncoder()/getMimeDecoder() if line-wrapping was relied on).",
        automated_by=(),
        effort=(1.0, 0.5),
        reference="https://docs.oracle.com/en/java/javase/11/docs/api/java.base/java/util/Base64.html",
    ),
    Rule(
        id="J11-003",
        title="JDK-internal API usage (sun.* / com.sun.*)",
        targets=frozenset({"java11", "java17", "java21"}),
        severity="blocker",
        matchers=(
            ImportMatcher(
                prefixes=("sun.", "com.sun."),
                exclude_prefixes=(
                    "com.sun.net.httpserver",
                    "com.sun.management",
                    "com.sun.nio.sctp",
                    "com.sun.security.auth",
                    "com.sun.jdi",
                ),
                exclude_classes=(
                    "sun.misc.BASE64Encoder",
                    "sun.misc.BASE64Decoder",
                    "sun.misc.Unsafe",
                    "sun.misc.Signal",
                    "sun.misc.SignalHandler",
                    "sun.reflect.ReflectionFactory",
                ),
            ),
        ),
        explanation="Internal sun.*/com.sun.* APIs are encapsulated or removed in JDK 11+. Run jdeps --jdk-internals on compiled classes for proof.",
        fix="Replace internal APIs with the public replacement reported by `jdeps --jdk-internals`.",
        automated_by=(),
        effort=(2.0, 1.0),
        reference="https://openjdk.org/jeps/260",
    ),
    Rule(
        id="J11-004",
        title="System classloader cast to URLClassLoader",
        targets=frozenset({"java11", "java17", "java21"}),
        severity="blocker",
        matchers=(
            CodeRegexMatcher(
                re.compile(r"\(\s*(?:java\.net\.)?URLClassLoader\s*\)\s*(?:ClassLoader\.getSystemClassLoader|.*\.getClassLoader\s*\(\s*\))")
            ),
        ),
        explanation="Since JDK 9, the application/system class loader is an internal AppClassLoader, no longer a URLClassLoader; casting throws ClassCastException.",
        fix="Remove the URLClassLoader cast; use ClassLoader.getResource()/getResources() or create an explicit URLClassLoader.",
        automated_by=(),
        effort=(1.5, 1.0),
        reference="https://docs.oracle.com/en/java/javase/11/migrate/significant-changes-jdk-release.html",
    ),
    Rule(
        id="J11-005",
        title="Fragile java.version string parsing",
        targets=frozenset({"java11", "java17", "java21"}),
        severity="behaviour",
        matchers=(
            CodeRegexMatcher(
                re.compile(
                    r'(?:getProperty\s*\(\s*"java\.(?:specification\.)?version"\s*\)[^;\n]{0,80}\.(?:substring|split|charAt)\s*\()'
                )
            ),
            CustomMatcher(kind="java_version_parsing"),
        ),
        explanation="JDK 9+ changed version strings from '1.8.0_x' to '11.0.x' / '17' / '21' (JEP 223); substring/split logic for '1.8' misparses or throws IndexOutOfBoundsException.",
        fix="Use Runtime.version().feature() (Java 9+) instead of slicing System.getProperty(\"java.version\").",
        automated_by=(),
        effort=(1.0, 0.5),
        reference="https://openjdk.org/jeps/223",
    ),
    Rule(
        id="J11-006",
        title="Removed Thread/Runtime/System methods in Java 11",
        targets=frozenset({"java11", "java17", "java21"}),
        severity="blocker",
        matchers=(
            CodeRegexMatcher(
                re.compile(r"\b(?:Runtime|System)\.runFinalizersOnExit\s*\(|\.\s*destroy\s*\(\s*\)|Thread\b[^;]{0,40}\.stop\s*\([^)]+\)")
            ),
        ),
        explanation="Thread.destroy(), Thread.stop(Throwable), Runtime.runFinalizersOnExit(), and System.runFinalizersOnExit() were removed in Java 11.",
        fix="Remove runFinalizersOnExit/Thread.destroy calls and replace Thread.stop(Throwable) with cooperative interruption.",
        automated_by=(),
        effort=(1.5, 1.0),
        reference="https://docs.oracle.com/en/java/javase/11/docs/api/java.base/java/lang/Thread.html",
    ),
    Rule(
        id="J11-007",
        title="JavaFX removed from JDK (requires OpenJFX dependency)",
        targets=frozenset({"java11", "java17", "java21"}),
        severity="blocker",
        matchers=(ImportMatcher(prefixes=("javafx.",)),),
        explanation="JavaFX was decoupled from Oracle/OpenJDK in Java 11 and must be added as OpenJFX dependencies.",
        fix="Add org.openjfx:javafx-controls / javafx-fxml dependencies matching your target JDK.",
        automated_by=(),
        effort=(2.0, 0.25),
        reference="https://openjfx.io/",
    ),
    Rule(
        id="J11-008",
        title="CLDR is the default locale data provider (JEP 252)",
        targets=frozenset({"java11", "java17", "java21"}),
        severity="behaviour",
        matchers=(
            CodeRegexMatcher(
                re.compile(
                    r"\b(?:new\s+SimpleDateFormat\s*\(|DateTimeFormatter\.ofPattern\s*\(|NumberFormat\.get(?:Currency|Percent|Number)?Instance\s*\([^)]+\))"
                )
            ),
        ),
        explanation="JEP 252 made CLDR the default locale provider in JDK 9+; date/time/currency formatting strings can differ from JDK 8 (e.g. narrow spaces, AM/PM, short month names).",
        fix="Verify locale-sensitive formatting tests against CLDR output. `-Djava.locale.providers=COMPAT,CLDR` is only a temporary bridge and COMPAT was removed in JDK 23.",
        automated_by=(),
        effort=(0.5, 0.2),
        reference="https://openjdk.org/jeps/252",
    ),
    Rule(
        id="J11-009",
        title="Default garbage collector changed from Parallel GC to G1 (JEP 248)",
        targets=frozenset({"java11", "java17", "java21"}),
        severity="behaviour",
        matchers=(CustomMatcher(kind="default_gc_change"),),
        explanation="JEP 248 changed the default GC from Parallel GC in Java 8 to G1 GC in Java 9+ when no explicit -XX:+Use*GC flag is set.",
        fix="Benchmark latency and throughput under G1, or explicitly pass -XX:+UseParallelGC if Parallel GC throughput is required.",
        automated_by=(),
        effort=(1.0, 0.0),
        reference="https://openjdk.org/jeps/248",
    ),
)
