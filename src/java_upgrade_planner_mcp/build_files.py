"""
Static Maven (`pom.xml`) and Gradle (`settings.gradle(.kts)`, `build.gradle(.kts)`,
`libs.versions.toml`, `gradle-wrapper.properties`) parsers.

Author: Pawan Gunjkar (pawangunjkar@gmail.com)
Ported from java-incident-triage-mcp.
"""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, Optional

from java_upgrade_planner_mcp.safety import SafetyError, resolve_allowed, walk_allowed

if TYPE_CHECKING:
    from java_upgrade_planner_mcp.context import UpgradeContext

try:
    import tomllib  # type: ignore[attr-defined]
except ImportError:  # Python 3.10 fallback
    tomllib = None

_PROP_RE = re.compile(r"\$\{([^}]+)\}")
_GRADLE_COORD_RE = re.compile(
    r"""(?P<conf>[A-Za-z0-9_]+)\s*\(?\s*(?:platform\s*\(\s*)?['"](?P<g>[A-Za-z0-9_.-]+):(?P<a>[A-Za-z0-9_.-]+)(?::(?P<v>[A-Za-z0-9_.${}-]+)(?::(?P<cls>[A-Za-z0-9_.-]+))?)?['"]"""
)
_GRADLE_DEP_CONF_RE = re.compile(r"(?i)(?:implementation|api|only|processor|compile|runtime|classpath)$")
_GRADLE_GENERIC_COORD_RE = re.compile(
    r"""['"]([A-Za-z0-9_.-]+):([A-Za-z0-9_.-]+):([A-Za-z0-9_.${}-]+)['"]"""
)
_GRADLE_PLUGIN_RE = re.compile(
    r"""\bid\s*\(?\s*['"]([A-Za-z0-9_.-]+)['"]\s*\)?\s*(?:\.\s*)?version\s*\(?\s*['"]([^'"]+)['"]"""
)
_GRADLE_INCLUDE_RE = re.compile(r"""\binclude\s*\(?\s*([^\n\r;]+)\)""")
_GRADLE_STRING_RE = re.compile(r"""['"]([^'"]+)['"]""")


@dataclass(frozen=True)
class DeclaredDependency:
    pom_rel: str
    group_id: str
    artifact_id: str
    version: str
    resolved_version: str
    scope: str = "compile"
    classifier: str = ""
    dep_type: str = "jar"
    section: str = "dependency"  # "dependency" | "dependencyManagement" | "annotationProcessor"
    line: int = 1
    note: str = ""


@dataclass(frozen=True)
class DeclaredPlugin:
    pom_rel: str
    group_id: str
    artifact_id: str
    version: str
    resolved_version: str
    line: int = 1
    compiler_release: str = ""
    compiler_source: str = ""
    compiler_target: str = ""
    compiler_args: tuple[str, ...] = ()
    fail_on_warning: bool = False
    surefire_arg_line: str = ""
    annotation_processors: tuple[tuple[str, str, str, int], ...] = ()  # (g, a, v, line)


@dataclass
class PomData:
    path: Path
    rel_path: str
    group_id: str
    artifact_id: str
    version: str
    packaging: str
    parent_coords: tuple[str, str, str]
    parent_line: int
    props: dict[str, tuple[str, int]]  # key -> (value, line)
    modules: list[tuple[str, str, int]]  # (module_rel, profile_id, line)
    managed_deps: dict[tuple[str, str], tuple[str, str, int]]  # (g,a) -> (version, classifier, line)
    imported_boms: list[tuple[str, str, str, int]]  # (g, a, v, line)
    deps: list[DeclaredDependency]
    plugins: list[DeclaredPlugin]
    source_dir: str = ""
    test_source_dir: str = ""


def _parse_xml_with_lines(path: Path) -> tuple[ET.Element, dict[int, int]]:
    """Parse XML safely (no DTD/ENTITY) and map element `id(el)` to approximate 1-based line number."""
    text = path.read_text(encoding="utf-8", errors="replace")
    if "<!DOCTYPE" in text or "<!ENTITY" in text:
        raise SafetyError(f"❌ Refusing XML file with DTD/ENTITY declaration: {path}")
    root = ET.fromstring(text)
    line_map: dict[int, int] = {}

    # Walk lines in raw text to track opening tags accurately enough for file:line reporting
    tag_positions: list[tuple[str, int]] = []
    for idx, line in enumerate(text.splitlines(), start=1):
        for m in re.finditer(r"<([A-Za-z_][A-Za-z0-9_.:-]*)\b", line):
            tname = m.group(1).split(":", 1)[-1]
            tag_positions.append((tname, idx))

    pos_cursor = 0

    def _assign(el: ET.Element) -> None:
        nonlocal pos_cursor
        short = _strip_ns(el.tag)
        for j in range(pos_cursor, len(tag_positions)):
            if tag_positions[j][0] == short:
                line_map[id(el)] = tag_positions[j][1]
                pos_cursor = j + 1
                break
        for ch in el:
            _assign(ch)

    _assign(root)
    return root, line_map


def _strip_ns(tag: str) -> str:
    return tag.split("}", 1)[-1] if "}" in tag else tag


def _child_text(el: Optional[ET.Element], name: str) -> str:
    if el is None:
        return ""
    for ch in el:
        if _strip_ns(ch.tag) == name:
            return (ch.text or "").strip()
    return ""


def _child_el(el: Optional[ET.Element], name: str) -> Optional[ET.Element]:
    if el is None:
        return None
    for ch in el:
        if _strip_ns(ch.tag) == name:
            return ch
    return None


def _children_named(el: Optional[ET.Element], name: str) -> list[ET.Element]:
    if el is None:
        return []
    return [ch for ch in el if _strip_ns(ch.tag) == name]


def resolve_props(val: str, props: dict[str, str]) -> str:
    cur = val
    for _ in range(6):
        nxt = _PROP_RE.sub(lambda m: props.get(m.group(1), m.group(0)), cur)
        if nxt == cur:
            break
        cur = nxt
    return cur


def load_pom(path: Path, repo_root: Path) -> Optional[PomData]:
    """Parse a single `pom.xml` statically with line numbers."""
    try:
        root, line_map = _parse_xml_with_lines(path)
    except (ET.ParseError, OSError):
        return None

    rel = path.relative_to(repo_root).as_posix()
    parent_el = _child_el(root, "parent")
    pg = _child_text(parent_el, "groupId")
    pa = _child_text(parent_el, "artifactId")
    pv = _child_text(parent_el, "version")
    parent_line = line_map.get(id(parent_el), 1) if parent_el is not None else 1

    g = _child_text(root, "groupId") or pg
    a = _child_text(root, "artifactId")
    v = _child_text(root, "version") or pv
    packaging = _child_text(root, "packaging") or "jar"

    props: dict[str, tuple[str, int]] = {}
    if v:
        props["project.version"] = (v, line_map.get(id(root), 1))
    if g:
        props["project.groupId"] = (g, line_map.get(id(root), 1))
    if pv:
        props["project.parent.version"] = (pv, parent_line)

    props_el = _child_el(root, "properties")
    if props_el is not None:
        for ch in props_el:
            props[_strip_ns(ch.tag)] = ((ch.text or "").strip(), line_map.get(id(ch), 1))

    modules: list[tuple[str, str, int]] = []
    mods_el = _child_el(root, "modules")
    for m_el in _children_named(mods_el, "module"):
        m_txt = (m_el.text or "").strip()
        if m_txt:
            modules.append((m_txt, "", line_map.get(id(m_el), 1)))

    profiles_el = _child_el(root, "profiles")
    for prof in _children_named(profiles_el, "profile"):
        pid = _child_text(prof, "id") or "default"
        pmods = _child_el(prof, "modules")
        for m_el in _children_named(pmods, "module"):
            m_txt = (m_el.text or "").strip()
            if m_txt:
                modules.append((m_txt, pid, line_map.get(id(m_el), 1)))

    def _read_dep_list(
        container: Optional[ET.Element],
        section: str,
    ) -> tuple[list[DeclaredDependency], list[tuple[str, str, str, int]]]:
        items: list[DeclaredDependency] = []
        boms: list[tuple[str, str, str, int]] = []
        if container is None:
            return items, boms
        for dep in _children_named(container, "dependency"):
            dg = _child_text(dep, "groupId")
            da = _child_text(dep, "artifactId")
            dv = _child_text(dep, "version")
            ds = _child_text(dep, "scope") or ("managed" if section == "dependencyManagement" else "compile")
            dc = _child_text(dep, "classifier")
            dt = _child_text(dep, "type") or "jar"
            dline = line_map.get(id(dep), 1)
            if ds == "import" and dt == "pom":
                boms.append((dg, da, dv, dline))
            else:
                items.append(
                    DeclaredDependency(
                        pom_rel=rel,
                        group_id=dg,
                        artifact_id=da,
                        version=dv,
                        resolved_version=dv,
                        scope=ds,
                        classifier=dc,
                        dep_type=dt,
                        section=section,
                        line=dline,
                    )
                )
        return items, boms

    dm_el = _child_el(_child_el(root, "dependencyManagement"), "dependencies")
    dm_items, dm_boms = _read_dep_list(dm_el, "dependencyManagement")
    managed_map = {(d.group_id, d.artifact_id): (d.version, d.classifier, d.line) for d in dm_items if d.version}
    deps_items, _ = _read_dep_list(_child_el(root, "dependencies"), "dependency")

    build_el = _child_el(root, "build")
    src_dir = _child_text(build_el, "sourceDirectory")
    test_src_dir = _child_text(build_el, "testSourceDirectory")

    plugins: list[DeclaredPlugin] = []
    for plug_container in (
        _child_el(build_el, "plugins"),
        _child_el(_child_el(build_el, "pluginManagement"), "plugins"),
    ):
        for pl in _children_named(plug_container, "plugin"):
            pl_g = _child_text(pl, "groupId") or "org.apache.maven.plugins"
            pl_a = _child_text(pl, "artifactId")
            pl_v = _child_text(pl, "version")
            pl_line = line_map.get(id(pl), 1)
            cfg = _child_el(pl, "configuration")
            c_rel = _child_text(cfg, "release")
            c_src = _child_text(cfg, "source")
            c_tgt = _child_text(cfg, "target")
            arg_line = _child_text(cfg, "argLine")
            fow = _child_text(cfg, "failOnWarning").lower() == "true"
            c_args: list[str] = []
            c_args_el = _child_el(cfg, "compilerArgs")
            for arg_el in _children_named(c_args_el, "arg"):
                if (arg_el.text or "").strip():
                    c_args.append((arg_el.text or "").strip())
            c_arg_single = _child_text(cfg, "compilerArgument")
            if c_arg_single:
                c_args.append(c_arg_single)
            aps: list[tuple[str, str, str, int]] = []
            ap_paths = _child_el(cfg, "annotationProcessorPaths")
            for path_el in _children_named(ap_paths, "path"):
                ap_g = _child_text(path_el, "groupId")
                ap_a = _child_text(path_el, "artifactId")
                ap_v = _child_text(path_el, "version")
                aps.append((ap_g, ap_a, ap_v, line_map.get(id(path_el), pl_line)))
            plugins.append(
                DeclaredPlugin(
                    pom_rel=rel,
                    group_id=pl_g,
                    artifact_id=pl_a,
                    version=pl_v,
                    resolved_version=pl_v,
                    line=pl_line,
                    compiler_release=c_rel,
                    compiler_source=c_src,
                    compiler_target=c_tgt,
                    compiler_args=tuple(c_args),
                    fail_on_warning=fow,
                    surefire_arg_line=arg_line,
                    annotation_processors=tuple(aps),
                )
            )

    return PomData(
        path=path,
        rel_path=rel,
        group_id=g,
        artifact_id=a,
        version=v,
        packaging=packaging,
        parent_coords=(pg, pa, pv),
        parent_line=parent_line,
        props=props,
        modules=modules,
        managed_deps=managed_map,
        imported_boms=dm_boms,
        deps=deps_items,
        plugins=plugins,
        source_dir=src_dir,
        test_source_dir=test_src_dir,
    )


def discover_maven_poms(repo_root: Path, ctx: "UpgradeContext") -> list[tuple[Path, str]]:
    """Return ordered `[(pom_path, profile_label), ...]` following root `<modules>` recursively."""
    root_pom = repo_root / "pom.xml"
    if not root_pom.is_file():
        return []

    ordered: list[tuple[Path, str]] = []
    seen: set[Path] = set()

    def _visit(pom_path: Path, profile_label: str) -> None:
        res = pom_path.resolve()
        if res in seen or not res.is_file():
            return
        try:
            resolve_allowed(res, ctx.settings.allowed_roots)
        except SafetyError:
            return
        seen.add(res)
        ordered.append((res, profile_label))
        parsed = load_pom(res, repo_root)
        if not parsed:
            return
        for mod_rel, prof, _ in parsed.modules:
            child_pom = (res.parent / mod_rel / "pom.xml")
            if child_pom.is_file():
                lbl = f"(profile {prof})" if prof else profile_label
                _visit(child_pom, lbl)

    _visit(root_pom, "")
    return ordered


def _load_m2_bom_managed(
    group_id: str,
    artifact_id: str,
    version: str,
    m2_repo: Path,
    depth: int = 0,
) -> tuple[dict[tuple[str, str], str], dict[str, str]]:
    """Best-effort read of an already-cached BOM/parent POM in `~/.m2` (no network)."""
    if depth > 4 or not (group_id and artifact_id and version) or "${" in version:
        return {}, {}
    pom_file = m2_repo.joinpath(*group_id.split("."), artifact_id, version, f"{artifact_id}-{version}.pom")
    if not pom_file.is_file():
        return {}, {}
    try:
        root, _ = _parse_xml_with_lines(pom_file)
    except (ET.ParseError, OSError, SafetyError):
        return {}, {}

    props: dict[str, str] = {}
    managed: dict[tuple[str, str], str] = {}
    parent_el = _child_el(root, "parent")
    if parent_el is not None:
        pg = _child_text(parent_el, "groupId")
        pa = _child_text(parent_el, "artifactId")
        pv = _child_text(parent_el, "version")
        p_man, p_props = _load_m2_bom_managed(pg, pa, pv, m2_repo, depth + 1)
        props.update(p_props)
        managed.update(p_man)

    props_el = _child_el(root, "properties")
    if props_el is not None:
        for ch in props_el:
            props[_strip_ns(ch.tag)] = (ch.text or "").strip()

    dm_el = _child_el(_child_el(root, "dependencyManagement"), "dependencies")
    for dep in _children_named(dm_el, "dependency"):
        dg = _child_text(dep, "groupId")
        da = _child_text(dep, "artifactId")
        dv = resolve_props(_child_text(dep, "version"), props)
        ds = _child_text(dep, "scope")
        dt = _child_text(dep, "type")
        if ds == "import" and dt == "pom":
            b_man, _ = _load_m2_bom_managed(dg, da, dv, m2_repo, depth + 1)
            for k, v in b_man.items():
                managed.setdefault(k, v)
        elif dg and da and dv:
            managed[(dg, da)] = dv

    return managed, props


def find_uncached_poms(pom: PomData, by_coords: dict[tuple[str, str], PomData], props: dict[str, str], m2_repo: Path) -> list[str]:
    """Return parent POMs and BOMs of `pom` that are not in `~/.m2`, so the versions they set are unknown."""
    pending = [pom.parent_coords] + [(g, a, v) for g, a, v, _ in pom.imported_boms]
    missing: list[str] = []
    for _ in range(20):
        if not pending:
            break
        g, a, raw_v = pending.pop(0)
        v = resolve_props(raw_v, props)
        if not (g and a and v) or (g, a) in by_coords:
            continue
        pom_file = m2_repo.joinpath(*g.split("."), a, v, f"{a}-{v}.pom")
        if "${" in v or not pom_file.is_file():
            missing.append(f"{g}:{a}:{v}")
            continue
        try:
            root, _ = _parse_xml_with_lines(pom_file)
        except (ET.ParseError, OSError, SafetyError):
            missing.append(f"{g}:{a}:{v}")
            continue
        parent_el = _child_el(root, "parent")
        if parent_el is not None:
            pending.append(tuple(_child_text(parent_el, k) for k in ("groupId", "artifactId", "version")))
    return missing


def resolve_pom_lineage(
    pom: PomData,
    by_coords: dict[tuple[str, str], PomData],
    by_path: dict[Path, PomData],
    m2_repo: Path,
) -> tuple[dict[str, str], dict[tuple[str, str], str], list[DeclaredDependency], list[DeclaredPlugin]]:
    """Resolve properties, managed deps (including cached ~/.m2 parent/BOMs), deps, and plugins for `pom`."""
    lineage: list[PomData] = [pom]
    cur = pom
    for _ in range(6):
        pg, pa, _ = cur.parent_coords
        nxt: Optional[PomData] = None
        if pg and pa and (pg, pa) in by_coords and by_coords[(pg, pa)] not in lineage:
            nxt = by_coords[(pg, pa)]
        else:
            cand_parent = (cur.path.parent.parent / "pom.xml").resolve()
            if cand_parent in by_path and by_path[cand_parent] not in lineage:
                p_info = by_path[cand_parent]
                if (p_info.group_id, p_info.artifact_id) == (pg, pa):
                    nxt = p_info
        if nxt is None:
            break
        lineage.append(nxt)
        cur = nxt

    merged_props: dict[str, str] = {}
    merged_managed: dict[tuple[str, str], str] = {}

    # Seed from top-most external parent if cached in ~/.m2 (e.g. spring-boot-starter-parent)
    top_pg, top_pa, top_pv = lineage[-1].parent_coords
    if top_pg and top_pa and top_pv:
        ext_man, ext_props = _load_m2_bom_managed(top_pg, top_pa, top_pv, m2_repo)
        merged_props.update(ext_props)
        merged_managed.update(ext_man)

    for ancestor in reversed(lineage):
        for k, (val, _) in ancestor.props.items():
            merged_props[k] = resolve_props(val, merged_props)
        for bg, ba, bv, _ in ancestor.imported_boms:
            rbv = resolve_props(bv, merged_props)
            b_man, _ = _load_m2_bom_managed(bg, ba, rbv, m2_repo)
            for k, v in b_man.items():
                merged_managed.setdefault(k, v)
        for (dg, da), (dv, _, _) in ancestor.managed_deps.items():
            merged_managed[(dg, da)] = resolve_props(dv, merged_props)

    if pom.version:
        merged_props["project.version"] = resolve_props(pom.version, merged_props)
    if pom.group_id:
        merged_props["project.groupId"] = resolve_props(pom.group_id, merged_props)

    resolved_deps: list[DeclaredDependency] = []
    for d in pom.deps:
        raw_v = resolve_props(d.version, merged_props) if d.version else ""
        res_v = raw_v or merged_managed.get((d.group_id, d.artifact_id), "")
        note = "managed" if (not raw_v and res_v) else ""
        resolved_deps.append(
            DeclaredDependency(
                pom_rel=d.pom_rel,
                group_id=d.group_id,
                artifact_id=d.artifact_id,
                version=d.version,
                resolved_version=res_v,
                scope=d.scope,
                classifier=d.classifier,
                dep_type=d.dep_type,
                section=d.section,
                line=d.line,
                note=note,
            )
        )

    resolved_plugins: list[DeclaredPlugin] = []
    for pl in pom.plugins:
        rv = resolve_props(pl.version, merged_props) if pl.version else ""
        resolved_plugins.append(
            DeclaredPlugin(
                pom_rel=pl.pom_rel,
                group_id=pl.group_id,
                artifact_id=pl.artifact_id,
                version=pl.version,
                resolved_version=rv,
                line=pl.line,
                compiler_release=resolve_props(pl.compiler_release, merged_props),
                compiler_source=resolve_props(pl.compiler_source, merged_props),
                compiler_target=resolve_props(pl.compiler_target, merged_props),
                compiler_args=pl.compiler_args,
                fail_on_warning=pl.fail_on_warning,
                surefire_arg_line=resolve_props(pl.surefire_arg_line, merged_props),
                annotation_processors=tuple(
                    (g, a, resolve_props(v, merged_props), ln) for g, a, v, ln in pl.annotation_processors
                ),
            )
        )

    return merged_props, merged_managed, resolved_deps, resolved_plugins


# ============================================================
# Gradle static reading
# ============================================================

def _parse_toml_simple(text: str) -> dict[str, Any]:
    """Minimal fallback parser for `gradle/libs.versions.toml` when running on Python 3.10 without tomli."""
    if tomllib is not None:
        return tomllib.loads(text)
    data: dict[str, dict[str, Any]] = {}
    section = ""
    for raw in text.splitlines():
        s = raw.split("#", 1)[0].strip()
        if not s:
            continue
        if s.startswith("[") and s.endswith("]"):
            section = s[1:-1].strip()
            data.setdefault(section, {})
            continue
        if "=" in s and section:
            k, v = s.split("=", 1)
            k = k.strip().strip('"').strip("'")
            v = v.strip()
            if v.startswith("{") and v.endswith("}"):
                inner: dict[str, str] = {}
                for part in v[1:-1].split(","):
                    if "=" in part:
                        ik, iv = part.split("=", 1)
                        inner[ik.strip()] = iv.strip().strip('"').strip("'")
                data[section][k] = inner
            else:
                data[section][k] = v.strip('"').strip("'")
    return data


@dataclass
class GradleBuildInfo:
    modules: list[tuple[str, Path]]  # (module_name, folder)
    plugins: list[tuple[str, str, str, int]]  # (rel_file, id, version, line)
    deps: list[DeclaredDependency]
    java_level: str = ""
    java_evidence: str = ""
    boot_version: str = ""
    boot_evidence: str = ""
    cloud_version: str = ""
    cloud_evidence: str = ""
    wrapper_version: str = ""
    wrapper_evidence: str = ""
    has_junit5: bool = False
    has_junit4: bool = False
    has_testng: bool = False
    has_spock: bool = False


def _normalize_java_num(raw: str) -> str:
    s = raw.strip().strip('"').strip("'")
    if s.startswith("JavaVersion.VERSION_"):
        tail = s[len("JavaVersion.VERSION_") :]
        if tail.startswith("1_"):
            return tail[2:]
        return tail
    if s == "1.8":
        return "8"
    return s


def read_static_gradle(repo_root: Path, ctx: "UpgradeContext") -> GradleBuildInfo:
    """Read `settings.gradle(.kts)`, `build.gradle(.kts)`, `libs.versions.toml`, and `gradle-wrapper.properties`."""
    all_files, _ = walk_allowed(repo_root, ctx.settings.allowed_roots, include_build_dirs=False)
    by_rel = {p.relative_to(repo_root).as_posix(): p for p in all_files}

    modules: list[tuple[str, Path]] = []
    for sname in ("settings.gradle.kts", "settings.gradle"):
        sp = by_rel.get(sname)
        if sp:
            text = sp.read_text(encoding="utf-8", errors="replace")
            for m in _GRADLE_INCLUDE_RE.finditer(text):
                for s in _GRADLE_STRING_RE.findall(m.group(1)):
                    mod_rel = s.lstrip(":").replace(":", "/")
                    if mod_rel and (repo_root / mod_rel).is_dir():
                        modules.append((mod_rel, repo_root / mod_rel))
            break
    if not modules:
        modules.append((repo_root.name, repo_root))

    plugins: list[tuple[str, str, str, int]] = []
    deps: list[DeclaredDependency] = []
    java_level = ""
    java_evidence = ""
    boot_version = ""
    boot_evidence = ""
    cloud_version = ""
    cloud_evidence = ""
    wrapper_version = ""
    wrapper_evidence = ""
    has_junit5 = has_junit4 = has_testng = has_spock = False

    # 1. Version catalog
    toml_path = by_rel.get("gradle/libs.versions.toml")
    if toml_path:
        try:
            toml_data = _parse_toml_simple(toml_path.read_text(encoding="utf-8", errors="replace"))
        except Exception:
            toml_data = {}
        versions = toml_data.get("versions", {}) if isinstance(toml_data.get("versions"), dict) else {}
        libs = toml_data.get("libraries", {}) if isinstance(toml_data.get("libraries"), dict) else {}
        t_plugins = toml_data.get("plugins", {}) if isinstance(toml_data.get("plugins"), dict) else {}
        for _, spec in libs.items():
            g = a = v = ""
            if isinstance(spec, str) and ":" in spec:
                pts = spec.split(":")
                g, a = pts[0], pts[1]
                v = pts[2] if len(pts) > 2 else ""
            elif isinstance(spec, dict):
                mod = str(spec.get("module") or "")
                if ":" in mod:
                    g, a = mod.split(":", 1)
                else:
                    g = str(spec.get("group") or "")
                    a = str(spec.get("name") or "")
                ver_obj = spec.get("version")
                if isinstance(ver_obj, dict):
                    v = str(versions.get(str(ver_obj.get("ref") or ""), ""))
                elif ver_obj is not None:
                    v = str(ver_obj)
                elif "version.ref" in spec:
                    v = str(versions.get(str(spec["version.ref"]), ""))
            if g and a:
                deps.append(
                    DeclaredDependency(
                        pom_rel="gradle/libs.versions.toml",
                        group_id=g,
                        artifact_id=a,
                        version=v,
                        resolved_version=v,
                        line=1,
                    )
                )
        for _, pspec in t_plugins.items():
            pid = pv = ""
            if isinstance(pspec, str) and ":" in pspec:
                pid, pv = pspec.split(":", 1)
            elif isinstance(pspec, dict):
                pid = str(pspec.get("id") or "")
                ver_obj = pspec.get("version")
                if isinstance(ver_obj, dict):
                    pv = str(versions.get(str(ver_obj.get("ref") or ""), ""))
                elif ver_obj is not None:
                    pv = str(ver_obj)
                elif "version.ref" in pspec:
                    pv = str(versions.get(str(pspec["version.ref"]), ""))
            if pid:
                plugins.append(("gradle/libs.versions.toml", pid, pv, 1))
                if pid == "org.springframework.boot" and pv and not boot_version:
                    boot_version = pv
                    boot_evidence = "gradle/libs.versions.toml"

    # 2. gradle-wrapper.properties
    wp = by_rel.get("gradle/wrapper/gradle-wrapper.properties")
    if wp:
        for idx, line in enumerate(wp.read_text(encoding="utf-8", errors="replace").splitlines(), start=1):
            if "distributionUrl" in line:
                wm = re.search(r"gradle-([0-9]+\.[0-9]+(?:\.[0-9]+)?)-", line)
                if wm:
                    wrapper_version = wm.group(1)
                    wrapper_evidence = f"gradle/wrapper/gradle-wrapper.properties:{idx}"

    # 3. build.gradle / build.gradle.kts
    for rel, p in sorted(by_rel.items()):
        if p.name not in ("build.gradle", "build.gradle.kts"):
            continue
        lines = p.read_text(encoding="utf-8", errors="replace").splitlines()
        for idx, line in enumerate(lines, start=1):
            for pm in _GRADLE_PLUGIN_RE.finditer(line):
                pid, pv = pm.group(1), pm.group(2)
                plugins.append((rel, pid, pv, idx))
                if pid == "org.springframework.boot" and not boot_version:
                    boot_version = pv
                    boot_evidence = f"{rel}:{idx}"

            if not java_level:
                jm = (
                    re.search(r"JavaLanguageVersion\.of\(\s*['\"]?(\d+)['\"]?\s*\)", line)
                    or re.search(r"jvmToolchain\(\s*(\d+)\s*\)", line)
                    or re.search(r"sourceCompatibility\s*=\s*([^\s;]+)", line)
                )
                if jm:
                    java_level = _normalize_java_num(jm.group(1))
                    java_evidence = f"{rel}:{idx}"

            if "useJUnitPlatform" in line:
                has_junit5 = True
            if "useTestNG" in line:
                has_testng = True

            matched_coord = False
            for cm in _GRADLE_COORD_RE.finditer(line):
                conf = cm.group("conf")
                g, a, v = cm.group("g"), cm.group("a"), cm.group("v") or ""
                # Without a version (BOM-managed) only a real dependency configuration counts.
                if not v and not _GRADLE_DEP_CONF_RE.search(conf):
                    continue
                matched_coord = True
                cls = cm.group("cls") or ""
                scope = "test" if "test" in conf.lower() else "compile"
                deps.append(
                    DeclaredDependency(
                        pom_rel=rel,
                        group_id=g,
                        artifact_id=a,
                        version=v,
                        resolved_version=v,
                        scope=scope,
                        classifier=cls,
                        line=idx,
                    )
                )
                if g == "org.springframework.cloud" and a == "spring-cloud-dependencies" and not cloud_version:
                    cloud_version = v
                    cloud_evidence = f"{rel}:{idx}"
                if g == "org.junit.jupiter" or a.startswith("junit-jupiter"):
                    has_junit5 = True
                elif g == "junit" and a == "junit":
                    has_junit4 = True
                elif g == "org.testng":
                    has_testng = True
                elif g == "org.spockframework":
                    has_spock = True

            if not matched_coord:
                for gm in _GRADLE_GENERIC_COORD_RE.finditer(line):
                    g, a, v = gm.group(1), gm.group(2), gm.group(3)
                    deps.append(
                        DeclaredDependency(
                            pom_rel=rel,
                            group_id=g,
                            artifact_id=a,
                            version=v,
                            resolved_version=v,
                            line=idx,
                        )
                    )

    return GradleBuildInfo(
        modules=modules,
        plugins=plugins,
        deps=deps,
        java_level=java_level,
        java_evidence=java_evidence,
        boot_version=boot_version,
        boot_evidence=boot_evidence,
        cloud_version=cloud_version,
        cloud_evidence=cloud_evidence,
        wrapper_version=wrapper_version,
        wrapper_evidence=wrapper_evidence,
        has_junit5=has_junit5,
        has_junit4=has_junit4,
        has_testng=has_testng,
        has_spock=has_spock,
    )
