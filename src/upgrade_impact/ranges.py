"""Read a bump's versions from the registry when its requirements are ranges.

Dependabot and Renovate usually move a requirement's lower bound to the new
version, so ``>=0.27`` to ``>=0.28.1`` reads as 0.27 to 0.28.1. Two common
shapes say nothing that way:

* an upper bound only: ``numpy<2`` to ``numpy<3`` (Dependabot's "Update numpy
  requirement from <2 to <3");
* a range widened with the same lower bound: ``pytest>=8,<9`` to
  ``pytest>=8,<10`` (Dependabot's ``widen`` strategy, the default for
  libraries).

Read by lower bound, the first has no versions and the second moves from 8 to
8, so the release notes in between are empty and the bump looked like a no-op
(or was not found at all). Both mean "the newest release the range allows":
that is what ``pip install`` or ``npm install`` resolves the requirement to,
and the reason the bot opened the PR. So each side becomes the newest
release its range allows, skipping pre-releases unless the range names one,
yanked PyPI releases and (when another one fits) deprecated npm versions.

A lock file can hold the project on an older release than the old range
allows; the report then shows which versions were picked and how, so the
reader can rerun with ``--from``/``--to``.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable

from packaging.specifiers import InvalidSpecifier, SpecifierSet
from packaging.version import InvalidVersion, Version

from upgrade_impact.models import Bump, Ecosystem
from upgrade_impact.npm_semver import SemVer, satisfies
from upgrade_impact.sources.registry import PackageInfo, RegistryError
from upgrade_impact.versions import Ver

# A pre-release named in a range: 2.0.0b1, 1.0.dev3, 3.0.0-rc.1.
_PRE_IN_SPEC = re.compile(r"\d\.?(?:a|b|rc|alpha|beta|pre|dev)\d|\d-[0-9A-Za-z]", re.I)


def _pypi_allows(spec: str) -> Callable[[str], bool] | None:
    try:
        specifiers = SpecifierSet(spec.replace(" ", ""))
    except InvalidSpecifier:
        return None
    pre = bool(_PRE_IN_SPEC.search(spec))

    def allows(raw: str) -> bool:
        try:
            version = Version(raw)
        except InvalidVersion:
            return False
        if version.is_prerelease and not pre:
            return False
        return specifiers.contains(version, prereleases=True)

    return allows


def _npm_allows(spec: str) -> Callable[[str], bool] | None:
    if satisfies("0.0.0", spec) is None:
        return None
    return lambda raw: satisfies(raw, spec) is True


def newest_allowed(
    spec: str,
    ecosystem: Ecosystem,
    versions: Iterable[str],
    unavailable: Iterable[str] = (),
) -> str | None:
    """The newest of ``versions`` that ``spec`` allows and an installer would pick;
    ``None`` when the spec is not understood or nothing fits."""
    allows = _pypi_allows(spec) if ecosystem == Ecosystem.PYPI else _npm_allows(spec)
    if allows is None:
        return None
    fitting = [v for v in versions if allows(v)]
    if ecosystem == Ecosystem.NPM:
        fitting = [v for v in fitting if SemVer.parse(v) is not None]
    skipped = set(unavailable)
    usable = [v for v in fitting if v not in skipped]
    if not usable and ecosystem == Ecosystem.NPM:
        usable = fitting  # npm installs a deprecated version when nothing else fits
    if not usable:
        return None
    return max(usable, key=Ver).strip()


def resolve_range(bump: Bump, info: PackageInfo) -> Bump:
    """``bump`` with both versions read from its requirements, and a ``resolution``
    that says how. A side that cannot be read keeps its placeholder, and the
    resolution says so."""
    if bump.to_spec is None:
        return bump
    to_version = newest_allowed(bump.to_spec, bump.ecosystem, info.versions, info.unavailable)
    from_version = (
        newest_allowed(bump.from_spec, bump.ecosystem, info.versions, info.unavailable)
        if bump.from_spec
        else None
    )
    if to_version is None:
        return bump.model_copy(
            update={
                "resolution": f"no {bump.ecosystem.value} release of {bump.package} fits "
                f"`{bump.to_spec}`; kept {bump.to_version} from the requirement"
            }
        )
    if from_version is not None and Ver(from_version) > Ver(to_version):
        from_version = None
    parts = []
    if bump.from_spec:
        parts.append(
            f"`{bump.from_spec}` allows {from_version} at most"
            if from_version
            else f"no release fits `{bump.from_spec}`"
        )
    parts.append(f"`{bump.to_spec}` allows {to_version}")
    resolution = "newest releases the ranges allow: " + ", ".join(parts)
    if from_version is not None and Ver(from_version) == Ver(to_version):
        resolution += " (the new range lets in no newer release yet)"
    return bump.model_copy(
        update={
            "from_version": from_version or bump.from_version,
            "to_version": to_version,
            "resolution": resolution,
        }
    )


def resolve_ranges(
    bumps: list[Bump], package: Callable[[Ecosystem, str], PackageInfo]
) -> list[Bump]:
    """Resolve every bump whose versions come from ranges (:attr:`Bump.is_range`);
    the others are returned as they are. A failed registry lookup leaves the
    placeholders and says so in ``resolution``."""
    out: list[Bump] = []
    for bump in bumps:
        if not bump.is_range:
            out.append(bump)
            continue
        try:
            info = package(bump.ecosystem, bump.package)
        except RegistryError as exc:
            out.append(
                bump.model_copy(
                    update={
                        "resolution": f"could not read `{bump.to_spec}` from the registry "
                        f"({exc}); kept {bump.to_version} from the requirement"
                    }
                )
            )
            continue
        out.append(resolve_range(bump, info))
    return out
