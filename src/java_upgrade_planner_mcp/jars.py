"""
Dependency JAR constant-pool scanner for javax.* -> jakarta.* readiness (JKT-JARS).

Author: Pawan Gunjkar (pawangunjkar@gmail.com)
Ported from java-incident-triage-mcp (classpath.py in-memory archive inspection).
"""

from __future__ import annotations

import hashlib
import json
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Optional

from java_upgrade_planner_mcp.classfile import ClassFileError, parse_class_bytes
from java_upgrade_planner_mcp.safety import MAX_ARCHIVE_ENTRY_BYTES, MAX_ARCHIVE_TOTAL_BYTES, is_safe_zip_entry

if TYPE_CHECKING:
    from java_upgrade_planner_mcp.context import UpgradeContext

# Moved javax.* package prefixes (matching Section 8.7)
MOVED_JAVAX_PREFIXES: tuple[str, ...] = (
    "javax.servlet",
    "javax.persistence",
    "javax.validation",
    "javax.annotation",
    "javax.transaction",
    "javax.ws.rs",
    "javax.inject",
    "javax.enterprise",
    "javax.ejb",
    "javax.jms",
    "javax.mail",
    "javax.xml.bind",
    "javax.json",
    "javax.websocket",
    "javax.activation",
    "javax.el",
    "javax.faces",
    "javax.batch",
    "javax.interceptor",
    "javax.decorator",
    "javax.resource",
    "javax.security.enterprise",
    "javax.security.auth.message",
    "javax.security.jacc",
    "javax.xml.soap",
    "javax.xml.ws",
    "javax.jws",
)

# Sub-packages of the prefixes above that STAY in the JDK (never flag)
STAY_IN_JDK_PREFIXES: tuple[str, ...] = (
    "javax.transaction.xa",
    "javax.annotation.processing",
)

JSR305_CLASSES: frozenset[str] = frozenset({
    "javax.annotation.Nonnull",
    "javax.annotation.Nullable",
    "javax.annotation.CheckForNull",
    "javax.annotation.ParametersAreNonnullByDefault",
    "javax.annotation.ParametersAreNullableByDefault",
    "javax.annotation.meta.When",
    "javax.annotation.meta.TypeQualifier",
    "javax.annotation.meta.TypeQualifierNickname",
    "javax.annotation.concurrent.Immutable",
    "javax.annotation.concurrent.ThreadSafe",
    "javax.annotation.concurrent.NotThreadSafe",
    "javax.annotation.concurrent.GuardedBy",
})

MOVED_JAKARTA_PREFIXES: tuple[str, ...] = tuple("jakarta." + p[len("javax."):] for p in MOVED_JAVAX_PREFIXES)


_JAKARTA_ANNOTATION_CLASSES: frozenset[str] = frozenset({
    "javax.annotation.PostConstruct",
    "javax.annotation.PreDestroy",
    "javax.annotation.Resource",
    "javax.annotation.Resources",
    "javax.annotation.Generated",
    "javax.annotation.Priority",
    "javax.annotation.ManagedBean",
    "javax.annotation.sql.DataSourceDefinition",
    "javax.annotation.sql.DataSourceDefinitions",
})


def match_moved_javax_prefix(class_name: str) -> Optional[str]:
    """Return the moved `javax.*` package prefix if `class_name` belongs to one, else None."""
    if class_name in JSR305_CLASSES:
        return None
    for stay in STAY_IN_JDK_PREFIXES:
        if class_name == stay or class_name.startswith(stay + "."):
            return None
    if class_name == "javax.annotation" or class_name.startswith("javax.annotation."):
        if class_name in _JAKARTA_ANNOTATION_CLASSES or class_name.startswith("javax.annotation.security."):
            return "javax.annotation"
        return None
    # Longest match first (e.g. javax.json.bind vs javax.json, javax.xml.ws vs javax.xml)
    for pref in sorted(MOVED_JAVAX_PREFIXES, key=len, reverse=True):
        if class_name == pref or class_name.startswith(pref + "."):
            return pref
    return None


def match_moved_jakarta_prefix(class_name: str) -> Optional[str]:
    """Return the `jakarta.*` namespace prefix if `class_name` belongs to one, else None."""
    for pref in sorted(MOVED_JAKARTA_PREFIXES, key=len, reverse=True):
        if class_name == pref or class_name.startswith(pref + "."):
            return pref
    return None


@dataclass(frozen=True)
class JarNamespaceReport:
    jar_path: str
    coordinates: str
    sha1: str
    total_classes: int
    javax_packages: dict[str, int] = field(default_factory=dict)  # prefix -> class count referencing it
    jakarta_packages: dict[str, int] = field(default_factory=dict)
    status: str = "clean"  # "javax_only" | "both" | "jakarta_only" | "clean" | "error"
    note: str = ""


def _jar_sha1(path: Path) -> str:
    h = hashlib.sha1()
    with path.open("rb") as fh:
        while chunk := fh.read(65536):
            h.update(chunk)
    return h.hexdigest()


def _load_cache(cache_file: Path) -> dict[str, dict]:
    if not cache_file.is_file():
        return {}
    try:
        data = json.loads(cache_file.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def _save_cache(cache_file: Path, data: dict[str, dict]) -> None:
    try:
        cache_file.parent.mkdir(parents=True, exist_ok=True)
        tmp = cache_file.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(data, indent=2), encoding="utf-8")
        tmp.replace(cache_file)
    except OSError:
        pass


def inspect_jar_namespaces(
    jar_path: Path,
    coordinates: str = "",
    ctx: Optional["UpgradeContext"] = None,
    cache: Optional[dict[str, dict]] = None,
) -> JarNamespaceReport:
    """Inspect a JAR's class-file constant pools for moved `javax.*` and `jakarta.*` references."""
    if not jar_path.is_file():
        return JarNamespaceReport(
            jar_path=str(jar_path),
            coordinates=coordinates or jar_path.name,
            sha1="",
            total_classes=0,
            status="error",
            note="jar not found in local Maven repository",
        )

    sha1 = _jar_sha1(jar_path)
    cache_file = (ctx.settings.work_dir / "jarcache.json") if ctx else None
    local_cache = cache if cache is not None else (_load_cache(cache_file) if cache_file else {})

    if sha1 in local_cache:
        cached = local_cache[sha1]
        return JarNamespaceReport(
            jar_path=str(jar_path),
            coordinates=coordinates or cached.get("coordinates", jar_path.name),
            sha1=sha1,
            total_classes=int(cached.get("total_classes", 0)),
            javax_packages=dict(cached.get("javax_packages", {})),
            jakarta_packages=dict(cached.get("jakarta_packages", {})),
            status=str(cached.get("status", "clean")),
            note=str(cached.get("note", "")),
        )

    javax_counts: dict[str, int] = {}
    jakarta_counts: dict[str, int] = {}
    total_classes = 0
    total_read = 0

    try:
        with zipfile.ZipFile(jar_path, "r") as zf:
            for info in zf.infolist():
                if not info.filename.endswith(".class") or not is_safe_zip_entry(info.filename):
                    continue
                if info.file_size > MAX_ARCHIVE_ENTRY_BYTES:
                    continue
                total_read += info.file_size
                if total_read > MAX_ARCHIVE_TOTAL_BYTES:
                    break
                raw = zf.read(info.filename)
                try:
                    parsed = parse_class_bytes(raw)
                except ClassFileError:
                    continue
                total_classes += 1

                # Count each prefix at most once per class file
                seen_jx: set[str] = set()
                seen_jk: set[str] = set()
                for ref in parsed.referenced_classes:
                    jx = match_moved_javax_prefix(ref)
                    if jx:
                        seen_jx.add(jx)
                    jk = match_moved_jakarta_prefix(ref)
                    if jk:
                        seen_jk.add(jk)
                for p in seen_jx:
                    javax_counts[p] = javax_counts.get(p, 0) + 1
                for p in seen_jk:
                    jakarta_counts[p] = jakarta_counts.get(p, 0) + 1
    except (zipfile.BadZipFile, OSError) as exc:
        return JarNamespaceReport(
            jar_path=str(jar_path),
            coordinates=coordinates or jar_path.name,
            sha1=sha1,
            total_classes=0,
            status="error",
            note=f"unreadable jar: {exc}",
        )

    if javax_counts and jakarta_counts:
        status = "both"
    elif javax_counts:
        status = "javax_only"
    elif jakarta_counts:
        status = "jakarta_only"
    else:
        status = "clean"

    report = JarNamespaceReport(
        jar_path=str(jar_path),
        coordinates=coordinates or jar_path.name,
        sha1=sha1,
        total_classes=total_classes,
        javax_packages=javax_counts,
        jakarta_packages=jakarta_counts,
        status=status,
    )

    local_cache[sha1] = {
        "coordinates": report.coordinates,
        "total_classes": total_classes,
        "javax_packages": javax_counts,
        "jakarta_packages": jakarta_counts,
        "status": status,
        "note": "",
    }
    if cache is None and cache_file is not None:
        _save_cache(cache_file, local_cache)

    return report


def resolve_m2_jar(group_id: str, artifact_id: str, version: str, m2_repo: Path) -> Optional[Path]:
    """Return path to `<m2>/<group>/<artifact>/<version>/<artifact>-<version>.jar` if it exists."""
    if not (group_id and artifact_id and version) or "${" in version:
        return None
    jar = m2_repo.joinpath(*group_id.split("."), artifact_id, version, f"{artifact_id}-{version}.jar")
    return jar if jar.is_file() else None


def inspect_project_jars(
    deps: list[tuple[str, str, str]],
    ctx: "UpgradeContext",
) -> tuple[list[JarNamespaceReport], list[str]]:
    """Inspect all resolved `deps` `(groupId, artifactId, version)` found in `~/.m2`."""
    cache_file = ctx.settings.work_dir / "jarcache.json"
    cache = _load_cache(cache_file)
    reports: list[JarNamespaceReport] = []
    missing: list[str] = []
    seen: set[tuple[str, str, str]] = set()

    for g, a, v in deps:
        if not (g and a and v) or "${" in v:
            continue
        key = (g, a, v)
        if key in seen:
            continue
        seen.add(key)
        jar = resolve_m2_jar(g, a, v, ctx.settings.m2_repo)
        if jar is None:
            missing.append(f"{g}:{a}:{v}")
            continue
        rep = inspect_jar_namespaces(jar, coordinates=f"{g}:{a}:{v}", ctx=ctx, cache=cache)
        reports.append(rep)

    _save_cache(cache_file, cache)
    return reports, missing
