"""Work out which dependency moved, from where to where.

Three sources, most precise first:

1. the manifest diff (``requirements*.txt``, ``pyproject.toml``, ``Pipfile``,
   ``package.json``): exact names and the old and new specifiers;
2. the PR body: Renovate's table (``| [pkg](...) | `1.0.0` -> `2.0.0` |``),
   Dependabot's group table (``| [pkg](...) | `1.0.0` | `2.0.0` |``) and its
   ``Updates `pkg` from 1.0.0 to 2.0.0`` lines;
3. the PR title (Dependabot ``Bump X from A to B``, Renovate ``Update dependency X to vB``).

Grouped PRs (``Bump the pip group with 3 updates``) carry one bump per package;
every one of them is returned.

A requirement's lower bound is usually the version it moves to. When it is not,
the bump keeps both requirements (``from_spec`` / ``to_spec``) and
:mod:`upgrade_impact.ranges` reads the versions from the registry: an upper
bound only (``numpy<2`` to ``numpy<3``), or a range widened with the same lower
bound (Dependabot's ``widen`` strategy, ``>=8,<9`` to ``>=8,<10``).

Lock files are ignored: they also list transitive dependencies, which would
turn one bump into dozens.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass

from packaging.requirements import InvalidRequirement, Requirement
from packaging.specifiers import InvalidSpecifier, SpecifierSet
from packaging.utils import canonicalize_name

from upgrade_impact.models import Bump, Ecosystem
from upgrade_impact.npm_semver import satisfies
from upgrade_impact.versions import Ver, version_from_spec

# Leading tags before the bot's own words: a gitmoji or its shortcode (FastAPI's
# and pydantic's "⬆ Bump ...", ":arrow_up: Bump ..."), "[pre-commit]" style tags
# and a conventional-commit type ("chore(deps): ", "chore(deps)(deps): " when a
# repository's prefix already has a scope).
_CONVENTIONAL_PREFIX = re.compile(
    r"^(?:(?::[a-z0-9_+-]+:|[^\w\s\[]+)\s+)*(?:\[[^\]]*\]\s*)*(?:[\w-]+(?:\([^)]*\))*!?:\s*)?"
)
# What Dependabot appends: the manifest's folder and, for a group with one update,
# the group ("... in /backend in the pip group").
_TITLE_SUFFIX = r"(?: in (?P<dir>\S+?))?(?: in the \S+ group)?"

_TITLE_PATTERNS = [
    re.compile(rf"^bump (?P<pkg>\S+) from (?P<from>\S+) to (?P<to>\S+?){_TITLE_SUFFIX}$", re.I),
    re.compile(
        rf"^update (?P<pkg>\S+) requirement from (?P<from>.+?) to (?P<to>.+?){_TITLE_SUFFIX}$",
        re.I,
    ),
    re.compile(r"^upgrade (?P<pkg>\S+) from (?P<from>\S+) to (?P<to>\S+)$", re.I),
    re.compile(
        r"^update (?:dependency|module|package) (?P<pkg>\S+) to (?P<to>\S+?)"
        r"(?: \[security\])?$",
        re.I,
    ),
    re.compile(r"^update (?P<pkg>[@\w./-]+) to (?P<to>v?\d\S*?)(?: \[security\])?$", re.I),
]

_BODY_CHANGE = re.compile(
    r"`?(?P<from>v?\d[^`|\s]*)`?\s*(?:->|→|&#8594;)\s*`?(?P<to>v?\d[^`|\s\]]*)`?"
)
_BODY_NAME = re.compile(r"^\s*\[?(?P<name>@?[\w./-]+)")
_BODY_VERSION_CELL = re.compile(r"^\s*`?(?P<v>v?\d[^`|\s]*)`?\s*$")
_BODY_UPDATES = re.compile(
    r"^\s*(?:[-*]\s+)?Updates?\s+`?(?P<pkg>@?[\w./-]+)`?\s+from\s+`?(?P<from>v?\d[^`\s]*)`?"
    r"\s+to\s+`?(?P<to>v?\d[^`\s]*?)`?\.?\s*$",
    re.I,
)
GROUP_TITLE = re.compile(
    r"^bump the (?P<group>\S+) group(?: across \d+ director(?:y|ies))?(?: in \S+)?"
    r" with \d+ updates?",
    re.I,
)

REQUIREMENTS_FILE = re.compile(
    r"(?:^|/)(?:(?:requirements|constraints)[^/]*|requirements/[^/]+)\.(?:txt|in)$", re.I
)
PYPROJECT_FILE = re.compile(r"(?:^|/)(?:pyproject\.toml|Pipfile|setup\.cfg)$")
PACKAGE_JSON = re.compile(r"(?:^|/)package\.json$")
NPM_HINTS = re.compile(r"(?:^|/)(?:package(?:-lock)?\.json|yarn\.lock|pnpm-lock\.yaml|\.npmrc)$")
PYPI_HINTS = re.compile(
    r"(?:^|/)(?:requirements[^/]*\.(?:txt|in)|pyproject\.toml|poetry\.lock|uv\.lock|Pipfile"
    r"(?:\.lock)?|setup\.(?:py|cfg))$",
    re.I,
)

_PACKAGE_JSON_ENTRY = re.compile(r'^\s*"(?P<name>@?[^"\s]+)"\s*:\s*"(?P<spec>[^"]*)"\s*,?\s*$')
_NPM_SPEC = re.compile(r"^(?:npm:[^@]+@)?[\^~>=<\s]*v?\d")
_PACKAGE_JSON_NON_DEPS = frozenset(
    {"version", "name", "main", "module", "types", "typings", "node", "npm", "engines"}
)
_POETRY_ENTRY = re.compile(
    r"^\s*(?P<name>[A-Za-z0-9][\w.-]*)\s*=\s*(?:\"(?P<spec>[^\"]+)\"|"
    r"\{[^}]*version\s*=\s*\"(?P<spec2>[^\"]+)\")"
)


_HUNK = re.compile(r"^@@ -\d+(?:,(\d+))? \+\d+(?:,(\d+))? @@")


class BumpError(ValueError):
    pass


def _clean_version(raw: str) -> str | None:
    raw = raw.strip().strip("`'\".,")
    return version_from_spec(raw) or None


def _clean_package(raw: str) -> str:
    """The package's name: quotes dropped, and pip extras too (``uvicorn[standard]``
    is the ``uvicorn`` project; npm names cannot contain brackets)."""
    return re.sub(r"\[[^\]]*\]$", "", raw.strip().strip("`'\"*")).strip()


_UPPER_BOUND = re.compile(r"<=?\s*v?(?P<v>\d[\w.+-]*)")
_REQUIREMENT_TITLE = _TITLE_PATTERNS[1]


def _spec_key(spec: str) -> str:
    parts = re.split(r"\s*,\s*", re.sub(r"\s+", " ", spec.strip().strip("`'\"")))
    return ",".join(sorted(p.replace(" ", "") for p in parts if p))


def upper_bound(spec: str) -> str | None:
    """The highest version a ``<`` / ``<=`` bound in ``spec`` names (``<2,>=1`` -> ``2``)."""
    found = [Ver(m.group("v").rstrip(".,;")) for m in _UPPER_BOUND.finditer(spec)]
    return max(found).raw if found else None


def _valid_spec(spec: str, ecosystem: Ecosystem) -> bool:
    """Whether ``spec`` is a requirement the registry lookup can read. Specs from a
    title end up in reports, so anything else is refused rather than echoed."""
    if ecosystem == Ecosystem.NPM:
        return satisfies("0.0.0", spec) is not None
    try:
        SpecifierSet(spec.replace(" ", ""))
    except InvalidSpecifier:
        return False
    return True


def range_bump(
    ecosystem: Ecosystem,
    package: str,
    old_spec: str,
    new_spec: str,
    *,
    source: str,
    manifest: str | None = None,
) -> Bump | None:
    """A bump between two requirements whose lower bounds do not describe the move:
    one of them has no lower bound (``<2``), or both have the same one (a widened
    range). The versions are placeholders until the registry is read
    (:func:`upgrade_impact.ranges.resolve_ranges`). ``None`` for an ordinary bump
    or two requirements that are the same."""
    old_spec, new_spec = old_spec.strip().strip("`'\""), new_spec.strip().strip("`'\"")
    if not old_spec or not new_spec or _spec_key(old_spec) == _spec_key(new_spec):
        return None
    if not (_valid_spec(old_spec, ecosystem) and _valid_spec(new_spec, ecosystem)):
        return None
    old_low, new_low = version_from_spec(old_spec), version_from_spec(new_spec)
    if old_low and new_low and Ver(old_low) != Ver(new_low):
        return None
    to_version = new_low or upper_bound(new_spec)
    if not to_version or (new_low is None and upper_bound(new_spec) is None):
        return None
    return Bump(
        ecosystem=ecosystem,
        package=package,
        from_version=old_low,
        to_version=to_version,
        manifest=manifest,
        source=source,
        from_spec=old_spec,
        to_spec=new_spec,
    )


def parse_title_range(title: str) -> tuple[str, str, str] | None:
    """``(package, old_spec, new_spec)`` from Dependabot's ``Update X requirement from
    A to B`` title when the lower bounds do not say where the package moves
    (``from <2 to <3``, ``from <9,>=8 to >=8,<10``)."""
    text = _CONVENTIONAL_PREFIX.sub("", title.strip()).strip()
    match = _REQUIREMENT_TITLE.match(text)
    if not match:
        return None
    old, new = match.group("from").strip("`"), match.group("to").strip("`")
    old_low, new_low = version_from_spec(old), version_from_spec(new)
    if old_low and new_low and Ver(old_low) != Ver(new_low):
        return None
    if _spec_key(old) == _spec_key(new) or (new_low is None and upper_bound(new) is None):
        return None
    return _clean_package(match.group("pkg")), old, new


def parse_title(title: str) -> tuple[str, str | None, str] | None:
    """``(package, from_version, to_version)`` from a Dependabot or Renovate title."""
    text = _CONVENTIONAL_PREFIX.sub("", title.strip()).strip()
    for pattern in _TITLE_PATTERNS:
        match = pattern.match(text)
        if not match:
            continue
        to_version = _clean_version(match.group("to"))
        if not to_version:
            continue
        groups = match.groupdict()
        from_version = _clean_version(groups["from"]) if groups.get("from") else None
        return _clean_package(match.group("pkg")), from_version, to_version
    return None


def is_group_title(title: str) -> bool:
    """A Dependabot grouped-update title (``Bump the npm group with 4 updates``)."""
    return bool(GROUP_TITLE.match(_CONVENTIONAL_PREFIX.sub("", title.strip()).strip()))


def _table_row(line: str) -> tuple[str, str, str] | None:
    cells = line.strip().strip("|").split("|")
    name = _BODY_NAME.match(cells[0]) if cells else None
    if not name:
        return None
    change = _BODY_CHANGE.search("|".join(cells[1:]))
    if change:
        start, end = change.group("from"), change.group("to")
    elif len(cells) >= 3 and (
        (old := _BODY_VERSION_CELL.match(cells[1])) and (new := _BODY_VERSION_CELL.match(cells[2]))
    ):
        # Dependabot's group table: | Package | From | To |
        start, end = old.group("v"), new.group("v")
    else:
        return None
    start_v, end_v = _clean_version(start), _clean_version(end)
    if not start_v or not end_v:
        return None
    return _clean_package(name.group("name")), start_v, end_v


def parse_body_table(body: str) -> list[tuple[str, str, str]]:
    """``(package, from, to)`` from a PR body: Renovate's ``| Package | Change |``
    rows, Dependabot's ``| Package | From | To |`` group table and its
    ``Updates `pkg` from A to B`` lines. Each package is listed once.

    Lines inside ``<details>`` blocks are skipped: that is where Dependabot quotes
    the package's own release notes and commits, which are not this PR's bumps."""
    rows: dict[str, tuple[str, str, str]] = {}
    depth = 0
    for line in (body or "").splitlines():
        lowered = line.lower()
        depth += lowered.count("<details")
        if depth > 0:
            depth = max(0, depth - lowered.count("</details>"))
            continue
        row: tuple[str, str, str] | None = None
        if line.startswith("|"):
            row = _table_row(line)
        elif match := _BODY_UPDATES.match(line):
            start, end = _clean_version(match.group("from")), _clean_version(match.group("to"))
            if start and end:
                row = (_clean_package(match.group("pkg")), start, end)
        if row is not None:
            rows.setdefault(row[0].lower(), row)
    return list(rows.values())


@dataclass(frozen=True, slots=True)
class FileDiff:
    path: str
    removed: list[str]
    added: list[str]


def split_unified_diff(text: str) -> list[FileDiff]:
    """Split ``git diff`` / ``diff -u`` output into per-file removed and added lines."""
    files: list[FileDiff] = []
    path: str | None = None
    removed: list[str] = []
    added: list[str] = []
    git_header = False
    old_left = new_left = 0

    def flush() -> None:
        if path is not None:
            files.append(FileDiff(path, list(removed), list(added)))

    for line in text.splitlines():
        if old_left > 0 or new_left > 0:
            if line.startswith("+"):
                added.append(line[1:])
                new_left -= 1
            elif line.startswith("-"):
                removed.append(line[1:])
                old_left -= 1
            elif not line.startswith("\\"):
                old_left -= 1
                new_left -= 1
            continue
        if line.startswith("diff --git "):
            flush()
            removed, added = [], []
            match = re.match(r"diff --git a/(.+?) b/(.+)$", line)
            path = match.group(2) if match else None
            git_header = True
        elif line.startswith("+++ "):
            target = line[4:].split("\t")[0].strip()
            if not git_header:
                flush()
                removed, added = [], []
                path = target[2:] if target.startswith("b/") else target
            git_header = False
        elif line.startswith("@@"):
            hunk = _HUNK.match(line)
            if hunk:
                old_left = int(hunk.group(1) or 1)
                new_left = int(hunk.group(2) or 1)
    flush()
    return files


def patch_lines(patch: str) -> tuple[list[str], list[str]]:
    """Removed and added lines of one GitHub API ``patch`` (hunks only, no file header)."""
    removed: list[str] = []
    added: list[str] = []
    for line in (patch or "").splitlines():
        if line.startswith(("+++", "---", "@@")):
            continue
        if line.startswith("+"):
            added.append(line[1:])
        elif line.startswith("-"):
            removed.append(line[1:])
    return removed, added


@dataclass(frozen=True, slots=True)
class _Entry:
    name: str
    version: str | None
    """The lower bound or pin; ``None`` for an upper bound only (``<2``)."""
    spec: str


def _python_entries(lines: Iterable[str], *, poetry_style: bool) -> dict[str, _Entry]:
    entries: dict[str, _Entry] = {}
    for raw in lines:
        line = raw.split(" #", 1)[0].strip().rstrip("\\").strip()
        if not line or line.startswith(("#", "-", "[")):
            continue
        if poetry_style:
            match = _POETRY_ENTRY.match(line)
            if match and match.group("name").lower() not in ("python", "version", "name"):
                spec = match.group("spec") or match.group("spec2") or ""
                version = version_from_spec(spec)
                if version or upper_bound(spec):
                    name = match.group("name")
                    entries[canonicalize_name(name)] = _Entry(name, version, spec.strip())
                    continue
        text = line.strip().strip(",").strip().strip("\"'")
        if "==" not in text and not re.search(r"[<>=~!]", text):
            continue
        try:
            requirement = Requirement(text)
        except InvalidRequirement:
            continue
        spec = str(requirement.specifier)
        version = version_from_spec(spec)
        if version or upper_bound(spec):
            entries[canonicalize_name(requirement.name)] = _Entry(requirement.name, version, spec)
    return entries


def _npm_entries(lines: Iterable[str]) -> dict[str, _Entry]:
    entries: dict[str, _Entry] = {}
    for line in lines:
        match = _PACKAGE_JSON_ENTRY.match(line)
        if not match:
            continue
        name, spec = match.group("name"), match.group("spec")
        if name in _PACKAGE_JSON_NON_DEPS or not _NPM_SPEC.match(spec):
            continue
        spec = spec.split("@")[-1] if spec.startswith("npm:") else spec
        version = version_from_spec(spec)
        if version or upper_bound(spec):
            entries[name] = _Entry(name, version, spec.strip())
    return entries


def bumps_from_manifest(path: str, removed: list[str], added: list[str]) -> list[Bump]:
    """Bumps visible in one manifest file's diff."""
    if PACKAGE_JSON.search(path):
        ecosystem = Ecosystem.NPM
        before, after = _npm_entries(removed), _npm_entries(added)
    elif REQUIREMENTS_FILE.search(path):
        ecosystem = Ecosystem.PYPI
        before = _python_entries(removed, poetry_style=False)
        after = _python_entries(added, poetry_style=False)
    elif PYPROJECT_FILE.search(path):
        ecosystem = Ecosystem.PYPI
        before = _python_entries(removed, poetry_style=True)
        after = _python_entries(added, poetry_style=True)
    else:
        return []
    bumps: list[Bump] = []
    for key, new in after.items():
        old = before.get(key)
        if old is None:
            continue
        ranged = range_bump(
            ecosystem, new.name, old.spec, new.spec, source="manifest-diff", manifest=path
        )
        if ranged is not None:
            bumps.append(ranged)
            continue
        if old.version is None or new.version is None or old.version == new.version:
            continue
        bumps.append(
            Bump(
                ecosystem=ecosystem,
                package=new.name,
                from_version=old.version,
                to_version=new.version,
                manifest=path,
                source="manifest-diff",
            )
        )
    return bumps


def infer_ecosystem(paths: Iterable[str], head_ref: str | None = None) -> Ecosystem | None:
    ref = (head_ref or "").lower()
    if "/npm_and_yarn/" in ref or ref.startswith("renovate/npm"):
        return Ecosystem.NPM
    if any(f"/{name}/" in ref for name in ("pip", "pip_compile", "pipenv", "poetry", "uv")):
        return Ecosystem.PYPI
    npm = pypi = False
    for path in paths:
        npm = npm or bool(NPM_HINTS.search(path))
        pypi = pypi or bool(PYPI_HINTS.search(path))
    if npm != pypi:
        return Ecosystem.NPM if npm else Ecosystem.PYPI
    return None


def _key(ecosystem: Ecosystem, package: str) -> tuple[Ecosystem, str]:
    name = canonicalize_name(package) if ecosystem == Ecosystem.PYPI else package.lower()
    return ecosystem, name


def _add_title_range(
    found: dict[tuple[Ecosystem, str], Bump],
    title_range: tuple[str, str, str],
    guessed: Ecosystem | None,
) -> None:
    """The title's ``requirement from <2 to <3`` bump, unless the manifest diff had it."""
    package, old_spec, new_spec = title_range
    eco = guessed or (Ecosystem.NPM if package.startswith("@") else None)
    if eco is None:
        if not found:
            raise BumpError(
                f"found {package!r} in the title but could not tell whether it is a PyPI "
                "or npm package; pass --ecosystem"
            )
        return
    ranged = range_bump(eco, package, old_spec, new_spec, source="title")
    if ranged is not None:
        found.setdefault(_key(ranged.ecosystem, ranged.package), ranged)


def resolve_bumps(
    *,
    title: str | None = None,
    body: str | None = None,
    files: list[FileDiff] | None = None,
    head_ref: str | None = None,
    ecosystem: Ecosystem | None = None,
) -> list[Bump]:
    """Merge the three sources. Manifest diffs win; the title fills gaps."""
    files = files or []
    found: dict[tuple[Ecosystem, str], Bump] = {}
    for diff in files:
        for bump in bumps_from_manifest(diff.path, diff.removed, diff.added):
            if ecosystem and bump.ecosystem != ecosystem:
                continue
            found.setdefault(_key(bump.ecosystem, bump.package), bump)

    guessed = ecosystem or infer_ecosystem([f.path for f in files], head_ref)
    fallbacks: list[tuple[str, str | None, str, str]] = [
        (pkg, start, end, "pr-body") for pkg, start, end in parse_body_table(body or "")
    ]
    title_range = parse_title_range(title) if title else None
    parsed_title = None if title_range else (parse_title(title) if title else None)
    if parsed_title:
        fallbacks.append((*parsed_title, "title"))
    if title_range:
        _add_title_range(found, title_range, guessed)
    for package, start, end, source in fallbacks:
        eco = guessed
        if eco is None:
            eco = Ecosystem.NPM if package.startswith("@") else None
        if eco is None:
            continue
        key = _key(eco, package)
        existing = found.get(key)
        if existing is None:
            found[key] = Bump(
                ecosystem=eco, package=package, from_version=start, to_version=end, source=source
            )
        elif existing.from_version is None and start:
            found[key] = existing.model_copy(update={"from_version": start})
    if not found and not fallbacks and title and is_group_title(title):
        raise BumpError(
            "this is a grouped update, but neither the manifest diff nor the PR body lists "
            "its packages; pass --package, --from and --to for each one"
        )
    if not found and parsed_title and guessed is None:
        raise BumpError(
            f"found {parsed_title[0]!r} in the title but could not tell whether it is a PyPI "
            "or npm package; pass --ecosystem"
        )
    return list(found.values())
