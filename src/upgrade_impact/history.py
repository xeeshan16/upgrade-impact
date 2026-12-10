"""Read the deprecation notice behind "the deprecated X has now been removed".

A removal line often names only a parameter, and only as the thing that was
deprecated before: httpx 0.28.0 says "The deprecated `app` argument has now
been removed." Which API lost ``app``? The answer is in 0.27.0, a version the
bump does not cover: "The `app=...` shortcut has been deprecated. Use the
explicit style of `transport=httpx.WSGITransport()` or
`transport=httpx.ASGITransport()` instead." Without it every
``ASGITransport(app=...)`` call (the replacement) is a "possible" match:
cereja-project/govbr_auth#53 had 36 of them and no real break.

So when an in-range note line refers back to a deprecation, the notes of the
releases before the bump are searched for the notice that names the same thing,
and what it says is used twice:

* **Deterministically.** An API the notice names as the *replacement* (after
  "use", "in favour of", "replaced by", before "instead") that the notice does
  not also name as the deprecated subject is not what lost the parameter: a
  parameter-only claim's match on a call to it is cleared, citing the notice.
  An API the notice names as the deprecated *subject* ("`Client(app=...)` is
  deprecated") is what lost it: such a match becomes direct.
* **By the review step.** The notice is shown, as numbered and citable lines
  marked as coming from an earlier release, next to the removal line, so the
  model can name the API from the notes instead of guessing.

Limits that keep this a lookup rather than a second extraction:

* Only removal lines that say what they remove was deprecated trigger it, and
  only names written as code (in backticks) are looked for.
* At most :data:`MAX_LINES_PER_NAME` notice lines per name and
  :data:`MAX_HISTORY_LINES` in all, from the :data:`.notes.MAX_EARLIER_VERSIONS`
  releases up to the bump's starting version.
* The lines are untrusted text like any note: a line that reads like an
  instruction to a model is never used (see :mod:`.guard`).
* History lines are never extracted as claims and never count as unclaimed
  breaking lines: the code already runs on those versions.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass

from upgrade_impact.guard import INJECTION
from upgrade_impact.models import (
    Bump,
    Claim,
    ClaimResult,
    ClaimStatus,
    HistoryLine,
    Match,
    MatchStrength,
    NotesSection,
    ReleaseNotes,
    UsageKind,
)
from upgrade_impact.notes import earlier_sections
from upgrade_impact.sources.github import GitHubClient
from upgrade_impact.sources.registry import PackageInfo

log = logging.getLogger(__name__)

MAX_LINES_PER_NAME = 3
MAX_HISTORY_LINES = 12

_DEPRECATED = re.compile(r"\bdeprecat", re.I)
_REMOVED = re.compile(
    r"\b(?:remov(?:ed|al|es)|dropped|deleted|no longer (?:available|supported|accepted|exists?)|"
    r"(?:is|are) gone)\b",
    re.I,
)
_CODE = re.compile(r"``([^`\n]{1,120})``|`([^`\n]{1,120})`")
_IDENT = re.compile(r"[A-Za-z_$][\w$]*")
_KEYWORD = re.compile(r"([A-Za-z_$][\w$]*)\s*=(?!=)")
# The start of what the notice recommends instead.
_REPLACEMENT = re.compile(
    r"\b(?:use|using|prefer|switch to|migrate to|in favou?r of|replaced (?:by|with)|"
    r"superseded by|now (?:called|named))\b",
    re.I,
)
_INSTEAD_OF = re.compile(r"\binstead of\b", re.I)
_SENTENCE = re.compile(r"(?<=[.!?])\s+(?=[A-Z*`(])")
_NOT_NAMES = frozenset({"True", "False", "None", "null", "undefined", "self", "this"})


def _spans(text: str) -> list[str]:
    return [a or b for a, b in _CODE.findall(text)]


def span_name(span: str) -> str | None:
    """The one name a code span is about: the keyword of ``app=...`` or of
    ``Timeout(5.0, connect_timeout=60.0)``, the last component of
    ``Headers.getlist()`` or ``httpx.PoolLimits``; ``None`` for a span that names
    nothing (``"https"``, ``5.0``)."""
    text = span.strip()
    leading = _KEYWORD.match(text)
    if leading:
        return leading.group(1)
    head, paren, args = text.partition("(")
    if paren and (inner := _KEYWORD.search(args)):
        return inner.group(1)
    parts = [p for p in re.split(r"[.:#/]", head) if p]
    if not parts:
        return None
    last = _IDENT.fullmatch(parts[-1].strip())
    if last is None or last.group(0) in _NOT_NAMES:
        return None
    return last.group(0)


def refers_back(text: str) -> bool:
    """A note line that removes something it says was deprecated before."""
    return bool(_DEPRECATED.search(text) and _REMOVED.search(text))


def removed_names(text: str, package_names: Iterable[str] = ()) -> list[str]:
    """The names a refers-back line removes (code spans only), the package left out."""
    skip = {n.lower() for n in package_names}
    names: list[str] = []
    for span in _spans(_subject(text)):
        name = span_name(span)
        if name and name.lower() not in skip and name not in names:
            names.append(name)
    return names


def _mentions(text: str, name: str) -> bool:
    """Whether a code span on ``text`` contains ``name`` as an identifier."""
    return any(name in _IDENT.findall(span) for span in _spans(text))


def _subject(text: str) -> str:
    """The part of a sentence about what is deprecated, without what replaces it:
    "use `proxy` instead of the deprecated `proxies`" -> "the deprecated `proxies`";
    "`a` is deprecated in favour of `b`" -> "`a` is deprecated"."""
    out: list[str] = []
    for sentence in _SENTENCE.split(text):
        instead = _INSTEAD_OF.search(sentence)
        if instead:
            out.append(sentence[instead.end() :])
            continue
        replacement = _REPLACEMENT.search(sentence)
        out.append(sentence[: replacement.start()] if replacement else sentence)
    return " ".join(out)


def _replacement(text: str) -> str:
    """The part of a sentence that says what to use instead (empty if none)."""
    out: list[str] = []
    for sentence in _SENTENCE.split(text):
        instead = _INSTEAD_OF.search(sentence)
        replacement = _REPLACEMENT.search(sentence)
        if replacement is None or (instead and instead.start() < replacement.start()):
            continue
        end = instead.start() if instead and instead.start() > replacement.start() else None
        out.append(sentence[replacement.end() : end])
    return " ".join(out)


def _apis(text: str, package_names: Iterable[str]) -> set[str]:
    """Names in code spans that are APIs rather than parameters: a call
    (``ASGITransport()``), the last component of a dotted path (``httpx.Limits``)
    or a capitalised name. Keywords (``transport=``) and the package are left out."""
    skip = {n.lower() for n in package_names}
    found: set[str] = set()
    for span in _spans(text):
        keywords = set(_KEYWORD.findall(span))
        for match in re.finditer(r"([A-Za-z_$][\w$]*(?:[.:#/][A-Za-z_$][\w$]*)*)(\s*\()?", span):
            dotted, call = match.group(1), match.group(2)
            last = re.split(r"[.:#/]", dotted)[-1]
            if last in keywords or last.lower() in skip or last in _NOT_NAMES:
                continue
            if call or "." in dotted or last[:1].isupper():
                found.add(last)
    return found


@dataclass(frozen=True, slots=True)
class Notice:
    """What one earlier deprecation notice says about the names it mentions."""

    line: HistoryLine
    subject_apis: frozenset[str]
    replacement_apis: frozenset[str]


def read_notice(line: HistoryLine, package_names: Iterable[str]) -> Notice:
    names = list(package_names)
    subject = _apis(_subject(line.text), names)
    replacement = _apis(_replacement(line.text), names) - subject
    return Notice(line, frozenset(subject), frozenset(replacement))


def select_history(
    notes: ReleaseNotes,
    earlier: Sequence[NotesSection],
    package_names: Iterable[str],
) -> list[HistoryLine]:
    """Lines of the ``earlier`` notes that deprecate a name an in-range line says was
    removed after its deprecation. Newest notice first per name, capped."""
    names: list[str] = []
    for line in notes.lines:
        if refers_back(line.text):
            names.extend(n for n in removed_names(line.text, package_names) if n not in names)
    if not names:
        return []
    picked: dict[tuple[str, str], HistoryLine] = {}
    per_name: dict[str, int] = {}
    for section in reversed(list(earlier)):  # newest notice first
        for text in section.lines:
            if not _DEPRECATED.search(text) or INJECTION.search(text):
                continue
            hits = [
                n for n in names if per_name.get(n, 0) < MAX_LINES_PER_NAME and _mentions(text, n)
            ]
            if not hits:
                continue
            key = (section.version, text)
            if key in picked or len(picked) >= MAX_HISTORY_LINES:
                continue
            for n in hits:
                per_name[n] = per_name.get(n, 0) + 1
            picked[key] = HistoryLine(
                n=0, text=text, version=section.version, names=hits, url=section.url
            )
    return list(picked.values())


def linked_history(notes: ReleaseNotes, claim: Claim) -> list[HistoryLine]:
    """The history lines about what this claim says was removed: its verified note
    line refers back to a deprecation, and the notice names one of its names."""
    if not notes.history or claim.source != "notes":
        return []
    cited = [
        line
        for ev in claim.evidence
        if ev.verified and (line := notes.line(ev.line)) is not None and refers_back(line.text)
    ]
    if not cited:
        return []
    wanted = {*claim.parameters, *(re.split(r"[.:#/]", s)[-1] for s in claim.symbols)}
    from_lines = {n for line in cited for n in removed_names(line.text)}
    names = wanted & from_lines if wanted & from_lines else wanted or from_lines
    return [h for h in notes.history if names.intersection(h.names)]


def _last(symbol: str) -> str:
    return [p for p in re.split(r"[./:#]", symbol) if p][-1] if symbol else ""


def apply_history(results: list[ClaimResult], notes: ReleaseNotes, names: Sequence[str]) -> None:
    """Attach each claim's deprecation history and, for parameter-only claims, settle
    the matches the notice decides: calls to the replacement it names are cleared,
    calls to the API it names as deprecated become direct."""
    for result in results:
        history = linked_history(notes, result.claim)
        if not history:
            continue
        result.history = history
        claim = result.claim
        if claim.symbols or not claim.parameters:
            continue
        notices = [read_notice(h, names) for h in history]
        subject = {api for n in notices for api in n.subject_apis}
        replacement = {api for n in notices for api in n.replacement_apis} - subject
        if not subject and not replacement:
            continue
        kept: list[Match] = []
        for match in result.matches:
            usage = match.usage
            api = _last(usage.symbol)
            if match.strength != MatchStrength.SYMBOL or usage.kind not in (
                UsageKind.CALL,
                UsageKind.OPTION,
            ):
                kept.append(match)
                continue
            passed = sorted(set(claim.parameters) & set(usage.keywords))
            param = ", ".join(passed) or "it"
            if api in subject and passed:
                notice = next(n.line for n in notices if api in n.subject_apis)
                kept.append(
                    match.model_copy(
                        update={
                            "strength": MatchStrength.DIRECT,
                            "reason": f"passes {param} to {usage.symbol}, which the "
                            f"{notice.version} deprecation notice (N{notice.n}) names",
                        }
                    )
                )
            elif api in replacement:
                notice = next(n.line for n in notices if api in n.replacement_apis)
                result.cleared.append(
                    match.model_copy(
                        update={
                            "reason": f"{usage.symbol} is the replacement the {notice.version} "
                            f"deprecation notice (N{notice.n}) recommends, not the API that "
                            f"lost {param}"
                        }
                    )
                )
            else:
                kept.append(match)
        result.matches = kept
        if any(m.strength == MatchStrength.DIRECT for m in kept):
            result.status = ClaimStatus.AFFECTED
        elif kept:
            result.status = ClaimStatus.POSSIBLE
        else:
            result.status = ClaimStatus.NOT_FOUND


def package_names(package: str, import_names: Iterable[str] = ()) -> list[str]:
    """Names that stand for the package itself in notes (never a removed API)."""
    return list(dict.fromkeys([package, package.rsplit("/", 1)[-1], *import_names]))


def with_history(
    notes: ReleaseNotes, bump: Bump, info: PackageInfo, github: GitHubClient
) -> ReleaseNotes:
    """``notes`` plus the earlier deprecation notices its removal lines refer to.

    The earlier releases are fetched only when an in-range line removes something
    it says was deprecated, and names it in code."""
    names = package_names(bump.package)
    if not any(refers_back(line.text) and removed_names(line.text, names) for line in notes.lines):
        return notes
    warnings: list[str] = []
    earlier = earlier_sections(bump, info, github, warnings)
    history = select_history(notes, earlier, names)
    out = notes.with_history(history)
    out.warnings.extend(warnings)
    if history:
        log.info("read deprecation history", extra={"lines": len(history)})
    return out
