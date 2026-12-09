"""Version skew: a bump that another installed package does not follow.

github/codeql-action bumped ``@octokit/plugin-rest-endpoint-methods`` from 17
to 18 and its build failed, although 18.0.0 only *added* methods and its
notes list no breaking change. ``@actions/github``, which the code also
imports, depends on the package with ``^17.0.0``, so after the bump npm
installed two copies: 18.0.0 for the code's own type import and 17.0.0 under
``@actions/github``. The code typed the client ``@actions/github`` returns
with the v18 ``Api`` type, and the two no longer matched. The fix rewrote
the import lines and the alias that used them.

Release notes cannot say this; the project's lock file can. For each
installed package that depends on the bumped one, :func:`find_skew` checks
whether its declared range accepted the old version and rejects the new
one, which is exactly when the bump splits a shared copy in two (or, for a
peer range, makes npm refuse the install or run a plugin against a host it
does not support). Ranges that already rejected the old version are older
splits, not this bump's.

:func:`skew_results` then turns that into findings the way the code meets
it. Two copies side by side are common and mostly harmless (on 59 npm bumps
of the dev split, code imported a package that keeps the old copy next to
the bumped one in 7 clean bumps, and none of them needed a change). What
breaks is a value or a type that crosses from one copy to the other, and the
code shows two places where it does:

* a TypeScript type-only import of the bumped package (``import type``,
  ``import { type X }``) in a file that also imports the other package: the
  types describe one copy and the values come from the other;
* an ``instanceof`` check against the bumped package in such a file: a class
  from one copy does not recognise objects made by the other.

Those become a ``lockfile`` claim, "possible" (never "affected": whether the
two types still agree is for a compiler to say), on the bumped package's
usages in that file. A peer range the new version is outside holds the bump
at "review". Every other skew is listed for information, with where the code
imports the other package.
"""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path

from upgrade_impact.lockfiles import LockedPackage, read_all
from upgrade_impact.models import (
    Bump,
    Claim,
    ClaimKind,
    ClaimResult,
    ClaimStatus,
    Ecosystem,
    Match,
    MatchStrength,
    Skew,
    Usage,
    UsageKind,
)
from upgrade_impact.npm_semver import SemVer, satisfies

SOURCE = "lockfile"


def _same(a: str | None, b: str | None) -> bool:
    if not a or not b:
        return False
    va, vb = SemVer.parse(a), SemVer.parse(b)
    return va is not None and va == vb


def _same_line(version: str, target: str | None) -> bool:
    """``version`` is ``target`` or a later release in its semver-compatible line
    (``^target``): what a lock file holds once it has been refreshed since."""
    if not target:
        return False
    return _same(version, target) or satisfies(version, f"^{target}") is True


def _relevant(locked: LockedPackage, bump: Bump) -> bool:
    """A lock file that installs the bump's old or new version line (a sample app
    pinned to another major is not part of this bump)."""
    return any(
        _same_line(v, bump.to_version) or _same_line(v, bump.from_version) for v in locked.installed
    )


def _splits(spec: str, declared: bool, bump: Bump, post_bump: bool) -> bool:
    """Whether this requirement accepted the old version and rejects the new one."""
    if declared:
        after = satisfies(bump.to_version, spec)
        if after is not False:
            return False  # accepts the new version, or not a semver range
        if bump.from_version is None:
            return True
        return satisfies(bump.from_version, spec) is True
    # Only a resolved version is known (pnpm): trust it only in a lock file that
    # already holds the new version, where a different copy is a second copy.
    if not post_bump or _same(spec, bump.to_version):
        return False
    line = f"^{spec}"
    if satisfies(bump.to_version, line) is not False:
        return False
    return bump.from_version is None or satisfies(bump.from_version, line) is True


def find_skew(root: Path, bump: Bump) -> tuple[list[Skew], list[str]]:
    """Installed packages whose range on ``bump.package`` the bump leaves behind,
    and the lock files that install the package. npm only; ``([], [])`` without
    lock files."""
    if bump.ecosystem != Ecosystem.NPM:
        return [], []
    found: dict[tuple[str, str, str], Skew] = {}
    read: list[str] = []
    for locked in read_all(root, bump.package):
        if not _relevant(locked, bump):
            continue
        read.append(locked.path)
        post_bump = any(_same_line(v, bump.to_version) for v in locked.installed)
        for req in locked.requirements:
            if not _splits(req.spec, req.declared, bump, post_bump):
                continue
            key = (req.dependent, req.spec, req.kind)
            if key in found:
                found[key].copies += 1
                continue
            keeps = (
                req.resolved if req.resolved and not _same(req.resolved, bump.to_version) else None
            )
            found[key] = Skew(
                dependent=req.dependent,
                dependent_version=req.dependent_version,
                spec=req.spec,
                declared=req.declared,
                kind=req.kind,
                keeps=keeps,
                lockfile=req.lockfile,
                line=req.line,
            )
    order = {"peer": 0, "dependency": 1, "optional": 2, "optional peer": 3}
    skews = sorted(found.values(), key=lambda s: (order.get(s.kind, 4), s.dependent))
    return skews, read


def _module_of(usage: Usage) -> str:
    return usage.module or usage.symbol.split(".", 1)[0]


def _imports(usage: Usage, package: str) -> bool:
    module = _module_of(usage)
    return module == package or module.startswith(f"{package}/")


def describe(skew: Skew, bump: Bump) -> str:
    who = f"{skew.dependent} {skew.dependent_version}" if skew.dependent_version else skew.dependent
    if skew.declared:
        wants = f"declares {skew.kind} {bump.package} {skew.spec!r}"
    else:
        wants = f"resolves {bump.package} to {skew.spec}"
    if skew.peer:
        after = f"{bump.to_version} is outside it"
    elif skew.keeps:
        after = f"it keeps its own copy, {skew.keeps}, next to {bump.to_version}"
    else:
        after = f"{bump.to_version} is outside it"
    return f"{who} {wants}; {after}"


def _crosses(usage: Usage) -> bool:
    """A usage of the bumped package that only works if both sides share a copy."""
    return usage.import_style == "type" or "instanceof" in usage.snippet


def _why(usage: Usage, typed: set[str], meeting: str) -> str:
    """Why a usage is where the two copies meet; ``meeting`` names the other side."""
    if usage.import_style == "type":
        what = "a type-only import: the two copies' types may not match"
    elif "instanceof" in usage.snippet:
        what = "an instanceof check: objects made by the other copy fail it"
    elif usage.symbol in typed:
        name = usage.symbol.rsplit(".", 1)[-1]
        what = f"uses the type {name}: the two copies' types may not match"
    else:
        what = "the two copies meet in this file"
    return f"{meeting}; {what}"


def skew_results(
    skews: Sequence[Skew],
    bump: Bump,
    usages: Sequence[Usage],
    dependent_usages: Sequence[Usage],
) -> list[ClaimResult]:
    """``lockfile`` claims for the files where the bumped package's types or
    ``instanceof`` checks meet a package that keeps the other copy. Sets
    ``imported_at`` on every skew the code imports and ``claim`` on those a
    claim covers."""
    results: list[ClaimResult] = []
    crossing = {u.path for u in usages if _crosses(u)}
    by_dependent: dict[str, list[Skew]] = {}
    for skew in skews:
        by_dependent.setdefault(skew.dependent, []).append(skew)
    for dependent, group in by_dependent.items():
        imported = sorted(
            (u for u in dependent_usages if _imports(u, dependent)),
            key=lambda u: (u.path, u.line),
        )
        if not imported:
            continue
        sites = sorted({(u.path, u.line) for u in imported if u.kind == UsageKind.IMPORT})
        for skew in group:
            skew.imported_at = [f"{path}:{line}" for path, line in sites[:10]]
        first_line: dict[str, int] = {}
        for u in imported:
            first_line.setdefault(u.path, u.line)
        shared = crossing & set(first_line)
        chosen = [u for u in usages if u.path in shared]
        if not chosen:
            continue
        first = group[0]
        other = first.keeps or f"in {first.spec!r}"
        claim_id = f"L{len(results) + 1}"
        typed = {u.symbol for u in chosen if u.import_style == "type"}
        matches = [
            Match(
                usage=usage,
                strength=MatchStrength.SYMBOL,
                reason=_why(
                    usage,
                    typed,
                    f"this file also imports {dependent} at line {first_line[usage.path]}, "
                    f"which uses {bump.package} {other}",
                ),
            )
            for usage in chosen
        ]
        results.append(
            ClaimResult(
                claim=Claim(
                    id=claim_id,
                    kind=ClaimKind.TYPE_CHANGED,
                    summary=describe(first, bump)
                    + "; types and instanceof checks do not cross the two copies",
                    symbols=[dependent],
                    version=bump.to_version,
                    verified=True,
                    source=SOURCE,
                ),
                status=ClaimStatus.POSSIBLE,
                matches=matches,
            )
        )
        for skew in group:
            skew.claim = claim_id
    return results
