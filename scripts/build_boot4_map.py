"""
Generate `data/boot4_map.json` by comparing released Spring jars on Maven Central.

For each target Boot 4 version it records, relative to the last 2.7.x and 3.5.x releases:
  * classes:    public Spring and Hibernate classes that moved (old FQCN -> new FQCN) or disappeared (old FQCN -> "")
  * properties: configuration keys Boot marks as removed (deprecation level "error"), with the replacement
  * modules:    the Boot module (artifactId) that contains each moved Boot class
  * unmanaged:  groupId:artifactId pairs the old Boot BOM managed and the new one does not

Only names are stored, no Spring code. Usage:
    python scripts/build_boot4_map.py --cache <folder> [--targets 4.1.4 4.2.1]

Author: Pawan Gunjkar (pawangunjkar@gmail.com)
"""

from __future__ import annotations

import argparse
import io
import json
import re
import struct
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

CENTRAL = "https://repo1.maven.org/maven2"
OUT = Path(__file__).resolve().parents[1] / "src" / "java_upgrade_planner_mcp" / "data" / "boot4_map.json"
Coord = tuple[str, str, str]


def fetch(coord: Coord, ext: str, cache: Path) -> bytes | None:
    g, a, v = coord
    rel = f"{g.replace('.', '/')}/{a}/{v}/{a}-{v}.{ext}"
    local = cache / rel
    if local.is_file():
        return local.read_bytes()
    for attempt in range(3):
        try:
            with urllib.request.urlopen(f"{CENTRAL}/{rel}", timeout=60) as resp:
                data = resp.read()
            local.parent.mkdir(parents=True, exist_ok=True)
            local.write_bytes(data)
            return data
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                return None
        except OSError:
            pass
        if attempt == 2:
            raise RuntimeError(f"download failed: {rel}")
    return None


def _tag(el: ET.Element, name: str) -> str:
    found = el.find(f"{{*}}{name}")
    return (found.text or "").strip() if found is not None else ""


def managed(coord: Coord, cache: Path, inherited: dict[str, str] | None = None) -> dict[tuple[str, str], str]:
    """All managed `(group, artifact) -> version` of a BOM, following parents and imported BOMs."""
    data = fetch(coord, "pom", cache)
    if data is None:
        return {}
    root = ET.fromstring(data)
    out: dict[tuple[str, str], str] = {}
    props: dict[str, str] = {}
    parent = root.find("{*}parent")
    if parent is not None:
        pc = (_tag(parent, "groupId"), _tag(parent, "artifactId"), _tag(parent, "version"))
        pdata = fetch(pc, "pom", cache)
        if pdata is not None:
            pprops = ET.fromstring(pdata).find("{*}properties")
            if pprops is not None:
                props.update({p.tag.split("}")[-1]: (p.text or "").strip() for p in pprops if isinstance(p.tag, str)})
            out.update(managed(pc, cache))
    own = root.find("{*}properties")
    if own is not None:
        props.update({p.tag.split("}")[-1]: (p.text or "").strip() for p in own if isinstance(p.tag, str)})
    props.update({"project.version": coord[2], "project.groupId": coord[0]})

    def sub(text: str) -> str:
        for _ in range(5):
            new = re.sub(r"\$\{([^}]+)\}", lambda m: props.get(m.group(1), m.group(0)), text)
            if new == text:
                break
            text = new
        return text

    for dep in root.findall("{*}dependencyManagement/{*}dependencies/{*}dependency"):
        c = (sub(_tag(dep, "groupId")), sub(_tag(dep, "artifactId")), sub(_tag(dep, "version")))
        if _tag(dep, "scope") == "import":
            for k, v in managed(c, cache).items():
                out.setdefault(k, v)
        else:
            out[(c[0], c[1])] = c[2]
    return out


def is_public(data: bytes) -> bool:
    """True for a public top-level class file (walks the constant pool to the access flags)."""
    if data[:4] != b"\xca\xfe\xba\xbe":
        return False
    count = struct.unpack(">H", data[8:10])[0]
    pos, i = 10, 1
    size = {3: 4, 4: 4, 5: 8, 6: 8, 7: 2, 8: 2, 9: 4, 10: 4, 11: 4, 12: 4, 15: 3, 16: 2, 17: 4, 18: 4, 19: 2, 20: 2}
    while i < count:
        tag = data[pos]
        if tag == 1:
            pos += 3 + struct.unpack(">H", data[pos + 1 : pos + 3])[0]
        else:
            pos += 1 + size[tag]
        i += 2 if tag in (5, 6) else 1
    return bool(struct.unpack(">H", data[pos : pos + 2])[0] & 0x0001)


def read_release(boot: str, cache: Path) -> dict:
    bom = managed(("org.springframework.boot", "spring-boot-dependencies", boot), cache)
    coords = [
        (g, a, v)
        for (g, a), v in sorted(bom.items())
        if (g.startswith("org.springframework") or (g.startswith("org.hibernate") and a == "hibernate-core")) and not re.search(r"-(?:docs|bom|cli|gradle-plugin|maven-plugin)$|^spring-boot-starter", a)
    ]
    with ThreadPoolExecutor(12) as pool:
        jars = list(pool.map(lambda c: fetch(c, "jar", cache), coords))
    classes: set[str] = set()
    removed_props: dict[str, str] = {}
    live_props: set[str] = set()
    used = 0
    module_of: dict[str, str] = {}
    for (_, artifact, _), blob in zip(coords, jars):
        if blob is None:
            continue
        used += 1
        with zipfile.ZipFile(io.BytesIO(blob)) as zf:
            for name in zf.namelist():
                if name.endswith(".class") and "$" not in name and name.startswith(("org/springframework/", "org/hibernate/")) and "/internal/" not in name and not name.endswith("-info.class"):
                    if is_public(zf.read(name)):
                        fqcn = name[:-6].replace("/", ".")
                        classes.add(fqcn)
                        module_of[fqcn] = artifact
                elif name.endswith("spring-configuration-metadata.json"):
                    for prop in json.loads(zf.read(name)).get("properties", []):
                        dep = prop.get("deprecation")
                        if isinstance(dep, dict) and dep.get("level") == "error":
                            removed_props[prop["name"]] = dep.get("replacement") or ""
                        else:
                            live_props.add(prop["name"])
    for key in live_props:
        removed_props.pop(key, None)
    print(f"Boot {boot}: {used} jars, {len(classes)} public classes, {len(live_props)} live and {len(removed_props)} removed properties", flush=True)
    return {"bom": bom, "classes": classes, "removed_props": removed_props, "live_props": live_props, "module_of": module_of}


def closest(old: str, candidates: list[str]) -> str:
    """The same-named class sharing the most package segments, or "" when two are equally close."""
    if len(candidates) == 1:
        return candidates[0]
    words = set(old.split(".")[:-1])
    ranked = sorted(((len(words & set(c.split(".")[:-1])), c) for c in candidates), reverse=True)
    return ranked[0][1] if ranked[0][0] > ranked[1][0] else ""


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--cache", required=True, type=Path)
    ap.add_argument("--sources", nargs="+", default=["2.7.18", "3.5.16"])
    ap.add_argument("--targets", nargs="+", default=["4.1.4", "4.2.1"])
    args = ap.parse_args()

    rel = {v: read_release(v, args.cache) for v in [*args.sources, *args.targets]}
    out: dict = {"sources": args.sources, "targets": {}}
    for tgt in args.targets:
        new = rel[tgt]
        by_simple: dict[str, list[str]] = {}
        for c in new["classes"]:
            by_simple.setdefault(c.rsplit(".", 1)[1], []).append(c)
        entry: dict = {"classes": {}, "ambiguous": {}, "properties": dict(sorted(new["removed_props"].items())), "unmanaged": {}, "modules": {}}
        for src in args.sources:
            old = rel[src]
            # Keys already removed before 4.x may have left the metadata since.
            for key, repl in old["removed_props"].items():
                if key not in new["live_props"]:
                    entry["properties"].setdefault(key, repl)
            for c in sorted(old["classes"] - new["classes"]):
                cands = sorted(by_simple.get(c.rsplit(".", 1)[1], []))
                # A class that still exists at its own address in the old release is not a move target.
                cands = [x for x in cands if x not in old["classes"]]
                best = closest(c, cands) if cands else ""
                entry["classes"][c] = best
                if best.startswith("org.springframework.boot."):
                    entry["modules"][best] = new["module_of"][best]
                if cands and not best:
                    entry["ambiguous"][c] = cands
            for (g, a) in sorted(set(old["bom"]) - set(new["bom"])):
                entry["unmanaged"].setdefault(f"{g}:{a}", []).append(src.rsplit(".", 1)[0])
        out["targets"][tgt] = entry
        moved = sum(1 for v in entry["classes"].values() if v)
        print(f"-> {tgt}: {moved} moved, {len(entry['classes']) - moved} without a same-named successor ({len(entry['ambiguous'])} ambiguous), {len(entry['properties'])} removed properties, {len(entry['unmanaged'])} unmanaged")
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(out, indent=0, sort_keys=True) + "\n", encoding="utf-8", newline="\n")
    print(f"wrote {OUT} ({OUT.stat().st_size // 1024} KB)")


if __name__ == "__main__":
    main()
