"""Notes too thin to earn "no impact": major versions with no listed break, and
dependencies raised to a new major."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from upgrade_impact.config import Settings
from upgrade_impact.gaps import dependency_lines, dependency_major, is_major, thin_notes
from upgrade_impact.mcp_server.tools import assessment
from upgrade_impact.models import (
    Bump,
    BumpReport,
    Claim,
    ClaimKind,
    Ecosystem,
    Evidence,
    NotesSection,
    ReleaseNotes,
    Report,
)
from upgrade_impact.pipeline import Target, check_bump
from upgrade_impact.providers.fake import ScriptedChat
from upgrade_impact.render import render_markdown, render_text


def _bump(start: str | None, end: str, package: str = "vite-plugin-pwa") -> Bump:
    return Bump(
        ecosystem=Ecosystem.NPM, package=package, from_version=start, to_version=end, source="x"
    )


def _notes(*lines: str, package: str = "vite-plugin-pwa") -> ReleaseNotes:
    return ReleaseNotes.from_sections(
        package, [NotesSection(version="1.0.0", source="github-release", lines=list(lines))]
    )


@pytest.mark.parametrize(
    ("start", "end", "major"),
    [
        ("0.21.2", "1.0.0", True),
        ("5.2.0", "6.0.1", True),
        ("0.27", "0.28", True),  # a new minor on 0.x
        ("0.0.3", "0.0.4", True),  # a new patch on 0.0.x
        ("1.4.0", "1.5.0", False),
        ("0.27.0", "0.27.2", False),
        ("2.0.0", "2.0.0", False),
        ("v3.1.0", "v4.0.0-beta.1", True),
        (None, "2.0.0", False),  # nothing to compare
    ],
)
def test_is_major(start: str | None, end: str, major: bool) -> None:
    assert is_major(_bump(start, end)) is major


@pytest.mark.parametrize(
    "line",
    [
        "Updated workbox to 7",
        "* update `workbox-build` to v7.0.0 (#580)",
        "Bump undici from 5.28.4 to 6.0.1",
        "build(deps): bump requests from 2.31.0 to 3.0.0",
        "deps: update pydantic to 2.0",
        "Upgraded to React 18",
        "chore(deps): update dependency rollup-plugin-visualizer to v6",
    ],
)
def test_dependency_majors(line: str) -> None:
    assert dependency_major(line, "vite-plugin-pwa")


@pytest.mark.parametrize(
    "line",
    [
        "Bump undici from 5.28.4 to 5.29.0",  # not a major
        "Updated docs",
        "chore(deps-dev): bump eslint from 8.57.0 to 9.0.0",  # dev dependency
        "bump eslint to 9",  # tooling
        "Update to TypeScript 5",
        "Update dependency @types/node to v20",
        "ci: bump actions/checkout to v4",
        "Bump vite-plugin-pwa to 1.0.0",  # the package itself
        "Bump the package to 2.0",
        "Upgrade to the latest version",
        "update to v2 of the API",  # no dependency named
        "Update Python to 3.12",  # the runtime is the runtime check's job
        "Updated the Spanish translation to 2 new strings",
    ],
)
def test_not_dependency_majors(line: str) -> None:
    assert not dependency_major(line, "vite-plugin-pwa")


def _claim(line: int) -> Claim:
    return Claim(
        id="C1",
        summary="x",
        kind=ClaimKind.REMOVED,
        evidence=[Evidence(line=line, quote="x", verified=True)],
    )


def test_a_claim_on_a_dependency_line_takes_it_out() -> None:
    notes = _notes("Updated workbox to 7", "Bump undici from 5.28.4 to 6.0.1")
    assert [n.n for n in dependency_lines(notes, [])] == [1, 2]
    assert [n.n for n in dependency_lines(notes, [_claim(1)])] == [2]


def test_thin_notes() -> None:
    major, minor = _bump("0.21.2", "1.0.0"), _bump("1.4.0", "1.5.0")
    quiet = _notes("Add `injectRegister: 'script-defer'`", "Fix the dev server reload")
    assert thin_notes(major, quiet, [])
    assert not thin_notes(minor, quiet, [])
    assert not thin_notes(major, quiet, [_claim(1)])  # a verified claim is something to check
    assert not thin_notes(major, _notes(), [])  # no notes at all is "unknown", not this
    assert not thin_notes(major, _notes("* Removed the `mode` option"), [])
    assert not thin_notes(major, _notes("### ⚠ BREAKING CHANGES", "* mode: prod"), [])
    held = dependency_lines(_notes("Updated workbox to 7"), [])
    assert not thin_notes(major, _notes("Updated workbox to 7"), [], held)


# -- end to end ------------------------------------------------------------------------


def _repo(tmp_path: Path) -> Path:
    (tmp_path / "vite.config.ts").write_text(
        "import { VitePWA } from 'vite-plugin-pwa'\n\n"
        "export default { plugins: [VitePWA({ registerType: 'autoUpdate' })] }\n",
        encoding="utf-8",
    )
    return tmp_path


def _check(bump: Bump, notes: ReleaseNotes, root: Path, chat: ScriptedChat | None) -> BumpReport:
    return check_bump(
        bump,
        target=Target(source="test", bumps=[bump]),
        code_root=root,
        chat=chat,
        registry=None,  # type: ignore[arg-type]
        github=None,  # type: ignore[arg-type]
        settings=Settings(llm_cache="off"),
        import_names=["vite-plugin-pwa"],
        notes=notes,
    )


def _extraction(*claims: dict[str, Any]) -> str:
    lines = sorted({ev["line"] for c in claims for ev in c["evidence"]})
    return json.dumps({"breaking_lines": lines, "claims": list(claims)})


def test_a_quiet_major_is_review_not_no_impact(tmp_path: Path) -> None:
    notes = _notes("Add `injectRegister: 'script-defer'`", "Fix the dev server reload")
    for chat in (None, ScriptedChat([_extraction()])):
        report = _check(_bump("0.21.2", "1.0.0"), notes, _repo(tmp_path), chat)
        assert report.verdict == "review"
        assert report.review_causes == {"thin_notes": 1}
        assert report.review_reasons == ["major version, but the notes list no breaking change"]
    # The same notes on a minor bump are a clean "no impact".
    assert _check(_bump("1.4.0", "1.5.0"), notes, _repo(tmp_path), None).verdict == "no-impact"


def test_a_verified_claim_earns_no_impact_on_a_major(tmp_path: Path) -> None:
    notes = _notes("The `mode` option now only accepts 'production'", "Fix the dev server reload")
    claim = {
        "evidence": [{"line": 1, "quote": "The `mode` option now only accepts"}],
        "summary": "mode accepts only production",
        "kind": "behavior_changed",
        "symbols": ["VitePWA"],
        "parameters": ["mode"],
    }
    report = _check(
        _bump("0.21.2", "1.0.0"), notes, _repo(tmp_path), ScriptedChat([_extraction(claim)])
    )
    assert report.thin_notes is False
    assert report.verdict == "no-impact"  # the code never passes `mode`


def test_a_dependency_major_holds_review_and_is_shown(tmp_path: Path) -> None:
    notes = _notes("Updated workbox to 7", "Fix the dev server reload")
    report = _check(_bump("0.21.2", "1.0.0"), notes, _repo(tmp_path), ScriptedChat([_extraction()]))
    assert report.verdict == "review"
    assert report.review_causes == {"dependency": 1}
    assert report.review_reasons == ["1 note line(s) raise a dependency to a new major version"]
    assert [n.n for n in report.dependencies] == [1]
    whole = Report(source="t", repository_root=str(tmp_path), bumps=[report])
    text = render_text(whole)
    assert "[dependency] 1 note line(s) raise a dependency to a new major version" in text
    assert "N1 (1.0.0): Updated workbox to 7" in text
    assert "- N1 (1.0.0): Updated workbox to 7" in render_markdown(whole)
    payload = assessment(whole)
    assert payload["bumps"][0]["dependency_major_note_lines"] == [
        {"line": 1, "text": "Updated workbox to 7"}
    ]
