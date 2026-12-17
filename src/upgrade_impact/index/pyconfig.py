"""Find where a Python project configures a package: tool sections in config files.

Many of the bumps Dependabot opens are for packages nobody imports: pytest and
its plugins, ruff, mypy, black, isort, coverage, flake8, pylint. They break a
project through its configuration instead (a renamed or removed setting, a
removed lint rule still listed in ``ignore``, a flag in ``addopts`` that no
longer exists), so an index of imports and calls finds nothing and the bump
reads as "no impact".

This module reads the files those tools read and records, for the sections
that belong to the bumped package, every setting as a ``config`` usage at the
line that writes it (``keywords`` holds the key), and every name-like value
(``ANN101``, ``E501``, ``--strict-markers``, ``auto``) as a ``config`` usage
with no keywords whose symbol ends in that value. :mod:`.match` matches a
claim's parameters against the keys and its symbols against keys and values.

Which sections belong to a package:

* ``pyproject.toml``: ``[tool.<name>...]`` where ``<name>`` is the package or
  its import name (``tool.ruff.lint``, ``tool.coverage.run``,
  ``tool.setuptools_scm``). Plugins share their host's section: a
  ``pytest-*`` bump reads ``[tool.pytest.ini_options]``, a ``flake8-*``
  bump reads ``[flake8]``.
* INI files (``setup.cfg``, ``tox.ini``): ``[<name>]``, ``[<name>:...]``
  (``coverage:run``), ``[tool:<name>]`` (``tool:pytest``) and mypy's
  per-module ``[mypy-<module>]``.
* A tool's own file (``ruff.toml``, ``pytest.ini``, ``mypy.ini``,
  ``.flake8``, ``.coveragerc``, ``.isort.cfg``, ``pylintrc``) belongs to it
  as a whole.

Parsing is line based so every usage has the line a person would edit; a TOML
key is only kept when :mod:`tomllib` finds the same key in the same table, so a
key-looking line inside a multi-line string is never reported. Snippets are
redacted (:mod:`upgrade_impact.redact`): config files hold tokens more often
than code does.
"""

from __future__ import annotations

import logging
import os
import re
import tomllib
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from packaging.utils import canonicalize_name

from upgrade_impact.models import Usage, UsageKind
from upgrade_impact.redact import redact_line

log = logging.getLogger(__name__)

MAX_FILE_BYTES = 512_000
MAX_FILES = 200
MAX_SNIPPET = 200
MAX_VALUE = 64

SKIP_DIRS = frozenset(
    {
        ".git",
        ".hg",
        ".svn",
        ".venv",
        "venv",
        "env",
        ".env",
        ".tox",
        ".nox",
        "node_modules",
        "site-packages",
        "__pycache__",
        ".mypy_cache",
        ".ruff_cache",
        ".pytest_cache",
        "build",
        "dist",
        ".eggs",
        ".cache",
    }
)


@dataclass(frozen=True, slots=True)
class ConfigFile:
    """How to read one file name: its format, and the tool that owns all of it
    (``None`` when the file holds sections of several tools)."""

    format: str  # "toml" or "ini"
    owner: str | None = None


FILES: dict[str, ConfigFile] = {
    "pyproject.toml": ConfigFile("toml"),
    "ruff.toml": ConfigFile("toml", "ruff"),
    ".ruff.toml": ConfigFile("toml", "ruff"),
    "setup.cfg": ConfigFile("ini"),
    "tox.ini": ConfigFile("ini"),
    "pytest.ini": ConfigFile("ini", "pytest"),
    "mypy.ini": ConfigFile("ini", "mypy"),
    ".mypy.ini": ConfigFile("ini", "mypy"),
    ".flake8": ConfigFile("ini", "flake8"),
    ".coveragerc": ConfigFile("ini", "coverage"),
    ".isort.cfg": ConfigFile("ini", "isort"),
    "pylintrc": ConfigFile("ini", "pylint"),
    ".pylintrc": ConfigFile("ini", "pylint"),
}

# Packages whose section is named after something else.
SECTION_ALIASES: dict[str, tuple[str, ...]] = {
    "hatchling": ("hatch",),
    "poetry-core": ("poetry",),
    "pdm-backend": ("pdm",),
    "setuptools-scm": ("setuptools-scm",),
    "basedpyright": ("basedpyright", "pyright"),
}
# Plugins configured in their host's section: ``pytest-asyncio`` -> ``pytest``.
PLUGIN_HOSTS = ("pytest", "flake8", "mypy", "pylint", "coverage")

# A value worth matching a claim's symbol against: a name, a rule code or a flag.
_VALUE = re.compile(r"--?[A-Za-z][\w-]*|[A-Za-z_][\w:-]*")
# In a list of several names, each must look like a code, flag or identifier
# (``E203``, ``--strict``, ``missing-docstring``, ``asyncio_mode``), not a plain word.
_CODE_LIKE = re.compile(r"^-|[0-9_:A-Z-]")
_LITERALS = frozenset({"true", "false", "yes", "no", "on", "off", "none"})


def section_tools(package: str, import_names: Iterable[str] = ()) -> frozenset[str]:
    """The canonical tool names whose config sections belong to ``package``."""
    name = canonicalize_name(package)
    tools = {name, *SECTION_ALIASES.get(name, ())}
    tools.update(canonicalize_name(n.split(".", 1)[0]) for n in import_names)
    for host in PLUGIN_HOSTS:
        if name.startswith(f"{host}-"):
            tools.add(host)
    return frozenset(tools)


@dataclass(slots=True)
class ConfigIndex:
    usages: list[Usage] = field(default_factory=list)
    files: list[str] = field(default_factory=list)
    """Config files with at least one section of the package."""
    parse_errors: int = 0


def iter_config_files(root: Path) -> Iterator[Path]:
    """The config files under ``root`` (one walk, skipping virtualenvs, caches and
    build output), in a stable order."""
    count = 0
    for directory, dirs, files in os.walk(root):
        dirs[:] = sorted(d for d in dirs if d not in SKIP_DIRS and not d.endswith(".egg-info"))
        for name in sorted(files):
            if name not in FILES:
                continue
            path = Path(directory) / name
            if not path.is_file() or path.stat().st_size > MAX_FILE_BYTES:
                continue
            count += 1
            if count > MAX_FILES:
                log.warning("stopping after %d config files", MAX_FILES)
                return
            yield path


def index_config(root: Path, package: str, import_names: Iterable[str] = ()) -> ConfigIndex:
    """Every setting and name-like value in ``package``'s config sections under
    ``root``."""
    tools = section_tools(package, import_names)
    index = ConfigIndex()
    for path in iter_config_files(root):
        relative = path.relative_to(root).as_posix()
        spec = FILES[path.name]
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            index.parse_errors += 1
            continue
        reader = _toml_entries if spec.format == "toml" else _ini_entries
        try:
            entries = list(reader(text, spec.owner))
        except tomllib.TOMLDecodeError:
            index.parse_errors += 1
            continue
        lines = text.splitlines()
        found = [
            _usage(relative, spec.owner, lines, entry)
            for entry in entries
            if (tool := _tool_of(entry.section, spec.owner)) and tool in tools
        ]
        if found:
            index.files.append(relative)
            index.usages.extend(found)
    return index


@dataclass(frozen=True, slots=True)
class Entry:
    """One setting (``value`` is ``None``) or one value of a setting."""

    section: tuple[str, ...]
    key: str
    line: int
    column: int
    value: str | None = None


def _tool_of(section: tuple[str, ...], owner: str | None) -> str | None:
    """The canonical tool a section belongs to."""
    if owner is not None:
        return canonicalize_name(owner)
    if not section:
        return None
    head = section[0]
    if head == "tool" and len(section) > 1:  # pyproject [tool.x...]
        return canonicalize_name(section[1])
    if head.startswith("tool:"):  # setup.cfg [tool:pytest]
        return canonicalize_name(head[5:])
    if ":" in head:  # [coverage:run]
        return canonicalize_name(head.split(":", 1)[0])
    if head.startswith("mypy-"):  # per-module [mypy-package.*]
        return "mypy"
    if head == "metadata" or head.startswith("options"):  # setup.cfg's own sections
        return "setuptools"
    return canonicalize_name(head)


def _symbol(entry: Entry, owner: str | None) -> str:
    """``tool.ruff.lint`` + ``select`` -> ``ruff.lint.select``; a value is appended
    as the last component so a claim naming the value matches it."""
    parts = list(entry.section)
    if parts and parts[0] == "tool":
        parts = parts[1:]
    elif parts and parts[0].startswith("tool:"):
        parts[0] = parts[0][5:]
    if owner is not None and (not parts or parts[0] != owner):
        parts.insert(0, owner)
    parts = [p.replace(":", ".") for p in parts]
    parts.append(entry.key)
    if entry.value is not None:
        parts.append(entry.value)
    return ".".join(parts)


def _usage(path: str, owner: str | None, lines: list[str], entry: Entry) -> Usage:
    raw = lines[entry.line - 1].strip() if entry.line <= len(lines) else ""
    snippet, _ = redact_line(raw[:MAX_SNIPPET])
    where = path.rsplit("/", 1)[-1]
    section = ".".join(entry.section) or "top level"
    via = (
        f"{where} [{section}] {entry.key}"
        if entry.value is None
        else f"a value of {entry.key} in {where} [{section}]"
    )
    return Usage(
        path=path,
        line=entry.line,
        column=entry.column,
        symbol=_symbol(entry, owner),
        kind=UsageKind.CONFIG,
        keywords=[entry.key] if entry.value is None else [],
        snippet=snippet,
        via=via,
    )


def _values(text: str) -> Iterator[tuple[int, str]]:
    """Name-like tokens in one string literal (or one bare INI value line), with
    their offsets: ``"-ra --strict-markers"`` gives ``-ra`` and ``--strict-markers``,
    ``--cov=pkg`` gives ``--cov``, ``E203, W503`` gives both codes. Text that is not
    a list of names (a log format, a path, a URL) gives nothing at all, so a word
    inside a sentence never becomes a value."""
    found: list[tuple[int, str]] = []
    pieces = list(re.finditer(r"[^\s,]+", text))
    for match in pieces:
        token = match.group(0)
        if token.startswith("-"):
            token = token.split("=", 1)[0]
        if len(token) > MAX_VALUE or not _VALUE.fullmatch(token):
            return
        if len(pieces) > 1 and not _CODE_LIKE.search(token):
            return  # several plain words: a description ("markers = ['slow: marks ...']")
        if token.lower() not in _LITERALS:
            found.append((match.start(), token))
    yield from found


# ----------------------------------------------------------------------------- TOML

_HEADER = re.compile(r"\s*\[\[?\s*(?P<path>[^\[\]]+?)\s*\]\]?\s*(?:#.*)?$")
_KEY_PART = r"(?:[A-Za-z0-9_-]+|\"[^\"\n]*\"|'[^'\n]*')"
_KEY = re.compile(rf"\s*(?P<key>{_KEY_PART}(?:\s*\.\s*{_KEY_PART})*)\s*=(?P<value>.*)$")
_STRING = re.compile(r"\"(?:[^\"\\\n]|\\.)*\"|'[^'\n]*'")


def _split_key(text: str) -> tuple[str, ...]:
    parts = re.findall(_KEY_PART, text)
    return tuple(p[1:-1] if p[:1] in "\"'" else p for p in parts)


def _has(data: Any, path: tuple[str, ...]) -> bool:
    """Whether ``path`` exists in parsed TOML (arrays of tables: in any element)."""
    if not path:
        return True
    if isinstance(data, list):
        return any(_has(item, path) for item in data)
    if not isinstance(data, dict) or path[0] not in data:
        return False
    return _has(data[path[0]], path[1:])


def _strip_strings(text: str) -> str:
    return _STRING.sub(lambda m: " " * len(m.group(0)), text)


def _toml_entries(text: str, owner: str | None) -> Iterator[Entry]:
    data = tomllib.loads(text)
    table: tuple[str, ...] = ()
    lines = text.splitlines()
    in_multiline: str | None = None  # the closing delimiter of a multi-line string
    open_key: tuple[tuple[str, ...], str] | None = None  # a value spanning lines
    depth = 0
    for number, line in enumerate(lines, start=1):
        if in_multiline is not None:
            if in_multiline in line:
                in_multiline = None
            continue
        if depth > 0 and open_key is not None:
            yield from _value_entries(open_key[0], open_key[1], number, line, 0)
            depth += _depth(line)
            if depth <= 0:
                depth, open_key = 0, None
            continue
        if header := _HEADER.match(line):
            table = _split_key(header.group("path"))
            continue
        key = _KEY.match(line)
        if key is None:
            continue
        path = _split_key(key.group("key"))
        value = key.group("value")
        for delimiter in ('"""', "'''"):
            if value.lstrip().startswith(delimiter) and value.count(delimiter) == 1:
                in_multiline = delimiter
        full = table + path
        if not _has(data, full):
            continue
        section, name = full[:-1], full[-1]
        yield Entry(section, name, number, len(line) - len(line.lstrip()) + 1)
        offset = len(line) - len(value)
        if in_multiline is None:
            yield from _value_entries(section, name, number, value, offset)
        depth = _depth(value) if in_multiline is None else 0
        if depth > 0:
            open_key = (section, name)


def _depth(text: str) -> int:
    """How many brackets ``text`` opens (strings and comments ignored)."""
    clean = _strip_strings(text).split("#", 1)[0]
    return clean.count("[") + clean.count("{") - clean.count("]") - clean.count("}")


def _value_entries(
    section: tuple[str, ...], key: str, number: int, text: str, offset: int
) -> Iterator[Entry]:
    for literal in _STRING.finditer(text):
        body = literal.group(0)[1:-1]
        for start, token in _values(body):
            column = offset + literal.start() + 2 + start
            yield Entry(section, key, number, column, value=token)


# ----------------------------------------------------------------------------- INI

_INI_SECTION = re.compile(r"\[(?P<name>[^\]]+)\]\s*(?:[#;].*)?$")
_INI_KEY = re.compile(r"(?P<key>[A-Za-z0-9_.\-]+)\s*[=:](?P<value>.*)$")


def _ini_entries(text: str, owner: str | None) -> Iterator[Entry]:
    section: tuple[str, ...] = ()
    current: str | None = None  # the key whose value continues on indented lines
    for number, line in enumerate(text.splitlines(), start=1):
        if not line.strip() or line.lstrip()[:1] in "#;":
            continue
        if line[:1] in " \t":
            if current is not None and section:
                yield from _ini_values(section, current, number, line, 0)
            continue
        current = None
        if header := _INI_SECTION.match(line):
            section = (header.group("name").strip(),)
            continue
        key = _INI_KEY.match(line)
        if key is None or not section:
            continue
        current = key.group("key")
        yield Entry(section, current, number, 1)
        value = key.group("value")
        yield from _ini_values(section, current, number, value, len(line) - len(value))


def _ini_values(
    section: tuple[str, ...], key: str, number: int, text: str, offset: int
) -> Iterator[Entry]:
    body = re.split(r"\s[#;]", text, maxsplit=1)[0]
    for start, token in _values(body):
        yield Entry(section, key, number, offset + start + 1, value=token)
