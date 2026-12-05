"""What a package lets you import, read from its published package.json.

Release notes rarely say that a deep import stopped working. react-ace 15.0.0
added an ``exports`` field that lists only ``.`` and ``./package.json``, so
``import ace from "react-ace/lib/ace"`` no longer resolves in Node, webpack 5,
Vite, esbuild or Jest 28+, and its notes never mention it. The registry has
the answer: every version's package.json, including ``exports``, ``type`` and
``main``. Comparing the start and end versions gives two deterministic checks
against the module paths the code actually loads:

* **A module path that is no longer exported.** The path was importable in the
  start version (no ``exports`` field, so any file was, or the map exported
  it) and the end version's map does not export it, or maps it to ``null``.
  Every import, ``require``, dynamic ``import()``, re-export and test mock of
  that path is affected. A TypeScript type-only import is "possible": it is
  erased at run time, but type checking with ``node16`` or ``bundler``
  resolution fails.
* **CommonJS dropped.** The path could be ``require()``d in the start version
  and resolves only to an ES module in the end version. Node 20.19+ and
  22.12+ can ``require()`` a synchronous ES module, so ``require()`` calls are
  "possible", or affected when the project declares a Node floor below those.

Both checks only ever add findings with their reason; they cannot clear a
claim the notes made. They need the registry's manifests (npm only); without
them nothing is checked.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from typing import Any

from upgrade_impact.models import (
    Claim,
    ClaimKind,
    ClaimResult,
    ClaimStatus,
    Match,
    MatchStrength,
    PublishedManifest,
    ReleaseNotes,
    Usage,
    UsageKind,
)
from upgrade_impact.runtime import Floor

SOURCE = "package.json"

# The conditions Node matches for ``require()``, besides the target's own order.
_REQUIRE_CONDITIONS = frozenset({"require", "node", "node-addons", "default"})
# Node versions that can require() a synchronous ES module without a flag.
_REQUIRE_ESM = ((20, 19), (22, 12))


def subpath_of(module: str, package: str) -> str | None:
    """``react-ace/lib/ace`` -> ``./lib/ace``; ``react-ace`` -> ``.``; another
    package -> ``None``."""
    if module == package:
        return "."
    if module.startswith(f"{package}/"):
        return f"./{module[len(package) + 1 :]}"
    return None


def _subpath_map(exports: Any) -> dict[str, Any]:
    """The ``exports`` field as a subpath map (``"./x"`` keys)."""
    if isinstance(exports, dict) and any(str(k).startswith(".") for k in exports):
        return {str(k): v for k, v in exports.items() if str(k).startswith(".")}
    # A string, an array or a conditions object is sugar for the main entry only.
    return {".": exports}


def _substitute(value: Any, star: str) -> Any:
    if isinstance(value, str):
        return value.replace("*", star)
    if isinstance(value, list):
        return [_substitute(v, star) for v in value]
    if isinstance(value, dict):
        return {k: _substitute(v, star) for k, v in value.items()}
    return value


def _lookup(exports: Any, subpath: str) -> tuple[bool, Any]:
    """Whether a key of the map covers ``subpath``, and its target (with ``*``
    substituted). The most specific pattern wins, as in Node's resolver."""
    mapping = _subpath_map(exports)
    if subpath in mapping and "*" not in subpath:
        return True, mapping[subpath]
    best: tuple[tuple[int, int], Any] | None = None
    for key, value in mapping.items():
        if "*" in key:
            prefix, _, suffix = key.partition("*")
            if (
                subpath.startswith(prefix)
                and subpath != prefix
                and subpath.endswith(suffix)
                and len(subpath) >= len(key)
            ):
                star = subpath[len(prefix) : len(subpath) - len(suffix)]
                rank = (len(prefix), len(key))
                if best is None or rank > best[0]:
                    best = (rank, _substitute(value, star))
        elif key.endswith("/") and subpath.startswith(key):  # deprecated folder mapping
            rank = (len(key), len(key))
            if best is None or rank > best[0]:
                best = (rank, _substitute(value, subpath[len(key) :]))
    if best is None:
        return False, None
    return True, best[1]


def _targets(value: Any, conditions: frozenset[str] | None) -> list[str]:
    """The file paths a target can resolve to: all of them (``conditions`` is
    ``None``), or the one Node picks for ``conditions``."""
    if value is None:
        return []
    if isinstance(value, str):
        return [value]
    if isinstance(value, list):
        out: list[str] = []
        for item in value:
            found = _targets(item, conditions)
            if found and conditions is not None:
                return found
            out.extend(found)
        return out
    if isinstance(value, dict):
        if conditions is None:
            return [t for v in value.values() for t in _targets(v, None)]
        for key, item in value.items():
            if key in conditions:
                found = _targets(item, conditions)
                if found:
                    return found
        return []
    return []


def exported(manifest: PublishedManifest, subpath: str) -> bool:
    """Whether ``subpath`` can be imported from this version at all."""
    if manifest.exports is None:
        return True  # no exports field: every file in the package is reachable
    found, value = _lookup(manifest.exports, subpath)
    return found and bool(_targets(value, None))


def _is_commonjs(path: str, package_type: str | None) -> bool:
    name = path.rsplit("/", 1)[-1].lower()
    if name.endswith((".cjs", ".cts", ".json", ".node")):
        return True
    if name.endswith((".mjs", ".mts")):
        return False
    return package_type != "module"


def requirable(manifest: PublishedManifest, subpath: str) -> bool:
    """Whether ``require()`` of ``subpath`` loads a CommonJS module."""
    if manifest.exports is None:
        path = (manifest.main or "index.js") if subpath == "." else subpath[2:]
        return _is_commonjs(path, manifest.type)
    found, value = _lookup(manifest.exports, subpath)
    if not found:
        return False
    targets = _targets(value, _REQUIRE_CONDITIONS)
    return bool(targets) and _is_commonjs(targets[0], manifest.type)


def _floor_blocks_require(floor: Floor | None) -> bool:
    """True when the declared Node floor predates require() of an ES module."""
    if floor is None or floor.runtime != "node":
        return False
    version = (*floor.version, 0, 0)[:2]
    if version < _REQUIRE_ESM[0][0:2]:
        return True
    return (21, 0) <= version < _REQUIRE_ESM[1]


def _loads(usage: Usage) -> str:
    return {
        "require": "require()s",
        "dynamic": "import()s",
        "mock": "names",
        "export": "re-exports from",
        "type": "type-imports from",
    }.get(usage.import_style or "", "imports from")


def _modules(usages: Iterable[Usage], package: str) -> dict[str, tuple[str, list[Usage]]]:
    """Import usages by module path, each with its subpath in ``package``."""
    out: dict[str, tuple[str, list[Usage]]] = {}
    for usage in usages:
        if usage.kind != UsageKind.IMPORT or not usage.module:
            continue
        sub = subpath_of(usage.module, package)
        if sub is None:
            continue
        out.setdefault(usage.module, (sub, []))[1].append(usage)
    return out


def _status(matches: Sequence[Match]) -> ClaimStatus:
    if any(m.strength == MatchStrength.DIRECT for m in matches):
        return ClaimStatus.AFFECTED
    return ClaimStatus.POSSIBLE


def entry_point_results(
    notes: ReleaseNotes,
    usages: Sequence[Usage],
    package: str,
    floor: Floor | None = None,
) -> list[ClaimResult]:
    """Findings from the published manifests of the bump's two versions, as claims
    whose source is ``package.json`` (no note lines). Empty without manifests."""
    if len(notes.manifests) != 2:
        return []
    start, end = notes.manifests
    hidden: list[Match] = []
    hidden_modules: list[str] = []
    esm: list[Match] = []
    esm_modules: list[str] = []
    blocked_by_floor = _floor_blocks_require(floor)
    for module, (sub, found) in sorted(_modules(usages, package).items()):
        if exported(start, sub) and not exported(end, sub):
            hidden_modules.append(module)
            for usage in found:
                typed = usage.import_style == "type"
                hidden.append(
                    Match(
                        usage=usage,
                        strength=MatchStrength.SYMBOL if typed else MatchStrength.DIRECT,
                        reason=f"{_loads(usage)} {module}, which {end.version} does not export"
                        + ("; type-only, so only type checking breaks" if typed else ""),
                    )
                )
        elif exported(end, sub) and requirable(start, sub) and not requirable(end, sub):
            required = [u for u in found if u.import_style == "require"]
            if not required:
                continue
            esm_modules.append(module)
            for usage in required:
                if blocked_by_floor and floor is not None:
                    strength = MatchStrength.DIRECT
                    lowest = ".".join(str(part) for part in floor.version)
                    reason = (
                        f"require()s {module}, an ES module in {end.version}; the project "
                        f"declares node {floor.spec}, and Node {lowest} cannot require() "
                        "an ES module"
                    )
                else:
                    strength = MatchStrength.SYMBOL
                    reason = (
                        f"require()s {module}, an ES module in {end.version}; that works "
                        "only on Node 20.19+ or 22.12+, and not if it uses top-level await"
                    )
                esm.append(Match(usage=usage, strength=strength, reason=reason))
    results: list[ClaimResult] = []
    if hidden:
        results.append(
            ClaimResult(
                claim=Claim(
                    id=f"M{len(results) + 1}",
                    kind=ClaimKind.REMOVED,
                    summary=(
                        f"{package} {end.version}'s package.json `exports` no longer "
                        f"exports {_listed(hidden_modules, package)} (importable in "
                        f"{start.version})"
                    ),
                    symbols=hidden_modules,
                    version=end.version,
                    verified=True,
                    source=SOURCE,
                ),
                status=_status(hidden),
                matches=hidden,
            )
        )
    if esm:
        results.append(
            ClaimResult(
                claim=Claim(
                    id=f"M{len(results) + 1}",
                    kind=ClaimKind.REMOVED,
                    summary=(
                        f"{package} {end.version} publishes {_listed(esm_modules, package)} "
                        f"as an ES module only; {start.version} had a CommonJS build"
                    ),
                    symbols=esm_modules,
                    version=end.version,
                    verified=True,
                    source=SOURCE,
                ),
                status=_status(esm),
                matches=esm,
            )
        )
    return results


def _listed(modules: Sequence[str], package: str) -> str:
    def name(module: str) -> str:
        sub = subpath_of(module, package) or module
        return "its main entry" if sub == "." else f"`{sub}`"

    names = [name(m) for m in modules[:4]]
    more = f" and {len(modules) - 4} more" if len(modules) > 4 else ""
    return ", ".join(names) + more
