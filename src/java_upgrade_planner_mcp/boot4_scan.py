"""
Boot 4 checks that need the generated map or more than one line of a file.

Author: Pawan Gunjkar (pawangunjkar@gmail.com)
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import TYPE_CHECKING, Callable

from java_upgrade_planner_mcp.properties import canonicalize_spring_key
from java_upgrade_planner_mcp.rules import Finding, get_rule
from java_upgrade_planner_mcp.rules.boot4 import (
    REPLACEMENT_HINTS,
    STARTER_FOR_LIBRARY,
    UNMANAGED_HINTS,
    Boot4Map,
    load_boot4_map,
)

if TYPE_CHECKING:
    from java_upgrade_planner_mcp.build_files import DeclaredDependency
    from java_upgrade_planner_mcp.project import ProjectModel

SourceText = tuple[Path, str, str, str, str]  # (path, relative path, module, scope, blanked code)

_IMPORT = re.compile(r"^\s*import\s+(?:static\s+)?([A-Za-z0-9_.$]+\*?)")
_KEY_IN_STRING = re.compile(r"^(?:\$\{)?([a-z][A-Za-z0-9_-]*(?:\.[A-Za-z0-9_\[\]-]+)+)\s*(?:[=:}].*)?$")
_STRING = re.compile(r'"((?:[^"\\]|\\.)*)"')
_SPRING_OR_HIBERNATE = ("org.springframework.", "org.hibernate.")
_COVERED_BY_OTHER_RULES = ("org.springframework.boot.test.mock.mockito.",)
_THIRD_PARTY_STARTER = re.compile(r"spring-boot-starter|-spring-boot(?:\d)?(?:-|$)|^spring-boot-")


def _finding(rule_id: str, module: str, rel: str, line: int, snippet: str, scope: str, detail: str = "") -> Finding:
    rule = get_rule(rule_id)
    assert rule is not None, rule_id
    return Finding(rule.id, rule.title, rule.severity, module, rel, line, snippet, scope=scope, detail=detail)


def changed_classes(symbol: str, code: str, bmap: Boot4Map, by_package: dict[str, list[str]]) -> list[str]:
    """Old class names a single import refers to: plain, nested, static and wildcard imports."""
    if symbol.endswith(".*"):
        base = symbol[:-2]
        if base in bmap.classes:
            return [base]
        return [c for c in by_package.get(base, ()) if re.search(rf"\b{re.escape(c.rsplit('.', 1)[1])}\b", code)]
    name = symbol
    while name.count(".") > 2:
        if name in bmap.classes:
            return [name]
        name = name.rsplit(".", 1)[0]
    return []


def _class_findings(sources: list[SourceText], flagged: set[tuple[str, int]], bmap: Boot4Map) -> list[Finding]:
    by_package: dict[str, list[str]] = {}
    for c in bmap.classes:
        by_package.setdefault(c.rsplit(".", 1)[0], []).append(c)
    out: list[Finding] = []
    for _, rel, module, scope, code in sources:
        body = "\n".join(ln for ln in code.splitlines() if not _IMPORT.match(ln))
        for line_no, line in enumerate(code.splitlines(), start=1):
            m = _IMPORT.match(line)
            if not m or not m.group(1).startswith(_SPRING_OR_HIBERNATE):
                continue
            for old in changed_classes(m.group(1), body, bmap, by_package):
                if old.startswith(_COVERED_BY_OTHER_RULES):
                    continue
                new = REPLACEMENT_HINTS.get(old) or bmap.classes[old]
                if bmap.classes[old]:
                    jar = bmap.modules.get(new)
                    out.append(_finding("SB4-MOVED", module, rel, line_no, f"{old} -> {new}" + (f" (in {jar})" if jar else ""), scope))
                elif old in bmap.ambiguous:
                    out.append(_finding("SB4-MOVED", module, rel, line_no, f"{old} -> " + " or ".join(bmap.ambiguous[old]), scope))
                elif (rel, line_no) not in flagged:
                    out.append(_finding("SB4-GONE", module, rel, line_no, old + (f" -> {new}" if new else ""), scope))
    return out


def _file_findings(sources: list[SourceText], flagged: set[tuple[str, int]]) -> list[Finding]:
    out: list[Finding] = []
    for path, rel, module, scope, code in sources:
        lines = code.splitlines()
        if "TestRestTemplate" in code and "@SpringBootTest" in code and "AutoConfigureTestRestTemplate" not in code:
            at = next(i for i, ln in enumerate(lines, start=1) if "@SpringBootTest" in ln)
            out.append(_finding("SB4-005", module, rel, at, "@SpringBootTest using TestRestTemplate", scope))
        if "org.springframework.security.config" in code:
            for i, ln in enumerate(lines, start=1):
                if re.search(r"\.\s*and\s*\(\s*\)|\bauthorizeRequests\s*\(", ln) and (rel, i) not in flagged:
                    out.append(_finding("SB4-010", module, rel, i, ln.strip(), scope))
    return out


def _property_string_findings(sources: list[SourceText], bmap: Boot4Map) -> list[Finding]:
    """Removed keys inside annotations and code: @Value, @SpringBootTest(properties), @ConditionalOnProperty."""
    removed = {canonicalize_spring_key(k): v for k, v in bmap.properties.items()}
    out: list[Finding] = []
    for path, rel, module, scope, code in sources:
        for i, (raw, blanked) in enumerate(
            zip(path.read_text(encoding="utf-8", errors="replace").splitlines(), code.splitlines()), start=1
        ):
            if '"' not in raw or not blanked.strip():
                continue
            for literal in _STRING.findall(raw):
                m = _KEY_IN_STRING.match(literal)
                key = canonicalize_spring_key(m.group(1)) if m else ""
                if key in removed:
                    out.append(_finding("SB4-PROPS", module, rel, i, f"{m.group(1)} -> {removed[key] or '(removed)'}", scope))
    return out


def _unversioned(dep: "DeclaredDependency") -> bool:
    return not dep.version and (not dep.resolved_version or dep.note.startswith("managed by the Spring Boot BOM"))


def _dependency_findings(project: "ProjectModel", bmap: Boot4Map) -> list[Finding]:
    out: list[Finding] = []
    module_of = {m.build_file_rel: m.name for m in project.modules}
    coords = {f"{d.group_id}:{d.artifact_id}" for d in project.all_deps}
    seen: set[tuple[str, str]] = set()
    for d in project.all_deps:
        ga = f"{d.group_id}:{d.artifact_id}"
        if (d.pom_rel, ga) in seen:
            continue
        seen.add((d.pom_rel, ga))
        module = "(build)" if d.pom_rel == "pom.xml" and project.is_multi_module else module_of.get(d.pom_rel, "(build)")

        starter = STARTER_FOR_LIBRARY.get(ga)
        if starter and f"org.springframework.boot:{starter}" not in coords:
            out.append(_finding("SB4-002", module, d.pom_rel, d.line, f"{ga} -> {starter}", "build"))

        hint = UNMANAGED_HINTS.get(ga, "")
        if d.group_id == "org.testcontainers" and _unversioned(d):
            hint = f"renamed to testcontainers-{d.artifact_id} in Testcontainers 2"
        if ga in bmap.unmanaged and ga != "org.hibernate:hibernate-jpamodelgen" and (hint or _unversioned(d)):
            out.append(_finding("SB4-BOM", module, d.pom_rel, d.line, f"{ga} — {hint or 'declare an explicit version or replace it'}", "build"))

        if not d.group_id.startswith("org.springframework") and _THIRD_PARTY_STARTER.search(d.artifact_id):
            out.append(_finding("SB4-019", module, d.pom_rel, d.line, f"{ga}:{d.resolved_version or '?'}", "build"))
    return out


def _release_findings(project: "ProjectModel", target_boot: str) -> list[Finding]:
    out: list[Finding] = []
    boot = project.boot_version or ""
    if boot and not boot.startswith(("3.5.", "4.")):
        out.append(_finding("SB4-001", "(build)", project.boot_evidence or "pom.xml", 1, f"Spring Boot {boot} < 3.5.x", "build"))
    cloud = project.spring_cloud_version or ""
    if cloud and not cloud.startswith(("2025.1", "2026.")):
        out.append(_finding("SB4-018", "(build)", project.spring_cloud_evidence or "pom.xml", 1, f"Spring Cloud {cloud} does not support Spring Boot {target_boot}", "build"))
    return out


def add_boot4_findings(
    project: "ProjectModel",
    target_boot: str,
    sources: list[SourceText],
    existing: list[Finding],
    add: Callable[[Finding], None],
) -> None:
    """Run every SB4 check that the generic matchers cannot express."""
    bmap = load_boot4_map(target_boot)
    flagged = {(f.file, f.line) for f in existing}
    found = [
        *_release_findings(project, target_boot),
        *_dependency_findings(project, bmap),
        *_class_findings(sources, flagged, bmap),
        *_file_findings(sources, flagged),
        *_property_string_findings(sources, bmap),
    ]
    for f in found:
        add(f)
