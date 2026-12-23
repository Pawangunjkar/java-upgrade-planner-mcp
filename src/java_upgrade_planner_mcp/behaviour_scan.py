"""
Checks for upgrades that build, start and pass their tests but answer requests differently.

Each one was found by comparing recorded responses of a real application before and after its upgrade.

Author: Pawan Gunjkar (pawangunjkar@gmail.com)
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import TYPE_CHECKING, Callable, Iterable

from java_upgrade_planner_mcp.properties import parse_properties_with_lines, parse_spring_yaml_with_lines
from java_upgrade_planner_mcp.rules import Finding, get_rule

if TYPE_CHECKING:
    from java_upgrade_planner_mcp.boot4_scan import SourceText
    from java_upgrade_planner_mcp.project import ProjectModel

# `.anyRequest().authenticated()` and the Kotlin DSL `authorize(anyRequest, authenticated)`
_ANY_REQUEST_RESTRICTED = re.compile(
    r"\.\s*anyRequest\s*\(\s*\)\s*\.\s*(?!permitAll\b)\w+|\bauthorize\s*\(\s*anyRequest\s*,\s*(?!permitAll\b)\w+"
)
_ERROR_PAGE_ALLOWED = re.compile(r"\bDispatcherType\s*\.\s*ERROR\b|\bshouldFilterAllDispatcherTypes\b")
_ROUTE = re.compile(r"@(?:Get|Post|Put|Delete|Patch|Request)Mapping\b")
_TRAILING_SLASH_HANDLED = re.compile(r"\bUrlHandlerFilter\b|\bsetUseTrailingSlashMatch\s*\(\s*true")
_UNWRAP_KEY = "spring.jackson.deserialization.unwraprootvalue"


def _finding(rule_id: str, module: str, rel: str, line: int, snippet: str, scope: str) -> Finding:
    rule = get_rule(rule_id)
    assert rule is not None, rule_id
    return Finding(rule.id, rule.title, rule.severity, module, rel, line, snippet, scope=scope)


def _line_of(text: str, pos: int) -> int:
    return text.count("\n", 0, pos) + 1


def _error_page_findings(sources: list["SourceText"]) -> list[Finding]:
    out: list[Finding] = []
    for path, rel, module, scope, code in sources:
        m = _ANY_REQUEST_RESTRICTED.search(code)
        if not m or scope == "test" or "org.springframework.security" not in code or _ERROR_PAGE_ALLOWED.search(code):
            continue
        if '"/error' in path.read_text(encoding="utf-8", errors="replace"):
            continue
        at = _line_of(code, m.start() + code[m.start():].index("anyRequest"))
        out.append(_finding("SB3-018", module, rel, at, re.sub(r"\s+", "", m.group(0)) + " also covers the internal error page", scope))
    return out


def _trailing_slash_findings(sources: list["SourceText"]) -> list[Finding]:
    """One finding per module: the change applies to every route at once."""
    if any(_TRAILING_SLASH_HANDLED.search(code) for *_, code in sources):
        return []
    routes: dict[str, list[tuple[str, int, int]]] = {}
    for _, rel, module, scope, code in sources:
        hits = list(_ROUTE.finditer(code)) if scope == "main" else []
        if hits:
            routes.setdefault(module, []).append((rel, _line_of(code, hits[0].start()), len(hits)))
    return [
        _finding("SB3-005", module, files[0][0], files[0][1], f"{sum(n for *_, n in files)} mappings in {len(files)} files stop matching URLs that end in /", "main")
        for module, files in routes.items()
    ]


def _graphql_json_findings(
    project: "ProjectModel", sources: list["SourceText"], files: Iterable[Path], module_for: Callable[[Path], str]
) -> list[Finding]:
    if not any(d.group_id == "com.netflix.graphql.dgs" for d in project.all_deps):
        return []
    if any("GraphQlHttpHandler" in code for *_, code in sources):  # already has its own JSON settings
        return []
    out: list[Finding] = []
    for path in files:
        suffix = path.suffix.lower()
        if not path.name.startswith("application") or suffix not in (".properties", ".yml", ".yaml"):
            continue
        text = path.read_text(encoding="utf-8", errors="replace")
        for key, value, line in (parse_properties_with_lines if suffix == ".properties" else parse_spring_yaml_with_lines)(text):
            if re.sub(r"[-_]", "", key.lower()) == _UNWRAP_KEY and value.strip().lower() == "true":
                rel = path.relative_to(project.repo_root).as_posix()
                out.append(_finding("SB3-019", module_for(path), rel, line, f"{key}={value}", "resource"))
    return out


def add_behaviour_findings(
    project: "ProjectModel",
    active_targets: frozenset[str],
    sources: list["SourceText"],
    files: Iterable[Path],
    module_for: Callable[[Path], str],
    add: Callable[[Finding], None],
) -> None:
    found = _graphql_json_findings(project, sources, files, module_for)
    if "boot3" in active_targets:
        found += [*_error_page_findings(sources), *_trailing_slash_findings(sources)]
    for f in found:
        add(f)
