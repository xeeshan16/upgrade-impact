"""Migration guides linked from release notes: found, fetched from the package's own
repository only, cut to prose, and an unread guide holds the bump at "review"."""

from __future__ import annotations

from pathlib import Path

import httpx

from upgrade_impact.eval.runner import notes_cache_path
from upgrade_impact.guides import (
    MAX_GUIDE_LINES,
    find_guides,
    follow_guides,
    guide_lines,
    with_guides,
)
from upgrade_impact.mcp_server.tools import assessment
from upgrade_impact.models import Bump, BumpReport, Ecosystem, NotesSection, ReleaseNotes, Report
from upgrade_impact.render import render_markdown, render_text
from upgrade_impact.sources.github import GitHubClient

REPO = ("webpack", "webpack-dev-server")
GUIDE_URL = "https://github.com/webpack/webpack-dev-server/blob/main/migration-v5.md"
# The real 5.0.0 changelog entry: the whole list of breaking changes is behind the link.
LINKING = NotesSection(
    version="5.0.0",
    source="changelog",
    lines=[f"[Migration Guide and Changes]({GUIDE_URL})."],
)
LATER = NotesSection(version="5.0.1", source="changelog", lines=["### Bug Fixes", "- types"])


def _bump(start: str = "4.15.1", end: str = "5.0.2") -> Bump:
    return Bump(
        ecosystem=Ecosystem.NPM,
        package="webpack-dev-server",
        from_version=start,
        to_version=end,
        source="flags",
    )


def _github(handler) -> GitHubClient:  # type: ignore[no-untyped-def]
    return GitHubClient(transport=httpx.MockTransport(handler), sleep=lambda _: None)


def _serving(files: dict[str, str], seen: list[str] | None = None) -> GitHubClient:
    def handler(request: httpx.Request) -> httpx.Response:
        if seen is not None:
            seen.append(str(request.url))
        text = files.get(request.url.path)
        return httpx.Response(200, text=text) if text is not None else httpx.Response(404)

    return _github(handler)


def _section(*lines: str, version: str = "5.0.0") -> NotesSection:
    return NotesSection(version=version, source="github-release", lines=list(lines))


# -- finding links ---------------------------------------------------------------


def test_finds_the_real_webpack_dev_server_link() -> None:
    [link] = find_guides([LINKING], REPO)
    assert link.path == "migration-v5.md"
    assert link.ref == "main"
    assert link.version == "5.0.0"


def test_link_text_or_file_name_makes_a_guide() -> None:
    links = find_guides(
        [
            _section(
                "See the [upgrade guide](https://github.com/webpack/webpack-dev-server/blob/v5/docs/UPGRADE.md)",
                "- Details in [this document](https://github.com/webpack/webpack-dev-server/blob/main/MIGRATING.md#v5)",
                "- Read [the docs](./docs/migration/v5.md) before upgrading",
            )
        ],
        REPO,
    )
    assert [(link.path, link.ref) for link in links] == [
        ("docs/UPGRADE.md", "v5"),
        ("MIGRATING.md", "main"),
        ("docs/migration/v5.md", "HEAD"),
    ]


def test_other_hosts_are_recorded_but_not_fetchable() -> None:
    [docs, other_repo] = find_guides(
        [
            _section(
                "See the [migration guide](https://webpack.js.org/migrate/5/).",
                "[Migration](https://github.com/someone/else/blob/main/MIGRATION.md)",
            )
        ],
        REPO,
    )
    assert docs.path is None
    assert docs.url == "https://webpack.js.org/migrate/5/"
    assert other_repo.path is None  # only the package's own repository is fetched


def test_issue_links_anchors_and_ordinary_links_are_not_guides() -> None:
    links = find_guides(
        [
            _section(
                "- migrate the client to ESM ([#5045](https://github.com/webpack/webpack-dev-server/issues/5045))",
                "- Migrate to the new API, see https://github.com/webpack/webpack-dev-server/pull/4999",
                "- See [migration notes](#migration-notes) below",
                "- Updated the [server option docs](https://webpack.js.org/configuration/dev-server/)",
                "- Database migrations ([docs](https://example.com/migrations-howto))",
                "- [migrate](https://github.com/webpack/webpack-dev-server/blob/main/lib/migrate.js)",
                "- See the [migration guide](https://example.com/guide.zip)",
            )
        ],
        REPO,
    )
    assert links == []


def test_one_link_per_url_and_guides_do_not_link_onwards() -> None:
    guide = NotesSection(
        version="5.0.0",
        source="migration-guide",
        lines=[
            "[Older migration guide](https://github.com/webpack/webpack-dev-server/blob/main/migration-v4.md)"
        ],
    )
    again = _section(f"[Migration guide]({GUIDE_URL}#breaking)", version="5.0.1")
    assert [link.path for link in find_guides([LINKING, guide, again], REPO)] == ["migration-v5.md"]


# -- reading a guide -------------------------------------------------------------


def test_real_guide_keeps_prose_and_drops_code(fixtures: Path) -> None:
    text = (fixtures / "notes" / "webpack-dev-server-migration-v5.md").read_text()
    lines = guide_lines(text, "4.15.1", "5.0.2")
    assert (
        "- The `server.options.cacert` option was removed in favor of the "
        "`server.options.ca` option."
    ) in lines
    assert any(line.startswith("- The `http2` and `https` options were removed") for line in lines)
    assert not any("module.exports" in line or "passphrase" in line for line in lines)


def test_guide_with_version_headings_is_cut_to_the_range() -> None:
    text = "\n".join(
        [
            "# Upgrading",
            "## 5.0.0",
            "- `listen` was removed.",
            "## 4.0.0",
            "- `contentBase` was removed.",
        ]
    )
    assert guide_lines(text, "4.15.1", "5.0.2") == ["- `listen` was removed."]


def test_guide_lines_are_capped() -> None:
    text = "\n".join(f"- change {i}" for i in range(MAX_GUIDE_LINES + 50))
    assert len(guide_lines(text, None, "5.0.0")) == MAX_GUIDE_LINES


# -- following -------------------------------------------------------------------


def test_guide_is_inserted_after_the_section_that_linked_it(fixtures: Path) -> None:
    guide = (fixtures / "notes" / "webpack-dev-server-migration-v5.md").read_text()
    seen: list[str] = []
    github = _serving({"/webpack/webpack-dev-server/main/migration-v5.md": guide}, seen)
    result = follow_guides([LINKING, LATER], REPO, github, start="4.15.1", end="5.0.2")
    assert [(s.version, s.source) for s in result.sections] == [
        ("5.0.0", "changelog"),
        ("5.0.0", "migration-guide"),
        ("5.0.1", "changelog"),
    ]
    assert result.sections[1].url == GUIDE_URL
    assert result.unread == []
    assert result.warnings == []
    assert seen == [
        "https://raw.githubusercontent.com/webpack/webpack-dev-server/main/migration-v5.md"
    ]


def test_missing_guide_and_other_hosts_are_unread() -> None:
    sections = [
        LINKING,
        _section("See the [migration guide](https://webpack.js.org/migrate/5/)."),
    ]
    result = follow_guides(sections, REPO, _serving({}), start="4.15.1", end="5.0.2")
    assert result.sections == sections
    assert result.unread == [GUIDE_URL, "https://webpack.js.org/migrate/5/"]
    assert any("missing or empty" in w for w in result.warnings)


def test_at_most_two_guides_are_fetched() -> None:
    names = ["MIGRATION-a.md", "MIGRATION-b.md", "MIGRATION-c.md"]
    sections = [
        _section(f"[Migration guide](https://github.com/webpack/webpack-dev-server/blob/main/{n})")
        for n in names
    ]
    seen: list[str] = []
    files = {f"/webpack/webpack-dev-server/main/{n}": "- `x` was removed." for n in names}
    result = follow_guides(sections, REPO, _serving(files, seen), start="4.0.0", end="5.0.0")
    assert len(seen) == 2
    assert sum(s.source == "migration-guide" for s in result.sections) == 2
    assert result.unread == [
        "https://github.com/webpack/webpack-dev-server/blob/main/MIGRATION-c.md"
    ]


def test_with_guides_only_follows_major_bumps(fixtures: Path) -> None:
    guide = (fixtures / "notes" / "webpack-dev-server-migration-v5.md").read_text()
    github = _serving({"/webpack/webpack-dev-server/main/migration-v5.md": guide})
    notes = ReleaseNotes.from_sections(
        "webpack-dev-server", [LINKING, LATER], repository="webpack/webpack-dev-server"
    )
    major = with_guides(notes, _bump(), github)
    assert "migration-guide" in {s.source for s in major.sections}
    assert major.versions == ["5.0.0", "5.0.1"]  # one entry per version
    assert [line.n for line in major.lines] == list(range(1, len(major.lines) + 1))
    cacert = [line for line in major.lines if "cacert" in line.text]
    assert cacert
    assert cacert[0].version == "5.0.0"

    minor = with_guides(notes, _bump("5.0.0", "5.0.2"), github)
    assert minor is notes


def test_with_guides_records_unread_guides() -> None:
    notes = ReleaseNotes.from_sections(
        "webpack-dev-server", [LINKING], repository="webpack/webpack-dev-server"
    )
    out = with_guides(notes, _bump(), _serving({}))
    assert out.unread_guides == [GUIDE_URL]
    assert out.lines == notes.lines


# -- the answer ------------------------------------------------------------------


def _report(unread: list[str], notes_lines: int = 1) -> BumpReport:
    return BumpReport(bump=_bump(), notes_lines=notes_lines, unread_guides=unread)


def test_unread_guide_holds_review_and_is_shown() -> None:
    held = _report([GUIDE_URL])
    assert held.verdict == "review"
    assert held.review_causes == {"guide": 1}
    assert held.review_reasons == ["1 linked migration guide(s) not read"]
    assert _report([]).verdict == "no-impact"
    assert _report([GUIDE_URL], notes_lines=0).verdict == "unknown"

    report = Report(source="flags", repository_root=".", bumps=[held])
    assert "[guide]" in render_text(report)
    assert GUIDE_URL in render_text(report)
    assert f"<{GUIDE_URL}>" in render_markdown(report)
    assert assessment(report)["bumps"][0]["unread_migration_guides"] == [GUIDE_URL]


def test_eval_notes_cache_key_changes_with_the_collector(tmp_path: Path) -> None:
    """Notes cached before guides were followed must not be reused."""
    import hashlib
    import json

    from upgrade_impact.eval.dataset import Case

    root = Path(__file__).resolve().parents[1]
    first = (root / "data" / "cases.jsonl").read_text().splitlines()[0]
    case = Case.model_validate(json.loads(first))
    old_key = hashlib.sha256(
        f"{case.ecosystem.value}|{case.package}|{case.from_version}|{case.to_version}".encode()
    ).hexdigest()[:20]
    path = notes_cache_path(case, tmp_path)
    assert path.parent == tmp_path / "notes"
    assert path.stem != old_key


def test_a_cited_claim_cannot_clear_a_major_whose_guide_was_not_read(tmp_path: Path) -> None:
    """The dev-split miss (mdn/yari, webpack-dev-server 4 -> 5): the notes were only a
    link to the guide, the model cited that line for a claim that reached no code,
    and the cited claim was enough to call the bump "no impact"."""
    import json

    from upgrade_impact.config import Settings
    from upgrade_impact.pipeline import Target, check_bump
    from upgrade_impact.providers.fake import ScriptedChat

    (tmp_path / "start.js").write_text(
        'import WebpackDevServer from "webpack-dev-server";\n'
        "export const server = new WebpackDevServer(options, compiler);\n",
        encoding="utf-8",
    )
    claim = {
        "evidence": [{"line": 1, "quote": "Migration Guide and Changes"}],
        "summary": "5.0.0 has breaking changes listed in the migration guide",
        "kind": "other",
        "symbols": ["magicHtml"],
        "parameters": [],
    }
    extraction = json.dumps({"breaking_lines": [1], "claims": [claim]})
    # The model reads the one call into the package against that claim and, with
    # nothing concrete to check, clears it (verified quotes on both sides).
    cleared = json.dumps(
        {
            "decisions": [
                {
                    "candidate": "K1",
                    "verdict": "not_affected",
                    "code_line": 2,
                    "code_quote": "new WebpackDevServer(options, compiler)",
                    "note_line": 1,
                    "note_quote": "Migration Guide and Changes",
                    "notes_api": "",
                    "reason": "the notes name no change to the constructor",
                }
            ]
        }
    )

    def run(unread: list[str]) -> BumpReport:
        notes = ReleaseNotes.from_sections(
            "webpack-dev-server", [LINKING], repository="webpack/webpack-dev-server"
        )
        notes.unread_guides = unread
        bump = _bump()
        return check_bump(
            bump,
            target=Target(source="test", bumps=[bump]),
            code_root=tmp_path,
            chat=ScriptedChat([extraction, cleared]),
            registry=None,  # type: ignore[arg-type]
            github=None,  # type: ignore[arg-type]
            settings=Settings(llm_cache="off"),
            import_names=["webpack-dev-server"],
            notes=notes,
        )

    assert run([]).verdict == "no-impact"  # what 0.1.0 answered
    held = run([GUIDE_URL])
    assert held.verdict == "review"
    assert held.review_causes == {"guide": 1}
    assert held.unread_guides == [GUIDE_URL]
