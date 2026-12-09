"""
Maven (`javac`) and Gradle build-log parser, error template grouping, and rule mapping.

Author: Pawan Gunjkar (pawangunjkar@gmail.com)
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Optional

# Maven javac: [ERROR] /path/File.java:[line,col] message
_MVN_JAVAC_RE = re.compile(r"^\[ERROR\]\s+(.+?):\[(\d+),(\d+)\]\s+(.+)$")
# Gradle javac: /path/File.java:line: error: message
_GRADLE_JAVAC_RE = re.compile(r"^(.+?\.java):(\d+):\s*error:\s+(.+)$")
# Gradle Kotlin: e: file:///path/File.kt:line:col message  OR  e: /path/File.kt: (line, col): message
_GRADLE_KOTLIN_RE = re.compile(r"^e:\s+(?:file:///?)?(.+?):(?:\s*\((\d+),\s*(\d+)\):|(\d+):(\d+))\s+(.+)$")
# Maven reactor summary: [INFO] shop-common ... FAILURE [  2.872 s]
_MVN_REACTOR_RE = re.compile(r"^\[INFO\]\s+([A-Za-z0-9._-]+)\s+\.{2,}\s+(SUCCESS|FAILURE|SKIPPED)\b")
# Gradle task failure: > Task :shop-common:compileJava FAILED
_GRADLE_TASK_RE = re.compile(r"^>\s+Task\s+(:[^\s]+)\s+(FAILED|UP-TO-DATE|FROM-CACHE|NO-SOURCE)?")

_FOLLOWUP_RE = re.compile(r"^(?:\[ERROR\])?\s+(symbol:|location:|return type |required:|found:|reason:)(.*)$")

_JAVAX_TO_RULE = {
    "javax.servlet": "JKT-servlet",
    "javax.persistence": "JKT-persistence",
    "javax.validation": "JKT-validation",
    "javax.annotation": "JKT-annotation",
    "javax.transaction": "JKT-transaction",
    "javax.ws.rs": "JKT-ws-rs",
    "javax.inject": "JKT-inject",
    "javax.enterprise": "JKT-enterprise",
    "javax.ejb": "JKT-ejb",
    "javax.jms": "JKT-jms",
    "javax.mail": "JKT-mail",
    "javax.xml.bind": "JKT-xml-bind",
    "jakarta.xml.bind": "J11-001a",
    "javax.json.bind": "JKT-json-bind",
    "javax.json": "JKT-json",
    "javax.websocket": "JKT-websocket",
    "javax.activation": "JKT-activation",
    "javax.el": "JKT-el",
    "javax.faces": "JKT-faces",
    "javax.batch": "JKT-batch",
    "javax.interceptor": "JKT-interceptor",
    "javax.decorator": "JKT-decorator",
    "javax.resource": "JKT-resource",
    "javax.security.enterprise": "JKT-security-enterprise",
    "javax.security.auth.message": "JKT-security-auth-message",
    "javax.security.jacc": "JKT-security-jacc",
    "javax.xml.soap": "JKT-xml-soap",
    "javax.xml.ws": "JKT-xml-ws",
    "javax.jws": "JKT-jws",
}


@dataclass(frozen=True)
class CompilerError:
    file: str
    line: int
    col: int
    message: str
    details: tuple[str, ...] = ()
    module: str = "(root)"
    template: str = ""
    rule_id: str = "unclassified"


@dataclass(frozen=True)
class CompilerErrorGroup:
    template: str
    rule_id: str
    count: int
    modules: tuple[str, ...]
    locations: tuple[str, ...]  # first 3 file:line samples
    sample_detail: str = ""


@dataclass
class BuildLogAnalysis:
    build_tool: str  # "maven" | "gradle"
    succeeded: bool
    module_statuses: dict[str, str] = field(default_factory=dict)  # module -> SUCCESS|FAILURE|SKIPPED
    errors: list[CompilerError] = field(default_factory=list)
    groups: list[CompilerErrorGroup] = field(default_factory=list)
    failed_tasks: list[str] = field(default_factory=list)


def _normalize_file_path(raw: str, repo_hint: str = "") -> str:
    norm = raw.strip().replace("\\", "/")
    if norm.startswith("/") and len(norm) > 2 and norm[2] == ":":
        # Strip leading slash from Maven Windows path `/C:/Users/...`
        norm = norm[1:]
    if repo_hint:
        rh = repo_hint.replace("\\", "/").rstrip("/") + "/"
        low_n = norm.lower()
        low_r = rh.lower()
        idx = low_n.find(low_r)
        if idx != -1:
            norm = norm[idx + len(rh) :]
        else:
            # Strip temp workcopy prefix up to `/repo/`
            marker = "/repo/"
            mi = low_n.find(marker)
            if mi != -1:
                norm = norm[mi + len(marker) :]
    else:
        marker = "/repo/"
        mi = norm.lower().find(marker)
        if mi != -1:
            norm = norm[mi + len(marker) :]
        elif "/src/" in norm:
            # Trim up to module folder before /src/
            s_idx = norm.find("/src/")
            prefix = norm[:s_idx]
            mod_seg = prefix.rsplit("/", 1)[-1]
            norm = f"{mod_seg}{norm[s_idx:]}" if mod_seg else norm[s_idx + 1 :]
    return norm


def _infer_module(norm_file: str, known_modules: tuple[str, ...]) -> str:
    for m in known_modules:
        if norm_file.startswith(m + "/"):
            return m
    if "/src/" in norm_file:
        return norm_file.split("/src/", 1)[0].rsplit("/", 1)[-1] or "(root)"
    return "(root)"


def _templatize_message(msg: str, details: tuple[str, ...]) -> str:
    joined = msg + " " + " ".join(details)
    m = re.match(r"^package\s+([A-Za-z0-9_.$]+)\s+does not exist$", msg)
    if m:
        return "package {pkg} does not exist"
    if msg == "cannot find symbol":
        for d in details:
            sm = re.search(r"symbol:\s*(class|method|variable)\s+", d)
            if sm:
                return f"cannot find symbol: {sm.group(1)} {{sym}}"
        return "cannot find symbol"
    if re.search(r"cannot implement .+ in .+", msg):
        return "{m}() in {cls} cannot implement {m}() in {iface}"
    if re.search(r"method .+ in class .+ cannot be applied", msg):
        return "method {m} in class {cls} cannot be applied"
    if re.search(r"is not abstract and does not override abstract method", msg):
        return "{cls} is not abstract and does not override abstract method {m} in {iface}"
    if "incompatible types:" in msg:
        return "incompatible types"
    if "no suitable method found for" in msg:
        return "no suitable method found for {m}"
    _ = joined
    return re.sub(r"\b[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z0-9_$]+)+\b", "{type}", msg)


def map_error_to_rule(msg: str, details: tuple[str, ...]) -> str:
    """Map a javac/kotlinc error + details to a catalogue rule ID or 'unclassified'."""
    full = msg + "\n" + "\n".join(details)

    # Package does not exist
    pm = re.search(r"package\s+([A-Za-z0-9_.]+)\s+does not exist", full)
    if pm:
        pkg = pm.group(1)
        for pref, rid in sorted(_JAVAX_TO_RULE.items(), key=lambda kv: -len(kv[0])):
            if pkg == pref or pkg.startswith(pref + "."):
                return rid
        if pkg.startswith("sun.misc"):
            return "J11-002" if "BASE64" in full else "J11-003"
        if pkg.startswith(("sun.", "com.sun.")):
            return "J11-003"
        if pkg.startswith("jdk.nashorn"):
            return "J17-002"
        if pkg.startswith("java.rmi.activation"):
            return "J17-003"
        if pkg.startswith("javafx"):
            return "J11-007"
        if pkg.startswith("org.omg"):
            return "J11-001f"

    if "BASE64Encoder" in full or "BASE64Decoder" in full or "location: package sun.misc" in full:
        return "J11-002"
    if "XmlRootElement" in full or "XmlElement" in full or "jakarta.xml.bind" in full:
        return "J11-001a"
    if "cannot implement getFirst()" in full or "cannot implement getLast()" in full or "cannot implement reversed()" in full or "Sequenced" in full:
        return "J21-005"
    if any(k in full for k in ("WebSecurityConfigurerAdapter", "authorizeRequests", "antMatchers", "mvcMatchers", "EnableGlobalMethodSecurity")):
        return "SB3-003"
    if any(k in full for k in ("JobBuilderFactory", "StepBuilderFactory")):
        return "SB3-012"
    if any(k in full for k in ("TypeDef", "YesNoType", "org.hibernate.annotations.Type")):
        return "SB3-006"
    if "PagingAndSortingRepository" in full or ("cannot find symbol" in full and "method save(" in full):
        return "SB3-011"
    if "ConstructorBinding" in full:
        return "SB3-014"
    if "Pack200" in full:
        return "J17-004"
    if "java.lang.Compiler" in full:
        return "J21-004"
    if "javax.servlet" in full:
        return "JKT-servlet"
    if "javax.persistence" in full:
        return "JKT-persistence"
    if "javax.validation" in full:
        return "JKT-validation"
    return "unclassified"


def parse_build_log(
    log_text: str,
    *,
    repo_hint: str = "",
    known_modules: tuple[str, ...] = (),
) -> BuildLogAnalysis:
    """Parse a Maven or Gradle build log into deduplicated errors, grouped templates, and module statuses."""
    lines = log_text.splitlines()
    is_gradle = any(ln.startswith("> Task ") or _GRADLE_JAVAC_RE.match(ln) or _GRADLE_KOTLIN_RE.match(ln) for ln in lines)
    build_tool = "gradle" if is_gradle else "maven"

    module_statuses: dict[str, str] = {}
    failed_tasks: list[str] = []
    raw_errors: list[CompilerError] = []
    seen_dedup: set[tuple[str, int, int, str]] = set()

    i = 0
    while i < len(lines):
        ln = lines[i]

        rm = _MVN_REACTOR_RE.match(ln)
        if rm:
            module_statuses[rm.group(1)] = rm.group(2)
            i += 1
            continue

        gm_task = _GRADLE_TASK_RE.match(ln)
        if gm_task:
            task_name = gm_task.group(1)
            status = gm_task.group(2) or ""
            if status == "FAILED":
                failed_tasks.append(task_name)
                parts = [p for p in task_name.split(":") if p]
                mod_nm = parts[0] if len(parts) > 1 else "(root)"
                module_statuses[mod_nm] = "FAILURE"
            i += 1
            continue

        mm = _MVN_JAVAC_RE.match(ln)
        if mm:
            raw_file, ln_s, col_s, msg = mm.group(1), mm.group(2), mm.group(3), mm.group(4).strip()
            details: list[str] = []
            j = i + 1
            while j < len(lines):
                fm = _FOLLOWUP_RE.match(lines[j])
                if fm:
                    details.append(f"{fm.group(1)} {fm.group(2).strip()}".strip())
                    j += 1
                else:
                    break
            i = j
            norm_f = _normalize_file_path(raw_file, repo_hint)
            line_no, col_no = int(ln_s), int(col_s)
            dk = (norm_f, line_no, col_no, msg)
            if dk not in seen_dedup:
                seen_dedup.add(dk)
                det_t = tuple(details)
                raw_errors.append(
                    CompilerError(
                        file=norm_f,
                        line=line_no,
                        col=col_no,
                        message=msg,
                        details=det_t,
                        module=_infer_module(norm_f, known_modules),
                        template=_templatize_message(msg, det_t),
                        rule_id=map_error_to_rule(msg, det_t),
                    )
                )
            continue

        gjm = _GRADLE_JAVAC_RE.match(ln)
        if gjm:
            raw_file, ln_s, msg = gjm.group(1), gjm.group(2), gjm.group(3).strip()
            norm_f = _normalize_file_path(raw_file, repo_hint)
            line_no = int(ln_s)
            dk = (norm_f, line_no, 0, msg)
            if dk not in seen_dedup:
                seen_dedup.add(dk)
                raw_errors.append(
                    CompilerError(
                        file=norm_f,
                        line=line_no,
                        col=0,
                        message=msg,
                        module=_infer_module(norm_f, known_modules),
                        template=_templatize_message(msg, ()),
                        rule_id=map_error_to_rule(msg, ()),
                    )
                )
            i += 1
            continue

        gkm = _GRADLE_KOTLIN_RE.match(ln)
        if gkm:
            raw_file = gkm.group(1)
            line_no = int(gkm.group(2) or gkm.group(4) or 0)
            col_no = int(gkm.group(3) or gkm.group(5) or 0)
            msg = gkm.group(6).strip()
            norm_f = _normalize_file_path(raw_file, repo_hint)
            dk = (norm_f, line_no, col_no, msg)
            if dk not in seen_dedup:
                seen_dedup.add(dk)
                raw_errors.append(
                    CompilerError(
                        file=norm_f,
                        line=line_no,
                        col=col_no,
                        message=msg,
                        module=_infer_module(norm_f, known_modules),
                        template=_templatize_message(msg, ()),
                        rule_id=map_error_to_rule(msg, ()),
                    )
                )
            i += 1
            continue

        i += 1

    # Group errors by (template, rule_id)
    grp_map: dict[tuple[str, str], list[CompilerError]] = {}
    for err in raw_errors:
        grp_map.setdefault((err.template, err.rule_id), []).append(err)

    groups: list[CompilerErrorGroup] = []
    for (tmpl, rid), elist in sorted(grp_map.items(), key=lambda kv: (kv[0][1] == "unclassified", -len(kv[1]), kv[0][1])):
        mods = tuple(dict.fromkeys(e.module for e in elist))
        locs = tuple(f"{e.file}:{e.line}" for e in elist[:3])
        sample_det = f"{elist[0].message}" + (f" ({'; '.join(elist[0].details)})" if elist[0].details else "")
        groups.append(
            CompilerErrorGroup(
                template=tmpl,
                rule_id=rid,
                count=len(elist),
                modules=mods,
                locations=locs,
                sample_detail=sample_det,
            )
        )

    succeeded = ("BUILD FAILURE" not in log_text) and ("FAILURE: Build failed" not in log_text) and not failed_tasks and not raw_errors
    return BuildLogAnalysis(
        build_tool=build_tool,
        succeeded=succeeded,
        module_statuses=module_statuses,
        errors=raw_errors,
        groups=groups,
        failed_tasks=failed_tasks,
    )
