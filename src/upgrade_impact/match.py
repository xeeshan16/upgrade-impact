"""Match verified claims to code usages, deterministically.

Strengths:

- ``direct``: the code uses exactly what the claim is about (a removed symbol,
  or a call that passes the affected keyword);
- ``symbol``: the code uses the symbol, but whether the change bites depends on
  how (behaviour changes, calls that forward ``**kwargs``, references);
- ``import``: the claim names no symbol, so every import site is a candidate.

A parameter claim that names no API ("the `app` argument was removed") only
gives ``symbol`` matches: many APIs share parameter names.

A claim about a parameter is *not* matched by calls that visibly don't pass it:
``httpx.AsyncClient(timeout=10)`` is not affected by "the proxies argument was
removed". That is what lets the tool say "no impact" with a reason.

Options objects built away from the call (JavaScript) are also recorded as
``option`` usages at the line that writes each key. They match parameter claims
only, by the key they write; the call itself carries all the keys, so it is the
one a changed default or a symbol claim is matched against.

A claim that names a module path ("``react-ace/lib/ace`` was removed",
"``pkg.contrib`` moved") matches the import lines that load that module or one
below it, including named imports from it and test mocks of it.

Config files (``[tool.ruff.lint]``, ``[tool:pytest]``, ``.flake8``) give
``config`` usages: a setting matches a parameter claim by its key (``-`` and
``_`` are the same) or a symbol claim that names it; a value matches a symbol
claim that names it (``ANN101`` listed in ``ignore`` after the rule was
removed). A setting a removal or rename names is ``direct``: the section
belongs to the package, so there is no "which API" doubt. A changed default
never matches a setting, which sets the value explicitly.

A changed *default* is the mirror image: the calls that rely on it are the ones
that do not pass the parameter. dotenv 17 flipped ``quiet`` to false, so
``dotenv.config({ path })`` starts logging and ``config({ quiet: true })`` is
unaffected.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable

from upgrade_impact.models import (
    Claim,
    ClaimKind,
    ClaimResult,
    ClaimStatus,
    Match,
    MatchStrength,
    Usage,
    UsageKind,
)

_DIRECT_KINDS = frozenset({ClaimKind.REMOVED, ClaimKind.RENAMED})
_RUNTIME_KINDS = frozenset({ClaimKind.DROPPED_SUPPORT})
_DEFAULT_WORD = re.compile(r"\bdefault(?:s|ed)?\b", re.I)


def _is_default_change(claim: Claim) -> bool:
    if claim.kind == ClaimKind.DEFAULT_CHANGED:
        return True
    return claim.kind == ClaimKind.BEHAVIOR_CHANGED and bool(_DEFAULT_WORD.search(claim.summary))


def _match_default(
    claim: Claim, usage: Usage, params: set[str], symbol_hit: str | None
) -> Match | None:
    """Calls that do not pass the parameter get the new default."""
    if usage.kind in (UsageKind.IMPORT, UsageKind.OPTION):
        return None
    names = ", ".join(sorted(params))
    if usage.kind != UsageKind.CALL:
        if symbol_hit is None:
            return None
        return Match(
            usage=usage,
            strength=MatchStrength.SYMBOL,
            reason=f"references {usage.symbol} without a visible call",
        )
    if params.intersection(usage.keywords):
        return None  # sets the parameter explicitly, so the default does not apply
    if "**" in usage.keywords:
        return Match(
            usage=usage,
            strength=MatchStrength.SYMBOL,
            reason=f"forwards **kwargs, which may or may not set {names}",
        )
    if symbol_hit is None:
        return Match(
            usage=usage,
            strength=MatchStrength.SYMBOL,
            reason=f"calls {usage.symbol} without {names}, so it would get the new default; "
            "the notes do not say which API",
        )
    return Match(
        usage=usage,
        strength=MatchStrength.DIRECT,
        reason=f"calls {usage.symbol} without {names}, so it gets the new default",
    )


def _components(symbol: str, import_names: Iterable[str]) -> list[str]:
    """``httpx._client.Client.get`` -> ``["Client", "get"]``.

    The package prefix and private modules are dropped.
    """

    def dotted(name: str) -> str:
        return name.replace("::", ".").replace("#", ".").replace("/", ".")

    text = dotted(symbol)
    for prefix in sorted((dotted(n) for n in import_names), key=len, reverse=True):
        if text == prefix:
            return []
        if text.startswith(f"{prefix}."):
            text = text[len(prefix) + 1 :]
            break
    parts = [p for p in text.split(".") if p]
    while len(parts) > 1 and parts[0].startswith("_") and not parts[0].startswith("__"):
        parts = parts[1:]
    return parts


def symbol_matches(claim_symbol: str, usage_symbol: str, import_names: Iterable[str]) -> bool:
    names = list(import_names)
    wanted = _components(claim_symbol, names)
    have = _components(usage_symbol, names)
    if not wanted or not have:
        return False
    if have[-len(wanted) :] == wanted:
        return True
    # The claim is more qualified than the usage through module names only:
    # claim "sub.Thing", code "from pkg.sub import Thing" -> usage "pkg.sub.Thing".
    if len(wanted) > len(have) and wanted[-len(have) :] == have:
        return all(part[:1].islower() for part in wanted[: -len(have)])
    return False


def module_matches(claim_symbol: str, module: str, import_names: Iterable[str]) -> bool:
    """Whether an import of ``module`` loads the module path a claim names, or one
    below it: claim ``react-ace/lib/ace`` (or ``lib/ace``), import from
    ``react-ace/lib/ace``; claim ``pkg.contrib``, ``from pkg.contrib.x import y``.
    The package root itself is never a module-path match (every import loads it)."""
    names = list(import_names)
    wanted = _components(claim_symbol, names)
    have = _components(module, names)
    if not wanted or not have or len(wanted) > len(have):
        return False
    return have[: len(wanted)] == wanted


def _match_module(claim: Claim, usage: Usage, import_names: list[str]) -> Match | None:
    """An import line whose module path is the one the claim names."""
    if usage.kind != UsageKind.IMPORT or not usage.module or claim.parameters:
        return None
    hit = next((s for s in claim.symbols if module_matches(s, usage.module, import_names)), None)
    if hit is None:
        return None
    strength = MatchStrength.DIRECT if claim.kind in _DIRECT_KINDS else MatchStrength.SYMBOL
    loads = "names" if usage.import_style == "mock" else "imports from"
    return Match(usage=usage, strength=strength, reason=f"{loads} {usage.module} ({hit})")


def _match_option(
    claim: Claim, usage: Usage, params: set[str], symbol_hit: str | None
) -> Match | None:
    """An option key written for a call: it matters only when it is the parameter."""
    if not params or _is_default_change(claim):
        return None
    written = params.intersection(usage.keywords)
    if not written:
        return None
    names = ", ".join(sorted(written))
    if symbol_hit is None:
        return Match(
            usage=usage,
            strength=MatchStrength.SYMBOL,
            reason=f"sets {names} for {usage.symbol}; the notes do not say which API lost it",
        )
    return Match(usage=usage, strength=MatchStrength.DIRECT, reason=f"sets {names}")


def _norm_key(name: str) -> str:
    return name.strip("`-").replace("-", "_").lower()


def _match_config(
    claim: Claim, usage: Usage, params: set[str], symbol_hit: str | None
) -> Match | None:
    """A setting or value in the package's own config section."""
    where = usage.via or usage.path
    strength = MatchStrength.DIRECT if claim.kind in _DIRECT_KINDS else MatchStrength.SYMBOL
    if not usage.keywords:  # a value: only a claim that names it
        if symbol_hit is None:
            return None
        return Match(usage=usage, strength=strength, reason=f"lists {symbol_hit} ({where})")
    if _is_default_change(claim):
        return None  # set explicitly, so the new default does not apply
    keys = {_norm_key(k) for k in usage.keywords}
    written = sorted(p for p in params if _norm_key(p) in keys)
    if params and not written and symbol_hit is None:
        return None
    if not params and symbol_hit is None:
        return None
    name = ", ".join(written) or symbol_hit or usage.keywords[0]
    return Match(usage=usage, strength=strength, reason=f"sets {name} ({where})")


_SPECIAL: dict[UsageKind, Callable[[Claim, Usage, set[str], str | None], Match | None]] = {
    UsageKind.OPTION: _match_option,
    UsageKind.CONFIG: _match_config,
}


def _match_usage(claim: Claim, usage: Usage, import_names: list[str]) -> Match | None:
    params = set(claim.parameters)
    symbol_hit = next(
        (s for s in claim.symbols if symbol_matches(s, usage.symbol, import_names)), None
    )
    if claim.symbols and symbol_hit is None:
        return None
    if usage.kind in _SPECIAL:  # option keys and config lines have their own rules
        return _SPECIAL[usage.kind](claim, usage, params, symbol_hit)
    if params and _is_default_change(claim):
        return _match_default(claim, usage, params, symbol_hit)
    if params:
        if usage.kind == UsageKind.IMPORT:
            return None
        if usage.kind == UsageKind.CALL:
            passed = params.intersection(usage.keywords)
            if passed:
                names = ", ".join(sorted(passed))
                if symbol_hit is None:
                    # The notes name the parameter but not the API it belonged to, and
                    # many APIs share parameter names (Client(app=) vs ASGITransport(app=)).
                    return Match(
                        usage=usage,
                        strength=MatchStrength.SYMBOL,
                        reason=f"passes {names} to {usage.symbol}; the notes do not say "
                        "which API lost it",
                    )
                return Match(usage=usage, strength=MatchStrength.DIRECT, reason=f"passes {names}")
            if "**" in usage.keywords:
                return Match(
                    usage=usage,
                    strength=MatchStrength.SYMBOL,
                    reason="forwards **kwargs, which may include " + ", ".join(sorted(params)),
                )
            return None
        if symbol_hit is None:
            return None
        return Match(
            usage=usage,
            strength=MatchStrength.SYMBOL,
            reason=f"references {usage.symbol} without a visible call",
        )
    if symbol_hit is None:
        return None
    if claim.kind in _DIRECT_KINDS:
        return Match(usage=usage, strength=MatchStrength.DIRECT, reason=f"uses {symbol_hit}")
    return Match(usage=usage, strength=MatchStrength.SYMBOL, reason=f"uses {symbol_hit}")


def _with_via(match: Match | None) -> Match | None:
    if match is None or not match.usage.via or match.usage.kind == UsageKind.CONFIG:
        return match
    return match.model_copy(update={"reason": f"{match.reason}; {match.usage.via}"})


def match_claims(
    claims: list[Claim], usages: list[Usage], import_names: list[str]
) -> list[ClaimResult]:
    results: list[ClaimResult] = []
    imports = [u for u in usages if u.kind == UsageKind.IMPORT]
    # A package used only through its config (a pytest plugin, a linter): its settings
    # are the candidates for a claim that names nothing.
    settings = [u for u in usages if u.kind == UsageKind.CONFIG and u.keywords]
    for claim in claims:
        if not claim.symbols and not claim.parameters:
            if not usages:
                status = ClaimStatus.NOT_FOUND
                matches: list[Match] = []
            else:
                status = ClaimStatus.NEEDS_REVIEW
                reason = (
                    "runtime support changed; check your supported versions"
                    if claim.kind in _RUNTIME_KINDS
                    else "the claim names no symbol; every import is a candidate"
                )
                matches = [
                    Match(usage=u, strength=MatchStrength.IMPORT, reason=reason)
                    for u in imports or settings
                ]
            results.append(ClaimResult(claim=claim, status=status, matches=matches))
            continue
        matches = [
            m
            for u in usages
            if (
                m := _with_via(
                    _match_module(claim, u, import_names) or _match_usage(claim, u, import_names)
                )
            )
            is not None
        ]
        if any(m.strength == MatchStrength.DIRECT for m in matches):
            status = ClaimStatus.AFFECTED
        elif matches:
            status = ClaimStatus.POSSIBLE
        else:
            status = ClaimStatus.NOT_FOUND
        results.append(ClaimResult(claim=claim, status=status, matches=matches))
    order = {
        ClaimStatus.AFFECTED: 0,
        ClaimStatus.POSSIBLE: 1,
        ClaimStatus.NEEDS_REVIEW: 2,
        ClaimStatus.NOT_FOUND: 3,
    }
    results.sort(key=lambda r: order[r.status])
    return results
