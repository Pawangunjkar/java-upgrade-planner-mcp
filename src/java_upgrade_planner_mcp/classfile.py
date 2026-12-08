"""
Pure-Python JVM `.class` file parser (struct-based, Java 1.1 through Java 25 / major 69)
and constant-pool class reference extractor.

Author: Pawan Gunjkar (pawangunjkar@gmail.com)
Ported from java-incident-triage-mcp.
"""

from __future__ import annotations

import re
import struct
from dataclasses import dataclass

_MAGIC = 0xCAFEBABE

_PRIMITIVES = {
    "B": "byte",
    "C": "char",
    "D": "double",
    "F": "float",
    "I": "int",
    "J": "long",
    "S": "short",
    "Z": "boolean",
    "V": "void",
}

_DESC_OBJ_RE = re.compile(r"L([A-Za-z0-9_/$]+);")


class ClassFileError(ValueError):
    """Raised when bytes cannot be parsed as a valid JVM class file."""


@dataclass(frozen=True)
class MemberInfo:
    access_flags: int
    name: str
    descriptor: str


@dataclass(frozen=True)
class ParsedClassFile:
    major_version: int
    minor_version: int
    java_release: str
    access_flags: int
    this_class: str
    super_class: str
    interfaces: tuple[str, ...]
    fields: tuple[MemberInfo, ...]
    methods: tuple[MemberInfo, ...]
    referenced_classes: tuple[str, ...] = ()


def major_to_java_release(major: int) -> str:
    """Convert JVM class-file major version to human Java release string."""
    if major >= 49:
        return f"Java {major - 44}"
    mapping = {45: "Java 1.1", 46: "Java 1.2", 47: "Java 1.3", 48: "Java 1.4"}
    return mapping.get(major, f"major {major}")


def _read_u1(buf: bytes, pos: int) -> tuple[int, int]:
    if pos + 1 > len(buf):
        raise ClassFileError("unexpected EOF reading u1")
    return buf[pos], pos + 1


def _read_u2(buf: bytes, pos: int) -> tuple[int, int]:
    if pos + 2 > len(buf):
        raise ClassFileError("unexpected EOF reading u2")
    return struct.unpack_from(">H", buf, pos)[0], pos + 2


def _read_u4(buf: bytes, pos: int) -> tuple[int, int]:
    if pos + 4 > len(buf):
        raise ClassFileError("unexpected EOF reading u4")
    return struct.unpack_from(">I", buf, pos)[0], pos + 4


def _skip_attributes(buf: bytes, pos: int) -> int:
    attr_count, pos = _read_u2(buf, pos)
    for _ in range(attr_count):
        _, pos = _read_u2(buf, pos)
        attr_len, pos = _read_u4(buf, pos)
        if pos + attr_len > len(buf):
            raise ClassFileError("attribute length exceeds class file size")
        pos += attr_len
    return pos


def parse_class_bytes(data: bytes) -> ParsedClassFile:
    """Parse a JVM `.class` byte buffer into class header, members, and constant-pool class refs."""
    if len(data) < 10:
        raise ClassFileError("file shorter than 10-byte class header")
    magic, pos = _read_u4(data, 0)
    if magic != _MAGIC:
        raise ClassFileError(f"bad magic 0x{magic:08X} (expected 0xCAFEBABE)")

    minor, pos = _read_u2(data, pos)
    major, pos = _read_u2(data, pos)
    cp_count, pos = _read_u2(data, pos)
    if cp_count < 1:
        raise ClassFileError(f"invalid constant_pool_count {cp_count}")

    cp: list[object] = [None] * cp_count
    idx = 1
    while idx < cp_count:
        tag, pos = _read_u1(data, pos)
        if tag == 1:  # Utf8
            length, pos = _read_u2(data, pos)
            if pos + length > len(data):
                raise ClassFileError("truncated Utf8 constant")
            cp[idx] = data[pos : pos + length].decode("utf-8", errors="replace")
            pos += length
            idx += 1
        elif tag in (3, 4):  # Integer, Float
            pos += 4
            if pos > len(data):
                raise ClassFileError("truncated 4-byte constant")
            idx += 1
        elif tag in (5, 6):  # Long, Double occupy 2 constant-pool slots
            pos += 8
            if pos > len(data):
                raise ClassFileError("truncated 8-byte constant")
            idx += 2
        elif tag in (7, 8, 16, 19, 20):  # Class, String, MethodType, Module, Package
            val, pos = _read_u2(data, pos)
            cp[idx] = (tag, val)
            idx += 1
        elif tag in (9, 10, 11, 12, 17, 18):  # Refs, NameAndType, Dynamic, InvokeDynamic
            u1, pos = _read_u2(data, pos)
            u2, pos = _read_u2(data, pos)
            cp[idx] = (tag, u1, u2)
            idx += 1
        elif tag == 15:  # MethodHandle
            pos += 3
            if pos > len(data):
                raise ClassFileError("truncated MethodHandle constant")
            idx += 1
        else:
            raise ClassFileError(f"unsupported constant pool tag {tag} at index {idx}")

    def _utf8(cp_idx: int) -> str:
        if 0 < cp_idx < len(cp) and isinstance(cp[cp_idx], str):
            return cp[cp_idx]
        raise ClassFileError(f"expected Utf8 at constant pool index {cp_idx}")

    def _class_name(cp_idx: int) -> str:
        if cp_idx == 0:
            return ""
        if 0 < cp_idx < len(cp) and isinstance(cp[cp_idx], tuple) and cp[cp_idx][0] == 7:
            return _utf8(cp[cp_idx][1]).replace("/", ".")
        raise ClassFileError(f"expected Class at constant pool index {cp_idx}")

    ref_set: set[str] = set()
    for entry in cp:
        if not isinstance(entry, tuple):
            continue
        tag = entry[0]
        if tag == 7:  # CONSTANT_Class
            name_idx = entry[1]
            if 0 < name_idx < len(cp) and isinstance(cp[name_idx], str):
                raw = cp[name_idx]
                if raw.startswith("["):
                    for m in _DESC_OBJ_RE.finditer(raw):
                        ref_set.add(m.group(1).replace("/", "."))
                else:
                    ref_set.add(raw.replace("/", "."))
        elif tag == 12:  # CONSTANT_NameAndType -> (12, name_idx, desc_idx)
            desc_idx = entry[2]
            if 0 < desc_idx < len(cp) and isinstance(cp[desc_idx], str):
                for m in _DESC_OBJ_RE.finditer(cp[desc_idx]):
                    ref_set.add(m.group(1).replace("/", "."))
        elif tag == 16:  # CONSTANT_MethodType -> (16, desc_idx)
            desc_idx = entry[1]
            if 0 < desc_idx < len(cp) and isinstance(cp[desc_idx], str):
                for m in _DESC_OBJ_RE.finditer(cp[desc_idx]):
                    ref_set.add(m.group(1).replace("/", "."))

    access_flags, pos = _read_u2(data, pos)
    this_idx, pos = _read_u2(data, pos)
    super_idx, pos = _read_u2(data, pos)
    this_class = _class_name(this_idx)
    super_class = _class_name(super_idx)

    iface_count, pos = _read_u2(data, pos)
    interfaces: list[str] = []
    for _ in range(iface_count):
        if_idx, pos = _read_u2(data, pos)
        interfaces.append(_class_name(if_idx))

    def _read_members() -> list[MemberInfo]:
        nonlocal pos
        cnt, pos = _read_u2(data, pos)
        items: list[MemberInfo] = []
        for _ in range(cnt):
            m_flags, pos = _read_u2(data, pos)
            name_idx, pos = _read_u2(data, pos)
            desc_idx, pos = _read_u2(data, pos)
            pos = _skip_attributes(data, pos)
            desc = _utf8(desc_idx)
            for m in _DESC_OBJ_RE.finditer(desc):
                ref_set.add(m.group(1).replace("/", "."))
            items.append(MemberInfo(access_flags=m_flags, name=_utf8(name_idx), descriptor=desc))
        return items

    fields = tuple(_read_members())
    methods = tuple(_read_members())

    return ParsedClassFile(
        major_version=major,
        minor_version=minor,
        java_release=major_to_java_release(major),
        access_flags=access_flags,
        this_class=this_class,
        super_class=super_class,
        interfaces=tuple(interfaces),
        fields=fields,
        methods=methods,
        referenced_classes=tuple(sorted(ref_set)),
    )
