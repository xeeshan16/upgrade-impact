"""Which names a PyPI distribution is imported by, read from its wheel.

A project's name often differs from the modules it installs (``cyclonedx-python-lib``
installs ``cyclonedx``, ``types-requests`` installs ``requests-stubs``). A wrong guess
finds no usage at all, so a breaking bump reads as "no impact". The wheel's file list
answers it: a wheel is a zip archive, and its central directory (the last few KB of
the file) names every file. Only that part is fetched, with HTTP range requests;
nothing is downloaded whole, extracted or run.
"""

from __future__ import annotations

import re
import struct
from collections.abc import Iterable
from dataclasses import dataclass

# How much of a wheel's end is read first: the end-of-central-directory record is
# at most 22 + 65,535 bytes from the end, and most central directories fit too.
TAIL_BYTES = 66 * 1024
# torch's central directory is about 2 MB; anything much larger is not read.
MAX_DIRECTORY_BYTES = 16 * 1024 * 1024
# Packages that install hundreds of top-level modules (pywin32) are cut here.
MAX_IMPORT_NAMES = 64
# How deep namespace packages are followed (``opentelemetry/exporter/otlp/proto/http``
# is five folders down).
MAX_NAMESPACE_DEPTH = 6

_EOCD = b"PK\x05\x06"
_ZIP64_LOCATOR = b"PK\x06\x07"
_ZIP64_EOCD = b"PK\x06\x06"
_CENTRAL = b"PK\x01\x02"

_IDENTIFIER = re.compile(r"[A-Za-z_][A-Za-z0-9_]*\Z")
# foo.py, foo.pyi, foo.cpython-312-x86_64-linux-gnu.so, foo.abi3.so, foo.pyd
_MODULE_FILE = re.compile(
    r"([A-Za-z_][A-Za-z0-9_]*)(?:\.[A-Za-z0-9_\-]+)?\.(?:py|pyi|pyc|so|pyd)\Z"
)
# Top-level folders some wheels ship by mistake (cron-descriptor ships ``tools``); a
# project's own ``tests`` or ``tools`` package would otherwise count as a usage of
# the dependency.
_NOT_IMPORT_NAMES = frozenset(
    {
        "tests",
        "test",
        "docs",
        "doc",
        "examples",
        "example",
        "benchmarks",
        "benchmark",
        "scripts",
        "tools",
        "utils",
        "src",
        "__pycache__",
    }
)


class WheelError(ValueError):
    """The bytes are not a readable zip archive."""


@dataclass(frozen=True, slots=True)
class Directory:
    """Where a zip archive's central directory is."""

    offset: int
    size: int
    entries: int


def find_directory(tail: bytes, tail_start: int) -> Directory:
    """Locate the central directory from the last bytes of an archive.

    ``tail_start`` is the offset of ``tail`` in the whole file. Zip64 archives
    (over 65,535 entries or 4 GB) are read through their zip64 record when it lies
    in ``tail``.
    """
    at = tail.rfind(_EOCD)
    if at < 0 or len(tail) - at < 22:
        raise WheelError("no end-of-central-directory record")
    entries, size, offset = struct.unpack_from("<HII", tail, at + 10)
    if 0xFFFF in (entries,) or 0xFFFFFFFF in (size, offset):
        locator = at - 20
        if locator < 0 or tail[locator : locator + 4] != _ZIP64_LOCATOR:
            raise WheelError("zip64 archive without a zip64 locator")
        (record,) = struct.unpack_from("<Q", tail, locator + 8)
        rel = record - tail_start
        if rel < 0 or tail[rel : rel + 4] != _ZIP64_EOCD:
            raise WheelError("zip64 end record is not in the bytes read")
        entries, size, offset = struct.unpack_from("<QQQ", tail, rel + 32)
    if offset < 0 or size < 0:
        raise WheelError("bad central directory position")
    return Directory(offset=offset, size=size, entries=entries)


def directory_names(data: bytes, limit: int | None = None) -> list[str]:
    """The file names in a zip central directory."""
    names: list[str] = []
    pos = 0
    while pos + 46 <= len(data) and data[pos : pos + 4] == _CENTRAL:
        flags = struct.unpack_from("<H", data, pos + 8)[0]
        name_len, extra_len, comment_len = struct.unpack_from("<HHH", data, pos + 28)
        raw = data[pos + 46 : pos + 46 + name_len]
        if len(raw) < name_len:
            break
        names.append(raw.decode("utf-8" if flags & 0x800 else "cp437", errors="replace"))
        if limit is not None and len(names) >= limit:
            break
        pos += 46 + name_len + extra_len + comment_len
    if not names and data:
        raise WheelError("no central directory entries")
    return names


def _relative(path: str) -> list[str] | None:
    """A wheel member's path as installed into site-packages, or None when it is not
    installed there (metadata, scripts, headers, data files) or looks unsafe."""
    path = path.replace("\\", "/")
    if path.startswith("/") or path.endswith("/"):
        return None
    parts = [p for p in path.split("/") if p not in ("", ".")]
    if not parts or ".." in parts:
        return None
    top = parts[0]
    if top.endswith(".dist-info"):
        return None
    if top.endswith(".data"):
        # <name>.data/purelib/... and platlib/... install next to the packages.
        if len(parts) > 2 and parts[1] in ("purelib", "platlib"):
            return parts[2:]
        return None
    return parts


def import_names_from_files(paths: Iterable[str]) -> list[str]:
    """The top-level import names a wheel with these members provides.

    A folder with ``__init__`` is a package; a folder without one is a namespace
    and is followed to the packages inside it (``google/protobuf`` gives
    ``google.protobuf``) unless it holds modules itself. ``foo-stubs`` (PEP 561
    stub packages) is imported as ``foo``. Private names (``_pytest``) and folders
    such as ``tests`` are left out unless nothing else is there.
    """
    modules: set[str] = set()
    tree: dict[tuple[str, ...], set[str]] = {}
    for raw in paths:
        parts = _relative(raw)
        if parts is None:
            continue
        if len(parts) == 1:
            if match := _MODULE_FILE.match(parts[0]):
                modules.add(match.group(1))
            continue
        for depth in range(1, len(parts)):
            tree.setdefault(tuple(parts[:depth]), set())
        tree[tuple(parts[:-1])].add(parts[-1])

    def children(folder: tuple[str, ...]) -> list[tuple[str, ...]]:
        return sorted(k for k in tree if len(k) == len(folder) + 1 and k[:-1] == folder)

    def packages(folder: tuple[str, ...]) -> list[str]:
        names = list(folder)
        if len(folder) == 1 and names[0].endswith("-stubs"):
            names[0] = names[0][: -len("-stubs")]
        if not all(_IDENTIFIER.match(n) for n in names):
            return []
        files = tree.get(folder, set())
        if any(_MODULE_FILE.match(f) for f in files):
            return [".".join(names)]
        if len(folder) >= MAX_NAMESPACE_DEPTH:
            return []
        return [name for child in children(folder) for name in packages(child)]

    for folder in [k for k in tree if len(k) == 1]:
        modules.update(packages(folder))
    public = {n for n in modules if n.split(".", 1)[0] not in _NOT_IMPORT_NAMES}
    chosen = {n for n in public if not any(p.startswith("_") for p in n.split("."))} or public
    return sorted(chosen, key=lambda n: (n.lower(), n))[:MAX_IMPORT_NAMES]


_WHEEL_TAGS = re.compile(r"-(?P<py>[^-]+)-(?P<abi>[^-]+)-(?P<plat>[^-]+)\.whl\Z")


def wheel_preference(filename: str) -> int:
    """Lower is better: a pure wheel, then Linux x86-64, then any other wheel.
    Which modules a project installs almost never depends on the platform."""
    match = _WHEEL_TAGS.search(filename)
    if match is None:
        return 9
    plat = match.group("plat")
    if plat == "any":
        return 0
    if "linux" in plat and "x86_64" in plat:
        return 1
    return 2
