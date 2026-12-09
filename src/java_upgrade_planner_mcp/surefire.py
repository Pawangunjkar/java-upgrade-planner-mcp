"""
Surefire / Failsafe XML test-report parser, failure grouping, Spring ApplicationContext
root-cause extraction, and `java-incident-triage-mcp` hand-off suggestions.

Author: Pawan Gunjkar (pawangunjkar@gmail.com)
"""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

from java_upgrade_planner_mcp.buildlog import map_error_to_rule
from java_upgrade_planner_mcp.hints import call
from java_upgrade_planner_mcp.safety import SafetyError

_FRAME_RE = re.compile(r"^\s*at\s+(?:[A-Za-z0-9_.$-]+/)?([A-Za-z0-9_.$-]+)\(([^)]+)\)")
_CAUSED_BY_RE = re.compile(r"^Caused by:\s+([A-Za-z0-9_.$]+)(?::\s*(.*))?$")
_FRAMEWORK_PREFIXES = (
    "java.",
    "javax.",
    "jakarta.",
    "sun.",
    "jdk.",
    "org.junit.",
    "org.springframework.",
    "org.apache.",
    "org.hibernate.",
    "org.mockito.",
    "net.bytebuddy.",
    "org.assertj.",
)


@dataclass(frozen=True)
class TestCaseFailure:
    module: str
    suite: str
    test_name: str
    kind: str  # "failure" | "error"
    exc_type: str
    message: str
    root_cause: str
    first_app_frame: str
    rule_id: str
    xml_path: str
    triage_hint: str


@dataclass(frozen=True)
class FailureGroup:
    exc_type: str
    root_cause: str
    first_app_frame: str
    rule_id: str
    count: int
    tests: tuple[str, ...]
    sample_xml: str
    triage_hint: str


@dataclass
class TestReportSummary:
    total_tests: int = 0
    passed: int = 0
    failures: int = 0
    errors: int = 0
    skipped: int = 0
    by_module: dict[str, dict[str, int]] = field(default_factory=dict)
    groups: list[FailureGroup] = field(default_factory=list)
    mockito_agent_warnings: int = 0
    xml_files_read: int = 0


def _extract_root_cause_and_frame(stack_text: str, exc_type: str, msg: str) -> tuple[str, str]:
    lines = (stack_text or "").splitlines()
    root_cause = f"{exc_type}: {msg}".strip(": ")
    causes: list[str] = []
    app_frames: list[str] = []

    for ln in lines:
        cm = _CAUSED_BY_RE.match(ln.strip())
        if cm:
            c_cls, c_msg = cm.group(1), (cm.group(2) or "").strip()
            causes.append(f"{c_cls}: {c_msg}".strip(": "))
        fm = _FRAME_RE.match(ln)
        if fm:
            cls_meth = fm.group(1)
            loc = fm.group(2)
            if not cls_meth.startswith(_FRAMEWORK_PREFIXES):
                app_frames.append(f"{cls_meth}({loc})")

    if causes:
        root_cause = causes[-1]
    first_app = app_frames[0] if app_frames else ""
    return root_cause, first_app


def _map_test_failure_to_rule(exc_type: str, root_cause: str, stack_text: str, sys_out: str) -> str:
    combined = f"{exc_type}\n{root_cause}\n{stack_text}\n{sys_out}"
    if "NoResourceFoundException" in combined or ("expected:<200> but was:<404>" in combined):
        return "SB3-005"
    if "InaccessibleObjectException" in combined or "Unable to make" in combined and "accessible" in combined:
        return "J17-001"
    if "ClassNotFoundException: javax.xml.bind" in combined or "NoClassDefFoundError: javax/xml/bind" in combined:
        return "J11-001a"
    if "ClassNotFoundException: javax.servlet" in combined or "NoClassDefFoundError: javax/servlet" in combined:
        return "JKT-servlet"
    if "ClassNotFoundException: javax.persistence" in combined or "NoClassDefFoundError: javax/persistence" in combined:
        return "JKT-persistence"
    if "ClassNotFoundException: javax." in combined or "NoClassDefFoundError: javax/" in combined:
        return map_error_to_rule(combined.replace("/", "."), ())
    if "BeanCreationException" in combined or "UnsatisfiedDependencyException" in combined:
        return map_error_to_rule(combined, ())
    return "unclassified"


def _build_triage_hint(exc_type: str, root_cause: str, xml_path: str) -> str:
    low = (exc_type + " " + root_cause).lower()
    if any(k in low for k in ("nosuchmethoderror", "nosuchfielderror", "classnotfoundexception", "noclassdeffounderror")):
        return call("triage_incident", evidence=xml_path, repo_path=None)
    if "applicationcontext" in low or "beancreationexception" in low:
        return call("triage_classify", evidence=xml_path)
    return call("triage_classify", evidence=xml_path)


def _infer_module_from_xml(xml_file: Path) -> str:
    parts = xml_file.parts
    if "target" in parts:
        idx = parts.index("target")
        if idx > 0:
            return parts[idx - 1]
    if "build" in parts:
        idx = parts.index("build")
        if idx > 0:
            return parts[idx - 1]
    return "(root)"


def parse_surefire_reports(xml_paths: list[Path]) -> TestReportSummary:
    """Parse `TEST-*.xml` surefire/failsafe reports into counts and grouped failures."""
    summary = TestReportSummary()
    all_failures: list[TestCaseFailure] = []

    for xp in sorted(xml_paths):
        if not xp.is_file():
            continue
        try:
            raw = xp.read_text(encoding="utf-8", errors="replace")
            if "<!DOCTYPE" in raw or "<!ENTITY" in raw:
                raise SafetyError(f"❌ Refusing XML file with DTD/ENTITY declaration: {xp}")
            root = ET.fromstring(raw)
        except (ET.ParseError, OSError):
            continue

        if root.tag != "testsuite":
            continue
        summary.xml_files_read += 1
        mod = _infer_module_from_xml(xp)
        t_cnt = int(root.attrib.get("tests", "0") or 0)
        f_cnt = int(root.attrib.get("failures", "0") or 0)
        e_cnt = int(root.attrib.get("errors", "0") or 0)
        s_cnt = int(root.attrib.get("skipped", "0") or 0)
        p_cnt = max(0, t_cnt - f_cnt - e_cnt - s_cnt)

        summary.total_tests += t_cnt
        summary.failures += f_cnt
        summary.errors += e_cnt
        summary.skipped += s_cnt
        summary.passed += p_cnt

        m_stats = summary.by_module.setdefault(mod, {"tests": 0, "passed": 0, "failures": 0, "errors": 0, "skipped": 0})
        m_stats["tests"] += t_cnt
        m_stats["passed"] += p_cnt
        m_stats["failures"] += f_cnt
        m_stats["errors"] += e_cnt
        m_stats["skipped"] += s_cnt

        suite_name = root.attrib.get("name", xp.stem)
        for tc in root.findall("testcase"):
            tc_name = tc.attrib.get("name", "unknown")
            tc_cls = tc.attrib.get("classname", suite_name)
            sys_out = tc.findtext("system-out") or ""
            sys_err = tc.findtext("system-err") or ""
            if "Dynamic loading of agents will be disallowed" in sys_err or "Mockito is currently self-attaching" in sys_err:
                summary.mockito_agent_warnings += 1

            for tag in ("failure", "error"):
                el = tc.find(tag)
                if el is None:
                    continue
                exc_type = el.attrib.get("type", "AssertionError" if tag == "failure" else "Exception")
                msg = el.attrib.get("message", "")
                stack = el.text or ""
                root_cause, app_frame = _extract_root_cause_and_frame(stack, exc_type, msg)
                rid = _map_test_failure_to_rule(exc_type, root_cause, stack, sys_out)
                t_hint = _build_triage_hint(exc_type, root_cause, str(xp))
                all_failures.append(
                    TestCaseFailure(
                        module=mod,
                        suite=tc_cls,
                        test_name=f"{tc_cls}.{tc_name}",
                        kind=tag,
                        exc_type=exc_type,
                        message=msg,
                        root_cause=root_cause,
                        first_app_frame=app_frame,
                        rule_id=rid,
                        xml_path=str(xp),
                        triage_hint=t_hint,
                    )
                )

    grp_map: dict[tuple[str, str, str], list[TestCaseFailure]] = {}
    for fl in all_failures:
        key = (fl.exc_type, fl.root_cause, fl.first_app_frame)
        grp_map.setdefault(key, []).append(fl)

    groups: list[FailureGroup] = []
    for (etype, rcause, app_f), flist in sorted(grp_map.items(), key=lambda kv: (-len(kv[1]), kv[0][0])):
        groups.append(
            FailureGroup(
                exc_type=etype,
                root_cause=rcause,
                first_app_frame=app_f,
                rule_id=flist[0].rule_id,
                count=len(flist),
                tests=tuple(f.test_name for f in flist[:5]),
                sample_xml=flist[0].xml_path,
                triage_hint=flist[0].triage_hint,
            )
        )
    summary.groups = groups
    return summary
