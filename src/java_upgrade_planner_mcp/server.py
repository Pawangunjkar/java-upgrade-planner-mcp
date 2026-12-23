"""
Java Upgrade Planner MCP Server — Main Entry Point.

Author: Pawan Gunjkar (pawangunjkar@gmail.com)

Plans and verifies Java 8/11 -> 17/21, Spring Boot 2 -> 3, and javax -> jakarta
platform upgrades locally without modifying the user's repository.
"""

from __future__ import annotations

import hmac
import importlib.metadata
import ipaddress
import os
import shutil
import sys
from pathlib import Path

import anyio
from mcp.server.fastmcp import FastMCP
from mcp.types import ToolAnnotations

from java_upgrade_planner_mcp import __version__
from java_upgrade_planner_mcp.context import UpgradeContext
from java_upgrade_planner_mcp.job_tools import register_job_tools
from java_upgrade_planner_mcp.jobs import JobManager
from java_upgrade_planner_mcp.plan_tools import register_plan_tools
from java_upgrade_planner_mcp.prompts import register_prompts
from java_upgrade_planner_mcp.report_tools import register_report_tools
from java_upgrade_planner_mcp.rewrite import get_recipe_index
from java_upgrade_planner_mcp.rewrite_tools import register_rewrite_tools
from java_upgrade_planner_mcp.rules import render_rules_markdown
from java_upgrade_planner_mcp.safety import _guarded, run_tool
from java_upgrade_planner_mcp.scan_tools import register_scan_tools
from java_upgrade_planner_mcp.verify_tools import register_verify_tools

_READ_ONLY_ANNOTATIONS = ToolAnnotations(
    readOnlyHint=True,
    destructiveHint=False,
    idempotentHint=True,
    openWorldHint=False,
)

mcp = FastMCP(
    "java-upgrade",
    instructions=(
        "Java Upgrade Planner MCP — plan and check Java 8/11 → 17/21, Spring Boot 2 → 3 and javax → jakarta. "
        "Start with upgrade_scan_project(repo_path, target_java, target_boot), then upgrade_plan. "
        "upgrade_rewrite_dry_run and upgrade_verify run Maven on a COPY of the repository (never the original) "
        "as background jobs: poll them with upgrade_job_status. Building needs UPGRADE_ALLOW_BUILD=true. "
        "File paths must be inside UPGRADE_ALLOWED_ROOTS. 'Triage' calls in the output belong to java-incident-triage-mcp."
    ),
)

ctx = UpgradeContext.from_env()
ctx.job_manager = JobManager(ctx)
try:
    get_recipe_index(ctx)
except Exception:
    pass
register_scan_tools(mcp, ctx)
register_plan_tools(mcp, ctx)
register_rewrite_tools(mcp, ctx)
register_verify_tools(mcp, ctx)
register_job_tools(mcp, ctx)
register_report_tools(mcp, ctx)
register_prompts(mcp, ctx)


@mcp.resource("upgrade://rules", mime_type="text/markdown")
def rules_resource() -> str:
    """Full Java upgrade rule catalogue grouped by target and severity."""
    return render_rules_markdown()


def _probe_binary(exe_or_name: str, version_args: list[str]) -> str:
    exe_path = Path(exe_or_name)
    if exe_path.is_absolute():
        resolved = str(exe_path) if exe_path.exists() else None
    else:
        resolved = shutil.which(exe_or_name)
        if not resolved and exe_or_name == "mvn":
            resolved = shutil.which("mvn.cmd")
    if not resolved:
        return "not found"
    code, out, err = run_tool([resolved, *version_args], cwd=Path.cwd(), timeout=10)
    combined = (out or err or "").strip().splitlines()
    first_line = combined[0] if combined else f"exit {code}"
    return f"{resolved} ({first_line})"


def _format_free_space(path: Path) -> str:
    probe = path
    while not probe.exists() and probe.parent != probe:
        probe = probe.parent
    try:
        usage = shutil.disk_usage(probe)
        return f"{usage.free / (1024 ** 3):.1f} GB free"
    except OSError:
        return "unknown"


def _check_m2_rewrite_status() -> list[str]:
    lines: list[str] = []
    m2 = ctx.settings.m2_repo
    pver = ctx.settings.rewrite_plugin_version
    if pver:
        plugin_jar = m2 / "org" / "openrewrite" / "maven" / "rewrite-maven-plugin" / pver / f"rewrite-maven-plugin-{pver}.jar"
        status = "✅ cached" if plugin_jar.is_file() else "⚠️ missing in ~/.m2"
        lines.append(f"    - rewrite-maven-plugin:{pver}: {status}")
    else:
        lines.append("    - rewrite-maven-plugin: not pinned yet (set UPGRADE_REWRITE_PLUGIN_VERSION)")

    if ctx.settings.rewrite_recipes:
        for coord in ctx.settings.rewrite_recipes:
            parts = coord.split(":")
            if len(parts) >= 3:
                g, a, v = parts[0], parts[1], parts[2]
                jar = m2.joinpath(*g.split("."), a, v, f"{a}-{v}.jar")
                status = "✅ cached" if jar.is_file() else "⚠️ missing in ~/.m2"
                lines.append(f"    - {coord}: {status}")
            else:
                lines.append(f"    - {coord}: ⚠️ missing version")
    else:
        lines.append("    - rewrite recipes: none pinned yet (set UPGRADE_REWRITE_RECIPES)")
    return lines


@mcp.tool(annotations=_READ_ONLY_ANNOTATIONS)
@_guarded
async def upgrade_check_environment() -> str:
    """Check server/Python/MCP versions, local JDKs, Maven, build/offline flags, OpenRewrite cache, and disk space.

    Args:
        None.
    """
    def _work() -> str:
        try:
            mcp_ver = importlib.metadata.version("mcp")
        except importlib.metadata.PackageNotFoundError:
            mcp_ver = "unknown"

        roots = ", ".join(str(r) for r in ctx.settings.allowed_roots)
        java_info = _probe_binary("java", ["-version"])
        javac_info = _probe_binary("javac", ["-version"])
        from .scanner import find_jdeps_binary
        _jd, _jd_lbl = find_jdeps_binary(0, ctx)
        jdeps_info = f"{_jd} ({_jd_lbl})" if _jd else "not found"
        mvn_info = _probe_binary("mvn", ["--version"])
        git_info = _probe_binary("git", ["--version"])
        free_space = _format_free_space(ctx.settings.work_dir)

        lines = [
            f"🧭 java-upgrade-planner-mcp v{__version__}",
            f"  • Python: {sys.version.split()[0]} ({sys.executable})",
            f"  • MCP SDK: {mcp_ver}",
            f"  • UPGRADE_ALLOWED_ROOTS: {roots}",
            f"  • UPGRADE_WORK_DIR: {ctx.settings.work_dir} ({free_space})",
            f"  • UPGRADE_REPORT_DIR: {ctx.settings.report_dir}",
            f"  • UPGRADE_ALLOW_BUILD: {str(ctx.settings.allow_build).lower()} "
            f"(UPGRADE_MAVEN_OFFLINE={str(ctx.settings.maven_offline).lower()})",
            f"  • UPGRADE_MAX_JOBS: {ctx.settings.max_jobs}, UPGRADE_BUILD_TIMEOUT: {ctx.settings.build_timeout}s, "
            f"UPGRADE_KEEP_WORKCOPIES: {ctx.settings.keep_workcopies}",
            "  • Toolchain on PATH:",
            f"    - java:  {java_info}",
            f"    - javac: {javac_info}",
            f"    - jdeps: {jdeps_info}",
            f"    - mvn:   {mvn_info}",
            f"    - git:   {git_info}",
        ]

        if ctx.settings.jdks:
            lines.append("  • Configured UPGRADE_JDKS:")
            for ver, home in sorted(ctx.settings.jdks.items()):
                bin_dir = home / "bin"
                j_exe = bin_dir / ("java.exe" if os.name == "nt" else "java")
                jc_exe = bin_dir / ("javac.exe" if os.name == "nt" else "javac")
                jd_exe = bin_dir / ("jdeps.exe" if os.name == "nt" else "jdeps")
                lines.append(
                    f"    - JDK {ver}: {home} "
                    f"(java: {'ok' if j_exe.exists() else 'missing'}, "
                    f"javac: {'ok' if jc_exe.exists() else 'missing'}, "
                    f"jdeps: {'ok' if jd_exe.exists() else 'missing'})"
                )
        else:
            lines.append("  • Configured UPGRADE_JDKS: (unset — builds use PATH JDK with --release)")

        lines.append(f"  • OpenRewrite cache ({ctx.settings.m2_repo}):")
        lines.extend(_check_m2_rewrite_status())
        lines.extend([
            "",
            "Next",
            "  1. upgrade_check_environment() verified local setup; configure UPGRADE_ALLOWED_ROOTS for your Java repo.",
        ])
        return "\n".join(lines)

    return await anyio.to_thread.run_sync(_work)


# ============================================================
# HTTP Health Route & Entry Point
# ============================================================

@mcp.custom_route("/health", methods=["GET"])
async def health_check(_request):
    from starlette.responses import JSONResponse

    return JSONResponse({"status": "healthy", "server": "java-upgrade-planner-mcp", "version": __version__})


def _is_loopback_host(host: str) -> bool:
    h = (host or "").strip().lower()
    if h in ("127.0.0.1", "localhost", "::1"):
        return True
    try:
        return ipaddress.ip_address(h).is_loopback
    except ValueError:
        return False


def _build_bearer_app(asgi_app, expected_token: str):
    """Wrap an ASGI app with Bearer token verification (bypassing /health)."""
    from starlette.middleware.base import BaseHTTPMiddleware
    from starlette.responses import JSONResponse

    class _BearerMiddleware(BaseHTTPMiddleware):
        async def dispatch(self, request, call_next):
            if request.url.path == "/health":
                return await call_next(request)
            auth = request.headers.get("authorization", "")
            prefix = "Bearer "
            if not auth.startswith(prefix):
                return JSONResponse({"error": "Unauthorized: missing Bearer token"}, status_code=401)
            supplied = auth[len(prefix) :].strip()
            if not hmac.compare_digest(supplied, expected_token):
                return JSONResponse({"error": "Forbidden: invalid Bearer token"}, status_code=403)
            return await call_next(request)

    asgi_app.add_middleware(_BearerMiddleware)
    return asgi_app


def main() -> None:
    """Console entry point for PyPI / uvx installs and HTTP mode."""
    transport = os.environ.get("MCP_TRANSPORT", "").strip().lower()
    if not transport:
        if "--http" in sys.argv:
            transport = "streamable-http"
        elif os.environ.get("K_SERVICE"):
            transport = "streamable-http"
        else:
            transport = "stdio"

    if transport in ("http", "streamable-http", "sse"):
        port = int(os.environ.get("PORT", str(ctx.settings.port)))
        host = os.environ.get("HOST", ctx.settings.host).strip() or "127.0.0.1"
        token = os.environ.get("UPGRADE_HTTP_TOKEN", ctx.settings.http_token).strip()
        if not _is_loopback_host(host) and not token:
            print(
                f"❌ Refusing to bind HTTP server on non-loopback host {host!r} without UPGRADE_HTTP_TOKEN. "
                "Set UPGRADE_HTTP_TOKEN to a strong secret, or bind HOST=127.0.0.1.",
                file=sys.stderr,
            )
            sys.exit(1)

        mcp.settings.host = host
        mcp.settings.port = port
        mcp.settings.stateless_http = True
        mcp.settings.json_response = True
        from mcp.server.transport_security import TransportSecuritySettings

        # On localhost, only accept localhost host names, so a web page cannot reach this server
        # by pointing its own domain at 127.0.0.1. Elsewhere the bearer token does the protecting.
        names = [f"{name}:*" for name in ("127.0.0.1", "localhost", "[::1]")]
        loopback = _is_loopback_host(host)
        mcp.settings.transport_security = TransportSecuritySettings(
            enable_dns_rebinding_protection=loopback,
            allowed_hosts=names if loopback else [],
            allowed_origins=[f"http://{name}" for name in names] if loopback else [],
        )

        if not loopback:
            import uvicorn

            app = _build_bearer_app(mcp.streamable_http_app(), token)
            uvicorn.run(app, host=host, port=port, log_level="warning")
        else:
            resolved = "sse" if transport == "sse" else "streamable-http"
            mcp.run(transport=resolved)
    else:
        mcp.run(transport="stdio")


if __name__ == "__main__":
    main()
