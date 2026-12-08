"""
Shared test helpers for java-upgrade-planner-mcp tests.

Author: Pawan Gunjkar (pawangunjkar@gmail.com)
"""

from __future__ import annotations

import hashlib
from pathlib import Path


def snapshot_tree_hashes(root: Path) -> dict[str, str]:
    """Compute SHA-256 hashes of all regular files under `root` for immutability assertions."""
    hashes: dict[str, str] = {}
    for p in sorted(root.rglob("*")):
        if p.is_file():
            rel = p.relative_to(root).as_posix()
            hashes[rel] = hashlib.sha256(p.read_bytes()).hexdigest()
    return hashes
