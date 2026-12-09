"""npm's semver ranges: does a version satisfy ``^17.0.0 || >=18.1 <19``?

Lock files record the range each installed package declares on its
dependencies, and that range decides whether npm, Yarn or pnpm can share one
copy of a package or must install a second one. This module answers that
question with node-semver's rules:

* a range is ``||``-separated comparator sets; a set holds when every
  comparator in it holds;
* ``^``, ``~``, x-ranges (``1.x``, ``1.2``, ``*``) and hyphen ranges
  (``1.2 - 2``) desugar into ``>=``/``<`` pairs, with ``-0`` upper bounds so a
  pre-release of the next major is outside ``^1``;
* a pre-release version satisfies a set only if some comparator in that set
  names a pre-release of the same ``major.minor.patch`` (npm's default,
  without ``includePrerelease``).

Anything that is not a semver range (``npm:alias@^1``, ``workspace:*``,
``file:``, git and URL specifiers, dist-tags such as ``latest``) gives
``None``: unknown, never a guess.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from functools import total_ordering

_NUM = r"0|[1-9]\d*"
_PART = r"[xX*]|0|[1-9]\d*"
_PRE = r"(?:-?([0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*))?"
_BUILD = r"(?:\+[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*)?"
_VERSION = re.compile(
    rf"^v?({_NUM})\.({_NUM})\.({_NUM})(?:-([0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*))?{_BUILD}$"
)
# A possibly partial version inside a range: 1, 1.2, 1.2.x, 1.2.3-beta.1.
_PARTIAL = re.compile(rf"^v?({_PART})(?:\.({_PART})(?:\.({_PART}){_PRE}{_BUILD})?)?$")
_OPERATOR = re.compile(r"^(<=|>=|<|>|=|\^|~>|~)?\s*(.*)$")
_HYPHEN = re.compile(r"^\s*(\S+)\s+-\s+(\S+)\s*$")
_NOT_SEMVER = (
    "npm:",
    "workspace:",
    "file:",
    "link:",
    "portal:",
    "patch:",
    "git",
    "http:",
    "https:",
    "github:",
    "catalog:",
)


@total_ordering
@dataclass(frozen=True, slots=True)
class SemVer:
    """A full ``major.minor.patch[-pre]`` version (build metadata dropped)."""

    major: int
    minor: int
    patch: int
    pre: tuple[int | str, ...] = ()

    @classmethod
    def parse(cls, text: str) -> SemVer | None:
        """A version string, or ``None``. Partial versions (``18``, ``18.1``) are
        padded with zeros, so a bump title's ``to 18`` reads as 18.0.0."""
        raw = text.strip().lstrip("=").strip()
        match = _VERSION.match(raw)
        if match:
            major, minor, patch, pre = match.groups()
            return cls(int(major), int(minor), int(patch), _identifiers(pre))
        partial = re.fullmatch(rf"v?({_NUM})(?:\.({_NUM}))?", raw)
        if partial:
            return cls(int(partial.group(1)), int(partial.group(2) or 0), 0)
        return None

    @property
    def release(self) -> tuple[int, int, int]:
        return (self.major, self.minor, self.patch)

    def __lt__(self, other: SemVer) -> bool:
        if self.release != other.release:
            return self.release < other.release
        return _pre_key(self.pre) < _pre_key(other.pre)

    def __str__(self) -> str:
        base = f"{self.major}.{self.minor}.{self.patch}"
        return f"{base}-{'.'.join(str(p) for p in self.pre)}" if self.pre else base


def _identifiers(pre: str | None) -> tuple[int | str, ...]:
    if not pre:
        return ()
    return tuple(int(p) if p.isdigit() else p for p in pre.split("."))


def _pre_key(pre: tuple[int | str, ...]) -> tuple[object, ...]:
    """No pre-release sorts above any pre-release; numeric identifiers sort below
    alphanumeric ones; a shorter list sorts first when it is a prefix."""
    if not pre:
        return (1,)
    return (0, *((0, p, "") if isinstance(p, int) else (1, 0, p) for p in pre))


@dataclass(frozen=True, slots=True)
class Comparator:
    op: str  # one of < <= > >= =
    version: SemVer

    def test(self, v: SemVer) -> bool:
        if self.op == "<":
            return v < self.version
        if self.op == "<=":
            return v <= self.version
        if self.op == ">":
            return v > self.version
        if self.op == ">=":
            return v >= self.version
        return v == self.version


_ANY: tuple[Comparator, ...] = (Comparator(">=", SemVer(0, 0, 0)),)


def _is_x(part: str | None) -> bool:
    return part is None or part in ("x", "X", "*")


def _caret(low: SemVer, minor: int | None, patch: int | None) -> tuple[Comparator, ...]:
    """``^1.2.3`` -> ``>=1.2.3 <2.0.0-0``; ``^0.2.3`` -> ``<0.3.0-0``; ``^0.0.3`` ->
    ``<0.0.4-0``; a missing part widens the range (``^0.x`` -> ``<1.0.0-0``)."""
    if low.major > 0 or minor is None:
        high = SemVer(low.major + 1, 0, 0, (0,))
    elif minor > 0 or patch is None:
        high = SemVer(0, minor + 1, 0, (0,))
    else:
        high = SemVer(0, 0, patch + 1, (0,))
    return (Comparator(">=", low), Comparator("<", high))


def _tilde(low: SemVer, minor: int | None) -> tuple[Comparator, ...]:
    """``~1.2.3`` -> ``>=1.2.3 <1.3.0-0``; ``~1`` -> ``<2.0.0-0``."""
    if minor is None:
        return (Comparator(">=", low), Comparator("<", SemVer(low.major + 1, 0, 0, (0,))))
    return (Comparator(">=", low), Comparator("<", SemVer(low.major, minor + 1, 0, (0,))))


def _xrange(op: str, major: int, minor: int | None) -> tuple[Comparator, ...] | None:
    """A partial version (``1``, ``1.2``, ``1.2.x``) with or without an operator."""
    if minor is None:
        floor, next_up = SemVer(major, 0, 0), SemVer(major + 1, 0, 0, (0,))
    else:
        floor, next_up = SemVer(major, minor, 0), SemVer(major, minor + 1, 0, (0,))
    table: dict[str, tuple[Comparator, ...]] = {
        "": (Comparator(">=", floor), Comparator("<", next_up)),
        ">": (Comparator(">=", SemVer(*next_up.release)),),
        ">=": (Comparator(">=", floor),),
        "<": (Comparator("<", SemVer(*floor.release, (0,))),),
        "<=": (Comparator("<", next_up),),
    }
    return table.get("" if op == "=" else op)


def _expand(op: str, text: str) -> tuple[Comparator, ...] | None:
    """One comparator token (operator plus possibly partial version) as plain
    comparators; ``None`` if it is not semver, ``()`` if it matches nothing."""
    match = _PARTIAL.match(text) if text else None
    if text and not match:
        return None
    if match is None or _is_x(match.group(1)):
        # "*", "x" or "": anything, except "<*" and ">*", which match nothing.
        return () if op in ("<", ">") else _ANY
    major_s, minor_s, patch_s, pre_s = match.groups()
    major = int(major_s)
    minor = None if _is_x(minor_s) else int(minor_s)
    patch = None if _is_x(patch_s) else int(patch_s)
    pre = _identifiers(pre_s) if patch is not None else ()
    low = SemVer(major, minor or 0, patch or 0, pre)
    if op == "^":
        return _caret(low, minor, patch)
    if op in ("~", "~>"):
        return _tilde(low, minor)
    if minor is None or patch is None:
        return _xrange(op, major, minor)
    return (Comparator(op or "=", low),)


def _comparator_set(text: str) -> tuple[Comparator, ...] | None:
    text = text.strip()
    hyphen = _HYPHEN.match(text)
    if hyphen:
        low = _expand(">=", hyphen.group(1))
        high = _expand("<=", hyphen.group(2))
        if low is None or high is None:
            return None
        return (*low, *high)
    # "> 1.2" and ">=1.2" are both legal; glue an operator to its version.
    tokens = re.sub(r"(<=|>=|<|>|=|\^|~>|~)\s+", r"\1", text).split()
    out: list[Comparator] = []
    for token in tokens or [""]:
        match = _OPERATOR.match(token)
        if not match:
            return None
        expanded = _expand(match.group(1) or "", match.group(2))
        if expanded is None:
            return None
        if not expanded:
            return ()  # matches nothing
        out.extend(expanded)
    return tuple(out)


@dataclass(frozen=True, slots=True)
class Range:
    """A parsed npm range: a list of comparator sets, any of which may hold."""

    raw: str
    sets: tuple[tuple[Comparator, ...], ...]

    @classmethod
    def parse(cls, text: str) -> Range | None:
        raw = text.strip()
        if raw.startswith(_NOT_SEMVER) or "/" in raw:
            return None
        sets: list[tuple[Comparator, ...]] = []
        for part in raw.split("||"):
            parsed = _comparator_set(part)
            if parsed is None:
                return None
            sets.append(parsed)
        return cls(raw, tuple(sets))

    def test(self, version: SemVer) -> bool:
        for comparators in self.sets:
            if not comparators or not all(c.test(version) for c in comparators):
                continue
            if not version.pre:
                return True
            # A pre-release only matches a set that names one of the same release.
            if any(c.version.pre and c.version.release == version.release for c in comparators):
                return True
        return False


def satisfies(version: str, spec: str) -> bool | None:
    """Whether ``version`` is inside the npm range ``spec``; ``None`` when either
    is not semver (aliases, tags, git or file specifiers)."""
    parsed = SemVer.parse(version)
    rng = Range.parse(spec)
    if parsed is None or rng is None:
        return None
    return rng.test(parsed)
