"""
Path guard, bounded directory walking, archive zip-bomb checks, subprocess sandboxing,
centralized redaction, and output-size clamping.

Author: Pawan Gunjkar (pawangunjkar@gmail.com)
Ported from java-incident-triage-mcp.
"""

from __future__ import annotations

import functools
import inspect
import os
import re
import shlex
import shutil
import subprocess
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable, Optional

from java_upgrade_planner_mcp.redact import redact_text

if TYPE_CHECKING:
    from java_upgrade_planner_mcp.context import UpgradeContext

OUTPUT_CHAR_LIMIT = 40_000
SUBPROCESS_OUTPUT_LIMIT = 8 * 1024 * 1024  # 8 MB
MAX_ARCHIVE_ENTRY_BYTES = 64 * 1024 * 1024  # 64 MB per nested entry
MAX_ARCHIVE_TOTAL_BYTES = 2 * 1024 * 1024 * 1024  # 2 GB total uncompressed budget per call
MAX_WALK_FILES = 200_000

SKIP_DIRS_DEFAULT = frozenset({
    ".git",
    "node_modules",
    "target",
    "build",
    ".gradle",
    ".idea",
    "out",
})

_ALLOWED_EXECUTABLES = frozenset({"git", "mvn", "mvn.cmd", "mvnw", "mvnw.cmd", "java", "javac", "jdeps"})
_WRAPPER_EXECUTABLES = frozenset({"mvnw", "mvnw.cmd"})

_GIT_REF_RE = re.compile(r"^[A-Za-z0-9._/@^~{}-]{1,200}$")
_RECIPE_ID_RE = re.compile(r"^[A-Za-z0-9_.$]+$")
_MVN_COORDS_RE = re.compile(r"^[A-Za-z0-9._-]+(:[A-Za-z0-9._-]+){1,3}$")
_MODULE_NAME_RE = re.compile(r"^[A-Za-z0-9._/-]+$")
_SHELL_META_RE = re.compile(r"[;&|`$><\r\n]")


class SafetyError(ValueError):
    """Structured user-facing safety rejection starting with ❌."""


class PathGuardError(SafetyError):
    """Raised when a path violates UPGRADE_ALLOWED_ROOTS or Windows/UNC/NUL safety checks."""


def _clamp(value: int, lo: int, hi: int, default: Optional[int] = None) -> int:
    try:
        v = int(value)
    except (TypeError, ValueError):
        v = default if default is not None else lo
    return max(lo, min(hi, v))


def clamp_output(text: str, limit: int = OUTPUT_CHAR_LIMIT, hint: str = "") -> str:
    """Cap tool output at `limit` characters on a clean line boundary with a clear truncation notice."""
    if len(text) <= limit:
        return text
    note = f"\n\n⚠️ Output truncated at {limit:,} characters (total {len(text):,})."
    if hint:
        note += f" {hint}"
    budget = max(200, limit - len(note))
    cut = text[:budget]
    last_nl = cut.rfind("\n")
    if last_nl > budget // 2:
        cut = cut[:last_nl]
    return cut + note


def _finalize_output(result: Any) -> Any:
    if isinstance(result, str):
        return clamp_output(redact_text(result))
    return result


def _guarded(fn: Callable[..., Any]) -> Callable[..., Any]:
    """Wrap sync or async MCP tool handlers with exception shielding, centralized redaction, and 40 KB cap."""
    if inspect.iscoroutinefunction(fn):
        @functools.wraps(fn)
        async def _async_wrapper(*args: Any, **kwargs: Any) -> Any:
            try:
                res = await fn(*args, **kwargs)
            except SafetyError as exc:
                msg = str(exc)
                res = msg if msg.startswith(("❌", "⚠️", "ℹ️")) else f"❌ {msg}"
            except Exception as exc:
                res = f"❌ Unexpected error in {fn.__name__}: {type(exc).__name__}: {exc}"
            return _finalize_output(res)

        return _async_wrapper

    @functools.wraps(fn)
    def _sync_wrapper(*args: Any, **kwargs: Any) -> Any:
        try:
            res = fn(*args, **kwargs)
        except SafetyError as exc:
            msg = str(exc)
            res = msg if msg.startswith(("❌", "⚠️", "ℹ️")) else f"❌ {msg}"
        except Exception as exc:
            res = f"❌ Unexpected error in {fn.__name__}: {type(exc).__name__}: {exc}"
        return _finalize_output(res)

    return _sync_wrapper


def _is_unc_path(raw: str) -> bool:
    return raw.startswith(("\\\\", "//")) and not raw.startswith(("\\\\.\\", "\\\\?\\"))


def resolve_allowed(raw_path: str | Path, allowed_roots: tuple[Path, ...]) -> Path:
    """Resolve `raw_path` and verify it lies inside `allowed_roots`."""
    raw_str = str(raw_path).strip()
    if not raw_str:
        raise PathGuardError("❌ Empty file path.")
    if "\x00" in raw_str:
        raise PathGuardError("❌ Invalid path containing NUL byte.")
    if raw_str.startswith(("\\\\.\\", "\\\\?\\")):
        raise PathGuardError(f"❌ Device paths are not allowed: {raw_str}")

    if _is_unc_path(raw_str):
        unc_allowed = any(_is_unc_path(str(r)) for r in allowed_roots)
        if not unc_allowed:
            raise PathGuardError(f"❌ UNC path rejected because no UNC root is in UPGRADE_ALLOWED_ROOTS: {raw_str}")

    try:
        expanded = Path(raw_str).expanduser()
        resolved = expanded.resolve()
    except OSError as exc:
        raise PathGuardError(f"❌ Could not resolve path {raw_str!r}: {exc}") from exc

    resolved_roots = [r.resolve() for r in allowed_roots]
    for root in resolved_roots:
        try:
            resolved.relative_to(root)
            return resolved
        except ValueError:
            continue

    roots_display = ", ".join(str(r) for r in resolved_roots)
    raise PathGuardError(
        f"❌ Path '{resolved}' is outside UPGRADE_ALLOWED_ROOTS ({roots_display}). "
        "Add its parent folder to UPGRADE_ALLOWED_ROOTS to allow reading it."
    )


def _is_within_any_root(candidate: Path, resolved_roots: list[Path]) -> bool:
    try:
        res = candidate.resolve()
    except OSError:
        return False
    for root in resolved_roots:
        try:
            res.relative_to(root)
            return True
        except ValueError:
            continue
    return False


def walk_allowed(
    root: Path,
    allowed_roots: tuple[Path, ...],
    *,
    include_build_dirs: bool = False,
    max_files: int = MAX_WALK_FILES,
) -> tuple[list[Path], bool]:
    """Bounded directory walk that skips VCS/build dirs and refuses symlink/junction escapes."""
    safe_root = resolve_allowed(root, allowed_roots)
    resolved_roots = [r.resolve() for r in allowed_roots]
    skip_dirs = {".git", "node_modules", ".gradle", ".idea"} if include_build_dirs else set(SKIP_DIRS_DEFAULT)
    is_junction = getattr(os.path, "isjunction", lambda _p: False)

    collected: list[Path] = []
    hit_limit = False

    for dirpath, dirnames, filenames in os.walk(safe_root, followlinks=False):
        cur_dir = Path(dirpath)
        if not _is_within_any_root(cur_dir, resolved_roots):
            dirnames[:] = []
            continue

        kept_dirs: list[str] = []
        for d in sorted(dirnames):
            if d in skip_dirs:
                continue
            dpath = cur_dir / d
            if dpath.is_symlink() or is_junction(str(dpath)):
                if not _is_within_any_root(dpath, resolved_roots):
                    continue
            kept_dirs.append(d)
        dirnames[:] = kept_dirs

        for fname in sorted(filenames):
            fpath = cur_dir / fname
            if fpath.is_symlink() and not _is_within_any_root(fpath, resolved_roots):
                continue
            collected.append(fpath)
            if len(collected) >= max_files:
                hit_limit = True
                return collected, hit_limit

    return collected, hit_limit


def is_safe_zip_entry(name: str) -> bool:
    """Reject archive entry paths with traversal (`..`), absolute paths, or Windows drive letters."""
    if not name or "\x00" in name:
        return False
    norm = name.replace("\\", "/")
    if norm.startswith("/") or re.match(r"^[A-Za-z]:", norm):
        return False
    parts = [p for p in norm.split("/") if p]
    return ".." not in parts


def validate_git_ref(ref: str) -> str:
    """Validate a git ref/revision against an allowlist regex and disallow leading '-'."""
    cleaned = ref.strip()
    if not cleaned:
        raise SafetyError("❌ Empty git ref.")
    if cleaned.startswith("-"):
        raise SafetyError(f"❌ Invalid git ref (cannot start with '-'): {cleaned!r}")
    if not _GIT_REF_RE.fullmatch(cleaned):
        raise SafetyError(f"❌ Invalid git ref characters: {cleaned!r}")
    return cleaned


def validate_recipe_id(recipe_id: str) -> str:
    """Validate an OpenRewrite recipe id against `^[A-Za-z0-9_.$]+$`."""
    cleaned = recipe_id.strip()
    if not cleaned or not _RECIPE_ID_RE.fullmatch(cleaned):
        raise SafetyError(
            f"❌ Invalid OpenRewrite recipe id {recipe_id!r}. Expected a dotted identifier like 'org.openrewrite.java.migrate.UpgradeToJava17'."
        )
    return cleaned


def validate_maven_coords(coords: str) -> str:
    """Validate Maven coordinates (`groupId:artifactId[:version][:classifier]`)."""
    cleaned = coords.strip()
    if not cleaned or not _MVN_COORDS_RE.fullmatch(cleaned):
        raise SafetyError(
            f"❌ Invalid Maven coordinates {coords!r}. Expected 'groupId:artifactId[:version]'."
        )
    return cleaned


def validate_module_name(module: str) -> str:
    """Validate a Maven module name / relative path against `^[A-Za-z0-9._/-]+$` with no `..`."""
    cleaned = module.strip()
    if not cleaned:
        return ""
    if cleaned.startswith("/") or ".." in cleaned.split("/") or not _MODULE_NAME_RE.fullmatch(cleaned):
        raise SafetyError(
            f"❌ Invalid module name {module!r}. Expected a relative module folder or artifactId."
        )
    return cleaned


def validate_maven_args(raw_args: str, allowed_roots: tuple[Path, ...]) -> list[str]:
    """Parse and validate `UPGRADE_MAVEN_ARGS`: disallow `-Dexec.*` and `-Dmaven.repo.local` outside allowed roots."""
    if not raw_args or not raw_args.strip():
        return []
    if _SHELL_META_RE.search(raw_args):
        raise SafetyError("❌ UPGRADE_MAVEN_ARGS contains disallowed shell metacharacters.")

    try:
        tokens = shlex.split(raw_args, posix=(os.name != "nt"))
    except ValueError as exc:
        raise SafetyError(f"❌ Could not parse UPGRADE_MAVEN_ARGS: {exc}") from exc

    cleaned: list[str] = []
    for raw_tok in tokens:
        tok = raw_tok.strip('"').strip("'") if os.name == "nt" else raw_tok
        if not tok:
            continue
        low = tok.lower()
        if low.startswith("-dexec.") or low == "-dexec":
            raise SafetyError(f"❌ Disallowed Maven argument in UPGRADE_MAVEN_ARGS: {tok}")
        if low.startswith("-dmaven.repo.local="):
            repo_val = tok.split("=", 1)[1].strip()
            resolve_allowed(repo_val, allowed_roots)
        cleaned.append(tok)
    return cleaned


def _normalize_exe_name(exe: str) -> str:
    base = os.path.basename(exe).lower()
    if base.endswith(".exe"):
        base = base[:-4]
    return base


def _truncate_output(text: str, limit: int = SUBPROCESS_OUTPUT_LIMIT) -> str:
    if len(text) <= limit:
        return text
    return text[:limit] + f"\n... [truncated at {limit:,} chars]"


def run_tool(
    args: list[str],
    cwd: Path,
    timeout: int = 30,
    extra_env: Optional[dict[str, Optional[str]]] = None,
    *,
    allow_build: bool = False,
) -> tuple[int, str, str]:
    """Run an allowlisted external executable without a shell and with bounded UTF-8 output."""
    if not args:
        raise SafetyError("❌ No executable specified.")
    exe_raw = args[0]
    exe_key = _normalize_exe_name(exe_raw)
    if exe_key not in _ALLOWED_EXECUTABLES:
        raise SafetyError(f"❌ Executable {exe_raw!r} is not on the allowlist ({sorted(_ALLOWED_EXECUTABLES)}).")
    if exe_key in _WRAPPER_EXECUTABLES and not allow_build:
        raise SafetyError(
            "❌ Running a project Maven wrapper (mvnw) is disabled unless UPGRADE_ALLOW_BUILD=true."
        )

    exe_path = Path(exe_raw)
    if exe_path.is_absolute() or os.sep in exe_raw or "/" in exe_raw:
        resolved_exe = str(exe_path) if exe_path.exists() else None
    else:
        resolved_exe = shutil.which(exe_raw)
        if not resolved_exe and exe_key == "mvn":
            resolved_exe = shutil.which("mvn.cmd")
    if not resolved_exe:
        return 127, "", f"{exe_raw} not found on PATH"

    env = os.environ.copy()
    if extra_env:
        for k, v in extra_env.items():
            if v is None:
                env.pop(k, None)
            else:
                env[k] = v

    try:
        proc = subprocess.run(
            [resolved_exe, *args[1:]],
            cwd=str(cwd),
            shell=False,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=max(1, int(timeout)),
            env=env,
        )
        return proc.returncode, _truncate_output(proc.stdout or ""), _truncate_output(proc.stderr or "")
    except subprocess.TimeoutExpired as exc:
        out = exc.stdout.decode("utf-8", errors="replace") if isinstance(exc.stdout, bytes) else (exc.stdout or "")
        err = exc.stderr.decode("utf-8", errors="replace") if isinstance(exc.stderr, bytes) else (exc.stderr or "")
        return 124, _truncate_output(out), f"Command timed out after {timeout}s\n{_truncate_output(err)}".strip()
    except OSError as exc:
        return 126, "", f"Failed to execute {exe_raw}: {exc}"


def run_git(
    subargs: list[str],
    repo_root: Path,
    ctx: "UpgradeContext",
    timeout: int = 30,
) -> tuple[int, str, str]:
    """Run read-only git commands with fsmonitor/hooks/ext-diff/textconv disabled."""
    if not subargs:
        raise SafetyError("❌ Empty git command.")
    subcmd = subargs[0]
    if subcmd not in {"rev-parse", "ls-files", "log", "show"}:
        raise SafetyError(f"❌ Git subcommand {subcmd!r} is disabled (read-only operations only).")

    safe_root = resolve_allowed(repo_root, ctx.settings.allowed_roots)
    hooks_dir = str(ctx.empty_hooks_dir())
    hardened_subargs = list(subargs)
    if subcmd in {"log", "show"}:
        extra: list[str] = []
        if "--no-ext-diff" not in hardened_subargs:
            extra.append("--no-ext-diff")
        if "--no-textconv" not in hardened_subargs:
            extra.append("--no-textconv")
        hardened_subargs[1:1] = extra

    full_args = [
        "git",
        "--no-pager",
        "-c",
        "core.fsmonitor=false",
        "-c",
        f"core.hooksPath={hooks_dir}",
        *hardened_subargs,
    ]
    git_env = {
        "GIT_TERMINAL_PROMPT": "0",
        "GIT_OPTIONAL_LOCKS": "0",
    }
    return run_tool(
        full_args,
        cwd=safe_root,
        timeout=timeout,
        extra_env=git_env,
    )
