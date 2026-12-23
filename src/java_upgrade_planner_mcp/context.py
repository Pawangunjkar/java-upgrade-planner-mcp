"""
Configuration settings and shared runtime context for java-upgrade-planner-mcp.

Author: Pawan Gunjkar (pawangunjkar@gmail.com)
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional


def _env_bool(name: str, default: bool) -> bool:
    raw = os.environ.get(name, "").strip().lower()
    if not raw:
        return default
    if raw in ("1", "true", "yes", "on"):
        return True
    if raw in ("0", "false", "no", "off"):
        return False
    return default


def _env_int(name: str, default: int, minimum: int = 1) -> int:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    try:
        return max(minimum, int(raw))
    except ValueError:
        return default


def _env_float(name: str) -> Optional[float]:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return None
    try:
        val = float(raw)
        return val if val > 0 else None
    except ValueError:
        return None


def _parse_allowed_roots(raw: str) -> tuple[Path, ...]:
    if not raw.strip():
        return (Path.cwd().resolve(),)
    roots: list[Path] = []
    for part in raw.split(os.pathsep):
        cleaned = part.strip()
        if not cleaned:
            continue
        expanded = Path(cleaned).expanduser()
        try:
            resolved = expanded.resolve()
        except OSError:
            resolved = expanded.absolute()
        if resolved not in roots:
            roots.append(resolved)
    return tuple(roots) if roots else (Path.cwd().resolve(),)


def _parse_jdks(raw: str) -> dict[str, Path]:
    """Parse `UPGRADE_JDKS` (`17=C:\\jdks\\jdk-17;21=C:\\jdks\\jdk-21`)."""
    result: dict[str, Path] = {}
    if not raw.strip():
        return result
    for entry in raw.split(os.pathsep):
        item = entry.strip()
        if not item or "=" not in item:
            continue
        ver, _, home = item.partition("=")
        v = ver.strip()
        h = home.strip().strip('"').strip("'")
        if v and h:
            result[v] = Path(h).expanduser()
    return result


def _parse_csv(raw: str, default: tuple[str, ...] = ()) -> tuple[str, ...]:
    if not raw.strip():
        return default
    items = [item.strip() for item in raw.split(",") if item.strip()]
    return tuple(items)


DEFAULT_REWRITE_PLUGIN_VERSION = "6.46.1"
DEFAULT_REWRITE_RECIPES: tuple[str, ...] = (
    "org.openrewrite.recipe:rewrite-migrate-java:3.42.1",
    "org.openrewrite.recipe:rewrite-spring:6.37.1",
)


@dataclass(frozen=True)
class Settings:
    """Environment-driven settings for java-upgrade-planner-mcp."""

    allowed_roots: tuple[Path, ...]
    work_dir: Path = Path.home() / ".java-upgrade-planner-mcp" / "work"
    report_dir: Path = Path.home() / ".java-upgrade-planner-mcp" / "reports"
    allow_build: bool = False
    maven_offline: bool = False
    maven_args: str = ""
    jdks: dict[str, Path] = field(default_factory=dict)
    rewrite_plugin_version: str = DEFAULT_REWRITE_PLUGIN_VERSION
    rewrite_recipes: tuple[str, ...] = DEFAULT_REWRITE_RECIPES
    disable_recipes: bool = False
    build_timeout: int = 1800
    max_jobs: int = 1
    keep_workcopies: int = 5
    hours_per_point: Optional[float] = None
    m2_repo: Path = Path.home() / ".m2" / "repository"
    host: str = "127.0.0.1"
    port: int = 8000
    http_token: str = ""

    @classmethod
    def from_env(cls) -> "Settings":
        base_home = Path.home() / ".java-upgrade-planner-mcp"
        work_raw = os.environ.get("UPGRADE_WORK_DIR", "").strip()
        report_raw = os.environ.get("UPGRADE_REPORT_DIR", "").strip()
        m2_raw = os.environ.get("UPGRADE_M2_REPO", "").strip()

        work_dir = Path(work_raw).expanduser().resolve() if work_raw else (base_home / "work").resolve()
        report_dir = Path(report_raw).expanduser().resolve() if report_raw else (base_home / "reports").resolve()
        m2_repo = Path(m2_raw).expanduser().resolve() if m2_raw else (Path.home() / ".m2" / "repository").resolve()

        plugin_ver = os.environ.get("UPGRADE_REWRITE_PLUGIN_VERSION", "").strip() or DEFAULT_REWRITE_PLUGIN_VERSION
        recipes_raw = os.environ.get("UPGRADE_REWRITE_RECIPES", "").strip()
        recipes = _parse_csv(recipes_raw, DEFAULT_REWRITE_RECIPES)

        return cls(
            allowed_roots=_parse_allowed_roots(os.environ.get("UPGRADE_ALLOWED_ROOTS", "")),
            work_dir=work_dir,
            report_dir=report_dir,
            allow_build=_env_bool("UPGRADE_ALLOW_BUILD", False),
            maven_offline=_env_bool("UPGRADE_MAVEN_OFFLINE", False),
            maven_args=os.environ.get("UPGRADE_MAVEN_ARGS", "").strip(),
            jdks=_parse_jdks(os.environ.get("UPGRADE_JDKS", "")),
            rewrite_plugin_version=plugin_ver,
            rewrite_recipes=recipes,
            disable_recipes=_env_bool("UPGRADE_DISABLE_RECIPES", False),
            build_timeout=_env_int("UPGRADE_BUILD_TIMEOUT", 1800, minimum=1),
            max_jobs=_env_int("UPGRADE_MAX_JOBS", 1, minimum=1),
            keep_workcopies=_env_int("UPGRADE_KEEP_WORKCOPIES", 5, minimum=1),
            hours_per_point=_env_float("UPGRADE_HOURS_PER_POINT"),
            m2_repo=m2_repo,
            host=os.environ.get("HOST", "127.0.0.1").strip() or "127.0.0.1",
            port=_env_int("PORT", 8000, minimum=1),
            http_token=os.environ.get("UPGRADE_HTTP_TOKEN", "").strip(),
        )


@dataclass
class UpgradeContext:
    """Shared context passed to every tool module."""

    settings: Settings
    job_manager: Optional[Any] = None
    last_scans: dict[str, Any] = field(default_factory=dict)
    last_plans: dict[str, Any] = field(default_factory=dict)
    last_estimates: dict[str, Any] = field(default_factory=dict)
    recipe_index: Optional[Any] = None

    @classmethod
    def from_env(cls) -> "UpgradeContext":
        return cls(settings=Settings.from_env())

    def empty_hooks_dir(self) -> Path:
        """Return an empty directory inside work_dir for disabling repo git hooks."""
        hooks = self.settings.work_dir / "empty_hooks"
        hooks.mkdir(parents=True, exist_ok=True)
        return hooks
