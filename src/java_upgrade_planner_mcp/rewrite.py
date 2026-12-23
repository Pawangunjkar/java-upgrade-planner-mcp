"""
OpenRewrite recipe discovery, dry-run command construction, and patch/log parsing.

Author: Pawan Gunjkar (pawangunjkar@gmail.com)
"""

from __future__ import annotations

import re
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Optional

from java_upgrade_planner_mcp.project import ProjectModel
from java_upgrade_planner_mcp.safety import (
    SafetyError,
    validate_maven_args,
    validate_maven_coords,
    validate_module_name,
    validate_recipe_id,
)

if TYPE_CHECKING:
    from java_upgrade_planner_mcp.context import Settings, UpgradeContext

_RECIPE_ID_RE = re.compile(r"^[A-Za-z0-9_.$]+$")


@dataclass(frozen=True)
class RecipeInfo:
    id: str
    display_name: str
    description: str
    jar: str
    sub_recipes: tuple[str, ...] = ()
    imperative: bool = False


@dataclass
class RecipeIndex:
    recipes: dict[str, RecipeInfo] = field(default_factory=dict)
    jars_scanned: list[str] = field(default_factory=list)
    missing_coords: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class PatchFileSummary:
    path: str
    status: str  # "modified" | "added" | "deleted"
    added: int
    deleted: int
    recipes: tuple[str, ...] = ()
    diff_text: str = ""


@dataclass
class DryRunAnalysis:
    succeeded: bool
    files: list[PatchFileSummary] = field(default_factory=list)
    by_recipe: dict[str, int] = field(default_factory=dict)
    by_module: dict[str, int] = field(default_factory=dict)
    patch_file: str = ""
    estimated_time_saved: str = ""
    error_block: str = ""
    likely_cause: str = ""


def _parse_recipe_yaml_doc(doc: str, jar_name: str) -> Optional[RecipeInfo]:
    """Parse a single `type: specs.openrewrite.org/v1beta/recipe` YAML document from `META-INF/rewrite/`."""
    lines = doc.splitlines()
    doc_type = ""
    rid = ""
    display = ""
    desc_lines: list[str] = []
    sub_recipes: list[str] = []

    section = ""
    in_desc_block = False
    for raw in lines:
        stripped = raw.strip()
        if not stripped or stripped.startswith("#"):
            continue

        indent = len(raw) - len(raw.lstrip(" "))
        if indent == 0:
            in_desc_block = False
            section = ""
            if ":" in raw:
                k, _, v = raw.partition(":")
                key = k.strip()
                val = v.strip().strip('"').strip("'")
                if key == "type":
                    doc_type = val
                elif key == "name":
                    rid = val
                elif key == "displayName":
                    display = val
                elif key == "description":
                    if val in (">-", ">", "|", "|-"):
                        in_desc_block = True
                    else:
                        desc_lines.append(val)
                elif key == "recipeList":
                    section = "recipeList"
        elif in_desc_block and indent >= 2:
            desc_lines.append(stripped)
        elif section == "recipeList" and indent == 2 and stripped.startswith("- "):
            item = stripped[2:].strip().rstrip(":")
            if _RECIPE_ID_RE.fullmatch(item) and item not in sub_recipes:
                sub_recipes.append(item)

    if doc_type != "specs.openrewrite.org/v1beta/recipe" or not _RECIPE_ID_RE.fullmatch(rid):
        return None
    return RecipeInfo(
        id=rid,
        display_name=display or rid.rsplit(".", 1)[-1],
        description=" ".join(desc_lines).strip(),
        jar=jar_name,
        sub_recipes=tuple(sub_recipes),
        imperative=False,
    )


def discover_recipe_jars(settings: "Settings") -> tuple[list[Path], list[str]]:
    """Locate pinned recipe jars and sibling `org.openrewrite.recipe:rewrite-*` jars in `~/.m2`."""
    m2 = settings.m2_repo
    found: list[Path] = []
    seen: set[Path] = set()
    missing: list[str] = []

    for coord in settings.rewrite_recipes:
        validate_maven_coords(coord)
        parts = coord.split(":")
        if len(parts) < 3:
            missing.append(coord)
            continue
        g, a, v = parts[0], parts[1], parts[2]
        jar = m2.joinpath(*g.split("."), a, v, f"{a}-{v}.jar")
        if jar.is_file():
            res = jar.resolve()
            if res not in seen:
                seen.add(res)
                found.append(res)
        else:
            missing.append(coord)

    # Include transitive rewrite-* recipe jars present in ~/.m2 when pinned jars are present
    recipe_root = m2 / "org" / "openrewrite" / "recipe"
    if found and recipe_root.is_dir():
        for jar in sorted(recipe_root.glob("rewrite-*/*/*.jar")):
            if jar.name.endswith(("-sources.jar", "-javadoc.jar", "-tests.jar")):
                continue
            res = jar.resolve()
            if res not in seen:
                seen.add(res)
                found.append(res)

    return found, missing


def build_recipe_index(settings: "Settings") -> RecipeIndex:
    """Scan `META-INF/rewrite/*.yml` inside pinned OpenRewrite jars to build `RecipeIndex`."""
    jars, missing = discover_recipe_jars(settings)
    index = RecipeIndex(missing_coords=missing)

    for jar in jars:
        index.jars_scanned.append(jar.name)
        try:
            with zipfile.ZipFile(jar, "r") as zf:
                for entry in zf.namelist():
                    if not (entry.startswith("META-INF/rewrite/") and entry.endswith((".yml", ".yaml"))):
                        continue
                    txt = zf.read(entry).decode("utf-8", errors="replace")
                    for doc in re.split(r"(?m)^---\s*$", txt):
                        info = _parse_recipe_yaml_doc(doc, jar.name)
                        if info is None:
                            continue
                        if info.id not in index.recipes:
                            index.recipes[info.id] = info
        except (zipfile.BadZipFile, OSError):
            continue

    # Register imperative/Java sub-recipes referenced in any recipeList
    referenced: list[tuple[str, str]] = []
    for info in list(index.recipes.values()):
        for sub_id in info.sub_recipes:
            if sub_id not in index.recipes:
                referenced.append((sub_id, info.jar))
    for sub_id, parent_jar in referenced:
        if sub_id not in index.recipes:
            index.recipes[sub_id] = RecipeInfo(
                id=sub_id,
                display_name=sub_id.rsplit(".", 1)[-1],
                description="Imperative Java recipe referenced by declarative recipeList.",
                jar=parent_jar,
                imperative=True,
            )

    return index


def get_recipe_index(ctx: "UpgradeContext", refresh: bool = False) -> RecipeIndex:
    if ctx.recipe_index is None or refresh:
        ctx.recipe_index = RecipeIndex(missing_coords=[]) if ctx.settings.disable_recipes else build_recipe_index(ctx.settings)
    return ctx.recipe_index


def require_recipes_enabled(ctx: "UpgradeContext") -> None:
    """Refuse recipe runs when `UPGRADE_DISABLE_RECIPES=true`."""
    if ctx.settings.disable_recipes:
        raise SafetyError(
            "❌ OpenRewrite recipes are off (UPGRADE_DISABLE_RECIPES=true). rewrite-spring and rewrite-migrate-java use the "
            "Moderne Source Available License, which does not allow running them as a paid service for other companies."
        )


def parse_recipe_list(recipes_csv: str) -> list[str]:
    items = [r.strip() for r in (recipes_csv or "").split(",") if r.strip()]
    if not items:
        raise SafetyError("❌ `recipes` must contain at least one OpenRewrite recipe ID.")
    return [validate_recipe_id(r) for r in items]


def build_maven_rewrite_command(
    ctx: "UpgradeContext",
    goal: str,
    recipes: list[str],
    *,
    module: str = "",
) -> list[str]:
    """Construct validated `mvn` command for `dryRunNoFork` or `runNoFork`."""
    if goal not in ("dryRunNoFork", "runNoFork"):
        raise SafetyError(f"❌ Unsupported OpenRewrite goal {goal!r}.")
    pver = ctx.settings.rewrite_plugin_version.strip()
    if not pver or pver.upper() in ("RELEASE", "LATEST"):
        raise SafetyError(
            "❌ UPGRADE_REWRITE_PLUGIN_VERSION must be pinned to a concrete version (never RELEASE/LATEST)."
        )
    if not ctx.settings.rewrite_recipes:
        raise SafetyError("❌ UPGRADE_REWRITE_RECIPES is empty; configure recipe coordinates.")

    coords = [validate_maven_coords(c) for c in ctx.settings.rewrite_recipes]
    extra = validate_maven_args(ctx.settings.maven_args, ctx.settings.allowed_roots)
    mod_clean = validate_module_name(module)

    cmd = ["mvn", "-B", "--no-transfer-progress", "-Dstyle.color=never"]
    if ctx.settings.maven_offline:
        cmd.append("-o")
    cmd.extend(extra)
    if mod_clean:
        cmd.extend(["-pl", mod_clean, "-am"])

    # Populate target/classes for multi-module sibling dependencies without aborting on old-code compile errors
    cmd.extend([
        "test-compile",
        "-Dmaven.compiler.failOnError=false",
        f"org.openrewrite.maven:rewrite-maven-plugin:{pver}:{goal}",
        f"-Drewrite.recipeArtifactCoordinates={','.join(coords)}",
        f"-Drewrite.activeRecipes={','.join(recipes)}",
        "-Drewrite.exportDatatables=false",
    ])
    return cmd


def _diagnose_maven_failure(log_text: str) -> tuple[str, str]:
    lines = log_text.splitlines()
    err_lines: list[str] = []
    capturing = False
    for ln in lines:
        if ln.startswith("[ERROR]"):
            capturing = True
            err_lines.append(ln)
            if len(err_lines) >= 20:
                break
        elif capturing:
            break
    err_block = "\n".join(err_lines).strip()
    low = log_text.lower()
    if "outofmemoryerror" in low or "java heap space" in low:
        cause = "OutOfMemoryError during Maven/OpenRewrite execution — increase heap with `MAVEN_OPTS=-Xmx2g`."
    elif "offline" in low and ("not been downloaded" in low or "cannot access central" in low):
        cause = "Offline mode (`UPGRADE_MAVEN_OFFLINE=true`) missing plugin/recipe artifact in `~/.m2`; run `mvn -B dependency:get` or disable offline mode."
    elif "could not find artifact" in low or "plugin" in low and "not found" in low:
        cause = "Missing Maven plugin, parent POM, or recipe artifact in `~/.m2` / configured repositories."
    elif "failed to parse" in low or "parseexception" in low:
        cause = "OpenRewrite failed to parse a source or resource file."
    else:
        cause = "Maven exited with a build error; inspect the first `[ERROR]` block above."
    return err_block or "\n".join(lines[-20:]), cause


def parse_dryrun_log(log_text: str) -> tuple[dict[str, list[str]], str, str, str, str]:
    """Parse OpenRewrite dryRun/run Maven log for `{file_rel: [recipes]}`, patch_path, time_saved, err, cause."""
    file_recipes: dict[str, list[str]] = {}
    patch_file = ""
    time_saved = ""
    cur_file: Optional[str] = None
    expect_patch_path = False

    for raw in log_text.splitlines():
        if not raw.strip():
            continue
        if expect_patch_path:
            expect_patch_path = False
            m_p = re.match(r"^\[WARNING\]\s+(.+?)\s*$", raw)
            if m_p:
                patch_file = m_p.group(1).strip()
                continue

        m_hdr = re.match(
            r"^\[WARNING\]\s+These recipes (?:would make|made) changes to\s+(.+?):\s*$",
            raw,
        )
        if m_hdr:
            cur_file = m_hdr.group(1).strip().replace("\\", "/")
            file_recipes.setdefault(cur_file, [])
            continue

        if raw.startswith("[WARNING] Patch file available:"):
            cur_file = None
            expect_patch_path = True
            continue

        m_ts = re.match(r"^\[WARNING\]\s+Estimate time saved:\s*(.+)$", raw)
        if m_ts:
            cur_file = None
            time_saved = m_ts.group(1).strip()
            continue

        if cur_file is not None:
            m_rec = re.match(r"^\[WARNING\]\s+([A-Za-z0-9_.$]+)\s*$", raw)
            if m_rec:
                rid = m_rec.group(1)
                if rid not in file_recipes[cur_file]:
                    file_recipes[cur_file].append(rid)
            else:
                cur_file = None

    err_block, cause = _diagnose_maven_failure(log_text)
    return file_recipes, patch_file, time_saved, err_block, cause


def parse_unified_patch(
    patch_text: str,
    file_recipes: Optional[dict[str, list[str]]] = None,
) -> list[PatchFileSummary]:
    """Parse a unified git-style patch into per-file `+`/`-` stats, status, and full hunk text."""
    if not patch_text.strip():
        return []

    chunks = re.split(r"(?m)^(?=diff --git )", patch_text)
    summaries: list[PatchFileSummary] = []
    rec_map = file_recipes or {}

    for chunk in chunks:
        if not chunk.strip().startswith("diff --git "):
            continue
        lines = chunk.splitlines()
        hdr_m = re.match(r"^diff --git a/(.+?) b/(.+?)\s*$", lines[0])
        if not hdr_m:
            continue
        a_path = hdr_m.group(1).replace("\\", "/")
        b_path = hdr_m.group(2).replace("\\", "/")

        status = "modified"
        if any(ln.startswith("new file mode") or ln.strip() == "--- /dev/null" for ln in lines[:6]):
            status = "added"
        elif any(ln.startswith("deleted file mode") or ln.strip() == "+++ /dev/null" for ln in lines[:6]):
            status = "deleted"

        rel_path = a_path if status == "deleted" else b_path
        added = deleted = 0
        in_hunk = False
        for ln in lines:
            if ln.startswith("@@ "):
                in_hunk = True
                continue
            if not in_hunk:
                continue
            if ln.startswith("+") and not ln.startswith("+++"):
                added += 1
            elif ln.startswith("-") and not ln.startswith("---"):
                deleted += 1

        recipes = tuple(rec_map.get(rel_path, []))
        summaries.append(
            PatchFileSummary(
                path=rel_path,
                status=status,
                added=added,
                deleted=deleted,
                recipes=recipes,
                diff_text=chunk.strip(),
            )
        )

    return summaries


def analyze_dry_run(
    log_text: str,
    patch_text: str,
    returncode: int,
    project: Optional[ProjectModel] = None,
) -> DryRunAnalysis:
    """Combine Maven log and `rewrite.patch` into a structured `DryRunAnalysis`."""
    file_recipes, patch_file, time_saved, err_block, cause = parse_dryrun_log(log_text)
    succeeded = (returncode == 0) and ("BUILD FAILURE" not in log_text)
    if not succeeded:
        return DryRunAnalysis(
            succeeded=False,
            patch_file=patch_file,
            error_block=err_block,
            likely_cause=cause,
        )

    files = parse_unified_patch(patch_text, file_recipes)
    by_recipe: dict[str, int] = {}
    by_module: dict[str, int] = {}

    mod_prefixes: list[tuple[str, str]] = []
    if project:
        for m in project.modules:
            if m.rel_folder and m.rel_folder != ".":
                mod_prefixes.append((m.rel_folder.rstrip("/") + "/", m.name))

    for pf in files:
        for rid in pf.recipes:
            by_recipe[rid] = by_recipe.get(rid, 0) + 1
        matched_mod = "(root)"
        for pref, mname in mod_prefixes:
            if pf.path.startswith(pref):
                matched_mod = mname
                break
        by_module[matched_mod] = by_module.get(matched_mod, 0) + 1

    return DryRunAnalysis(
        succeeded=True,
        files=files,
        by_recipe=by_recipe,
        by_module=by_module,
        patch_file=patch_file,
        estimated_time_saved=time_saved,
    )


def format_gradle_rewrite_instructions(ctx: "UpgradeContext", recipes: list[str]) -> str:
    """Return copy-pasteable OpenRewrite Gradle configuration without executing Gradle."""
    active_lines = "\n".join(f'    activeRecipe("{r}")' for r in recipes)
    return "\n".join([
        "ℹ️ Gradle builds are read statically and never executed by this server.",
        "Run OpenRewrite locally using the Gradle plugin in `build.gradle.kts`:",
        "",
        "```kotlin",
        "plugins {",
        '    id("org.openrewrite.rewrite") version "6.27.0"',
        "}",
        "",
        "rewrite {",
        active_lines,
        "}",
        "```",
        "",
        "Then run:",
        "  ./gradlew rewriteDryRun",
    ])
