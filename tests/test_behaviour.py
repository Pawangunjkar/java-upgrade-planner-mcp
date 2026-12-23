"""
Upgrades that pass their tests but answer requests differently: found in the RealWorld sample app.

Author: Pawan Gunjkar (pawangunjkar@gmail.com)
"""

from __future__ import annotations

from pathlib import Path

import pytest

from java_upgrade_planner_mcp.context import Settings, UpgradeContext
from java_upgrade_planner_mcp.scanner import scan_project

SECURITY = "import org.springframework.security.config.annotation.web.builders.HttpSecurity;\nclass S {{ void f(HttpSecurity http) {{ http.authorizeHttpRequests(r -> r\n{rules}); }} }}\n"
CONTROLLER = '@RestController class C {\n  @GetMapping("/orders") String a() { return ""; }\n  @PostMapping("/orders") String b() { return ""; }\n}\n'


def _hits(tmp_path: Path, rule_id: str, files: dict[str, str], boot: str = "2.7.18", target: str = "3.5") -> list:
    files = {"build.gradle": f"plugins {{\n    id 'org.springframework.boot' version '{boot}'\n}}\n", **files}
    for rel, text in files.items():
        (tmp_path / "app" / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / "app" / rel).write_text(text, encoding="utf-8")
    ctx = UpgradeContext(settings=Settings(allowed_roots=(tmp_path.resolve(),), work_dir=tmp_path / "w"))
    scan = scan_project(tmp_path / "app", ctx, target_java=21, target_boot=target)
    return [f for f in scan.findings if f.rule_id == rule_id]


@pytest.mark.parametrize(
    ("rules", "expected"),
    [
        ('.requestMatchers("/a").permitAll()\n.anyRequest()\n.authenticated()', 1),
        (".anyRequest().hasRole(ADMIN)", 1),
        (".anyRequest().permitAll()", 0),
        (".dispatcherTypeMatchers(DispatcherType.ERROR).permitAll()\n.anyRequest().authenticated()", 0),
        ('.requestMatchers("/error").permitAll()\n.anyRequest().authenticated()', 0),
    ],
)
def test_error_page_rule(tmp_path: Path, rules: str, expected: int):
    files = {"src/main/java/S.java": SECURITY.format(rules=rules)}
    assert len(_hits(tmp_path, "SB3-018", files)) == expected
    # Applications already on 3.x have made this change.
    assert not _hits(tmp_path, "SB3-018", files, boot="3.5.16", target="4.2")


def test_error_page_rule_points_at_any_request(tmp_path: Path):
    (hit,) = _hits(tmp_path, "SB3-018", {"src/main/java/S.java": SECURITY.format(rules=".x()\n.anyRequest()\n.authenticated()")})
    assert hit.line == 4


def test_trailing_slash_is_reported_once_per_module(tmp_path: Path):
    files = {"src/main/java/C.java": CONTROLLER, "src/main/java/D.java": CONTROLLER.replace("class C", "class D")}
    (hit,) = _hits(tmp_path, "SB3-005", files)
    assert hit.snippet.startswith("4 mappings in 2 files")
    files["src/main/java/W.java"] = "class W { Object f() { return UrlHandlerFilter.trailingSlashHandler(x); } }\n"
    assert not _hits(tmp_path, "SB3-005", files)


@pytest.mark.parametrize(
    ("group", "file", "text", "expected"),
    [
        ("com.netflix.graphql.dgs", "application.properties", "spring.jackson.deserialization.UNWRAP_ROOT_VALUE=true\n", 1),
        ("com.netflix.graphql.dgs", "application-prod.yml", "spring:\n  jackson:\n    deserialization:\n      unwrap-root-value: true\n", 1),
        ("com.netflix.graphql.dgs", "application.properties", "spring.jackson.deserialization.unwrap-root-value=false\n", 0),
        ("com.example", "application.properties", "spring.jackson.deserialization.unwrap-root-value=true\n", 0),
    ],
)
def test_graphql_root_unwrapping(tmp_path: Path, group: str, file: str, text: str, expected: int):
    files = {
        "build.gradle": f"plugins {{\n    id 'org.springframework.boot' version '2.6.3'\n}}\ndependencies {{\n    implementation '{group}:some-starter:4.9.21'\n}}\n",
        f"src/main/resources/{file}": text,
    }
    assert len(_hits(tmp_path, "SB3-019", files)) == expected
    files["src/main/java/G.java"] = "class G { GraphQlHttpHandler own() { return null; } }\n"
    assert not _hits(tmp_path, "SB3-019", files)
