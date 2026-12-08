"""
Live MCP stdio smoke test for java-upgrade-planner-mcp.

Author: Pawan Gunjkar (pawangunjkar@gmail.com)
"""

from __future__ import annotations

import asyncio
import os
import sys
import tempfile
from pathlib import Path

from mcp.client.session import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client


def _text_of(res) -> str:
    return "\n".join(c.text for c in res.content if getattr(c, "type", None) == "text")


async def run_smoke(phase: str = "full") -> None:
    root = Path(__file__).resolve().parents[1]
    work_dir = tempfile.mkdtemp(prefix="upgrade-smoke-work-")
    report_dir = tempfile.mkdtemp(prefix="upgrade-smoke-reports-")
    env = os.environ.copy()
    env.update(
        {
            "PYTHONIOENCODING": "utf-8",
            "UPGRADE_ALLOWED_ROOTS": str(root),
            "UPGRADE_WORK_DIR": work_dir,
            "UPGRADE_REPORT_DIR": report_dir,
        }
    )

    params = StdioServerParameters(
        command=sys.executable,
        args=["-m", "java_upgrade_planner_mcp"],
        env=env,
    )

    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()

            tools_res = await session.list_tools()
            tool_names = [t.name for t in tools_res.tools]
            assert "upgrade_check_environment" in tool_names, f"Missing upgrade_check_environment in {tool_names}"

            env_res = await session.call_tool("upgrade_check_environment", {})
            env_txt = _text_of(env_res)
            assert "java-upgrade-planner-mcp" in env_txt, env_txt

            if phase == "phase1":
                assert len(tool_names) == 1, f"Phase 1 expected 1 tool, got {len(tool_names)}: {tool_names}"
                print(f"SMOKE OK (phase1, {len(tool_names)} tool)")
                return

            assert len(tool_names) == 19, f"Expected 19 tools, got {len(tool_names)}: {tool_names}"

            prompts_res = await session.list_prompts()
            prompt_names = {p.name for p in prompts_res.prompts}
            assert len(prompt_names) == 5, f"Expected 5 prompts, got {prompt_names}"

            sample_repo = root / "tests" / "fixtures" / "projects" / "legacy-shop"
            if sample_repo.exists():
                scan_res = await session.call_tool(
                    "upgrade_scan_project",
                    {"repo_path": str(sample_repo), "target_java": 21, "target_boot": "3.4"},
                )
                assert "legacy-shop" in _text_of(scan_res)

                plan_res = await session.call_tool(
                    "upgrade_plan",
                    {"repo_path": str(sample_repo), "target_java": 21, "target_boot": "3.4"},
                )
                assert "Baseline" in _text_of(plan_res)

            build_log = root / "tests" / "fixtures" / "real" / "verify_compile.log"
            if build_log.exists():
                log_res = await session.call_tool(
                    "upgrade_parse_build_log",
                    {"evidence": str(build_log)},
                )
                assert _text_of(log_res).strip()

            rules_res = await session.read_resource("upgrade://rules")
            rules_txt = "\n".join(getattr(c, "text", "") for c in rules_res.contents)
            assert "JKT-" in rules_txt, "Missing JKT- rules in upgrade://rules"

            print(f"SMOKE OK ({len(tool_names)} tools, {len(prompt_names)} prompts, rules OK)")


if __name__ == "__main__":
    mode = sys.argv[1] if len(sys.argv) > 1 else "full"
    asyncio.run(run_smoke(mode))
