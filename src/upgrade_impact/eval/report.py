"""Markdown rendering of an eval summary."""

from __future__ import annotations

from typing import Any

from upgrade_impact.eval.runner import MODES


def _pct(value: float | None, ci: list[float] | tuple[float, float] | None = None) -> str:
    if value is None:
        return "n/a"
    text = f"{100 * value:.1f}%"
    if ci:
        text += f" ({100 * ci[0]:.0f}-{100 * ci[1]:.0f})"
    return text


# Per-case rows are listed when the run is this small (a real-model sample).
MAX_CASE_ROWS = 40
MAX_FLAGGED = 20
MAX_CLAIMS = 12
_CAUSES = {
    "possible": "possible matches",
    "no_api": "claims naming no API",
    "runtime": "of which runtime",
    "unclaimed": "unclaimed note lines",
    "suspicious": "injection-like note lines",
    "dependency": "dependency majors",
    "thin_notes": "major with no listed break",
    "guide": "unread migration guides",
    "peer": "peer ranges left behind",
    "budget": "time budget",
}


def _causes(counts: dict[str, int]) -> str:
    return ", ".join(f"{_CAUSES.get(k, k)}: {v}" for k, v in counts.items()) or "—"


def _case_table(rows: list[dict[str, Any]]) -> list[str]:
    out = [
        "",
        "Per case (upgrade-impact):",
        "",
        "| Case | Label | Notes | Verdict | Affected / possible lines | Held at review by | "
        "Ruled out |",
        "|---|---|---|---|---|---|---|",
    ]
    for row in rows:
        p = row["systems"].get("upgrade-impact")
        if p is None:
            continue
        ruled = ", ".join(f"{k} {v}" for k, v in (p.get("dismissed") or {}).items()) or "—"
        verdict = f"error: {p['error'][:60]}" if p["error"] else p.get("verdict") or "—"
        out.append(
            f"| [{row['id']}]({row['url']}) | {row['label']} | {row['notes_lines']} | "
            f"{verdict} | {len(p['affected'])} / {len(p['possible'])} | "
            f"{_causes(p.get('review_causes') or {})} | {ruled} |"
        )
    with_claims = [
        (row, p) for row in rows if (p := row["systems"].get("upgrade-impact")) and p.get("claims")
    ]
    if with_claims:
        out += ["", "Claims per case (upgrade-impact):", ""]
        for row, p in with_claims:
            out.append(f"- {row['id']} ({row['label']}):")
            out += [f"  - {c}" for c in p["claims"][:MAX_CLAIMS]]
            if len(p["claims"]) > MAX_CLAIMS:
                out.append(f"  - ... and {len(p['claims']) - MAX_CLAIMS} more")
    return out


def _cause_lines(title: str, by_label: dict[str, dict[str, int]] | None) -> list[str]:
    if not by_label or not any(by_label.values()):
        return []
    out = ["", title, ""]
    out += [f"- {label} cases: {_causes(counts)}" for label, counts in by_label.items() if counts]
    return out


def _verdict_lines(summary: dict[str, Any]) -> list[str]:
    out: list[str] = []
    verdicts = {n: e["verdicts"] for n, e in summary["systems"].items() if "verdicts" in e}
    if verdicts:
        out += ["", "Bump verdicts (upgrade-impact's own answer per case):", ""]
        for name, by_label in verdicts.items():
            for label, counts in by_label.items():
                if counts:
                    parts = ", ".join(f"{k}: {v}" for k, v in sorted(counts.items()))
                    out.append(f"- {name}, {label} cases: {parts}")
    for name, entry in summary["systems"].items():
        out += _cause_lines(
            f'What held {name} at "review" (cases per cause):', entry.get("review_causes")
        )
        out += _cause_lines(
            'Held at "review" by that cause alone (otherwise "no impact"):',
            entry.get("review_sole_causes"),
        )
        if entry.get("dismissed_lines"):
            ruled = ", ".join(f"{k}: {v}" for k, v in entry["dismissed_lines"].items())
            out.append(f"- note lines ruled out ({name}): {ruled}")
        if flagged := entry.get("suspicious_lines"):
            out += ["", f"Note lines {name} flagged as injection-like (check for false positives):"]
            out.append("")
            out += [f"- {item['case']} {item['line']}" for item in flagged[:MAX_FLAGGED]]
    return out


def _guide_lines(guides: dict[str, dict[str, int]] | None) -> list[str]:
    if not guides or not any(v for counts in guides.values() for v in counts.values()):
        return []
    out = ["", "Migration guides linked from the notes of major bumps (cases):", ""]
    for label, counts in guides.items():
        out.append(
            f"- {label}: read {counts.get('cases_read', 0)}, "
            f"linked but not read {counts.get('cases_unread', 0)}"
        )
    return out


def _history_lines(history: dict[str, dict[str, int]] | None) -> list[str]:
    if not history or not any(counts.get("cases") for counts in history.values()):
        return []
    out = ["", "Earlier deprecation notices read for removal lines that refer back to one:", ""]
    out.extend(
        f"- {label}: {counts.get('cases', 0)} case(s), {counts.get('lines', 0)} notice line(s)"
        for label, counts in history.items()
    )
    return out


def render_summary(summary: dict[str, Any], rows: list[dict[str, Any]] | None = None) -> str:
    out = [
        "# upgrade-impact eval",
        "",
        f"Dataset `{summary.get('dataset', '?')}`, split `{summary.get('split', '?')}`: "
        f"{summary['cases_scored']} cases from {summary['repositories']} repositories "
        f"({summary['impact_cases']} impact, {summary['no_impact_cases']} no-impact). "
        f"Provider `{summary.get('provider', '?')}`, model `{summary.get('model', '?')}`. "
        f"Line hits within {summary['window']} lines of a fixed hunk. "
        "95% intervals resample repositories.",
        "",
        "| System | Scoring | File precision | File recall | Hunk recall | Detected | "
        "False alarms | Lines/case |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for name, entry in summary["systems"].items():
        for mode in MODES:
            if mode == "lenient" and entry["lenient"] == entry["strict"]:
                continue
            m, ci = entry[mode]["metrics"], entry[mode]["ci95"]
            lines = m.get("lines_per_case")
            out.append(
                f"| {name} | {mode} | {_pct(m['file_precision'], ci.get('file_precision'))} | "
                f"{_pct(m['file_recall'], ci.get('file_recall'))} | "
                f"{_pct(m['hunk_recall'], ci.get('hunk_recall'))} | "
                f"{_pct(m['detection_rate'], ci.get('detection_rate'))} | "
                f"{_pct(m['false_alarm_rate'], ci.get('false_alarm_rate'))} | "
                f"{'n/a' if lines is None else f'{lines:.1f}'} |"
            )
    out += [
        "",
        "| System | Calls (cached) | Tokens in/out | Seconds | Errors |",
        "|---|---|---|---|---|",
    ]
    for name, entry in summary["systems"].items():
        out.append(
            f"| {name} | {entry['calls']} ({entry['cached_calls']}) | "
            f"{entry['input_tokens']}/{entry['output_tokens']} | {entry['seconds']} | "
            f"{entry['errors']} |"
        )
    out += _verdict_lines(summary)
    out += _guide_lines(summary.get("guides"))
    out += _history_lines(summary.get("history"))
    if rows and len(rows) <= MAX_CASE_ROWS:
        out += _case_table(rows)
    if summary.get("case_errors"):
        out += ["", "Cases that could not be scored:", ""]
        out += [f"- {k}: {v}" for k, v in summary["case_errors"].items()]
    return "\n".join(out) + "\n"
