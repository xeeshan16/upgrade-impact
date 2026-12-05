"""Entry points from the published package.json: deep imports a new ``exports``
map hides, and CommonJS builds that were dropped."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx
import pytest

from upgrade_impact.config import Settings
from upgrade_impact.entrypoints import (
    entry_point_results,
    exported,
    requirable,
    subpath_of,
)
from upgrade_impact.index.javascript import index_js_repository
from upgrade_impact.mcp_server.tools import assessment
from upgrade_impact.models import (
    Bump,
    ClaimStatus,
    Ecosystem,
    MatchStrength,
    NotesSection,
    PublishedManifest,
    ReleaseNotes,
    Report,
)
from upgrade_impact.pipeline import Target, check_bump, fetch_notes
from upgrade_impact.providers.fake import ScriptedChat
from upgrade_impact.render import render_annotations, render_markdown, render_text
from upgrade_impact.runtime import project_floor
from upgrade_impact.sources.github import GitHubClient
from upgrade_impact.sources.registry import RegistryClient, npm_info

# Real entry-point fields, as the npm registry publishes them.
REACT_ACE_14 = PublishedManifest(version="14.0.1", main="lib/index.js")
REACT_ACE_15 = PublishedManifest(
    version="15.0.0",
    type="commonjs",
    main="lib/index.js",
    exports={
        ".": {
            "import": {"types": "./lib/index.d.mts", "default": "./lib/index.mjs"},
            "require": {"types": "./lib/index.d.ts", "default": "./lib/index.js"},
        },
        "./package.json": "./package.json",
    },
)
CHALK_4 = PublishedManifest(version="4.1.2", main="source")
CHALK_5 = PublishedManifest(version="5.0.0", type="module", exports="./source/index.js")


def _manifest(exports: Any, kind: str | None = None, main: str | None = None) -> PublishedManifest:
    return PublishedManifest(version="1.0.0", type=kind, main=main, exports=exports)


def _write(root: Path, rel: str, text: str) -> None:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def test_subpath_of() -> None:
    assert subpath_of("react-ace", "react-ace") == "."
    assert subpath_of("react-ace/lib/ace", "react-ace") == "./lib/ace"
    assert subpath_of("@scope/pkg/sub", "@scope/pkg") == "./sub"
    assert subpath_of("react-ace-builds/x", "react-ace") is None


@pytest.mark.parametrize(
    ("exports", "subpath", "expected"),
    [
        (None, "./lib/anything", True),  # no exports field: every file is reachable
        ("./index.js", ".", True),
        ("./index.js", "./lib/x", False),  # a string exports only the main entry
        ({"import": "./a.mjs", "require": "./a.cjs"}, ".", True),  # conditions sugar
        ({"import": "./a.mjs", "require": "./a.cjs"}, "./a.mjs", False),
        ({".": "./i.js", "./utils": "./u.js"}, "./utils", True),
        ({".": "./i.js", "./utils": "./u.js"}, "./utils/x", False),
        ({"./lib/*": "./dist/*.js"}, "./lib/ace", True),
        ({"./lib/*": "./dist/*.js"}, "./lib/", False),
        ({"./*": "./*", "./internal/*": None}, "./internal/x", False),  # most specific wins
        ({"./*": "./*", "./internal/*": None}, "./public/x", True),
        ({"./scss/": "./scss/"}, "./scss/main.scss", True),  # deprecated folder mapping
        ({"./x": {"browser": None, "node": None}}, "./x", False),
        ({"./x": [None, "./x.js"]}, "./x", True),
    ],
)
def test_exported(exports: Any, subpath: str, expected: bool) -> None:
    assert exported(_manifest(exports), subpath) is expected


@pytest.mark.parametrize(
    ("manifest", "subpath", "expected"),
    [
        (_manifest(None, main="lib/index.js"), ".", True),
        (_manifest(None, kind="module", main="index.js"), ".", False),
        (_manifest(None, kind="module", main="index.cjs"), ".", True),
        (_manifest(None, kind="module"), "./lib/x.cjs", True),
        (_manifest("./index.mjs"), ".", False),
        (_manifest({"import": "./a.mjs", "require": "./a.cjs"}, kind="module"), ".", True),
        (_manifest({"import": "./a.mjs", "default": "./a.mjs"}), ".", False),
        (_manifest({"types": "./a.d.ts", "default": "./a.js"}, kind="module"), ".", False),
        (_manifest({"node": {"require": "./n.cjs"}, "default": "./a.mjs"}), ".", True),
        (_manifest({".": "./a.js"}), "./b", False),  # not exported at all
        (CHALK_4, ".", True),
        (CHALK_5, ".", False),
        (REACT_ACE_15, ".", True),
    ],
)
def test_requirable(manifest: PublishedManifest, subpath: str, expected: bool) -> None:
    assert requirable(manifest, subpath) is expected


def _notes(start: PublishedManifest, end: PublishedManifest, package: str) -> ReleaseNotes:
    return ReleaseNotes(package=package, manifests=[start, end])


EDITOR = """\
import AceEditor from "react-ace";
import ace from "react-ace/lib/ace";
import type { IEditorProps } from "react-ace/lib/types";
"""
EDITOR_TEST = 'jest.mock("react-ace/lib/ace", () => ({}));\n'


def test_a_deep_import_the_new_exports_map_hides_is_affected(tmp_path: Path) -> None:
    _write(tmp_path, "src/Editor.tsx", EDITOR)
    _write(tmp_path, "src/Editor.test.js", EDITOR_TEST)
    usages = index_js_repository(tmp_path, ["react-ace"]).usages

    [result] = entry_point_results(
        _notes(REACT_ACE_14, REACT_ACE_15, "react-ace"), usages, "react-ace"
    )
    assert result.status == ClaimStatus.AFFECTED
    assert result.claim.source == "package.json"
    assert result.claim.id == "M1"
    assert result.claim.symbols == ["react-ace/lib/ace", "react-ace/lib/types"]
    assert "`./lib/ace`" in result.claim.summary
    places = {(m.usage.path, m.usage.line): m for m in result.matches}
    assert set(places) == {("src/Editor.tsx", 2), ("src/Editor.tsx", 3), ("src/Editor.test.js", 1)}
    assert places[("src/Editor.tsx", 2)].strength == MatchStrength.DIRECT
    assert places[("src/Editor.tsx", 2)].reason == (
        "imports from react-ace/lib/ace, which 15.0.0 does not export"
    )
    assert places[("src/Editor.test.js", 1)].reason.startswith("names react-ace/lib/ace")
    # A type-only import is erased at run time: only type checking breaks.
    assert places[("src/Editor.tsx", 3)].strength == MatchStrength.SYMBOL


def test_nothing_without_manifests_or_when_paths_stay_exported(tmp_path: Path) -> None:
    _write(tmp_path, "src/Editor.tsx", EDITOR)
    usages = index_js_repository(tmp_path, ["react-ace"]).usages
    assert entry_point_results(ReleaseNotes(package="react-ace"), usages, "react-ace") == []
    # 14.0.1 -> 14.0.1: nothing changed.
    same = _notes(REACT_ACE_14, REACT_ACE_14, "react-ace")
    assert entry_point_results(same, usages, "react-ace") == []
    # A path that was never exported is not a change this bump made.
    narrow = _manifest({".": "./i.js"})
    assert entry_point_results(_notes(narrow, narrow, "react-ace"), usages, "react-ace") == []


def test_require_of_a_package_that_went_esm_only(tmp_path: Path) -> None:
    _write(tmp_path, "scripts/log.js", 'const chalk = require("chalk");\nchalk.red("x");\n')
    _write(tmp_path, "src/ui.mjs", 'import chalk from "chalk";\nchalk.green("y");\n')
    usages = index_js_repository(tmp_path, ["chalk"]).usages
    notes = _notes(CHALK_4, CHALK_5, "chalk")

    [result] = entry_point_results(notes, usages, "chalk")
    assert result.status == ClaimStatus.POSSIBLE  # Node 20.19+/22.12+ can require() it
    assert [(m.usage.path, m.usage.line) for m in result.matches] == [("scripts/log.js", 1)]
    assert "ES module only" in result.claim.summary
    assert "Node 20.19+ or 22.12+" in result.matches[0].reason

    # A declared Node floor that predates require(esm) makes it affected.
    _write(tmp_path, "package.json", json.dumps({"engines": {"node": ">=18"}}))
    floor = project_floor(tmp_path, Ecosystem.NPM)
    [result] = entry_point_results(notes, usages, "chalk", floor)
    assert result.status == ClaimStatus.AFFECTED
    assert "declares node >=18" in result.matches[0].reason
    _write(tmp_path, "package.json", json.dumps({"engines": {"node": ">=22.12"}}))
    [result] = entry_point_results(notes, usages, "chalk", project_floor(tmp_path, Ecosystem.NPM))
    assert result.status == ClaimStatus.POSSIBLE


def _check(tmp_path: Path, notes: ReleaseNotes, chat: ScriptedChat | None) -> Report:
    bump = Bump(
        ecosystem=Ecosystem.NPM,
        package="react-ace",
        from_version="14.0.1",
        to_version="15.0.0",
        source="x",
    )
    bump_report = check_bump(
        bump,
        target=Target(source="test", bumps=[bump]),
        code_root=tmp_path,
        chat=chat,
        registry=None,  # type: ignore[arg-type]
        github=None,  # type: ignore[arg-type]
        settings=Settings(llm_cache="off"),
        notes=notes,
    )
    return Report(source="test", repository_root=str(tmp_path), bumps=[bump_report])


def _react_ace_notes() -> ReleaseNotes:
    notes = ReleaseNotes.from_sections(
        "react-ace",
        [
            NotesSection(
                version="15.0.0",
                source="github-release",
                lines=["## 15.0.0", "- Ship ESM and CommonJS builds (#1912)"],
            )
        ],
    )
    notes.manifests = [REACT_ACE_14, REACT_ACE_15]
    return notes


def test_check_reports_manifest_findings_with_and_without_a_model(tmp_path: Path) -> None:
    _write(tmp_path, "src/Editor.tsx", EDITOR)
    notes = _react_ace_notes()
    extraction = json.dumps({"breaking_lines": [], "claims": []})
    for chat in (None, ScriptedChat([extraction, extraction])):
        report = _check(tmp_path, notes, chat)
        [bump] = report.bumps
        assert bump.verdict == "affected"
        [result] = bump.results
        assert result.claim.source == "package.json"
        assert report.affected_lines() == 2  # the import and the type-only import

    text = render_text(report)
    assert "[affected] M1 removed: react-ace 15.0.0's package.json `exports`" in text
    assert "source: published package.json of react-ace 14.0.1 and 15.0.0" in text
    assert "src/Editor.tsx:2" in text
    markdown = render_markdown(report)
    assert "published package.json of react-ace 14.0.1 and 15.0.0" in markdown
    annotations = render_annotations(report)
    assert "::warning file=src/Editor.tsx,line=2" in annotations
    assert "release notes unverified" not in annotations

    [claim] = assessment(report)["bumps"][0]["claims"]
    assert (claim["source"], claim["notes"]) == ("package.json", [])
    assert [c["line"] for c in claim["code"]] == [2, 3]

    no_llm = render_text(_check(tmp_path, notes, None))
    assert "1 entry-point change(s) found in the published package.json" in no_llm


def test_npm_info_keeps_each_versions_entry_points() -> None:
    packument = {
        "name": "react-ace",
        "versions": {
            "14.0.1": {"main": "lib/index.js"},
            "15.0.0": {
                "type": "commonjs",
                "main": "lib/index.js",
                "exports": REACT_ACE_15.exports,
            },
            "broken": "not a document",
        },
    }
    info = npm_info(packument, "react-ace")
    assert info.manifests["14.0.1"] == REACT_ACE_14
    assert info.manifests["15.0.0"] == REACT_ACE_15
    assert "broken" not in info.manifests


def test_fetch_notes_attaches_both_manifests(tmp_path: Path) -> None:
    packument = {
        "name": "react-ace",
        "versions": {"14.0.1": {"main": "lib/index.js"}, "15.0.0": {"exports": "./x.js"}},
    }

    def registry(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=packument)

    def github(request: httpx.Request) -> httpx.Response:
        return httpx.Response(404, json={})

    bump = Bump(
        ecosystem=Ecosystem.NPM,
        package="react-ace",
        from_version="14.0.1",
        to_version="15.0.0",
        source="x",
    )
    notes = fetch_notes(
        bump,
        RegistryClient(transport=httpx.MockTransport(registry), sleep=lambda _: None),
        GitHubClient(transport=httpx.MockTransport(github), sleep=lambda _: None),
    )
    assert [m.version for m in notes.manifests] == ["14.0.1", "15.0.0"]
    unknown = bump.model_copy(update={"from_version": "13.0.0"})
    notes = fetch_notes(
        unknown,
        RegistryClient(transport=httpx.MockTransport(registry), sleep=lambda _: None),
        GitHubClient(transport=httpx.MockTransport(github), sleep=lambda _: None),
    )
    assert notes.manifests == []
