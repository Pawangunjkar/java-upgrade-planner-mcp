"""
JVM flag extraction and real-JDK verification (`<target java> <flag> -version`).

Author: Pawan Gunjkar (pawangunjkar@gmail.com)
"""

from __future__ import annotations

import os
import re
import shutil
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Optional

from java_upgrade_planner_mcp.rules import JvmFlagMatcher, Rule
from java_upgrade_planner_mcp.safety import run_tool, walk_allowed

if TYPE_CHECKING:
    from java_upgrade_planner_mcp.context import UpgradeContext
    from java_upgrade_planner_mcp.project import ProjectModel


@dataclass(frozen=True)
class FoundFlag:
    flag: str
    file_rel: str
    line: int
    source_kind: str


@dataclass(frozen=True)
class FlagCheckResult:
    flag: str
    status: str  # "ok" | "ignored with warning" | "fails to start" | "not run" | "unchecked"
    checked_on: str
    message: str
    known_replacement: str = ""


# Verified against JDK 25 (25.0.1) runs and JDK release notes (recorded in DECISIONS.md).
KNOWN_FLAG_NOTES: dict[str, str] = {
    "MaxPermSize": "PermGen removed in JDK 8; `-XX:MaxPermSize` fails to start on JDK 25 (use `-XX:MaxMetaspaceSize`).",
    "PermSize": "PermGen removed in JDK 8; `-XX:PermSize` fails to start on JDK 25 (use `-XX:MetaspaceSize`).",
    "UseConcMarkSweepGC": "CMS GC removed in JDK 14 (JEP 363); fails to start on JDK 25 (use G1 `-XX:+UseG1GC` or ZGC).",
    "UseParNewGC": "ParNew GC removed alongside CMS; fails to start on JDK 25.",
    "PrintGCDateStamps": "Legacy GC logging flags removed in JDK 9 (JEP 158); fails to start on JDK 25 (use `-Xlog:gc*:file=<path>:time,uptime`).",
    "PrintGCTimeStamps": "Legacy GC logging flags removed in JDK 9 (JEP 158); fails to start on JDK 25 (use `-Xlog:gc*:...`).",
    "PrintGCDetails": "Legacy GC logging flags removed in JDK 9 (JEP 158); use `-Xlog:gc*`.",
    "Xloggc": "`-Xloggc` is deprecated on JDK 9+ (warning on JDK 25); use `-Xlog:gc:file=<path>`.",
    "AggressiveOpts": "Removed in JDK 12; fails to start on JDK 25.",
    "UseBiasedLocking": "Biased locking deprecated in JDK 15 (JEP 374) and removed in JDK 18+; fails to start on JDK 25.",
    "illegal-access": "`--illegal-access` was removed in JDK 17 (JEP 403); ignored with warning on JDK 25 (use `--add-opens` only as stop-gap).",
    "java.security.manager": "Security Manager deprecated in JDK 17 (JEP 411); `-Djava.security.manager=allow` fails on JDK 24+ (JEP 486).",
}

_FLAG_TOKEN_RE = re.compile(r"(?:^|[\s\"'])(-(?:XX:[^\s\"']+|X[^\s\"']+|D[^\s\"']+)|--(?:illegal-access|add-opens|add-exports)(?:=[^\s\"']+|\s+[^\s\"']+))")


def _extract_flags_from_line(line: str) -> list[str]:
    flags: list[str] = []
    for m in _FLAG_TOKEN_RE.finditer(line):
        tok = m.group(1).strip().strip('"').strip("'")
        if not tok:
            continue
        # Only track JVM-relevant flags (skip generic app -D properties unless known JVM/security/locale/encoding)
        if tok.startswith("-D") and not any(
            k in tok
            for k in ("java.security.manager", "java.locale.providers", "file.encoding", "jdk.")
        ):
            continue
        flags.append(tok)
    return flags


def extract_jvm_flags(project: "ProjectModel", ctx: "UpgradeContext") -> list[FoundFlag]:
    """Find JVM flags across Dockerfiles, scripts, .mvn/jvm.config, pom.xml argLine, K8s YAML, and application.yml."""
    files, _ = walk_allowed(project.repo_root, ctx.settings.allowed_roots, include_build_dirs=False)
    found: list[FoundFlag] = []

    for p in files:
        rel = p.relative_to(project.repo_root).as_posix()
        low = p.name.lower()

        is_docker = low.startswith("dockerfile")
        is_script = low.endswith((".sh", ".bat", ".cmd")) or low == "setenv.sh"
        is_jvm_cfg = rel == ".mvn/jvm.config"
        is_yaml = low.endswith((".yml", ".yaml"))

        if not (is_docker or is_script or is_jvm_cfg or is_yaml):
            continue

        try:
            lines = p.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            continue

        for idx, line in enumerate(lines, start=1):
            s = line.strip()
            if not s or s.startswith("#") or (low.endswith((".bat", ".cmd")) and s.lower().startswith("rem ")):
                continue
            if is_docker and not re.search(r"\b(?:JAVA_OPTS|JAVA_TOOL_OPTIONS|JDK_JAVA_OPTIONS|ENTRYPOINT|CMD|java)\b", line):
                continue
            if is_yaml and not re.search(r"\b(?:JAVA_OPTS|JAVA_TOOL_OPTIONS|JDK_JAVA_OPTIONS|jvmArgs|jvm_options)\b", line):
                continue
            for fl in _extract_flags_from_line(line):
                found.append(FoundFlag(flag=fl, file_rel=rel, line=idx, source_kind=p.name))

    # Also collect flags from Maven surefire/failsafe <argLine>
    for mod in project.modules:
        for pl in mod.plugins:
            if pl.artifact_id in ("maven-surefire-plugin", "maven-failsafe-plugin") and pl.surefire_arg_line:
                for fl in _extract_flags_from_line(" " + pl.surefire_arg_line):
                    found.append(FoundFlag(flag=fl, file_rel=pl.pom_rel, line=pl.line, source_kind=pl.artifact_id))

    return found


def select_java_binary(target_java: int, ctx: "UpgradeContext") -> tuple[Optional[str], str, bool]:
    """Return `(java_exe, label, exact_target_match)` for running flag checks."""
    jdk_home = ctx.settings.jdks.get(str(target_java))
    if jdk_home:
        exe = jdk_home / "bin" / ("java.exe" if os.name == "nt" else "java")
        if exe.is_file():
            return str(exe), f"JDK {target_java}", True

    path_java = shutil.which("java")
    if path_java:
        code, out, err = run_tool([path_java, "-version"], cwd=Path.cwd(), timeout=10)
        combined = (out or "") + "\n" + (err or "")
        vm = re.search(r'version\s+"(\d+)(?:\.(\d+))?', combined)
        ver_lbl = f"JDK {vm.group(1)}" if vm else "PATH java"
        exact = bool(vm and vm.group(1) == str(target_java))
        return path_java, ver_lbl, exact
    return None, "unavailable", False


def _known_note_for_flag(flag: str) -> str:
    for key, note in KNOWN_FLAG_NOTES.items():
        if key in flag:
            return note
    return ""


# Options come from the project, so only harmless forms are given to a real JVM. Anything that can name
# a file, a class or a command (-XX:VMOptionsFile, -XX:OnError, -Xrun, -Xlog:...:file) is never run.
_RUNNABLE_FLAG_RE = re.compile(
    r"-XX:[+-](?!ReadVMOptionsFile)\w+"
    r"|-XX:\w+=\d+(?:\.\d+)?[kKmMgGtT]?"
    r"|-X(?:ms|mx|mn|ss)\d+[kKmMgGtT]?"
    r"|-X(?:int|comp|mixed|batch|rs|noclassgc|incgc|future)"
    r"|-Xlog:[\w+*=,]+"
    r"|-D(?:file\.encoding|java\.locale\.providers)=[\w,.-]+"
    r"|-Djava\.security\.manager(?:=(?:allow|disallow))?"
    r"|--illegal-access=\w+"
    r"|--add-(?:opens|exports)[=\s]+[\w./]+=[\w.,-]+"
)


def is_runnable_flag(flag: str) -> bool:
    """True when the option can be tried on a real JVM without touching files or starting programs."""
    return _RUNNABLE_FLAG_RE.fullmatch(flag) is not None


def check_flag_on_jdk(flag: str, java_exe: str, checked_label: str, exact_match: bool) -> FlagCheckResult:
    """Run `<java_exe> <flag> -version` with `JAVA_TOOL_OPTIONS` unset and classify exit/output."""
    env_override: dict[str, Optional[str]] = {"JAVA_TOOL_OPTIONS": None, "JDK_JAVA_OPTIONS": None}
    note = _known_note_for_flag(flag)
    if not is_runnable_flag(flag):
        return FlagCheckResult(
            flag=flag,
            status="not run",
            checked_on="read only",
            message="It can name a file, class or command, so check it by hand.",
            known_replacement=note,
        )
    parts = flag.split()
    with tempfile.TemporaryDirectory(prefix="flag-check-") as empty:
        code, out, err = run_tool([java_exe, *parts, "-version"], cwd=Path(empty), timeout=10, extra_env=env_override)
    combined = ((out or "") + "\n" + (err or "")).strip()
    checked_on = checked_label if exact_match else f"{checked_label}, not on requested target"

    if code != 0:
        first_err = next((ln.strip() for ln in combined.splitlines() if ln.strip() and not ln.startswith("NOTE:")), f"exit code {code}")
        return FlagCheckResult(
            flag=flag,
            status="fails to start",
            checked_on=checked_on,
            message=first_err,
            known_replacement=note,
        )

    warn_lines = [
        ln.strip()
        for ln in combined.splitlines()
        if any(w in ln.lower() for w in ("warning", "deprecated", "ignoring option", "obsolete"))
    ]
    if warn_lines:
        return FlagCheckResult(
            flag=flag,
            status="ignored with warning",
            checked_on=checked_on,
            message=warn_lines[0],
            known_replacement=note,
        )

    return FlagCheckResult(
        flag=flag,
        status="ok",
        checked_on=checked_on,
        message="",
        known_replacement=note,
    )


RULES: tuple[Rule, ...] = (
    Rule(
        id="FLG-001",
        title="Removed or deprecated JVM flags in startup/build configuration",
        targets=frozenset({"java11", "java17", "java21"}),
        severity="blocker",
        matchers=(
            JvmFlagMatcher(
                re.compile(
                    r"^-(?:XX:[+-]?(?:MaxPermSize|PermSize|UseConcMarkSweepGC|UseParNewGC|"
                    r"PrintGCDateStamps|PrintGCTimeStamps|PrintGCDetails|AggressiveOpts|UseBiasedLocking)|Xloggc:)"
                )
            ),
        ),
        explanation="Legacy PermGen, CMS GC, BiasedLocking, AggressiveOpts, and old GC logging flags fail to start or emit warnings on JDK 17/21+.",
        fix="Remove deleted flags and migrate `-Xloggc` / `-XX:+PrintGCDateStamps` to unified GC logging (`-Xlog:gc*:...`).",
        automated_by=(),
        effort=(0.5, 0.25),
        reference="https://openjdk.org/jeps/158",
    ),
)
