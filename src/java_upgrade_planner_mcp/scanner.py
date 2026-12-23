"""
Repository scanner: evaluates all catalogue rules across sources, resources, build files,
runtime hints, JVM flags, and Spring Boot properties, plus `jdeps` runner.

Author: Pawan Gunjkar (pawangunjkar@gmail.com)
"""

from __future__ import annotations

import os
import re
import shutil
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Optional

from java_upgrade_planner_mcp.behaviour_scan import add_behaviour_findings
from java_upgrade_planner_mcp.boot4_scan import add_boot4_findings
from java_upgrade_planner_mcp.project import ModuleInfo, ProjectModel, inspect_project
from java_upgrade_planner_mcp.properties import (
    PropertyCheckReport,
    canonicalize_spring_key,
    check_spring_properties,
    parse_properties_with_lines,
    parse_spring_yaml_with_lines,
)
from java_upgrade_planner_mcp.rules import (
    CodeRegexMatcher,
    CustomMatcher,
    DependencyMatcher,
    Finding,
    ImportMatcher,
    JvmFlagMatcher,
    PluginMatcher,
    PropertyKeyMatcher,
    ResourceMatcher,
    Rule,
    StringLiteralMatcher,
    compute_active_targets,
    get_rules,
)
from java_upgrade_planner_mcp.rules.build import LIB_MIN_VERSIONS, version_lt
from java_upgrade_planner_mcp.rules.flags import extract_jvm_flags
from java_upgrade_planner_mcp.rules.jakarta import JKT_STAY_PACKAGES
from java_upgrade_planner_mcp.safety import run_tool, validate_module_name, walk_allowed

if TYPE_CHECKING:
    from java_upgrade_planner_mcp.context import UpgradeContext

_SRC_EXTS = frozenset({".java", ".kt", ".groovy", ".scala"})
_RES_EXTS = frozenset({".properties", ".yml", ".yaml", ".xml"})

_IMPORT_LINE_RE = re.compile(r"^\s*import\s+(?:static\s+)?([A-Za-z0-9_.*$]+)\s*;?")
_JAVA_VERSION_VAR_RE = re.compile(
    r'([A-Za-z_][A-Za-z0-9_]*)\s*=\s*System\.getProperty\s*\(\s*"java\.(?:specification\.)?version"\s*\)'
)
_SEQUENCED_METHODS = frozenset({
    "getFirst",
    "getLast",
    "addFirst",
    "addLast",
    "removeFirst",
    "removeLast",
    "reversed",
    "firstEntry",
    "lastEntry",
    "pollFirstEntry",
    "pollLastEntry",
    "putFirst",
    "putLast",
    "sequencedKeySet",
    "sequencedValues",
    "sequencedEntrySet",
})
_SEQUENCED_SUPERS_RE = re.compile(
    r"\b(?:class|interface)\s+([A-Za-z_][A-Za-z0-9_]*)[^{]*\b(?:extends|implements)\s+([^{]+)\{",
    re.DOTALL,
)
_SEQUENCED_TYPE_NAMES = frozenset({
    "List",
    "Deque",
    "SortedSet",
    "NavigableSet",
    "LinkedHashSet",
    "TreeSet",
    "ArrayList",
    "LinkedList",
    "AbstractList",
    "AbstractSequentialList",
    "SortedMap",
    "NavigableMap",
    "LinkedHashMap",
    "TreeMap",
    "SequencedCollection",
    "SequencedSet",
    "SequencedMap",
})


@dataclass
class ScanResult:
    project: ProjectModel
    target_java: int
    target_boot: str
    target_jakarta: bool
    active_targets: frozenset[str]
    findings: list[Finding] = field(default_factory=list)
    property_report: Optional[PropertyCheckReport] = None
    not_enough_data_modules: list[str] = field(default_factory=list)

    @property
    def unchecked(self) -> list[str]:
        """What this scan could not look at. An empty finding list means nothing for these."""
        out = list(self.project.unchecked)
        rep = self.property_report
        if rep is not None and rep.files_scanned and rep.missing_jars:
            out.append(
                f"Renamed and removed Spring Boot properties: {len(rep.missing_jars)} metadata jar(s) of Boot "
                f"{rep.target_boot_version} are not in the local Maven cache. `upgrade_check_properties` lists the download commands."
            )
        return out


def blank_comments_and_strings(src: str) -> str:
    """Replace comments and string literals with spaces while preserving line structure."""
    out: list[str] = []
    i = 0
    n = len(src)
    in_lc = in_bc = in_str = False
    str_ch = ""
    while i < n:
        ch = src[i]
        nxt = src[i + 1] if i + 1 < n else ""
        if in_lc:
            if ch == "\n":
                in_lc = False
                out.append("\n")
            else:
                out.append(" ")
            i += 1
        elif in_bc:
            if ch == "*" and nxt == "/":
                in_bc = False
                out.extend((" ", " "))
                i += 2
            else:
                out.append("\n" if ch == "\n" else " ")
                i += 1
        elif in_str:
            if ch == "\\" and i + 1 < n:
                out.extend((" ", "\n" if nxt == "\n" else " "))
                i += 2
            elif ch == str_ch:
                in_str = False
                out.append(" ")
                i += 1
            else:
                out.append("\n" if ch == "\n" else " ")
                i += 1
        else:
            if ch == "/" and nxt == "/":
                in_lc = True
                out.extend((" ", " "))
                i += 2
            elif ch == "/" and nxt == "*":
                in_bc = True
                out.extend((" ", " "))
                i += 2
            elif ch in ('"', "'"):
                in_str = True
                str_ch = ch
                out.append(" ")
                i += 1
            else:
                out.append(ch)
                i += 1
    return "".join(out)


def extract_string_literals(src: str) -> list[tuple[int, str]]:
    """Extract double-quoted string literals outside comments as `(1-based line, value)`."""
    literals: list[tuple[int, str]] = []
    i = 0
    n = len(src)
    line = 1
    in_lc = in_bc = False
    while i < n:
        ch = src[i]
        nxt = src[i + 1] if i + 1 < n else ""
        if ch == "\n":
            in_lc = False
            line += 1
            i += 1
            continue
        if in_lc:
            i += 1
            continue
        if in_bc:
            if ch == "*" and nxt == "/":
                in_bc = False
                i += 2
            else:
                i += 1
            continue
        if ch == "/" and nxt == "/":
            in_lc = True
            i += 2
            continue
        if ch == "/" and nxt == "*":
            in_bc = True
            i += 2
            continue
        if ch == '"':
            start_line = line
            i += 1
            buf: list[str] = []
            while i < n:
                c = src[i]
                if c == "\\":
                    if i + 1 < n:
                        buf.append(src[i + 1])
                        i += 2
                        continue
                if c == '"':
                    i += 1
                    break
                if c == "\n":
                    line += 1
                buf.append(c)
                i += 1
            literals.append((start_line, "".join(buf)))
            continue
        i += 1
    return literals


def _module_for_path(fpath: Path, project: ProjectModel) -> tuple[str, str]:
    """Return `(module_name, scope)` for a file path inside `project`."""
    rel_posix = "/" + fpath.relative_to(project.repo_root).as_posix()
    scope = "test" if "/src/test/" in rel_posix else "main"
    # Choose the deepest module folder matching `fpath`
    best_mod: Optional[ModuleInfo] = None
    best_len = -1
    for m in project.modules:
        try:
            fpath.relative_to(m.folder)
            mlen = len(str(m.folder))
            if mlen > best_len:
                best_len = mlen
                best_mod = m
        except ValueError:
            continue
    return (best_mod.name if best_mod else "(build)"), scope


def _is_stay_package(symbol: str) -> bool:
    if symbol == "javax.security.auth.message" or symbol.startswith("javax.security.auth.message."):
        return False
    for stay in JKT_STAY_PACKAGES:
        if symbol == stay or symbol.startswith(stay + "."):
            return True
    return False


def _import_matches(symbol: str, matcher: ImportMatcher) -> bool:
    clean = symbol[:-2] if symbol.endswith(".*") else symbol
    if _is_stay_package(clean):
        return False
    for ex_cls in matcher.exclude_classes:
        if clean == ex_cls or clean.startswith(ex_cls + "."):
            return False
    for ex_pref in matcher.exclude_prefixes:
        if clean == ex_pref.rstrip(".") or clean.startswith(ex_pref.rstrip(".") + "."):
            return False
    if clean in matcher.exact_classes:
        return True
    for pref in matcher.prefixes:
        p = pref.rstrip(".")
        if clean == p or clean.startswith(p + "."):
            return True
    return False


def scan_project(
    repo_path: str | Path,
    ctx: "UpgradeContext",
    *,
    target_java: int = 17,
    target_boot: str = "",
    target_jakarta: str = "auto",
) -> ScanResult:
    """Scan a repository against active upgrade rules and return deduplicated `ScanResult`."""
    project = inspect_project(repo_path, ctx)
    active_targets = compute_active_targets(
        project.java_version, target_java, target_boot, target_jakarta, project.boot_version or ""
    )
    jakarta_flag = "jakarta" in active_targets
    rules = [r for r in get_rules() if r.targets & active_targets]

    findings: list[Finding] = []
    seen_keys: set[tuple[str, str, str, int, str]] = set()

    def _add(f: Finding) -> None:
        k = (f.rule_id, f.module, f.file, f.line, f.snippet)
        if k not in seen_keys:
            seen_keys.add(k)
            findings.append(f)

    all_files, _ = walk_allowed(project.repo_root, ctx.settings.allowed_roots, include_build_dirs=False)
    mod_by_name = {m.name: m for m in project.modules}

    # Pre-split rules by matcher type for fast single-pass scanning
    import_rules: list[tuple[Rule, ImportMatcher]] = []
    code_rules: list[tuple[Rule, CodeRegexMatcher]] = []
    str_rules: list[tuple[Rule, StringLiteralMatcher]] = []
    res_rules: list[tuple[Rule, ResourceMatcher]] = []
    prop_rules: list[tuple[Rule, PropertyKeyMatcher]] = []
    dep_rules: list[tuple[Rule, DependencyMatcher]] = []
    plug_rules: list[tuple[Rule, PluginMatcher]] = []
    flag_rules: list[tuple[Rule, JvmFlagMatcher]] = []
    custom_kinds: dict[str, Rule] = {}

    for r in rules:
        for m in r.matchers:
            if isinstance(m, ImportMatcher):
                import_rules.append((r, m))
            elif isinstance(m, CodeRegexMatcher):
                code_rules.append((r, m))
            elif isinstance(m, StringLiteralMatcher):
                str_rules.append((r, m))
            elif isinstance(m, ResourceMatcher):
                res_rules.append((r, m))
            elif isinstance(m, PropertyKeyMatcher):
                prop_rules.append((r, m))
            elif isinstance(m, DependencyMatcher):
                dep_rules.append((r, m))
            elif isinstance(m, PluginMatcher):
                plug_rules.append((r, m))
            elif isinstance(m, JvmFlagMatcher):
                flag_rules.append((r, m))
            elif isinstance(m, CustomMatcher):
                custom_kinds[m.kind] = r

    # 1. Walk source & resource files once
    source_texts: list[tuple[Path, str, str, str, str]] = []  # (path, rel, mod_name, scope, raw, blanked)
    has_java_version_rule = "java_version_parsing" in custom_kinds
    has_seq_rule = "sequenced_collections_conflict" in custom_kinds

    for fpath in all_files:
        rel = fpath.relative_to(project.repo_root).as_posix()
        suf = fpath.suffix.lower()
        rel_slash = "/" + rel

        if suf in _SRC_EXTS:
            try:
                raw = fpath.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            mod_name, scope = _module_for_path(fpath, project)
            blanked = blank_comments_and_strings(raw)
            blanked_lines = blanked.splitlines()
            raw_lines = raw.splitlines()
            mod_obj = mod_by_name.get(mod_name)

            # ImportMatcher on import lines and FQCN occurrences in blanked code
            for ln_idx, b_line in enumerate(blanked_lines, start=1):
                raw_ln = raw_lines[ln_idx - 1].strip() if ln_idx - 1 < len(raw_lines) else b_line.strip()
                im = _IMPORT_LINE_RE.match(b_line)
                if im:
                    sym = im.group(1)
                    for r, im_matcher in import_rules:
                        if _import_matches(sym, im_matcher):
                            _add(Finding(r.id, r.title, r.severity, mod_name, rel, ln_idx, raw_ln, scope=scope, automated_by=r.automated_by))
                else:
                    # Check fully-qualified references in code (e.g. javax.servlet.Filter)
                    for fq_m in re.finditer(r"\b((?:javax|sun|com\.sun|jdk\.nashorn|org\.omg|javafx)\.[A-Za-z0-9_.$]+)", b_line):
                        sym = fq_m.group(1)
                        for r, im_matcher in import_rules:
                            if _import_matches(sym, im_matcher):
                                _add(Finding(r.id, r.title, r.severity, mod_name, rel, ln_idx, raw_ln, scope=scope, automated_by=r.automated_by))

                # CodeRegexMatcher on blanked line
                for r, cr_matcher in code_rules:
                    if cr_matcher.pattern.search(b_line):
                        if cr_matcher.exclude_pattern and cr_matcher.exclude_pattern.search(b_line):
                            continue
                        sev = r.severity
                        if r.id == "J21-007" and mod_obj and mod_obj.has_werror:
                            sev = "blocker"
                        _add(Finding(r.id, r.title, sev, mod_name, rel, ln_idx, raw_ln, scope=scope, automated_by=r.automated_by))

            # StringLiteralMatcher on extracted string literals
            if str_rules:
                for lit_ln, lit_val in extract_string_literals(raw):
                    for r, sl_matcher in str_rules:
                        if sl_matcher.pattern.search(lit_val):
                            if sl_matcher.exclude_pattern and sl_matcher.exclude_pattern.search(lit_val):
                                continue
                            raw_ln = raw_lines[lit_ln - 1].strip() if lit_ln - 1 < len(raw_lines) else lit_val
                            _add(Finding(r.id, r.title, r.severity, mod_name, rel, lit_ln, raw_ln, scope=scope, automated_by=r.automated_by))

            # Custom: J11-005 variable-based java.version parsing
            if has_java_version_rule:
                jvr = custom_kinds["java_version_parsing"]
                for vm in _JAVA_VERSION_VAR_RE.finditer(raw):
                    vname = vm.group(1)
                    if re.search(rf"\b{re.escape(vname)}\.(?:substring|split|charAt)\s*\(", raw):
                        ln_no = raw[: vm.start()].count("\n") + 1
                        raw_ln = raw_lines[ln_no - 1].strip() if ln_no - 1 < len(raw_lines) else vm.group(0)
                        _add(Finding(jvr.id, jvr.title, jvr.severity, mod_name, rel, ln_no, raw_ln, scope=scope, automated_by=jvr.automated_by))

            # Custom: J21-005 Sequenced Collections declaration conflict
            if has_seq_rule:
                sqr = custom_kinds["sequenced_collections_conflict"]
                for sm in _SEQUENCED_SUPERS_RE.finditer(blanked):
                    parents_txt = sm.group(2)
                    parent_tokens = set(re.findall(r"\b([A-Za-z_][A-Za-z0-9_]*)\b", parents_txt))
                    if parent_tokens & _SEQUENCED_TYPE_NAMES:
                        # Look inside the class body for incompatible method declarations
                        body_start = sm.end()
                        for ln_idx in range(blanked[:body_start].count("\n") + 1, len(blanked_lines) + 1):
                            bln = blanked_lines[ln_idx - 1]
                            mm = re.search(
                                r"\b(?:public|protected)\s+(?!static\b)([A-Za-z0-9_<>\[\].?,\s]+?)\s+("
                                + "|".join(_SEQUENCED_METHODS)
                                + r")\s*\(",
                                bln,
                            )
                            if mm:
                                raw_ln = raw_lines[ln_idx - 1].strip() if ln_idx - 1 < len(raw_lines) else bln.strip()
                                _add(Finding(sqr.id, sqr.title, sqr.severity, mod_name, rel, ln_idx, raw_ln, scope=scope, automated_by=sqr.automated_by))

            # Custom: SB3-005 Spring MVC/WebFlux trailing-slash routes
            if "boot3_trailing_slash" in custom_kinds:
                tsr = custom_kinds["boot3_trailing_slash"]
                for ln_idx, rline in enumerate(raw_lines, start=1):
                    if re.search(
                        r'@(?:Request|Get|Post|Put|Delete|Patch)Mapping\s*\([^)]*["\']/[^"\']+/["\']',
                        rline,
                    ) or re.search(
                        r'\.(?:get|post|put|delete|patch)\s*\(\s*["\']/[^"\']+/["\']',
                        rline,
                    ):
                        _add(Finding(tsr.id, tsr.title, tsr.severity, mod_name, rel, ln_idx, rline.strip(), scope=scope, automated_by=tsr.automated_by))

            # Custom: SB3-011 / SB3-003 etc. handled via standard matchers + custom below
            source_texts.append((fpath, rel, mod_name, scope, blanked))

        elif suf in _RES_EXTS or "/META-INF/services/" in rel_slash or fpath.name in ("spring.factories", "org.springframework.boot.autoconfigure.AutoConfiguration.imports"):
            mod_name, _ = _module_for_path(fpath, project)
            try:
                raw = fpath.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            raw_lines = raw.splitlines()

            for r, rm in res_rules:
                if rm.filename_pattern and not rm.filename_pattern.search(rel):
                    continue
                if rm.content_pattern is None:
                    _add(Finding(r.id, r.title, r.severity, mod_name, rel, 1, rel, scope="resource", automated_by=r.automated_by))
                else:
                    if rm.exclude_content_pattern and rm.exclude_content_pattern.search(raw):
                        continue
                    for idx, ln in enumerate(raw_lines, start=1):
                        if rm.content_pattern.search(ln):
                            _add(Finding(r.id, r.title, r.severity, mod_name, rel, idx, ln.strip(), scope="resource", automated_by=r.automated_by))

            # PropertyKeyMatcher on application*.properties / .yml / .yaml
            if prop_rules and fpath.name.startswith("application") and suf in (".properties", ".yml", ".yaml"):
                kv_list = parse_properties_with_lines(raw) if suf == ".properties" else parse_spring_yaml_with_lines(raw)
                for pkey, pval, pln in kv_list:
                    for r, pm in prop_rules:
                        canon = canonicalize_spring_key(pkey)
                        matched = any(k.startswith(pref) for pref in pm.prefixes for k in (pkey, canon)) or pkey in pm.exact_keys or canon in pm.exact_keys
                        if matched and (pm.value_pattern is None or pm.value_pattern.search(pval)):
                            _add(Finding(r.id, r.title, r.severity, mod_name, rel, pln, f"{pkey}={pval}", scope="resource", automated_by=r.automated_by))

    # 2. Check declared dependencies & plugins (deduplicate root pom.xml under `(build)`)
    seen_dep_locs: set[tuple[str, str, str, int]] = set()
    for mod in project.modules:
        for d in mod.dependencies:
            target_mod = "(build)" if d.pom_rel == "pom.xml" and project.is_multi_module else mod.name
            loc_key = (d.pom_rel, d.group_id, d.artifact_id, d.line)
            if loc_key in seen_dep_locs:
                continue
            seen_dep_locs.add(loc_key)

            for r, dm in dep_rules:
                if dm.group_id and d.group_id != dm.group_id:
                    continue
                if dm.artifact_pattern and not dm.artifact_pattern.search(d.artifact_id):
                    continue
                if dm.version_below and not version_lt(d.resolved_version, dm.version_below):
                    continue
                _add(
                    Finding(
                        r.id,
                        r.title,
                        r.severity,
                        target_mod,
                        d.pom_rel,
                        d.line,
                        f"{d.group_id}:{d.artifact_id}:{d.resolved_version or '?'}",
                        scope="build",
                        automated_by=r.automated_by,
                    )
                )

    # Also check root pom.xml (when multi-module, root pom isn't in `active_modules`)
    root_pom_rel = "pom.xml"
    if project.build_tool == "maven" and project.is_multi_module:
        # Root dependencies/plugins were propagated in `project.all_deps` / `project.all_plugins`
        pass

    for pl in project.all_plugins:
        target_mod = "(build)" if pl.pom_rel == "pom.xml" and project.is_multi_module else next(
            (m.name for m in project.modules if m.build_file_rel == pl.pom_rel), "(build)"
        )
        for r, pm in plug_rules:
            if pl.artifact_id == pm.artifact_id and (not pm.version_below or version_lt(pl.resolved_version, pm.version_below)):
                _add(
                    Finding(
                        r.id,
                        r.title,
                        r.severity,
                        target_mod,
                        pl.pom_rel,
                        pl.line,
                        f"{pl.group_id}:{pl.artifact_id}:{pl.resolved_version or '?'}",
                        scope="build",
                        automated_by=r.automated_by,
                    )
                )

    # 3. JVM flags
    found_flags = extract_jvm_flags(project, ctx)
    for ff in found_flags:
        for r, fm in flag_rules:
            if fm.pattern.search(ff.flag):
                _add(Finding(r.id, r.title, r.severity, "(build)", ff.file_rel, ff.line, ff.flag, scope="build", automated_by=r.automated_by))

    # 4. Custom project-level / build-level rules
    _run_custom_build_rules(project, custom_kinds, target_java, target_boot, found_flags, _add)

    # 5. Removed configuration properties (the Boot 4 map also covers keys removed in 3.x)
    prop_report: Optional[PropertyCheckReport] = None
    props_rule = "SB4-PROPS" if "boot4" in active_targets else "SB3-PROPS"
    if active_targets & {"boot3", "boot4"} and target_boot:
        prop_report = check_spring_properties(project.repo_root, target_boot, ctx)
        for pm in prop_report.matches:
            if pm.level == "error":
                mod_name, _ = _module_for_path(project.repo_root / pm.file_rel, project)
                repl = f" -> {pm.replacement}" if pm.replacement else " (removed)"
                _add(
                    Finding(
                        props_rule,
                        "Removed or renamed Spring Boot properties",
                        "behaviour" if props_rule == "SB4-PROPS" else "blocker",
                        mod_name,
                        pm.file_rel,
                        pm.line,
                        f"{pm.key}{repl}",
                        scope="resource",
                    )
                )

    if active_targets & {"boot3", "boot4"}:
        add_behaviour_findings(project, active_targets, source_texts, all_files, lambda p: _module_for_path(p, project)[0], _add)
    if "boot4" in active_targets:
        add_boot4_findings(project, target_boot, source_texts, findings, _add)

    # 6. Check modules with unreadable / empty sources (lesson 0.1.3)
    not_enough: list[str] = []
    for m in project.modules:
        if m.packaging != "pom" and m.main_file_count == 0 and m.test_file_count == 0:
            not_enough.append(m.name)

    return ScanResult(
        project=project,
        target_java=target_java,
        target_boot=target_boot,
        target_jakarta=jakarta_flag,
        active_targets=active_targets,
        findings=findings,
        property_report=prop_report,
        not_enough_data_modules=not_enough,
    )


def _run_custom_build_rules(
    project: ProjectModel,
    custom_kinds: dict[str, Rule],
    target_java: int,
    target_boot: str,
    found_flags: list,
    add_fn,
) -> None:
    build_file = project.modules[0].build_file_rel if project.build_tool == "gradle" and project.modules else "pom.xml"

    # J11-009: Default GC changed to G1
    if "default_gc_change" in custom_kinds:
        r = custom_kinds["default_gc_change"]
        has_gc_flag = any(
            re.search(r"-XX:\+Use(?:G1|Parallel|ConcMarkSweep|Z|Shenandoah|Serial)GC", ff.flag)
            for ff in found_flags
        )
        if not has_gc_flag:
            add_fn(Finding(r.id, r.title, r.severity, "(build)", build_file, 1, "No explicit -XX:+Use*GC flag configured", scope="build"))

    # J21-006: Mockito / ByteBuddy dynamic agent warning
    if "mockito_dynamic_agent" in custom_kinds:
        r = custom_kinds["mockito_dynamic_agent"]
        uses_mockito = any("mockito" in d.artifact_id or d.artifact_id == "spring-boot-starter-test" for d in project.all_deps)
        if uses_mockito:
            has_agent_cfg = any(
                "-javaagent" in pl.surefire_arg_line or "EnableDynamicAgentLoading" in pl.surefire_arg_line
                for pl in project.all_plugins
                if pl.artifact_id in ("maven-surefire-plugin", "maven-failsafe-plugin")
            )
            if not has_agent_cfg:
                add_fn(
                    Finding(
                        r.id,
                        r.title,
                        r.severity,
                        "(build)",
                        build_file,
                        1,
                        "Mockito present without -javaagent or -XX:+EnableDynamicAgentLoading in surefire argLine",
                        scope="build",
                    )
                )

    # BLD-001: Compiler release config
    if "compiler_release_config" in custom_kinds:
        r = custom_kinds["compiler_release_config"]
        seen_poms: set[str] = set()
        for pl in project.all_plugins:
            if pl.artifact_id == "maven-compiler-plugin" and pl.pom_rel not in seen_poms:
                seen_poms.add(pl.pom_rel)
                target_mod = "(build)" if pl.pom_rel == "pom.xml" and project.is_multi_module else next(
                    (m.name for m in project.modules if m.build_file_rel == pl.pom_rel), "(build)"
                )
                if (pl.compiler_source or pl.compiler_target) and not pl.compiler_release:
                    add_fn(Finding(r.id, r.title, r.severity, target_mod, pl.pom_rel, pl.line, "<source>/<target> set without <release>", scope="build"))
        if project.build_tool == "maven" and "release" not in project.java_evidence and project.java_evidence:
            add_fn(Finding(r.id, r.title, r.severity, "(build)", "pom.xml", 1, project.java_evidence, scope="build"))

    # BLD-002: Library minimum versions
    if "lib_min_versions" in custom_kinds:
        r = custom_kinds["lib_min_versions"]
        seen_bld2: set[tuple[str, str, str, int]] = set()
        # Check dependencies and plugins
        items: list[tuple[str, str, str, str, int, str]] = [
            (d.pom_rel, d.group_id, d.artifact_id, d.resolved_version, d.line, d.note) for d in project.all_deps
        ] + [
            (pl.pom_rel, pl.group_id, pl.artifact_id, pl.resolved_version, pl.line, "") for pl in project.all_plugins
        ]
        for pom_rel, g, a, ver, ln, note in items:
            if not ver or "${" in ver:
                continue
            for spec in LIB_MIN_VERSIONS:
                if g == spec.group_id and a == spec.artifact_id:
                    req_min = spec.min_java21 if target_java >= 21 else spec.min_java17
                    if version_lt(ver, req_min):
                        k = (pom_rel, g, a, ln)
                        if k in seen_bld2:
                            continue
                        seen_bld2.add(k)
                        target_mod = "(build)" if pom_rel == "pom.xml" and project.is_multi_module else next(
                            (m.name for m in project.modules if m.build_file_rel == pom_rel), "(build)"
                        )
                        add_fn(
                            Finding(
                                r.id,
                                r.title,
                                r.severity,
                                target_mod,
                                pom_rel,
                                ln,
                                f"{spec.display_name} {ver} < {req_min} (min for Java {target_java})" + (f"; {note}, so the Boot upgrade moves it" if note.startswith("managed by the Spring Boot BOM") else ""),
                                scope="build",
                            )
                        )

    # BLD-003: Annotation processors for Jakarta
    if "jakarta_annotation_processors" in custom_kinds:
        r = custom_kinds["jakarta_annotation_processors"]
        for d in project.all_deps:
            if d.group_id == "com.querydsl" and d.artifact_id in ("querydsl-apt", "querydsl-jpa") and d.classifier != "jakarta":
                target_mod = "(build)" if d.pom_rel == "pom.xml" and project.is_multi_module else next(
                    (m.name for m in project.modules if m.build_file_rel == d.pom_rel), "(build)"
                )
                add_fn(Finding(r.id, r.title, r.severity, target_mod, d.pom_rel, d.line, f"{d.group_id}:{d.artifact_id} missing :jakarta classifier", scope="build"))
            if d.group_id == "org.hibernate" and d.artifact_id == "hibernate-jpamodelgen":
                target_mod = "(build)" if d.pom_rel == "pom.xml" and project.is_multi_module else next(
                    (m.name for m in project.modules if m.build_file_rel == d.pom_rel), "(build)"
                )
                add_fn(Finding(r.id, r.title, r.severity, target_mod, d.pom_rel, d.line, "org.hibernate:hibernate-jpamodelgen -> org.hibernate.orm", scope="build"))
        for pl in project.all_plugins:
            for ap_g, ap_a, ap_v, ap_ln in pl.annotation_processors:
                if ap_g == "org.hibernate" and ap_a == "hibernate-jpamodelgen":
                    add_fn(Finding(r.id, r.title, r.severity, "(build)", pl.pom_rel, ap_ln, "org.hibernate:hibernate-jpamodelgen in compiler annotationProcessorPaths", scope="build"))

    # BLD-004: Docker base images
    if "docker_base_image" in custom_kinds:
        r = custom_kinds["docker_base_image"]
        for h in project.runtime_hints:
            if h.kind != "docker":
                continue
            low = h.raw_line.lower()
            is_deprecated_openjdk = "openjdk:" in low
            below_target = bool(h.detected_java and h.detected_java.isdigit() and int(h.detected_java) < target_java)
            if is_deprecated_openjdk or below_target:
                add_fn(Finding(r.id, r.title, r.severity, "(build)", h.file_rel, h.line, h.raw_line, scope="build"))

    # BLD-005: CI Java versions
    if "ci_java_version" in custom_kinds:
        r = custom_kinds["ci_java_version"]
        for h in project.runtime_hints:
            if h.kind in ("github_actions", "jenkins", "gitlab_ci"):
                if h.detected_java and h.detected_java.isdigit() and int(h.detected_java) < target_java:
                    add_fn(Finding(r.id, r.title, r.severity, "(build)", h.file_rel, h.line, h.raw_line, scope="build"))

    # BLD-006: Wrapper versions
    if "wrapper_version" in custom_kinds:
        r = custom_kinds["wrapper_version"]
        if project.maven_wrapper_version and target_boot.startswith(("3", "4")) and version_lt(project.maven_wrapper_version, "3.6.3"):
            add_fn(Finding(r.id, r.title, r.severity, "(build)", ".mvn/wrapper/maven-wrapper.properties", 1, f"Maven wrapper {project.maven_wrapper_version} < 3.6.3", scope="build"))
        if project.gradle_wrapper_version:
            min_gr = "8.14" if target_boot.startswith("4") else "8.5" if target_java >= 21 else ("7.5" if target_boot.startswith("3") else "7.3")
            if version_lt(project.gradle_wrapper_version, min_gr):
                add_fn(Finding(r.id, r.title, r.severity, "(build)", "gradle/wrapper/gradle-wrapper.properties", 1, f"Gradle wrapper {project.gradle_wrapper_version} < {min_gr}", scope="build"))

    # JKT-CONTAINER
    if "servlet_container_jakarta" in custom_kinds:
        r = custom_kinds["servlet_container_jakarta"]
        if "(javax)" in project.container_info or "WAR" in project.container_info:
            add_fn(Finding(r.id, r.title, r.severity, "(build)", project.container_evidence or "pom.xml", 1, project.container_info, scope="build"))

    # SB3-001: Boot 3 requires Java 17+
    if "boot3_java17_baseline" in custom_kinds:
        r = custom_kinds["boot3_java17_baseline"]
        if target_java < 17:
            add_fn(Finding(r.id, r.title, r.severity, "(build)", "pom.xml", 1, f"target_java={target_java} < 17", scope="build"))

    # SB3-002: Not on latest 2.7.x
    if "boot_not_27" in custom_kinds:
        r = custom_kinds["boot_not_27"]
        if project.boot_version and project.boot_version.startswith("2.") and not project.boot_version.startswith("2.7."):
            add_fn(Finding(r.id, r.title, r.severity, "(build)", project.boot_evidence or "pom.xml", 1, f"Spring Boot {project.boot_version} < 2.7.x", scope="build"))

    # SB3-016: Spring Cloud compatibility (verified table added in Phase 3)
    if "spring_cloud_compat" in custom_kinds and project.spring_cloud_version:
        r = custom_kinds["spring_cloud_compat"]
        # Flag any 2020.x / 2021.x (Boot 2.x) train when targeting Boot 3
        if target_boot.startswith("3") and project.spring_cloud_version.startswith(("2020.", "2021.", "Hoxton", "Greenwich")):
            add_fn(
                Finding(
                    r.id,
                    r.title,
                    r.severity,
                    "(build)",
                    project.spring_cloud_evidence or "pom.xml",
                    1,
                    f"Spring Cloud {project.spring_cloud_version} does not support Spring Boot 3.x",
                    scope="build",
                )
            )


def _path_java_home() -> Optional[Path]:
    """The JDK home of the `java` on PATH, from `java -XshowSettings:properties` (follows Windows javapath links)."""
    java = shutil.which("java")
    if not java:
        return None
    _, out, err = run_tool([java, "-XshowSettings:properties", "-version"], cwd=Path.cwd(), timeout=15)
    m = re.search(r"^\s*java\.home = (.+)$", (out or "") + "\n" + (err or ""), re.MULTILINE)
    return Path(m.group(1).strip()) if m else None


def find_jdeps_binary(target_java: int, ctx: "UpgradeContext") -> tuple[Optional[str], str]:
    """`jdeps` from `UPGRADE_JDKS[target]`, else from the JDK of the `java` on PATH, else `jdeps` on PATH."""
    exe = "jdeps.exe" if os.name == "nt" else "jdeps"
    jdk_home = ctx.settings.jdks.get(str(target_java))
    if jdk_home and (jdk_home / "bin" / exe).is_file():
        return str(jdk_home / "bin" / exe), f"JDK {target_java} (UPGRADE_JDKS)"
    home = _path_java_home()
    if home and (home / "bin" / exe).is_file():
        _, out, err = run_tool([str(home / "bin" / exe), "-version"], cwd=Path.cwd(), timeout=10)
        return str(home / "bin" / exe), f"JDK {(out or err).strip()} (the java on PATH)"
    path_jdeps = shutil.which("jdeps")
    if path_jdeps:
        _, out, err = run_tool([path_jdeps, "-version"], cwd=Path.cwd(), timeout=10)
        return path_jdeps, f"JDK {(out or err).strip()}"
    return None, "unavailable"


def run_jdeps_check(
    project: ProjectModel,
    module_name: str,
    target_java: int,
    ctx: "UpgradeContext",
) -> tuple[bool, str, list[tuple[str, str, str]]]:
    """Run `jdeps --jdk-internals` on compiled `target/classes` of matching module(s).

    Returns `(ran_ok, message, [(class_or_pkg, internal_api, replacement)])`.
    """
    mod_filter = validate_module_name(module_name)
    targets = [m for m in project.modules if not mod_filter or m.name == mod_filter or m.rel_folder == mod_filter]
    if not targets:
        return False, f"❌ Module {module_name!r} not found in {project.name}.", []

    classes_dirs: list[tuple[ModuleInfo, Path]] = []
    for m in targets:
        for cand_rel in ("target/classes", "build/classes/java/main"):
            cdir = m.folder / cand_rel
            if cdir.is_dir() and any(cdir.rglob("*.class")):
                classes_dirs.append((m, cdir))
                break

    if not classes_dirs:
        lbl = mod_filter or targets[0].name
        return False, f"ℹ️ No compiled classes in {lbl}/target/classes; run upgrade_verify or build the module first.", []

    jdeps_exe, jdeps_lbl = find_jdeps_binary(target_java, ctx)
    if not jdeps_exe:
        return False, "ℹ️ `jdeps` not found on PATH or UPGRADE_JDKS.", []

    all_entries: list[tuple[str, str, str]] = []
    raw_chunks: list[str] = []

    for mod, cdir in classes_dirs:
        args = [jdeps_exe, "--jdk-internals", "--multi-release", str(target_java), "-q"]
        # Add cached dependency jars from ~/.m2 if available
        cp_jars = []
        for d in mod.dependencies:
            if d.group_id and d.artifact_id and d.resolved_version and "${" not in d.resolved_version:
                jar = ctx.settings.m2_repo.joinpath(*d.group_id.split("."), d.artifact_id, d.resolved_version, f"{d.artifact_id}-{d.resolved_version}.jar")
                if jar.is_file():
                    cp_jars.append(str(jar))
        if cp_jars:
            args.extend(["-cp", os.pathsep.join(cp_jars)])
        args.append(str(cdir))

        code, out, err = run_tool(args, cwd=project.repo_root, timeout=60)
        combined = "\n".join(x for x in (out, err) if x.strip()).strip()
        if combined:
            raw_chunks.append(f"[{mod.name} via {jdeps_lbl}]\n{combined}")
        for ln in combined.splitlines():
            # Format: "   com.acme.Class -> sun.misc.BASE64Encoder   JDK internal API (JDK removed internal API)"
            m_line = re.match(r"^\s*(\S+)\s+->\s+(\S+)\s+(.+)$", ln)
            if m_line and "JDK internal API" in m_line.group(3):
                all_entries.append((m_line.group(1), m_line.group(2), m_line.group(3).strip()))

    return True, "\n\n".join(raw_chunks) or f"ℹ️ No JDK internal API usage reported by {jdeps_lbl}.", all_entries
