"""
Java 17 -> 21 upgrade rules (JEP 400 UTF-8 default, JEP 421 finalization, Thread.stop/Compiler removals,
JEP 431 Sequenced Collections conflicts, JEP 451 Mockito agent, -Werror deprecations).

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

RULES: tuple[Rule, ...] = (
    Rule(
        id="J21-001",
        title="UTF-8 is the default charset (JEP 400, JDK 18+)",
        targets=frozenset({"java21"}),
        severity="behaviour",
        matchers=(
            CodeRegexMatcher(
                re.compile(
                    r"\b(?:"
                    r"new\s+FileReader\s*\([^,)]+\)"
                    r"|new\s+FileWriter\s*\([^,)]+(?:,\s*(?:true|false))?\)"
                    r"|new\s+String\s*\(\s*[A-Za-z_][A-Za-z0-9_.\[\]]*\s*\)"
                    r"|\.getBytes\s*\(\s*\)"
                    r"|new\s+InputStreamReader\s*\([^,)]+\)"
                    r"|new\s+OutputStreamWriter\s*\([^,)]+\)"
                    r"|new\s+Scanner\s*\([^,)]+\)"
                    r"|new\s+PrintStream\s*\([^,)]+\)"
                    r")"
                ),
                exclude_pattern=re.compile(r"Files\.newBufferedReader|new\s+String\s*\(\s*[\"']"),
            ),
        ),
        explanation="JEP 400 makes UTF-8 the default charset on all OSes (changing Windows/legacy-locale defaults). Files.newBufferedReader already uses UTF-8 and is safe.",
        fix="Pass StandardCharsets.UTF_8 (or the intended Charset) explicitly; `-Dfile.encoding=COMPAT` is only a temporary migration bridge.",
        automated_by=(),
        effort=(1.0, 0.2),
        reference="https://openjdk.org/jeps/400",
    ),
    Rule(
        id="J21-002",
        title="Finalization deprecated for removal (JEP 421)",
        targets=frozenset({"java21"}),
        severity="deprecation",
        matchers=(
            CodeRegexMatcher(re.compile(r"\b(?:protected|public)\s+void\s+finalize\s*\(\s*\)")),
        ),
        explanation="JEP 421 deprecates Object.finalize() for removal; future JDKs disable finalization.",
        fix="Replace finalize() with AutoCloseable/try-with-resources or java.lang.ref.Cleaner, and test with `--finalization=disabled`.",
        automated_by=(),
        effort=(1.5, 1.0),
        reference="https://openjdk.org/jeps/421",
    ),
    Rule(
        id="J21-003",
        title="Thread.stop(), suspend(), and resume() throw UnsupportedOperationException",
        targets=frozenset({"java21"}),
        severity="blocker",
        matchers=(
            CodeRegexMatcher(re.compile(r"\.\s*(?:stop|suspend|resume)\s*\(\s*\)")),
        ),
        explanation="Thread.stop() (JDK 20) and Thread.suspend()/resume() (JDK 19/20) unconditionally throw UnsupportedOperationException, and were removed in JDK 23.",
        fix="Replace with cooperative cancellation (interrupt(), volatile flags, or ExecutorService.shutdownNow()).",
        automated_by=("org.openrewrite.java.migrate.lang.ThreadStopUnsupported",),
        effort=(2.0, 1.0),
        reference="https://docs.oracle.com/en/java/javase/21/docs/api/java.base/java/lang/Thread.html",
    ),
    Rule(
        id="J21-004",
        title="java.lang.Compiler removed in Java 21",
        targets=frozenset({"java21"}),
        severity="blocker",
        matchers=(
            ImportMatcher(prefixes=(), exact_classes=("java.lang.Compiler",)),
            CodeRegexMatcher(re.compile(r"\bjava\.lang\.Compiler\b|\bCompiler\.(?:enable|disable|compileClass|compileClasses|command)\s*\(")),
        ),
        explanation="java.lang.Compiler was removed in JDK 21 (JDK-8205129).",
        fix="Remove calls to java.lang.Compiler and upgrade older libraries (e.g. legacy mvel2) that reference it.",
        automated_by=(),
        effort=(1.0, 0.5),
        reference="https://docs.oracle.com/en/java/javase/21/migrate/removed-apis.html",
    ),
    Rule(
        id="J21-005",
        title="Sequenced Collections method signature conflict (JEP 431)",
        targets=frozenset({"java21"}),
        severity="blocker",
        matchers=(CustomMatcher(kind="sequenced_collections_conflict"),),
        explanation="JEP 431 added default methods (getFirst, getLast, addFirst, addLast, removeFirst, removeLast, reversed, firstEntry, ...) to List, Deque, SortedSet, LinkedHashSet, SortedMap, and LinkedHashMap; subclasses declaring a method with the same name and an incompatible return type fail to compile.",
        fix="Rename the conflicting method in your subclass or adjust its return type to match SequencedCollection / SequencedMap.",
        automated_by=(),
        effort=(2.0, 1.5),
        reference="https://openjdk.org/jeps/431",
    ),
    Rule(
        id="J21-006",
        title="Mockito / ByteBuddy dynamic agent loading warning (JEP 451)",
        targets=frozenset({"java21"}),
        severity="behaviour",
        matchers=(CustomMatcher(kind="mockito_dynamic_agent"),),
        explanation="JEP 451 prints warnings when Mockito/ByteBuddy dynamically self-attaches an agent on Java 21+.",
        fix="Configure mockito-core as an explicit `-javaagent` in maven-surefire-plugin `<argLine>` (per Mockito docs), or pass `-XX:+EnableDynamicAgentLoading`.",
        automated_by=(),
        effort=(0.5, 0.0),
        reference="https://openjdk.org/jeps/451",
    ),
    Rule(
        id="J21-007",
        title="Deprecated constructors/methods in Java 19-20 (breaks -Werror builds)",
        targets=frozenset({"java21"}),
        severity="deprecation",
        matchers=(
            CodeRegexMatcher(
                re.compile(
                    r"\bnew\s+(?:java\.net\.)?URL\s*\("
                    r"|\bnew\s+(?:java\.util\.)?Locale\s*\("
                    r"|\bcurrentThread\s*\(\s*\)\s*\.getId\s*\(\s*\)|\b\w*[tT]hread\.getId\s*\(\s*\)"
                )
            ),
        ),
        explanation="new URL(...) (JDK 20), new Locale(...) (JDK 19), and Thread.getId() (JDK 19) are deprecated; builds with -Werror / failOnWarning=true will fail compilation.",
        fix="Use URI.create(...).toURL(), Locale.of(...) / Locale.Builder, and Thread.threadId().",
        automated_by=("org.openrewrite.java.migrate.net.URLConstructorToURICreate",),
        effort=(0.5, 0.2),
        reference="https://docs.oracle.com/en/java/javase/21/docs/api/java.base/java/lang/Thread.html#threadId()",
    ),
)
