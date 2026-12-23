"""
Rule catalogue schema, matchers, target selection, and Markdown resource renderer.

Author: Pawan Gunjkar (pawangunjkar@gmail.com)
"""

from __future__ import annotations

import difflib
import re
from dataclasses import dataclass, field
from typing import Any, Callable, Optional


@dataclass(frozen=True)
class ImportMatcher:
    """Matches Java/Kotlin imports and fully-qualified references in blanked source code."""

    prefixes: tuple[str, ...]
    exact_classes: tuple[str, ...] = ()
    exclude_prefixes: tuple[str, ...] = ()
    exclude_classes: tuple[str, ...] = ()


@dataclass(frozen=True)
class CodeRegexMatcher:
    """Matches regex on Java/Kotlin/Groovy code with comments and string literals blanked out."""

    pattern: re.Pattern[str]
    exclude_pattern: Optional[re.Pattern[str]] = None


@dataclass(frozen=True)
class StringLiteralMatcher:
    """Matches regex inside Java/Kotlin/Groovy string literals only."""

    pattern: re.Pattern[str]
    exclude_pattern: Optional[re.Pattern[str]] = None


@dataclass(frozen=True)
class ResourceMatcher:
    """Matches file names (globs/substrings) or content regex in resource/XML/config files."""

    filename_pattern: Optional[re.Pattern[str]] = None
    content_pattern: Optional[re.Pattern[str]] = None
    exclude_content_pattern: Optional[re.Pattern[str]] = None


@dataclass(frozen=True)
class DependencyMatcher:
    """Matches declared Maven/Gradle dependencies `(group_prefix, artifact_regex)`."""

    group_id: str = ""
    artifact_pattern: Optional[re.Pattern[str]] = None
    version_below: str = ""
    require_classifier: str = ""


@dataclass(frozen=True)
class PluginMatcher:
    """Matches declared Maven/Gradle build plugins."""

    artifact_id: str
    version_below: str = ""


@dataclass(frozen=True)
class PropertyKeyMatcher:
    """Matches Spring Boot application property key prefixes or exact keys."""

    prefixes: tuple[str, ...] = ()
    exact_keys: tuple[str, ...] = ()
    value_pattern: Optional[re.Pattern[str]] = None


@dataclass(frozen=True)
class JvmFlagMatcher:
    """Matches JVM flags extracted from Dockerfiles, scripts, .mvn/jvm.config, and argLine."""

    pattern: re.Pattern[str]


@dataclass(frozen=True)
class JarRefMatcher:
    """Placeholder matcher identifying rules evaluated by `jars.py` constant-pool inspection."""

    namespace: str = ""


@dataclass(frozen=True)
class CustomMatcher:
    """Calls a project/source custom detector function `(project, source_files) -> list[Finding]`."""

    kind: str


@dataclass(frozen=True)
class Rule:
    id: str
    title: str
    targets: frozenset[str]  # {"java11", "java17", "java21", "boot3", "boot4", "jakarta"}
    severity: str  # "blocker" | "behaviour" | "deprecation"
    matchers: tuple[Any, ...]
    explanation: str
    fix: str
    automated_by: tuple[str, ...]
    effort: tuple[float, float]  # (fixed_per_module, per_hit)
    reference: str


@dataclass(frozen=True)
class Finding:
    rule_id: str
    title: str
    severity: str
    module: str
    file: str
    line: int
    snippet: str
    scope: str = "main"  # "main" | "test" | "generated" | "build" | "resource"
    detail: str = ""
    automated_by: tuple[str, ...] = ()


def compute_active_targets(
    current_java: str,
    target_java: int,
    target_boot: str = "",
    target_jakarta: str = "auto",
    current_boot: str = "",
) -> frozenset[str]:
    """Determine active rule targets for the requested migration."""
    targets: set[str] = set()
    try:
        cur_j = int(current_java) if current_java and current_java.isdigit() else 8
    except ValueError:
        cur_j = 8

    if target_java >= 11 and cur_j < 11:
        targets.add("java11")
    if target_java >= 17 and cur_j < 17:
        targets.add("java17")
    if target_java >= 21 and cur_j < 21:
        targets.add("java21")

    # Even if current_java couldn't be determined or is 17 targeting 21, include target step rules
    if target_java == 17:
        targets.update({"java17"})
    elif target_java == 21:
        targets.update({"java21"})

    tgt_boot = (target_boot or "").strip()
    if tgt_boot.startswith("4"):
        targets.add("boot4")
    # A Boot 3 application already did the Boot 3 and Jakarta work; anything older still has both ahead.
    if tgt_boot.startswith("3") or (tgt_boot.startswith("4") and not current_boot.startswith(("3.", "4."))):
        targets.add("boot3")
        if target_jakarta != "false":
            targets.add("jakarta")
    elif str(target_jakarta).lower() in ("true", "1", "yes"):
        targets.add("jakarta")

    return frozenset(targets)


def _load_all_rules() -> tuple[Rule, ...]:
    from java_upgrade_planner_mcp.rules import boot4, build, flags, jakarta, java11, java17, java21

    rules: list[Rule] = []
    for mod in (java11, java17, java21, build, jakarta, flags, boot4):
        rules.extend(mod.RULES)

    # Boot 3 rules are added in Phase 3 (boot3.py); load gracefully if present
    try:
        from java_upgrade_planner_mcp.rules import boot3  # type: ignore
        rules.extend(boot3.RULES)
    except ImportError:
        pass
    return tuple(rules)


_RULES_CACHE: Optional[tuple[Rule, ...]] = None


def reset_rules_cache() -> None:
    global _RULES_CACHE
    _RULES_CACHE = None


def get_rules() -> tuple[Rule, ...]:
    global _RULES_CACHE
    if _RULES_CACHE is None:
        _RULES_CACHE = _load_all_rules()
    return _RULES_CACHE


def get_rule(rule_id: str) -> Optional[Rule]:
    low = (rule_id or "").strip().lower()
    for r in get_rules():
        if r.id.lower() == low:
            return r
    return None


def suggest_rule_ids(query: str, limit: int = 5) -> list[str]:
    rules = get_rules()
    id_map = {r.id: r for r in rules}
    candidates = [r.id for r in rules] + [r.title for r in rules]
    matches = difflib.get_close_matches(query.strip(), candidates, n=limit * 2, cutoff=0.25)
    out: list[str] = []
    for m in matches:
        if m in id_map:
            item = f"{m} — {id_map[m].title}"
        else:
            r = next((x for x in rules if x.title == m), None)
            item = f"{r.id} — {r.title}" if r else m
        if item not in out:
            out.append(item)
        if len(out) >= limit:
            break
    if not out:
        out = [f"{r.id} — {r.title}" for r in rules[:limit]]
    return out


def render_rules_markdown() -> str:
    """Render the full rule catalogue grouped by target and severity for `upgrade://rules`."""
    rules = get_rules()
    target_order = ("java11", "java17", "java21", "boot3", "boot4", "jakarta")
    sev_order = {"blocker": 0, "behaviour": 1, "deprecation": 2}
    lines = [
        "# Java Upgrade Planner Rule Catalogue",
        "",
        f"Total rules: **{len(rules)}**",
        "",
    ]
    for tgt in target_order:
        tgt_rules = [r for r in rules if tgt in r.targets]
        if not tgt_rules:
            continue
        tgt_rules.sort(key=lambda r: (sev_order.get(r.severity, 9), r.id))
        lines.append(f"## Target: `{tgt}` ({len(tgt_rules)} rules)")
        lines.append("")
        for r in tgt_rules:
            auto = ", ".join(r.automated_by) if r.automated_by else "manual"
            lines.append(f"### {r.id} — {r.title} (`{r.severity}`)")
            lines.append(f"- **Explanation:** {r.explanation}")
            lines.append(f"- **Fix:** {r.fix}")
            lines.append(f"- **Automation:** {auto}")
            lines.append(f"- **Reference:** {r.reference}")
            lines.append("")
    return "\n".join(lines)
