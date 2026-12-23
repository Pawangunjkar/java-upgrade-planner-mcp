"""
Spring Boot configuration metadata checker (SB3-PROPS) with pure-stdlib properties and YAML loaders.

Author: Pawan Gunjkar (pawangunjkar@gmail.com)
"""

from __future__ import annotations

import json
import re
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, Optional

from java_upgrade_planner_mcp.rules.build import parse_version_tuple
from java_upgrade_planner_mcp.safety import walk_allowed

if TYPE_CHECKING:
    from java_upgrade_planner_mcp.context import UpgradeContext

_BOOT_METADATA_ARTIFACTS = (
    "spring-boot",
    "spring-boot-autoconfigure",
    "spring-boot-actuator-autoconfigure",
)


@dataclass(frozen=True)
class DeprecatedPropertyMeta:
    name: str
    level: str  # "error" | "warning"
    replacement: str
    reason: str
    source_jar: str


@dataclass(frozen=True)
class PropertyMatch:
    key: str
    canonical_key: str
    file_rel: str
    line: int
    value: str
    level: str  # "error" | "warning"
    replacement: str
    reason: str


@dataclass
class PropertyCheckReport:
    target_boot_version: str
    jars_used: list[str] = field(default_factory=list)
    missing_jars: list[str] = field(default_factory=list)
    matches: list[PropertyMatch] = field(default_factory=list)
    files_scanned: int = 0


def canonicalize_spring_key(key: str) -> str:
    """Normalize Spring Boot relaxed-binding property keys (camelCase/underscores -> kebab-case)."""
    parts = key.strip().split(".")
    norm_parts: list[str] = []
    for p in parts:
        # Remove array index [0]
        p_clean = re.sub(r"\[\d+\]", "", p)
        # Convert camelCase -> kebab-case
        kebab = re.sub(r"([a-z0-9])([A-Z])", r"\1-\2", p_clean).replace("_", "-").lower()
        norm_parts.append(kebab)
    return ".".join(norm_parts)


def resolve_cached_boot_version(target_boot: str, m2_repo: Path) -> Optional[str]:
    """Resolve `target_boot` (e.g. '3', '3.4', or '3.4.1') to a cached version in `~/.m2`."""
    req = (target_boot or "").strip()
    base_dir = m2_repo / "org" / "springframework" / "boot" / "spring-boot-autoconfigure"
    if not base_dir.is_dir():
        return req if "." in req and len(req.split(".")) >= 3 else None

    available = [d.name for d in base_dir.iterdir() if d.is_dir() and (d / f"spring-boot-autoconfigure-{d.name}.jar").is_file()]
    if not available:
        return req if req.count(".") >= 2 else None

    if req in available:
        return req

    prefix = req + "." if req else "3."
    matching = [v for v in available if v.startswith(prefix)]
    if not matching and req == "3":
        matching = [v for v in available if v.startswith("3.")]
    if matching:
        matching.sort(key=parse_version_tuple, reverse=True)
        return matching[0]
    return req if req.count(".") >= 2 else None


def load_boot_deprecation_metadata(
    target_boot: str,
    m2_repo: Path,
) -> tuple[str, dict[str, DeprecatedPropertyMeta], list[str], list[str]]:
    """Load `spring-configuration-metadata.json` + `additional-*` from cached Boot jars (Boot 4: the bundled map)."""
    if (target_boot or "").strip().startswith("4"):
        from java_upgrade_planner_mcp.rules.boot4 import load_boot4_map

        bmap = load_boot4_map(target_boot)
        src = f"boot4_map.json ({bmap.version})"
        return bmap.version, {
            canonicalize_spring_key(k): DeprecatedPropertyMeta(k, "error", repl, "", src) for k, repl in bmap.properties.items()
        }, [src], []
    resolved_ver = resolve_cached_boot_version(target_boot, m2_repo) or target_boot.strip() or "3.4.1"
    meta_map: dict[str, DeprecatedPropertyMeta] = {}
    jars_used: list[str] = []
    missing_jars: list[str] = []

    for art in _BOOT_METADATA_ARTIFACTS:
        jar_path = m2_repo / "org" / "springframework" / "boot" / art / resolved_ver / f"{art}-{resolved_ver}.jar"
        if not jar_path.is_file():
            missing_jars.append(f"org.springframework.boot:{art}:{resolved_ver}")
            continue
        jars_used.append(f"{art}-{resolved_ver}.jar")
        try:
            with zipfile.ZipFile(jar_path, "r") as zf:
                for entry in (
                    "META-INF/spring-configuration-metadata.json",
                    "META-INF/additional-spring-configuration-metadata.json",
                ):
                    if entry not in zf.namelist():
                        continue
                    data = json.loads(zf.read(entry).decode("utf-8", errors="replace"))
                    for prop in data.get("properties", []):
                        dep = prop.get("deprecation")
                        if not isinstance(dep, dict):
                            continue
                        name = str(prop.get("name") or "").strip()
                        if not name:
                            continue
                        level = str(dep.get("level") or "warning").strip().lower()
                        replacement = str(dep.get("replacement") or "").strip()
                        reason = str(dep.get("reason") or "").strip()
                        canon = canonicalize_spring_key(name)
                        # Prefer 'error' over 'warning' if defined in both files
                        existing = meta_map.get(canon)
                        if existing is None or (existing.level != "error" and level == "error"):
                            meta_map[canon] = DeprecatedPropertyMeta(
                                name=name,
                                level=level,
                                replacement=replacement,
                                reason=reason,
                                source_jar=f"{art}-{resolved_ver}.jar",
                            )
        except (zipfile.BadZipFile, OSError, json.JSONDecodeError):
            missing_jars.append(f"org.springframework.boot:{art}:{resolved_ver}")

    return resolved_ver, meta_map, jars_used, missing_jars


def parse_properties_with_lines(text: str) -> list[tuple[str, str, int]]:
    """Parse `.properties` key/value pairs preserving 1-based line numbers and `\\` continuations."""
    entries: list[tuple[str, str, int]] = []
    lines = text.splitlines()
    i = 0
    while i < len(lines):
        start_ln = i + 1
        raw = lines[i]
        stripped = raw.lstrip()
        if not stripped or stripped.startswith(("#", "!")):
            i += 1
            continue
        acc = stripped
        while acc.endswith("\\") and not acc.endswith("\\\\") and i + 1 < len(lines):
            i += 1
            acc = acc[:-1] + lines[i].lstrip()
        m = re.match(r"^([^=:\s]+(?:\s*[^=:\s]+)*?)\s*[:=]\s*(.*)$", acc)
        if m:
            entries.append((m.group(1).strip(), m.group(2).strip(), start_ln))
        i += 1
    return entries


def parse_spring_yaml_with_lines(text: str) -> list[tuple[str, str, int]]:
    """Flatten Spring Boot YAML (`application*.yml`/`.yaml`) into `(dotted.key, value, line)` without PyYAML.

    Supports maps, lists (`- item` / `- key: val`), scalar strings, comments, and `---` multi-documents.
    """
    entries: list[tuple[str, str, int]] = []
    stack: list[tuple[int, str]] = []  # (indent, key_segment)
    list_index_by_indent: dict[int, int] = {}

    for idx, raw_line in enumerate(text.splitlines(), start=1):
        # Strip trailing comments outside quotes
        in_sq = in_dq = False
        cleaned_chars: list[str] = []
        for ch in raw_line:
            if ch == "'" and not in_dq:
                in_sq = not in_sq
            elif ch == '"' and not in_sq:
                in_dq = not in_dq
            elif ch == "#" and not in_sq and not in_dq:
                break
            cleaned_chars.append(ch)
        line = "".join(cleaned_chars).rstrip()
        if not line.strip():
            continue
        if line.strip() in ("---", "..."):
            stack.clear()
            list_index_by_indent.clear()
            continue

        indent = len(line) - len(line.lstrip(" "))
        content = line.lstrip(" ")

        # Handle list item `- ...`
        if content.startswith("- ") or content == "-":
            while stack and stack[-1][0] >= indent:
                stack.pop()
            idx_num = list_index_by_indent.get(indent, -1) + 1
            list_index_by_indent[indent] = idx_num
            after = content[1:].lstrip(" ")
            if not after:
                stack.append((indent, f"[{idx_num}]"))
                continue
            if ":" in after:
                k, _, v = after.partition(":")
                k = k.strip().strip('"').strip("'")
                v = v.strip().strip('"').strip("'")
                base_key = ".".join(seg for _, seg in stack)
                full_k = f"{base_key}[{idx_num}].{k}" if base_key else f"[{idx_num}].{k}"
                if v:
                    entries.append((full_k, v, idx))
                else:
                    stack.append((indent, f"[{idx_num}].{k}"))
            continue

        # Reset deeper list indices when returning to a shallower indent
        for li in list(list_index_by_indent.keys()):
            if li > indent:
                del list_index_by_indent[li]

        while stack and stack[-1][0] >= indent:
            stack.pop()

        if ":" in content:
            k, _, v = content.partition(":")
            key_seg = k.strip().strip('"').strip("'")
            val = v.strip()
            if (val.startswith('"') and val.endswith('"')) or (val.startswith("'") and val.endswith("'")):
                val = val[1:-1]
            if not key_seg:
                continue
            if val in ("", "|", ">", "|-", ">-"):
                stack.append((indent, key_seg))
            else:
                prefix = ".".join(seg for _, seg in stack)
                full_key = f"{prefix}.{key_seg}" if prefix else key_seg
                entries.append((full_key, val, idx))

    return entries


def check_spring_properties(
    repo_root: Path,
    target_boot: str,
    ctx: "UpgradeContext",
) -> PropertyCheckReport:
    """Check `application*.properties` and `application*.yml`/`.yaml` against target Boot metadata."""
    resolved_ver, meta_map, jars_used, missing_jars = load_boot_deprecation_metadata(
        target_boot, ctx.settings.m2_repo
    )
    report = PropertyCheckReport(
        target_boot_version=resolved_ver,
        jars_used=jars_used,
        missing_jars=missing_jars,
    )

    files, _ = walk_allowed(repo_root, ctx.settings.allowed_roots, include_build_dirs=False)
    config_files = [
        p
        for p in files
        if p.name.startswith("application")
        and p.suffix.lower() in (".properties", ".yml", ".yaml")
    ]
    report.files_scanned = len(config_files)

    for cfg in config_files:
        rel = cfg.relative_to(repo_root).as_posix()
        text = cfg.read_text(encoding="utf-8", errors="replace")
        if cfg.suffix.lower() == ".properties":
            kv_list = parse_properties_with_lines(text)
        else:
            kv_list = parse_spring_yaml_with_lines(text)

        for raw_key, val, line_no in kv_list:
            canon = canonicalize_spring_key(raw_key)
            # Ignore indexed list suffixes when matching e.g. foo[0].bar
            meta = meta_map.get(canon)
            if meta is None:
                continue
            report.matches.append(
                PropertyMatch(
                    key=raw_key,
                    canonical_key=canon,
                    file_rel=rel,
                    line=line_no,
                    value=val,
                    level=meta.level,
                    replacement=meta.replacement,
                    reason=meta.reason,
                )
            )

    return report
