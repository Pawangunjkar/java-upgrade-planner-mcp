# Build Log (`java-upgrade-planner-mcp`)

Continuous autonomous build log across Phases 1 → 6.

## Phase 1 — Core Scaffold, Safety, Work-Copy & Jobs — 2026-12-08 17:38 UTC
Gate: PASSED
Done:
- Created `java-upgrade-planner-mcp` project scaffold (`pyproject.toml`, `LICENSE`, `.gitignore`, `.env.example`, `DECISIONS.md`, `BUILD_LOG.md`, `uv.lock` pinned to App-Control-allowed native wheels `mcp==1.28.1`, `pydantic==2.13.4`, `pydantic-core==2.46.4`, `anyio==4.16.0`).
- Implemented `context.py` (`Settings` env vars + `UpgradeContext`), `redact.py`, `hints.py`, `evidence.py`, and `safety.py` (path guard, bounded walk, zip-entry checks, recipe/coordinate/module/maven-args validators, allowlisted executables including `mvnw` gated on `UPGRADE_ALLOW_BUILD`, hardened read-only git, centralized `@_guarded` redaction + 40 KB cap).
- Implemented `workcopy.py` (filtered repo copy into `UPGRADE_WORK_DIR/<job-id>/repo`, `.java-upgrade-planner-workcopy` marker, 50,000-file / 2 GB caps with biggest-folders report, marked-only pruning) and `jobs.py` (`JobManager` queue, concurrency limit, timeout, Windows/POSIX process-tree kill, `jobs.json` persistence with `lost` recovery on restart).
- Implemented `server.py` (`FastMCP("java-upgrade")`, `upgrade_check_environment`, `/health`, loopback-guarded HTTP/Bearer + stdio) and `scripts/smoke_stdio.py`.
Tests: 13/13 passed (0 skipped)
Real captures: none
Decisions: DEC-001, DEC-002, DEC-003, DEC-004, DEC-005, DEC-006
Known gaps: none
Next: Phase 2 — Project model, static Maven/Gradle reading, classfile/jar scanner, rules (J11/J17/J21/BLD/JKT/flags), properties check, jdeps, sample project `legacy-shop`, real JDK 25 captures, and Scan tools (`scan_tools.py`).
