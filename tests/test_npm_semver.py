from __future__ import annotations

import pytest

from upgrade_impact.npm_semver import Range, SemVer, satisfies


@pytest.mark.parametrize(
    ("version", "spec", "expected"),
    [
        # caret
        ("17.0.0", "^17.0.0", True),
        ("17.9.1", "^17.0.0", True),
        ("18.0.0", "^17.0.0", False),
        ("18.0.0-rc.1", "^17.0.0", False),  # -0 upper bound excludes pre-releases of 18
        ("0.2.5", "^0.2.3", True),
        ("0.3.0", "^0.2.3", False),
        ("0.0.3", "^0.0.3", True),
        ("0.0.4", "^0.0.3", False),
        ("1.9.9", "^1.x", True),
        ("0.9.0", "^0.x", True),
        ("1.0.0", "^0.x", False),
        ("0.0.9", "^0.0.x", True),
        ("0.1.0", "^0.0", False),
        # tilde
        ("1.2.9", "~1.2.3", True),
        ("1.3.0", "~1.2.3", False),
        ("1.9.0", "~1", True),
        ("1.2.0", "~>1.2", True),
        # comparators, spacing and hyphens
        ("2.0.0", ">=1.0.0 <2.0.0", False),
        ("1.5.0", ">= 1.0.0 < 2", True),
        ("2.4.9", "1.2.3 - 2.4", True),
        ("2.5.0", "1.2.3 - 2.4", False),
        ("1.2.0", "1.2 - 2", True),
        ("2.0.0", ">1", True),
        ("1.9.9", ">1", False),
        ("1.2.0", "<=1.1", False),
        ("1.1.9", "<=1.1", True),
        ("1.0.0", "<1.1", True),
        ("1.0.0", "=1.0.0", True),
        ("1.0.0", "v1.0.0", True),
        ("1.0.1", "1.0.0", False),
        # unions and wildcards
        ("5.0.0", "^4.0.0 || ^5.0.0", True),
        ("6.0.0", "^4 || ^5", False),
        ("8.57.0", "^8.56.0 || ^9.0.0", True),
        ("3.0.0", "*", True),
        ("3.0.0", "", True),
        ("3.0.0", "x", True),
        ("3.0.0", "<*", False),
        ("10.0.0", ">=8", True),
        ("v18.1.0", "18.x", True),
        # partial versions read as .0
        ("18", "^18.0.0", True),
        # pre-releases only match a set naming one of the same release
        ("1.2.3-beta.3", "^1.2.3-beta.2", True),
        ("1.2.3-beta.10", "^1.2.3-beta.2", True),
        ("1.2.4-beta.3", "^1.2.3-beta.2", False),
        ("1.2.3-alpha", "<1.2.3", False),
        # not semver: unknown, never a guess
        ("3.0.0", "latest", None),
        ("3.0.0", "npm:other@^1", None),
        ("3.0.0", "workspace:*", None),
        ("3.0.0", "github:owner/repo", None),
        ("3.0.0", "file:../lib", None),
        ("3.0.0", "git+https://example.com/x.git", None),
        ("not-a-version", "^1", None),
    ],
)
def test_satisfies(version: str, spec: str, expected: bool | None) -> None:
    assert satisfies(version, spec) is expected


def test_prerelease_ordering_follows_semver() -> None:
    order = [
        "1.0.0-alpha",
        "1.0.0-alpha.1",
        "1.0.0-alpha.beta",
        "1.0.0-beta",
        "1.0.0-beta.2",
        "1.0.0-beta.11",
        "1.0.0-rc.1",
        "1.0.0",
    ]
    parsed = [SemVer.parse(v) for v in order]
    assert all(p is not None for p in parsed)
    assert sorted(parsed) == parsed  # type: ignore[type-var]
    assert str(parsed[1]) == "1.0.0-alpha.1"


def test_range_keeps_its_text() -> None:
    rng = Range.parse("^1.2.3 || >=2")
    assert rng is not None
    assert rng.raw == "^1.2.3 || >=2"
    assert len(rng.sets) == 2
