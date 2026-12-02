"""When the release notes are too thin to earn "no impact".

The held-out eval found the other way a "no impact" goes wrong: not a skipped
line, but notes that never describe the break. Two shapes stood out:

* **A major release whose notes list no breaking change.** A major version is
  the maintainer saying something may break. When the notes in range contain
  no line that reads like a breaking change, no heading that announces one,
  and no verified claim, the tool has nothing to clear the bump with; it has
  only failed to find a reason to worry. That is "review", with the reason.
* **A dependency raised to a new major version** ("Updated workbox to 7",
  "Bump undici from 5.28.4 to 6.0.1"). The break, if any, is in the
  dependency's own notes, which the tool did not read; neither the claim
  extraction nor the second reading can rule it out from this line alone, so
  such lines are never dismissed. Housekeeping updates (dev dependencies, CI
  actions, type stubs, linters and test runners) are skipped, because users of
  the package never run them.

Both checks are deterministic and one-sided: they can turn "no impact" into
"review", never the reverse, and never touch "affected".
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence

from upgrade_impact.extract import BREAKING_HINT
from upgrade_impact.models import Bump, Claim, NoteLine, ReleaseNotes
from upgrade_impact.versions import Ver, parse

_UPDATE_VERB = re.compile(r"\b(?:update[ds]?|upgrade[ds]?|bump(?:s|ed)?)\b", re.I)

# "from 6.5.4 to 7.0.1" (also "6.5.4 -> 7.0.1"): compared as versions.
_FROM_TO = re.compile(
    r"\bfrom\s+`?v?(\d+(?:\.\d+){0,3})`?\s+(?:to|->|→)\s+`?v?(\d+(?:\.\d+){0,3})\b",
    re.I,
)
# "to 7", "to v7.0.0", "to workbox 7", "to `react` 18.0": a target that is a bare major
# (or N.0 / N.0.0). "to 3.12" is a minor and is not matched.
_TO_MAJOR = re.compile(
    r"\bto\s+(?:`?[@\w][\w@/.-]*`?\s+)?`?v?([1-9]\d*)(?:\.0){0,2}`?(?![\w.-]*\d)"
    # ...that ends the clause: "to 7.", "to 7 (#580)", "to 7 and ...", not "to 2 new strings".
    r"(?=\s*(?:$|[,;:.)(\[]|\s(?:and|for|in|with|which|so)\b))",
    re.I,
)
# What the line is updating: the token right after the verb (``dependency X``, ``X``,
# ``\`X\```), used to skip tooling.
_SUBJECT = re.compile(
    r"\b(?:update[ds]?|upgrade[ds]?|bump(?:s|ed)?)\s+(?:the\s+)?"
    r"(?:(?:dev\s+)?dependency\s+|dep\s+)?(?:to\s+)?`?(?P<name>[@\w][\w@/.-]*)`?",
    re.I,
)

# Updates that never reach the package's users: dev and build tooling, CI, docs.
_HOUSEKEEPING = re.compile(
    r"deps-dev|dev[- ]?dependenc|devdependenc|github[- ]actions?|\bactions/|"
    r"\b(?:ci|docs?|tests?|style)\s*[(:]|\(ci\)|pre-commit|lockfile|lock file",
    re.I,
)
# Dev and build tooling, and the runtimes themselves (runtime floors are checked by
# :mod:`.runtime` against the project's declared floor).
_TOOLING_NAMES = """
eslint prettier typescript vitest jest mocha chai ava rollup esbuild tsup tsx ts-node
husky lint-staged c8 nyc playwright cypress puppeteer storybook lerna nx turbo typedoc
semantic-release changesets biome oxlint pnpm yarn npm node nodejs node.js
ruff black isort flake8 pylint mypy pyright pytest pytest-cov coverage tox nox sphinx
mkdocs mkdocs-material pre-commit hatch hatchling setuptools wheel pip uv poetry twine
build python
"""
_TOOLING = frozenset(_TOOLING_NAMES.split())


def is_major(bump: Bump) -> bool:
    """Whether the bump crosses what semver calls a breaking boundary: a new major
    version, a new minor on ``0.x``, or a new patch on ``0.0.x``. An unknown start
    version is not a major (there is nothing to compare)."""
    start, end = parse(bump.from_version), parse(bump.to_version)
    if start is None or end is None:
        return False
    return _crosses_major(start, end)


def _crosses_major(start: Ver, end: Ver) -> bool:
    a = (*start.release, 0, 0, 0)[:3]
    b = (*end.release, 0, 0, 0)[:3]
    if b <= a:
        return False
    if a[0] != b[0]:
        return True
    if a[0] == 0 and a[1] != b[1]:
        return True
    return a[0] == 0 and a[1] == 0 and a[2] != b[2]


def _subject(text: str) -> str | None:
    match = _SUBJECT.search(text)
    return match.group("name").lower().strip("`.,:;") if match else None


def _is_tooling(name: str | None) -> bool:
    if name is None:
        return False
    if name.startswith(("@types/", "@typescript-eslint/", "eslint-", "@eslint/")):
        return True
    if name.startswith(("types-", "pytest-", "flake8-", "mypy-", "sphinx")):
        return True
    return name in _TOOLING


def dependency_major(text: str, package: str = "") -> bool:
    """Whether a note line raises a runtime dependency to a new major version.

    ``Updated workbox to 7``, ``Bump undici from 5.28.4 to 6.0.1`` and
    ``Upgraded to React 18`` are; ``Updated docs``,
    ``bump eslint to 9`` (tooling) and ``Bump the package to 2.0`` (the package
    itself) are not."""
    if not _UPDATE_VERB.search(text) or _HOUSEKEEPING.search(text):
        return False
    subject = _subject(text)
    if _is_tooling(subject) or (package and subject == package.lower()):
        return False
    if subject is None or re.match(r"v?\d", subject):
        return False  # "update to v2 of the API": no dependency named
    if subject in {"version", "versions", "the", "this", "package", "release", "latest"}:
        return False
    for match in _FROM_TO.finditer(text):
        if _crosses_major(Ver(match.group(1)), Ver(match.group(2))):
            return True
    if _FROM_TO.search(text):
        return False  # an explicit from/to that is not a major
    return _TO_MAJOR.search(text) is not None


def dependency_lines(
    notes: ReleaseNotes, claims: Sequence[Claim], package: str = ""
) -> list[NoteLine]:
    """Dependency-major lines that no verified claim cites."""
    cited = _cited(claims)
    return [
        line
        for line in notes.lines
        if line.n not in cited and dependency_major(line.text, package or notes.package)
    ]


def thin_notes(
    bump: Bump,
    notes: ReleaseNotes,
    claims: Sequence[Claim],
    extra: Iterable[NoteLine] = (),
) -> bool:
    """A major bump whose notes give nothing to check against: no breaking-looking
    line (a "Breaking changes" heading counts as one), no verified claim, and none of
    ``extra`` (lines another check already holds, such as dependency majors)."""
    if not notes.lines or not is_major(bump):
        return False
    if _cited(claims) or any(True for _ in extra):
        return False
    # Headings count here: "### BREAKING CHANGES" says the notes do describe breaks.
    return not any(BREAKING_HINT.search(line.text) for line in notes.lines)


def _cited(claims: Iterable[Claim]) -> set[int]:
    return {ev.line for claim in claims for ev in claim.evidence if ev.verified}
