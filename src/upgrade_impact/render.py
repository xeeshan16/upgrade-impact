"""Render a report as plain text or Markdown (JSON is ``Report.model_dump_json``)."""

from __future__ import annotations

from upgrade_impact.models import (
    Bump,
    BumpReport,
    ClaimResult,
    ClaimStatus,
    DismissedLine,
    Ecosystem,
    IndexStats,
    Match,
    MatchStrength,
    ModelRun,
    NoteLine,
    Report,
    Skew,
)
from upgrade_impact.skew import describe as describe_skew

# GitHub shows at most 10 annotations of each level per step; a few more than
# that would be dropped silently, so the rest are counted in one notice.
MAX_ANNOTATIONS = 10

MAX_MATCHES_SHOWN = 8

_LANGUAGE = {Ecosystem.PYPI: "Python", Ecosystem.NPM: "JavaScript/TypeScript"}

_VERDICT_TEXT = {
    "affected": "AFFECTED: at least one breaking change reaches your code",
    "review": "REVIEW: possible impact; read the matched lines",
    "no-impact": "NO IMPACT FOUND: none of the breaking changes reach your code",
    "unknown": "UNKNOWN: no release notes found",
}


_INFERRED = " (cited line flagged by the model; it gave no quote)"


def _quote(result: ClaimResult) -> list[tuple[int, str, str | None, str]]:
    return [
        (ev.line, ev.quote, result.claim.version, _INFERRED if ev.inferred else "")
        for ev in result.claim.evidence
        if ev.verified
    ]


def _imports_only(result: ClaimResult) -> bool:
    return bool(result.matches) and all(m.strength == MatchStrength.IMPORT for m in result.matches)


def _imports_summary(result: ClaimResult) -> str:
    files = sorted({m.usage.path for m in result.matches})
    shown = ", ".join(files[:3]) + (f" and {len(files) - 3} more" if len(files) > 3 else "")
    return f"imported in {shown}; {result.matches[0].reason}"


def _from_manifest(result: ClaimResult) -> bool:
    return result.claim.source != "notes"


def _source_text(result: ClaimResult, bump: BumpReport) -> str:
    """Where a claim that cites no note line comes from."""
    b = bump.bump
    if result.claim.source == "lockfile":
        where = sorted(
            {f"{s.lockfile}:{s.line}" if s.line else s.lockfile for s in _skews_of(result, bump)}
        )
        return "lock file " + (", ".join(where[:3]) or ", ".join(bump.lockfiles[:3]))
    if result.claim.source == "tarball":
        return f"files in the published {b.package} {b.from_version or '?'} and {b.to_version}"
    return f"published package.json of {b.package} {b.from_version or '?'} and {b.to_version}"


def _skews_of(result: ClaimResult, bump: BumpReport) -> list[Skew]:
    return [s for s in bump.skew if s.claim == result.claim.id]


def _config_text(idx: IndexStats) -> str:
    """``; 7 setting(s) and value(s) in 2 config file(s)`` when the package has config
    sections (Python), else nothing."""
    if not idx.config_files:
        return ""
    return f"; {idx.config_usages} setting(s) and value(s) in {idx.config_files} config file(s)"


def _headline(report: BumpReport) -> str:
    if report.model is None:
        found = [
            f"{n} {label}"
            for source, label in (
                ("package.json", "entry-point change(s) found in the published package.json"),
                ("tarball", "deep import(s) of files the new version no longer ships"),
                ("lockfile", "version-skew finding(s) from the lock file"),
            )
            if (n := sum(1 for r in report.results if r.claim.source == source))
        ]
        if found:
            return "claims: not extracted (--no-llm); " + "; ".join(found)
        return "claims: not extracted (--no-llm)"
    total = len(report.results)
    parts = [
        f"{report.count(ClaimStatus.AFFECTED)} affected",
        f"{report.count(ClaimStatus.POSSIBLE)} possible",
        f"{report.count(ClaimStatus.NEEDS_REVIEW)} need review",
        f"{report.count(ClaimStatus.NOT_FOUND)} not used by your code",
    ]
    return f"{total} breaking change(s): " + ", ".join(parts)


def _run_line(label: str, run: ModelRun | None) -> str | None:
    if run is None:
        return None
    fake = " (fake provider: heuristic stand-in, not a model)" if run.provider == "fake" else ""
    cached = f" ({run.cached_calls} from cache)" if run.cached_calls else ""
    return (
        f"{label}: {run.provider} {run.model}{fake}, {run.calls} call(s){cached}, "
        f"{run.usage.input_tokens:,} in / {run.usage.output_tokens:,} out tokens, "
        f"{run.latency_s:.1f} s"
    )


def _model_line(report: BumpReport) -> str | None:
    return _run_line("model", report.model)


def _review_line(report: BumpReport) -> str | None:
    return _run_line("code review", report.adjudication)


def _recheck_line(report: BumpReport) -> str | None:
    return _run_line("second reading", report.recheck)


def _run_lines(report: BumpReport) -> list[str]:
    runs = (_model_line(report), _recheck_line(report), _review_line(report))
    return [line for line in runs if line]


def _money(cost: float) -> str:
    if cost == 0:
        return "$0"
    return f"${cost:.4f}" if cost < 1 else f"${cost:.2f}"


def total_line(report: Report) -> str | None:
    """One line with the whole check's model calls, tokens, estimated cost and time."""
    acc = report.accounting
    if acc is None:
        return None
    cached = f" ({acc.cached_calls} from cache)" if acc.cached_calls else ""
    if acc.cost_usd is None:
        cost = "cost unknown (set UPGRADE_IMPACT_PRICE_IN/_OUT)"
    elif acc.price_basis == "local":
        cost = "$0 (local model)"
    else:
        cost = f"est. {_money(acc.cost_usd)} ({acc.price_basis})"
    return (
        f"total: {acc.calls} model call(s){cached}, {acc.input_tokens:,} in / "
        f"{acc.output_tokens:,} out tokens, {cost}, {report.elapsed_s:.1f} s"
    )


def _why(report: BumpReport) -> str | None:
    if report.verdict != "review":
        return None
    return "why review: " + "; ".join(report.review_reasons)


def _runtime(result: ClaimResult) -> str | None:
    check = result.runtime
    if check is None:
        return None
    where = f" ({check.path}:{check.line})" if check.path else ""
    return f"runtime: {check.reason}{where}"


def _dismissed_text(item: DismissedLine) -> str:
    who = "runtime" if item.by == "runtime" else "second reading"
    return f"N{item.line.n} ({item.line.version}): {item.line.text.strip()}  [{who}: {item.reason}]"


def _decision(match: Match) -> str | None:
    decision = match.adjudication
    if decision is None:
        return None
    cites = []
    if decision.code_line is not None:
        cites.append(f"code L{decision.code_line}")
    if decision.note_line is not None:
        cites.append(f"notes N{decision.note_line}")
    where = f" [{', '.join(cites)}]" if cites else ""
    if not decision.verified:
        return (
            f"model said {decision.verdict.value}, but its citations did not check out, "
            f"so it counts as unclear: {decision.reason}"
        )
    if decision.effective != decision.verdict:
        api = f" (it named {decision.notes_api!r})" if decision.notes_api else ""
        return (
            f"model said {decision.verdict.value}, but the notes do not name what this line "
            f"uses{api}, so it counts as unclear: {decision.reason}"
        )
    return f"model: {decision.verdict.value}{where}: {decision.reason}"


def _cleared_why(match: Match) -> str:
    """Why a candidate was cleared: the model's verdict, or the deprecation notice
    that names the API it calls as the replacement."""
    return _decision(match) or match.reason


def _text_result(result: ClaimResult, bump: BumpReport) -> list[str]:
    claim = result.claim
    out = ["", f"[{result.status.value}] {claim.id} {claim.kind.value}: {claim.summary}"]
    out.extend(
        f'  notes N{n} ({version}): "{quote}"{note}' for n, quote, version, note in _quote(result)
    )
    out.extend(
        f'  earlier N{h.n} ({h.version}, deprecation notice): "{h.text.strip()}"'
        for h in result.history
    )
    if _from_manifest(result):
        out.append(f"  source: {_source_text(result, bump)}")
    if claim.symbols or claim.parameters:
        names = ", ".join([*claim.symbols, *(f"{p}=" for p in claim.parameters)])
        out.append(f"  symbols: {names}")
    if runtime := _runtime(result):
        out.append(f"  {runtime}")
    if _imports_only(result):
        out.append(f"  {_imports_summary(result)}")
        return out
    for match in result.matches[:MAX_MATCHES_SHOWN]:
        usage = match.usage
        out.append(f"  {usage.path}:{usage.line}  {usage.snippet}  ({match.reason})")
        if decision := _decision(match):
            out.append(f"      {decision}")
    if len(result.matches) > MAX_MATCHES_SHOWN:
        out.append(f"  ... and {len(result.matches) - MAX_MATCHES_SHOWN} more")
    for match in result.cleared[:MAX_MATCHES_SHOWN]:
        usage = match.usage
        out.append(f"  cleared {usage.path}:{usage.line}  {usage.snippet}")
        out.append(f"      {_cleared_why(match)}")
    if len(result.cleared) > MAX_MATCHES_SHOWN:
        out.append(f"  ... and {len(result.cleared) - MAX_MATCHES_SHOWN} more cleared")
    return out


def _text_uncovered(report: BumpReport) -> list[str]:
    if not report.uncovered:
        return []
    out = [
        "",
        f"[unclaimed] {len(report.uncovered)} note line(s) read like breaking changes, "
        "but no verified claim cites them; check these by hand:",
    ]
    out.extend(
        f"  N{note.n} ({note.version}): {note.text.strip()}"
        for note in report.uncovered[:MAX_MATCHES_SHOWN]
    )
    if len(report.uncovered) > MAX_MATCHES_SHOWN:
        out.append(f"  ... and {len(report.uncovered) - MAX_MATCHES_SHOWN} more")
    return out


def _text_dependencies(report: BumpReport) -> list[str]:
    if not report.dependencies:
        return []
    out = [
        "",
        f"[dependency] {len(report.dependencies)} note line(s) raise a dependency to a new "
        "major version; its own release notes were not read, so check them by hand:",
    ]
    out.extend(
        f"  N{note.n} ({note.version}): {note.text.strip()}"
        for note in report.dependencies[:MAX_MATCHES_SHOWN]
    )
    if len(report.dependencies) > MAX_MATCHES_SHOWN:
        out.append(f"  ... and {len(report.dependencies) - MAX_MATCHES_SHOWN} more")
    return out


def _text_guides(report: BumpReport) -> list[str]:
    if not report.unread_guides:
        return []
    out = [
        "",
        f"[guide] the notes link to {len(report.unread_guides)} migration guide(s) that were "
        "not read; the breaking changes may be listed there:",
    ]
    out.extend(f"  {url}" for url in report.unread_guides[:MAX_MATCHES_SHOWN])
    return out


def _skew_text(skew: Skew, bump: BumpReport) -> str:
    where = f"{skew.lockfile}:{skew.line}" if skew.line else skew.lockfile
    more = f", {skew.copies} entries" if skew.copies > 1 else ""
    text = f"{describe_skew(skew, bump.bump)} ({where}{more})"
    if skew.claim:
        text += f"; see {skew.claim}"
    elif skew.peer:
        text += "; peer range: holds review"
    elif skew.imported_at:
        text += f"; imported at {', '.join(skew.imported_at[:2])}"
    return text


def _text_skew(report: BumpReport) -> list[str]:
    if not report.skew:
        return []
    out = [
        "",
        f"[lockfile] {len(report.skew)} installed package(s) declare a range on "
        f"{report.bump.package} that {report.bump.to_version} is outside:",
    ]
    out.extend(f"  {_skew_text(s, report)}" for s in report.skew[:MAX_MATCHES_SHOWN])
    if len(report.skew) > MAX_MATCHES_SHOWN:
        out.append(f"  ... and {len(report.skew) - MAX_MATCHES_SHOWN} more")
    return out


def _text_dismissed(report: BumpReport) -> list[str]:
    if not report.dismissed:
        return []
    out = [
        "",
        f"[ruled out] {len(report.dismissed)} breaking-looking note line(s) do not reach "
        "code that uses the package:",
    ]
    out.extend(f"  {_dismissed_text(d)}" for d in report.dismissed[:MAX_MATCHES_SHOWN])
    if len(report.dismissed) > MAX_MATCHES_SHOWN:
        out.append(f"  ... and {len(report.dismissed) - MAX_MATCHES_SHOWN} more")
    return out


def _text_header(report: BumpReport) -> list[str]:
    bump = report.bump
    notes = (
        f"release notes: {', '.join(report.notes_versions)} "
        f"from {', '.join(report.notes_sources)} ({report.notes_lines} lines)"
        if report.notes_lines
        else "release notes: none found"
    )
    idx = report.index
    out = [
        f"upgrade-impact: {bump.label}",
        *([f"versions: {bump.resolution}"] if bump.resolution else []),
        notes,
        f"code: {idx.usages - idx.config_usages} usage(s) of "
        f"{_names_text(idx.import_names) or bump.package} "
        f"in {idx.files_importing} file(s); "
        f"{idx.files_scanned} {_LANGUAGE[bump.ecosystem]} file(s) scanned" + _config_text(idx),
        _VERDICT_TEXT[report.verdict],
        _headline(report),
    ]
    if why := _why(report):
        out.insert(-1, why)
    if report.claims_dropped:
        out.append(
            f"({report.claims_dropped} claim(s) dropped: their quotes were not found in the notes)"
        )
    return out


def _bump_line(report: BumpReport) -> str:
    bump = report.bump
    affected = len(
        {
            (m.usage.path, m.usage.line)
            for r in report.results
            if r.status == ClaimStatus.AFFECTED
            for m in r.matches
        }
    )
    detail = f"{affected} affected line(s)" if affected else ""
    if report.verdict == "review":
        detail = "; ".join(report.review_reasons)
    return f"{bump.package} {bump.from_version or '?'} -> {bump.to_version}" + (
        f": {detail}" if detail else ""
    )


def _text_overview(report: Report) -> list[str]:
    if len(report.bumps) < 2:
        return []
    out = [f"upgrade-impact: {len(report.bumps)} bumps in {report.source}: {report.verdict}"]
    out.extend(f"  {b.verdict:<9}  {_bump_line(b)}" for b in report.ordered())
    out.append("")
    return out


def _names_text(names: list[str], shown: int = 3) -> str:
    """Import names for one line: a namespace package's wheel can install a dozen
    (the JSON report keeps them all)."""
    if len(names) <= shown + 1:
        return ", ".join(names)
    return f"{', '.join(names[:shown])} and {len(names) - shown} more"


def render_text(report: Report) -> str:
    out: list[str] = _text_overview(report)
    for bump_report in report.ordered():
        out.extend(_text_header(bump_report))
        for result in bump_report.results:
            out.extend(_text_result(result, bump_report))
        out.extend(_text_uncovered(bump_report))
        out.extend(_text_dependencies(bump_report))
        out.extend(_text_guides(bump_report))
        out.extend(_text_skew(bump_report))
        out.extend(_text_dismissed(bump_report))
        lines = _run_lines(bump_report)
        if lines:
            out.extend(["", *lines])
        out.extend(f"warning: {warning}" for warning in bump_report.warnings)
        out.append("")
    out.extend(f"note: {warning}" for warning in report.warnings)
    if total := total_line(report):
        out.append(total)
    return "\n".join(out).rstrip() + "\n"


def _markdown_overview(report: Report) -> list[str]:
    if len(report.bumps) < 2:
        return []
    out = [
        f"**{len(report.bumps)} bumps: {_VERDICT_TEXT[report.verdict]}**",
        "",
        "| verdict | package | change | why |",
        "|---|---|---|---|",
    ]
    for b in report.ordered():
        line = _bump_line(b)
        why = line.split(": ", 1)[1] if ": " in line else ""
        out.append(
            f"| {b.verdict} | `{b.bump.package}` | {b.bump.from_version or '?'} → "
            f"{b.bump.to_version} | {why.replace('|', chr(92) + '|')} |"
        )
    out.append("")
    return out


def render_markdown(report: Report) -> str:
    out = [*_markdown_overview(report), *_markdown_bumps(report)]
    if total := total_line(report):
        out.append(f"<sub>{total}</sub>")
    return "\n".join(out).rstrip() + "\n"


def _markdown_note_list(title: str, notes: list[NoteLine]) -> list[str]:
    if not notes:
        return []
    out = [title, ""]
    out.extend(
        f"- N{note.n} ({note.version}): {note.text.strip()}" for note in notes[:MAX_MATCHES_SHOWN]
    )
    return [*out, ""]


def _markdown_skew(report: BumpReport) -> list[str]:
    if not report.skew:
        return []
    bump = report.bump
    out = [
        f"Installed packages whose range on `{bump.package}` {bump.to_version} is outside "
        "(from the lock file):",
        "",
    ]
    out.extend(f"- {_skew_text(s, report)}" for s in report.skew[:MAX_MATCHES_SHOWN])
    return [*out, ""]


def _markdown_heading(bump: Bump) -> list[str]:
    out = [f"### `{bump.package}` {bump.from_version or '?'} → {bump.to_version}", ""]
    if bump.resolution:
        out.extend([f"<sub>Versions: {bump.resolution}.</sub>", ""])
    return out


def _markdown_bumps(report: Report) -> list[str]:
    out: list[str] = []
    for bump_report in report.ordered():
        out.extend(_markdown_heading(bump_report.bump))
        out.append(f"**{_VERDICT_TEXT[bump_report.verdict]}**. {_headline(bump_report)}.")
        out.append("")
        if why := _why(bump_report):
            out.append(f"_{why[0].upper()}{why[1:]}._")
            out.append("")
        if bump_report.notes_lines:
            out.append(
                f"Release notes: {', '.join(bump_report.notes_versions)} "
                f"({', '.join(bump_report.notes_sources)}, {bump_report.notes_lines} lines). "
                f"Code: {bump_report.index.usages - bump_report.index.config_usages} "
                f"usage(s) in {bump_report.index.files_importing} file(s)"
                f"{_config_text(bump_report.index)}."
            )
            out.append("")
        if bump_report.results:
            out.append("| status | change | notes | your code |")
            out.append("|---|---|---|---|")
            for result in bump_report.results:
                claim = result.claim
                cites = "<br>".join(
                    [
                        *(f"N{line}: “{quote}”" for line, quote, _, _ in _quote(result)),
                        *(
                            f"earlier N{h.n} ({h.version}): “{h.text.strip()}”"
                            for h in result.history
                        ),
                    ]
                )
                if _from_manifest(result):
                    cites = _source_text(result, bump_report)
                code = (
                    _imports_summary(result)
                    if _imports_only(result)
                    else "<br>".join(
                        [
                            *(
                                f"`{m.usage.path}:{m.usage.line}` {m.reason}"
                                + (f" — {d}" if (d := _decision(m)) else "")
                                for m in result.matches[:MAX_MATCHES_SHOWN]
                            ),
                            *(
                                f"cleared `{m.usage.path}:{m.usage.line}` — {_cleared_why(m)}"
                                for m in result.cleared[:MAX_MATCHES_SHOWN]
                            ),
                        ]
                    )
                    or "—"
                )
                if runtime := _runtime(result):
                    code = f"{runtime}<br>{code}" if code != "—" else runtime
                summary = claim.summary.replace("|", "\\|")
                out.append(
                    f"| {result.status.value} | {claim.kind.value}: {summary} | "
                    f"{cites.replace('|', chr(92) + '|')} | {code.replace('|', chr(92) + '|')} |"
                )
            out.append("")
        out.extend(
            _markdown_note_list(
                "Note lines that read like breaking changes but no verified claim cites "
                "(check by hand):",
                bump_report.uncovered,
            )
        )
        out.extend(
            _markdown_note_list(
                "Note lines that raise a dependency to a new major version (read that "
                "dependency's release notes):",
                bump_report.dependencies,
            )
        )
        if bump_report.unread_guides:
            out.append("Migration guides the notes link to that were not read (check by hand):")
            out.append("")
            out.extend(f"- <{url}>" for url in bump_report.unread_guides[:MAX_MATCHES_SHOWN])
            out.append("")
        out.extend(_markdown_skew(bump_report))
        if bump_report.dismissed:
            out.append(
                "<details><summary>Breaking-looking note lines ruled out "
                f"({len(bump_report.dismissed)})</summary>"
            )
            out.append("")
            for item in bump_report.dismissed[:MAX_MATCHES_SHOWN]:
                out.append(f"- {_dismissed_text(item)}")
            out.append("")
            out.append("</details>")
            out.append("")
        for line in _run_lines(bump_report):
            out.append(f"<sub>{line}</sub>")
            out.append("")
        for warning in bump_report.warnings:
            out.append(f"> {warning}")
        out.append("")
    return out


def _escape_data(text: str) -> str:
    return text.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")


def _escape_property(text: str) -> str:
    return _escape_data(text).replace(":", "%3A").replace(",", "%2C")


def _command(level: str, message: str, *, title: str, path: str | None, line: int | None) -> str:
    props = []
    if path:
        props.append(f"file={_escape_property(path)}")
        if line:
            props.append(f"line={line}")
    props.append(f"title={_escape_property(title)}")
    return f"::{level} {','.join(props)}::{_escape_data(message)}"


def render_annotations(report: Report) -> str:
    """GitHub Actions workflow commands: a ``warning`` on every affected code line,
    a ``notice`` on every possible one, each naming the claim and its note line,
    and a ``notice`` on the line naming a runtime version the bump drops.
    Paths are relative to the analysed repository root, which in a workflow is
    the checkout, so they land on the PR's files."""
    warnings: list[str] = []
    notices: list[str] = []
    seen: set[tuple[str, str, int]] = set()
    for bump_report in report.ordered():
        bump = bump_report.bump
        for result in bump_report.results:
            check = result.runtime
            if check is not None and check.satisfied is False and check.path and check.line:
                # A runtime the new version drops: a notice on the line that names it
                # (the manifest, .nvmrc, the Dockerfile or a CI matrix entry).
                key = (bump.package, check.path, check.line)
                if key not in seen:
                    seen.add(key)
                    title = f"{bump.package} {bump.to_version}: needs {check.required}"
                    message = f"{result.claim.summary}\nruntime: {check.reason}"
                    notices.append(
                        _command("notice", message, title=title, path=check.path, line=check.line)
                    )
            if result.status not in (ClaimStatus.AFFECTED, ClaimStatus.POSSIBLE):
                continue
            if _imports_only(result):
                continue
            cites = ", ".join(f"N{line}" for line, _, _, _ in _quote(result))
            for match in result.matches:
                usage = match.usage
                key = (bump.package, usage.path, usage.line)
                if key in seen:
                    continue
                seen.add(key)
                title = f"{bump.package} {bump.to_version}: {result.claim.kind.value}"
                origin = (
                    _source_text(result, bump_report)
                    if _from_manifest(result)
                    else f"release notes {cites or 'unverified'}"
                )
                message = f"{result.claim.summary} ({origin})"
                message += f"\n{match.reason}"
                if decision := _decision(match):
                    message += f"\n{decision}"
                bucket = warnings if result.status == ClaimStatus.AFFECTED else notices
                level = "warning" if bucket is warnings else "notice"
                bucket.append(
                    _command(level, message, title=title, path=usage.path, line=usage.line)
                )
    out = warnings[:MAX_ANNOTATIONS] + notices[:MAX_ANNOTATIONS]
    hidden = max(0, len(warnings) - MAX_ANNOTATIONS) + max(0, len(notices) - MAX_ANNOTATIONS)
    if hidden:
        out.append(
            _command(
                "notice",
                f"{hidden} more matched line(s) are listed in the job summary and the JSON report.",
                title="upgrade-impact",
                path=None,
                line=None,
            )
        )
    return "\n".join(out) + ("\n" if out else "")
