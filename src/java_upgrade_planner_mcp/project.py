"""
Repository project model: modules, dependency graph, current Java/Boot/Cloud/container/test versions,
runtime hints (Dockerfile, CI, wrappers), and source/resource/generated file inventory.

Author: Pawan Gunjkar (pawangunjkar@gmail.com)
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Optional

from java_upgrade_planner_mcp.build_files import (
    DeclaredDependency,
    DeclaredPlugin,
    PomData,
    discover_maven_poms,
    find_uncached_poms,
    load_pom,
    read_static_gradle,
    resolve_pom_lineage,
    resolve_props,
)
from java_upgrade_planner_mcp.safety import SafetyError, resolve_allowed, walk_allowed

if TYPE_CHECKING:
    from java_upgrade_planner_mcp.context import UpgradeContext

_SRC_EXTS = frozenset({".java", ".kt", ".groovy", ".scala"})
_RES_EXTS = frozenset({".properties", ".yml", ".yaml", ".xml"})
_BUILD_NAMES = frozenset({"pom.xml", "build.gradle", "build.gradle.kts", "settings.gradle", "settings.gradle.kts", "libs.versions.toml", "gradle-wrapper.properties", "maven-wrapper.properties"})


@dataclass(frozen=True)
class RuntimeHint:
    kind: str  # "docker" | "github_actions" | "jenkins" | "gitlab_ci" | "jdk_file" | "jvm_config" | "wrapper"
    file_rel: str
    line: int
    summary: str
    detected_java: str = ""
    raw_line: str = ""


@dataclass
class ModuleInfo:
    name: str
    artifact_id: str
    group_id: str
    version: str
    packaging: str
    folder: Path
    rel_folder: str
    build_file_rel: str
    parent_coords: tuple[str, str, str] = ("", "", "")
    profile: str = ""
    java_level: str = ""
    java_evidence: str = ""
    dependencies: list[DeclaredDependency] = field(default_factory=list)
    plugins: list[DeclaredPlugin] = field(default_factory=list)
    props: dict[str, str] = field(default_factory=dict)
    props_lines: dict[str, tuple[str, int]] = field(default_factory=dict)
    source_roots: tuple[Path, ...] = ()
    test_roots: tuple[Path, ...] = ()
    main_file_count: int = 0
    test_file_count: int = 0
    has_werror: bool = False


@dataclass
class ScanCounts:
    source_files: int = 0
    resource_files: int = 0
    build_files: int = 0
    skipped_generated_files: int = 0


@dataclass
class ProjectModel:
    repo_root: Path
    name: str
    build_tool: str  # "maven" | "gradle" | "unknown"
    modules: list[ModuleInfo] = field(default_factory=list)
    module_graph: dict[str, tuple[str, ...]] = field(default_factory=dict)
    java_version: str = ""
    java_evidence: str = ""
    java_conflicts: list[str] = field(default_factory=list)
    boot_version: str = ""
    boot_evidence: str = ""
    spring_cloud_version: str = ""
    spring_cloud_evidence: str = ""
    container_info: str = ""
    container_evidence: str = ""
    test_stack: str = ""
    surefire_version: str = ""
    failsafe_version: str = ""
    maven_wrapper_version: str = ""
    gradle_wrapper_version: str = ""
    runtime_hints: list[RuntimeHint] = field(default_factory=list)
    scan_counts: ScanCounts = field(default_factory=ScanCounts)
    all_deps: list[DeclaredDependency] = field(default_factory=list)
    all_plugins: list[DeclaredPlugin] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    unchecked: list[str] = field(default_factory=list)  # what the scan could not look at, and how to fix it

    @property
    def is_multi_module(self) -> bool:
        return len(self.modules) > 1


def _normalize_java(raw: str) -> str:
    s = (raw or "").strip()
    if s == "1.8":
        return "8"
    if s.startswith("1.") and len(s) > 2 and s[2:].isdigit():
        return s[2:]
    return s


def _count_source_files(roots: tuple[Path, ...]) -> int:
    total = 0
    for r in roots:
        if not r.is_dir():
            continue
        for _, _, fnames in os.walk(r, followlinks=False):
            for fn in fnames:
                if Path(fn).suffix.lower() in _SRC_EXTS:
                    total += 1
    return total


def _collect_runtime_hints(repo_root: Path, all_files: list[Path]) -> tuple[list[RuntimeHint], str]:
    """Extract runtime JDK hints from Dockerfiles, CI workflows, dotfiles, and Maven wrapper."""
    hints: list[RuntimeHint] = []
    maven_wrapper_ver = ""

    for p in all_files:
        rel = p.relative_to(repo_root).as_posix()
        name = p.name
        low = name.lower()

        if low.startswith("dockerfile"):
            lines = p.read_text(encoding="utf-8", errors="replace").splitlines()
            for idx, ln in enumerate(lines, start=1):
                m = re.match(r"^\s*FROM\s+([^\s]+)", ln, re.IGNORECASE)
                if m:
                    img = m.group(1)
                    jm = re.search(r":(\d+)(?:\b|[-_.])", img)
                    jver = jm.group(1) if jm else ""
                    hints.append(RuntimeHint("docker", rel, idx, f"Docker {img}", detected_java=jver, raw_line=ln.strip()))

        elif rel.startswith(".github/workflows/") and low.endswith((".yml", ".yaml")):
            lines = p.read_text(encoding="utf-8", errors="replace").splitlines()
            for idx, ln in enumerate(lines, start=1):
                m = re.search(r"java-version\s*:\s*['\"]?(\d+(?:\.\d+)?)['\"]?", ln)
                if m:
                    jv = _normalize_java(m.group(1))
                    hints.append(RuntimeHint("github_actions", rel, idx, f"CI java-version {jv}", detected_java=jv, raw_line=ln.strip()))

        elif name == "Jenkinsfile":
            lines = p.read_text(encoding="utf-8", errors="replace").splitlines()
            for idx, ln in enumerate(lines, start=1):
                m = re.search(r"\bjdk\b\s*['\"]([^'\"]+)['\"]", ln)
                if m:
                    raw_j = m.group(1)
                    jm = re.search(r"(\d+)", raw_j)
                    jv = jm.group(1) if jm else ""
                    hints.append(RuntimeHint("jenkins", rel, idx, f"Jenkins jdk {raw_j}", detected_java=jv, raw_line=ln.strip()))

        elif name == ".gitlab-ci.yml":
            lines = p.read_text(encoding="utf-8", errors="replace").splitlines()
            for idx, ln in enumerate(lines, start=1):
                m = re.search(r"^\s*image\s*:\s*['\"]?([^\s'\"]+)['\"]?", ln)
                if m and any(tok in m.group(1).lower() for tok in ("java", "jdk", "openjdk", "temurin", "maven", "gradle")):
                    img = m.group(1)
                    jm = re.search(r":(\d+)", img)
                    hints.append(RuntimeHint("gitlab_ci", rel, idx, f"GitLab CI image {img}", detected_java=(jm.group(1) if jm else ""), raw_line=ln.strip()))

        elif name in (".java-version", ".sdkmanrc", ".tool-versions"):
            lines = p.read_text(encoding="utf-8", errors="replace").splitlines()
            for idx, ln in enumerate(lines, start=1):
                s = ln.strip()
                if not s or s.startswith("#"):
                    continue
                if name == ".java-version":
                    jv = _normalize_java(s.split(".", 1)[0] if s.startswith(("11.", "17.", "21.")) else s)
                    hints.append(RuntimeHint("jdk_file", rel, idx, f"{name}: {s}", detected_java=jv, raw_line=s))
                    break
                if name == ".sdkmanrc" and s.startswith("java="):
                    val = s.split("=", 1)[1].strip()
                    jm = re.match(r"(\d+)", val)
                    hints.append(RuntimeHint("jdk_file", rel, idx, f".sdkmanrc {val}", detected_java=(jm.group(1) if jm else ""), raw_line=s))
                if name == ".tool-versions" and s.startswith("java "):
                    val = s.split(None, 1)[1].strip()
                    jm = re.search(r"(\d+)", val)
                    hints.append(RuntimeHint("jdk_file", rel, idx, f".tool-versions {val}", detected_java=(jm.group(1) if jm else ""), raw_line=s))

        elif rel == ".mvn/jvm.config":
            txt = p.read_text(encoding="utf-8", errors="replace").strip()
            if txt:
                hints.append(RuntimeHint("jvm_config", rel, 1, ".mvn/jvm.config present", raw_line=txt))

        elif rel == ".mvn/wrapper/maven-wrapper.properties":
            lines = p.read_text(encoding="utf-8", errors="replace").splitlines()
            for idx, ln in enumerate(lines, start=1):
                if "distributionUrl" in ln:
                    mm = re.search(r"apache-maven-([0-9]+\.[0-9]+(?:\.[0-9]+)?)", ln)
                    if mm:
                        maven_wrapper_ver = mm.group(1)
                        hints.append(RuntimeHint("wrapper", rel, idx, f"Maven wrapper {maven_wrapper_ver}", raw_line=ln.strip()))

    return hints, maven_wrapper_ver


def _detect_container(
    deps: list[DeclaredDependency], modules: list[ModuleInfo], hints: list[RuntimeHint], boot_version: str = ""
) -> tuple[str, str]:
    has_war = any(m.packaging == "war" for m in modules)
    art_set = {d.artifact_id: d for d in deps}

    if has_war:
        for h in hints:
            if h.kind == "docker" and any(srv in h.summary.lower() for srv in ("tomcat", "jetty", "wildfly", "payara", "tomee", "liberty")):
                return f"WAR ({h.summary})", f"{h.file_rel}:{h.line}"
        return "WAR (external servlet container)", next((m.build_file_rel for m in modules if m.packaging == "war"), "pom.xml")

    if "spring-boot-starter-jetty" in art_set:
        d = art_set["spring-boot-starter-jetty"]
        return "embedded Jetty", f"{d.pom_rel}:{d.line}"
    if "spring-boot-starter-undertow" in art_set:
        d = art_set["spring-boot-starter-undertow"]
        return "embedded Undertow", f"{d.pom_rel}:{d.line}"
    if "spring-boot-starter-web" in art_set or "spring-boot-starter-tomcat" in art_set:
        d = art_set.get("spring-boot-starter-tomcat") or art_set["spring-boot-starter-web"]
        ver = ""
        for td in deps:
            if td.artifact_id == "tomcat-embed-core" and td.resolved_version:
                ver = td.resolved_version
                break
        if ver.startswith("9."):
            return f"embedded Tomcat {ver} (javax)", f"{d.pom_rel}:{d.line}"
        if ver.startswith(("10.", "11.")):
            return f"embedded Tomcat {ver} (jakarta)", f"{d.pom_rel}:{d.line}"
        if boot_version.startswith(("2.", "3.", "4.")):
            # Boot 2 always brings a javax Tomcat, Boot 3 and 4 a jakarta one
            ns = "javax" if boot_version.startswith("2.") else "jakarta"
            return f"embedded Tomcat ({ns}), from Spring Boot {boot_version}", f"{d.pom_rel}:{d.line}"
        return "embedded Tomcat (via spring-boot-starter-web)", f"{d.pom_rel}:{d.line}"
    if "spring-boot-starter-webflux" in art_set:
        d = art_set["spring-boot-starter-webflux"]
        return "embedded Netty (WebFlux)", f"{d.pom_rel}:{d.line}"
    return "none detected", ""


def _detect_test_stack(
    deps: list[DeclaredDependency],
    plugins: list[DeclaredPlugin],
    modules: list[ModuleInfo],
    gradle_flags: tuple[bool, bool, bool, bool] = (False, False, False, False),
) -> tuple[str, str, str]:
    g_j5, g_j4, g_tn, g_sp = gradle_flags
    parts: list[str] = []
    art_map = {d.artifact_id: d for d in deps}

    if g_j5 or any(a.startswith("junit-jupiter") or a == "spring-boot-starter-test" for a in art_map):
        parts.append("JUnit 5")
    if g_j4 or "junit" in art_map:
        parts.append("JUnit 4")
    if g_tn or "testng" in art_map:
        parts.append("TestNG")
    if g_sp or any(a.startswith("spock-") for a in art_map):
        parts.append("Spock")

    mockito_ver = ""
    for d in deps:
        if d.artifact_id in ("mockito-core", "mockito-junit-jupiter", "mockito-inline") and d.resolved_version:
            mockito_ver = d.resolved_version
            break
    if mockito_ver:
        parts.append(f"Mockito {mockito_ver}")
    elif any(d.artifact_id.startswith("mockito-") or d.artifact_id == "spring-boot-starter-test" for d in deps):
        parts.append("Mockito")

    surefire_ver = ""
    failsafe_ver = ""
    for pl in plugins:
        if pl.artifact_id == "maven-surefire-plugin" and pl.resolved_version and not surefire_ver:
            surefire_ver = pl.resolved_version
        elif pl.artifact_id == "maven-failsafe-plugin" and pl.resolved_version and not failsafe_ver:
            failsafe_ver = pl.resolved_version

    total_tests = sum(m.test_file_count for m in modules)
    label = ", ".join(parts) if parts else "none declared"
    label += f"; {total_tests} test {'file' if total_tests == 1 else 'files'}"
    return label, surefire_ver, failsafe_ver


def _count_repository_scope(repo_root: Path, allowed_roots: tuple[Path, ...]) -> ScanCounts:
    """Count source/resource/build files and skipped generated/build files separately (lesson 0.1.5)."""
    all_inc, _ = walk_allowed(repo_root, allowed_roots, include_build_dirs=True)
    src_cnt = res_cnt = bld_cnt = gen_cnt = 0
    for p in all_inc:
        rel_posix = "/" + p.relative_to(repo_root).as_posix()
        in_build_out = (
            "/target/" in rel_posix
            or "/build/" in rel_posix
            or "/out/" in rel_posix
        )
        if in_build_out:
            if p.suffix.lower() in _SRC_EXTS or "/generated-sources/" in rel_posix or "/generated/" in rel_posix:
                gen_cnt += 1
            continue
        suf = p.suffix.lower()
        if p.name in _BUILD_NAMES or suf in (".gradle", ".kts"):
            bld_cnt += 1
        elif suf in _SRC_EXTS:
            src_cnt += 1
        elif suf in _RES_EXTS or "/META-INF/services/" in rel_posix or p.name == "spring.factories" or p.name.endswith(".imports"):
            res_cnt += 1
    return ScanCounts(source_files=src_cnt, resource_files=res_cnt, build_files=bld_cnt, skipped_generated_files=gen_cnt)


def inspect_project(repo_path: str | Path, ctx: "UpgradeContext") -> ProjectModel:
    """Build a complete static `ProjectModel` for a Maven or Gradle repository."""
    repo_root = resolve_allowed(repo_path, ctx.settings.allowed_roots)
    if not repo_root.is_dir():
        raise SafetyError(f"❌ Repository path is not a directory: {repo_root}")

    all_files, _ = walk_allowed(repo_root, ctx.settings.allowed_roots, include_build_dirs=False)
    runtime_hints, maven_wrapper_ver = _collect_runtime_hints(repo_root, all_files)
    counts = _count_repository_scope(repo_root, ctx.settings.allowed_roots)

    root_pom = repo_root / "pom.xml"
    has_gradle = any((repo_root / g).is_file() for g in ("build.gradle", "build.gradle.kts", "settings.gradle", "settings.gradle.kts"))

    if root_pom.is_file():
        return _inspect_maven_project(repo_root, ctx, runtime_hints, maven_wrapper_ver, counts)
    if has_gradle:
        return _inspect_gradle_project(repo_root, ctx, runtime_hints, counts)

    return ProjectModel(
        repo_root=repo_root,
        name=repo_root.name,
        build_tool="unknown",
        runtime_hints=runtime_hints,
        scan_counts=counts,
        notes=["No pom.xml or build.gradle(.kts) found at repository root."],
    )


def _inspect_maven_project(
    repo_root: Path,
    ctx: "UpgradeContext",
    runtime_hints: list[RuntimeHint],
    maven_wrapper_ver: str,
    counts: ScanCounts,
) -> ProjectModel:
    pom_entries = discover_maven_poms(repo_root, ctx)
    loaded: list[tuple[PomData, str]] = []
    by_coords: dict[tuple[str, str], PomData] = {}
    by_path: dict[Path, PomData] = {}

    for pp, prof_label in pom_entries:
        pdata = load_pom(pp, repo_root)
        if pdata:
            loaded.append((pdata, prof_label))
            by_path[pdata.path.resolve()] = pdata
            if pdata.group_id and pdata.artifact_id:
                by_coords[(pdata.group_id, pdata.artifact_id)] = pdata

    modules: list[ModuleInfo] = []
    all_deps: list[DeclaredDependency] = []
    all_plugins: list[DeclaredPlugin] = []
    java_levels_seen: list[tuple[str, str, str]] = []  # (mod_name, level, evidence)
    uncached: list[str] = []
    boot_version = ""
    boot_evidence = ""
    cloud_version = ""
    cloud_evidence = ""

    for pdata, prof_label in loaded:
        m_props, m_managed, r_deps, r_plugins = resolve_pom_lineage(
            pdata, by_coords, by_path, ctx.settings.m2_repo
        )
        uncached.extend(c for c in find_uncached_poms(pdata, by_coords, m_props, ctx.settings.m2_repo) if c not in uncached)

        mod_dir = pdata.path.parent
        rel_dir = "." if mod_dir == repo_root else mod_dir.relative_to(repo_root).as_posix()
        mod_name = pdata.artifact_id or rel_dir

        # Determine source and test roots
        s_roots: list[Path] = []
        t_roots: list[Path] = []
        if pdata.source_dir:
            cand = (mod_dir / resolve_props(pdata.source_dir, m_props)).resolve()
            if cand.is_dir():
                s_roots.append(cand)
        for sub in ("src/main/java", "src/main/kotlin", "src/main/groovy", "src/main/scala"):
            cand = mod_dir / sub
            if cand.is_dir() and cand not in s_roots:
                s_roots.append(cand)
        if pdata.test_source_dir:
            cand = (mod_dir / resolve_props(pdata.test_source_dir, m_props)).resolve()
            if cand.is_dir():
                t_roots.append(cand)
        for sub in ("src/test/java", "src/test/kotlin", "src/test/groovy", "src/test/scala"):
            cand = mod_dir / sub
            if cand.is_dir() and cand not in t_roots:
                t_roots.append(cand)

        # Java level per module
        j_lvl = ""
        j_ev = ""
        has_werror = False
        for pl in r_plugins:
            if pl.artifact_id == "maven-compiler-plugin":
                if pl.fail_on_warning or any("-Werror" in a for a in pl.compiler_args):
                    has_werror = True
                if pl.compiler_release:
                    j_lvl = _normalize_java(pl.compiler_release)
                    j_ev = f"maven-compiler-plugin <release>={pl.compiler_release} ({pl.pom_rel}:{pl.line})"
                elif pl.compiler_target or pl.compiler_source:
                    raw_v = pl.compiler_target or pl.compiler_source
                    j_lvl = _normalize_java(raw_v)
                    j_ev = f"maven-compiler-plugin <source/target>={raw_v} ({pl.pom_rel}:{pl.line})"

        if not j_lvl:
            for pk in ("maven.compiler.release", "java.version", "maven.compiler.target", "maven.compiler.source"):
                if pk in pdata.props:
                    raw_v, ln = pdata.props[pk]
                    resolved_v = resolve_props(raw_v, m_props)
                    if resolved_v and "${" not in resolved_v:
                        j_lvl = _normalize_java(resolved_v)
                        j_ev = f"{pk}={resolved_v} ({pdata.rel_path}:{ln})"
                        break
            if not j_lvl and "java.version" in m_props and not pdata.packaging == "pom":
                j_lvl = _normalize_java(m_props["java.version"])
                j_ev = f"inherited java.version={m_props['java.version']} ({pdata.rel_path})"

        if j_lvl and pdata.packaging != "pom":
            java_levels_seen.append((mod_name, j_lvl, j_ev))

        # Boot & Cloud detection
        pg, pa, pv = pdata.parent_coords
        if pg == "org.springframework.boot" and pa == "spring-boot-starter-parent" and pv and not boot_version:
            boot_version = resolve_props(pv, m_props)
            boot_evidence = f"spring-boot-starter-parent ({pdata.rel_path}:{pdata.parent_line})"

        for bg, ba, bv, bln in pdata.imported_boms:
            rbv = resolve_props(bv, m_props)
            if bg == "org.springframework.boot" and ba == "spring-boot-dependencies" and not boot_version:
                boot_version = rbv
                boot_evidence = f"spring-boot-dependencies BOM ({pdata.rel_path}:{bln})"
            if bg == "org.springframework.cloud" and ba == "spring-cloud-dependencies" and not cloud_version:
                cloud_version = rbv
                cloud_evidence = f"spring-cloud-dependencies BOM ({pdata.rel_path}:{bln})"

        # Infer Tomcat version if Boot 2.7/3.x managed it
        if ("org.apache.tomcat.embed", "tomcat-embed-core") in m_managed and not any(
            d.artifact_id == "tomcat-embed-core" for d in r_deps
        ):
            starter = next(
                (d for d in r_deps if d.artifact_id in ("spring-boot-starter-web", "spring-boot-starter-tomcat")), None
            )
            if starter is not None:
                r_deps.append(
                    DeclaredDependency(
                        pom_rel=pdata.rel_path,
                        group_id="org.apache.tomcat.embed",
                        artifact_id="tomcat-embed-core",
                        version="",
                        resolved_version=m_managed[("org.apache.tomcat.embed", "tomcat-embed-core")],
                        scope="compile",
                        section="dependencyManagement",
                        line=starter.line,
                        note=f"managed by the Spring Boot BOM, via {starter.artifact_id}",
                    )
                )

        # Mockito version if managed
        if ("org.mockito", "mockito-core") in m_managed and not any(d.artifact_id == "mockito-core" for d in r_deps):
            starter = next((d for d in r_deps if d.artifact_id == "spring-boot-starter-test"), None)
            if starter is not None:
                r_deps.append(
                    DeclaredDependency(
                        pom_rel=pdata.rel_path,
                        group_id="org.mockito",
                        artifact_id="mockito-core",
                        version="",
                        resolved_version=m_managed[("org.mockito", "mockito-core")],
                        scope="test",
                        section="dependencyManagement",
                        line=starter.line,
                        note=f"managed by the Spring Boot BOM, via {starter.artifact_id}",
                    )
                )

        m_info = ModuleInfo(
            name=mod_name,
            artifact_id=pdata.artifact_id,
            group_id=pdata.group_id,
            version=pdata.version,
            packaging=pdata.packaging,
            folder=mod_dir,
            rel_folder=rel_dir,
            build_file_rel=pdata.rel_path,
            parent_coords=pdata.parent_coords,
            profile=prof_label,
            java_level=j_lvl,
            java_evidence=j_ev,
            dependencies=r_deps,
            plugins=r_plugins,
            props=m_props,
            props_lines=pdata.props,
            source_roots=tuple(s_roots),
            test_roots=tuple(t_roots),
            main_file_count=_count_source_files(tuple(s_roots)),
            test_file_count=_count_source_files(tuple(t_roots)),
            has_werror=has_werror,
        )
        modules.append(m_info)
        all_deps.extend(r_deps)
        all_plugins.extend(r_plugins)

    # Filter out root aggregator pom if there are child modules, for module_graph / reporting
    child_modules = [m for m in modules if not (m.packaging == "pom" and len(modules) > 1 and m.rel_folder == ".")]
    active_modules = child_modules if child_modules else modules

    # Inter-module dependency graph
    in_repo_coords = {(m.group_id, m.artifact_id): m.name for m in active_modules if m.artifact_id}
    in_repo_arts = {m.artifact_id: m.name for m in active_modules if m.artifact_id}
    graph: dict[str, tuple[str, ...]] = {}
    for m in active_modules:
        deps_on: list[str] = []
        for d in m.dependencies:
            target_name = in_repo_coords.get((d.group_id, d.artifact_id)) or in_repo_arts.get(d.artifact_id)
            if target_name and target_name != m.name and target_name not in deps_on:
                deps_on.append(target_name)
        graph[m.name] = tuple(deps_on)

    # Determine project-level Java version & conflicts
    root_java = ""
    root_java_ev = ""
    if modules:
        root_mod = modules[0]
        for pk in ("maven.compiler.release", "java.version", "maven.compiler.target", "maven.compiler.source"):
            if pk in root_mod.props_lines:
                raw_v, ln = root_mod.props_lines[pk]
                rv = resolve_props(raw_v, root_mod.props)
                root_java = _normalize_java(rv)
                root_java_ev = f"{pk}={rv} ({root_mod.build_file_rel}:{ln})"
                break
        if not root_java and root_mod.java_level:
            root_java = root_mod.java_level
            root_java_ev = root_mod.java_evidence
    if not root_java and java_levels_seen:
        root_java = java_levels_seen[0][1]
        root_java_ev = java_levels_seen[0][2]

    distinct_levels = {lvl for _, lvl, _ in java_levels_seen if lvl}
    java_conflicts: list[str] = []
    if len(distinct_levels) > 1:
        summary = ", ".join(f"{mn}={lvl}" for mn, lvl, _ in java_levels_seen if lvl)
        java_conflicts.append(f"Conflicting module Java levels: {summary}")

    container_info, container_ev = _detect_container(all_deps, active_modules, runtime_hints, boot_version)
    test_stack, surefire_ver, failsafe_ver = _detect_test_stack(all_deps, all_plugins, active_modules)

    return ProjectModel(
        repo_root=repo_root,
        name=repo_root.name,
        build_tool="maven",
        modules=active_modules,
        module_graph=graph,
        java_version=root_java or "unknown",
        java_evidence=root_java_ev,
        java_conflicts=java_conflicts,
        boot_version=boot_version,
        boot_evidence=boot_evidence,
        spring_cloud_version=cloud_version,
        spring_cloud_evidence=cloud_evidence,
        container_info=container_info,
        container_evidence=container_ev,
        test_stack=test_stack,
        surefire_version=surefire_ver,
        failsafe_version=failsafe_ver,
        maven_wrapper_version=maven_wrapper_ver,
        runtime_hints=runtime_hints,
        scan_counts=counts,
        all_deps=all_deps,
        all_plugins=all_plugins,
        unchecked=[
            f"Library versions set by {', '.join(uncached[:3])}{' and more' if len(uncached) > 3 else ''}: "
            "not in the local Maven cache. Run `mvn -B validate` in the project, then scan again."
        ] if uncached else [],
    )


def _inspect_gradle_project(
    repo_root: Path,
    ctx: "UpgradeContext",
    runtime_hints: list[RuntimeHint],
    counts: ScanCounts,
) -> ProjectModel:
    ginfo = read_static_gradle(repo_root, ctx)
    modules: list[ModuleInfo] = []
    for mod_name, mod_dir in ginfo.modules:
        s_roots = tuple(mod_dir / sub for sub in ("src/main/java", "src/main/kotlin", "src/main/groovy") if (mod_dir / sub).is_dir())
        t_roots = tuple(mod_dir / sub for sub in ("src/test/java", "src/test/kotlin", "src/test/groovy") if (mod_dir / sub).is_dir())
        rel_dir = "." if mod_dir == repo_root else mod_dir.relative_to(repo_root).as_posix()
        build_rel = (
            f"{rel_dir}/build.gradle.kts" if (mod_dir / "build.gradle.kts").is_file()
            else f"{rel_dir}/build.gradle" if (mod_dir / "build.gradle").is_file()
            else "build.gradle"
        ).lstrip("./")
        mod_deps = [d for d in ginfo.deps if rel_dir == "." or d.pom_rel.startswith(rel_dir + "/") or d.pom_rel == "gradle/libs.versions.toml"]
        modules.append(
            ModuleInfo(
                name=mod_name,
                artifact_id=mod_name.rsplit("/", 1)[-1],
                group_id="",
                version="",
                packaging="jar",
                folder=mod_dir,
                rel_folder=rel_dir,
                build_file_rel=build_rel,
                java_level=ginfo.java_level,
                java_evidence=ginfo.java_evidence,
                dependencies=mod_deps,
                source_roots=s_roots,
                test_roots=t_roots,
                main_file_count=_count_source_files(s_roots),
                test_file_count=_count_source_files(t_roots),
            )
        )

    container_info, container_ev = _detect_container(ginfo.deps, modules, runtime_hints, ginfo.boot_version)
    test_stack, _, _ = _detect_test_stack(
        ginfo.deps, [], modules, (ginfo.has_junit5, ginfo.has_junit4, ginfo.has_testng, ginfo.has_spock)
    )

    unversioned = sum(1 for d in ginfo.deps if not d.resolved_version)
    return ProjectModel(
        repo_root=repo_root,
        name=repo_root.name,
        build_tool="gradle",
        modules=modules,
        module_graph={m.name: () for m in modules},
        java_version=ginfo.java_level or "unknown",
        java_evidence=ginfo.java_evidence,
        boot_version=ginfo.boot_version,
        boot_evidence=ginfo.boot_evidence,
        spring_cloud_version=ginfo.cloud_version,
        spring_cloud_evidence=ginfo.cloud_evidence,
        container_info=container_info,
        container_evidence=container_ev,
        test_stack=test_stack,
        gradle_wrapper_version=ginfo.wrapper_version,
        runtime_hints=runtime_hints,
        scan_counts=counts,
        all_deps=ginfo.deps,
        notes=["Gradle project read statically: convention plugins and buildSrc logic cannot be evaluated without running Gradle."],
        unchecked=[
            f"Versions of {unversioned} Gradle {'dependency' if unversioned == 1 else 'dependencies'} set by a BOM or plugin. "
            "Compare the output of `gradlew dependencies` by hand."
        ] if unversioned else [],
    )
