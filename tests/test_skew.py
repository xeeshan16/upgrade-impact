from __future__ import annotations

import io
import json
import tarfile
from pathlib import Path

from upgrade_impact.config import Settings
from upgrade_impact.eval.snapshot import is_source
from upgrade_impact.index.javascript import index_js_repository
from upgrade_impact.mcp_server.tools import assessment
from upgrade_impact.models import (
    Bump,
    BumpReport,
    ClaimStatus,
    Ecosystem,
    NotesSection,
    ReleaseNotes,
    Report,
    Skew,
)
from upgrade_impact.pipeline import Target, check_bump
from upgrade_impact.render import render_annotations, render_markdown, render_text
from upgrade_impact.skew import find_skew, skew_results
from upgrade_impact.sources.github import extract_source

PKG = "@octokit/plugin-rest-endpoint-methods"


def _bump(from_version: str | None = "17.0.0", to_version: str = "18.0.0") -> Bump:
    return Bump(
        ecosystem=Ecosystem.NPM,
        package=PKG,
        from_version=from_version,
        to_version=to_version,
        source="flags",
    )


def _lock(packages: dict[str, object]) -> str:
    return json.dumps({"name": "app", "lockfileVersion": 3, "packages": packages}, indent=2)


# After the bump: @actions/github keeps 17.0.0; an older nested split is not this bump's.
LOCK = _lock(
    {
        "": {"dependencies": {"@actions/github": "^8.0.1", PKG: "^18.0.0"}},
        "node_modules/@actions/github": {
            "version": "8.0.1",
            "dependencies": {PKG: "^17.0.0"},
        },
        f"node_modules/@actions/github/node_modules/{PKG}": {"version": "17.0.0"},
        f"node_modules/{PKG}": {"version": "18.0.0"},
        "node_modules/@actions/artifact/node_modules/@actions/github": {
            "version": "6.0.0",
            "dependencies": {PKG: "^10.4.0"},
        },
        f"node_modules/@actions/artifact/node_modules/{PKG}": {"version": "10.4.1"},
        "node_modules/@octokit/rest": {"version": "22.0.0", "dependencies": {PKG: "^18.0.0"}},
        "node_modules/eslint-plugin-octo": {
            "version": "1.0.0",
            "peerDependencies": {PKG: "^16.0.0 || ^17.0.0"},
        },
    }
)

# The two files of the codeql-action fix, in the shape they had before it.
API_CLIENT = """\
import * as core from "@actions/core";
import * as githubUtils from "@actions/github/lib/utils";
import { type Octokit } from "@octokit/core";
import { type Api } from "@octokit/plugin-rest-endpoint-methods";

/** The type of GitHub API client we use. */
export type ApiClient = Octokit & Api;

export function getApiClient(token: string): ApiClient {
  return new githubUtils.GitHub({ auth: token });
}
"""

# Imports both packages, but only as values that never meet.
HELPERS = """\
import { restEndpointMethods } from "@octokit/plugin-rest-endpoint-methods";
import { context } from "@actions/github";

export const plugins = [restEndpointMethods];
export const repo = () => context.repo;
"""


def _write(root: Path, rel: str, text: str) -> None:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def test_only_ranges_the_bump_leaves_behind_are_skew(tmp_path: Path) -> None:
    _write(tmp_path, "package-lock.json", LOCK)
    skews, lockfiles = find_skew(tmp_path, _bump())
    assert lockfiles == ["package-lock.json"]
    got = [(s.dependent, s.kind, s.spec, s.keeps) for s in skews]
    # peer first; the ^10.4.0 split predates the bump; @octokit/rest follows it
    assert got == [
        ("eslint-plugin-octo", "peer", "^16.0.0 || ^17.0.0", None),
        ("@actions/github", "dependency", "^17.0.0", "17.0.0"),
    ]
    assert skews[1].line is not None


def test_unknown_start_version_keeps_every_range_that_rejects_the_new_one(
    tmp_path: Path,
) -> None:
    _write(tmp_path, "package-lock.json", LOCK)
    skews, _ = find_skew(tmp_path, _bump(from_version=None))
    assert {s.spec for s in skews} == {"^16.0.0 || ^17.0.0", "^17.0.0", "^10.4.0"}


def test_lock_files_of_other_versions_and_python_bumps_are_ignored(tmp_path: Path) -> None:
    _write(tmp_path, "sample/package-lock.json", LOCK)
    assert find_skew(tmp_path, _bump("3.0.0", "4.0.0")) == ([], [])
    pypi = Bump(ecosystem=Ecosystem.PYPI, package="httpx", to_version="1.0.0", source="x")
    assert find_skew(tmp_path, pypi) == ([], [])


PNPM_PRE = """\
lockfileVersion: '9.0'
importers:
  .:
    dependencies:
      rest:
        specifier: ^17.0.0
        version: 17.0.0
packages:
  client@2.0.0:
    resolution: {integrity: sha512-x}
  rest@17.0.0:
    resolution: {integrity: sha512-z}
snapshots:
  client@2.0.0:
    dependencies:
      rest: 17.0.0
  rest@17.0.0: {}
"""


def test_resolved_only_versions_count_only_once_the_lock_holds_the_new_one(
    tmp_path: Path,
) -> None:
    bump = Bump(
        ecosystem=Ecosystem.NPM,
        package="rest",
        from_version="17.0.0",
        to_version="18.0.0",
        source="x",
    )
    # Before the bump everything shares 17.0.0; pnpm does not say client's range.
    _write(tmp_path, "pnpm-lock.yaml", PNPM_PRE)
    assert find_skew(tmp_path, bump)[0] == []
    post = PNPM_PRE.replace(
        "specifier: ^17.0.0\n        version: 17.0.0",
        "specifier: ^18.0.0\n        version: 18.0.0",
    ).replace(
        "  rest@17.0.0:\n    resolution",
        "  rest@18.0.0:\n    resolution: {}\n  rest@17.0.0:\n    resolution",
    )
    _write(tmp_path, "pnpm-lock.yaml", post)
    [skew] = find_skew(tmp_path, bump)[0]
    assert (skew.dependent, skew.declared, skew.keeps) == ("client", False, "17.0.0")
    assert "resolves rest to 17.0.0" in render_text(_report_for(bump, skew))


def _report_for(bump: Bump, skew: Skew) -> Report:
    return Report(source="t", repository_root="t", bumps=[BumpReport(bump=bump, skew=[skew])])


def test_types_that_cross_copies_become_a_possible_claim(tmp_path: Path) -> None:
    _write(tmp_path, "package-lock.json", LOCK)
    _write(tmp_path, "src/api-client.ts", API_CLIENT)
    _write(tmp_path, "src/helpers.ts", HELPERS)
    skews, _ = find_skew(tmp_path, _bump())
    usages = index_js_repository(tmp_path, [PKG]).usages
    dependents = index_js_repository(tmp_path, sorted({s.dependent for s in skews})).usages

    [result] = skew_results(skews, _bump(), usages, dependents)
    assert result.status == ClaimStatus.POSSIBLE
    assert result.claim.source == "lockfile"
    assert result.claim.id == "L1"
    lines = [(m.usage.path, m.usage.line) for m in result.matches]
    assert lines == [("src/api-client.ts", 4), ("src/api-client.ts", 7)]
    assert "type-only import" in result.matches[0].reason
    assert "uses the type Api" in result.matches[1].reason
    assert "imports @actions/github at line 2" in result.matches[0].reason
    github = next(s for s in skews if s.dependent == "@actions/github")
    assert github.claim == "L1"
    assert github.imported_at == ["src/api-client.ts:2", "src/helpers.ts:2"]


def test_value_imports_alone_are_listed_not_claimed(tmp_path: Path) -> None:
    _write(tmp_path, "package-lock.json", LOCK)
    _write(tmp_path, "src/helpers.ts", HELPERS)
    skews, _ = find_skew(tmp_path, _bump())
    usages = index_js_repository(tmp_path, [PKG]).usages
    dependents = index_js_repository(tmp_path, ["@actions/github"]).usages
    assert skew_results(skews, _bump(), usages, dependents) == []
    github = next(s for s in skews if s.dependent == "@actions/github")
    assert (github.claim, github.imported_at) == (None, ["src/helpers.ts:2"])


def test_instanceof_against_the_bumped_package_is_a_crossing(tmp_path: Path) -> None:
    _write(tmp_path, "package-lock.json", LOCK)
    _write(
        tmp_path,
        "src/errors.js",
        'import { RequestError } from "@octokit/plugin-rest-endpoint-methods";\n'
        'import { getOctokit } from "@actions/github";\n'
        "export const isRequestError = (e) => e instanceof RequestError;\n"
        "export const client = getOctokit;\n",
    )
    skews, _ = find_skew(tmp_path, _bump())
    usages = index_js_repository(tmp_path, [PKG]).usages
    dependents = index_js_repository(tmp_path, ["@actions/github"]).usages
    [result] = skew_results(skews, _bump(), usages, dependents)
    reasons = {m.usage.line: m.reason for m in result.matches}
    assert "instanceof check" in reasons[3]


def _check(tmp_path: Path) -> Report:
    bump = _bump()
    notes = ReleaseNotes.from_sections(
        PKG,
        [
            NotesSection(
                version="18.0.0",
                source="github-release",
                lines=["## 18.0.0", "- Add Actions cache-limit endpoints (#900)"],
            )
        ],
    )
    bump_report = check_bump(
        bump,
        target=Target(source="test", bumps=[bump]),
        code_root=tmp_path,
        chat=None,
        registry=None,  # type: ignore[arg-type]
        github=None,  # type: ignore[arg-type]
        settings=Settings(llm_cache="off"),
        notes=notes,
    )
    return Report(source="test", repository_root=str(tmp_path), bumps=[bump_report])


def test_check_reports_skew_and_the_peer_range_holds_review(tmp_path: Path) -> None:
    _write(tmp_path, "package-lock.json", LOCK)
    _write(tmp_path, "src/helpers.ts", HELPERS)
    report = _check(tmp_path)
    [bump] = report.bumps
    # no claim (values only), but the plugin's peer range keeps it from "no impact"
    # (as does the major whose notes list no break, ADR 0004)
    assert bump.results == []
    assert bump.review_causes == {"thin_notes": 1, "peer": 1}
    assert bump.verdict == "review"
    assert "1 installed package(s) declare a peer range the new version is outside" in (
        bump.review_reasons
    )
    text = render_text(report)
    assert "[lockfile] 2 installed package(s) declare a range on" in text
    assert "eslint-plugin-octo 1.0.0 declares peer" in text
    assert "; peer range: holds review" in text
    assert "imported at src/helpers.ts:2" in text


def test_check_renders_the_claim_everywhere(tmp_path: Path) -> None:
    _write(tmp_path, "package-lock.json", LOCK)
    _write(tmp_path, "src/api-client.ts", API_CLIENT)
    report = _check(tmp_path)
    [bump] = report.bumps
    [result] = bump.results
    assert result.claim.source == "lockfile"
    assert bump.verdict == "review"

    text = render_text(report)
    assert "1 version-skew finding(s) from the lock file" in text
    assert "[possible] L1 type_changed: @actions/github 8.0.1 declares dependency" in text
    assert "source: lock file package-lock.json:" in text
    assert "see L1" in text
    markdown = render_markdown(report)
    assert "lock file package-lock.json:" in markdown
    assert "Installed packages whose range on" in markdown
    annotations = render_annotations(report)
    assert annotations.startswith("::notice file=src/api-client.ts,line=4,")
    view = assessment(report)
    [skew] = [s for s in view["bumps"][0]["version_skew"] if s["claim"]]
    assert skew["dependent"] == "@actions/github"
    assert skew["keeps"] == "17.0.0"
    assert view["bumps"][0]["claims"][0]["source"] == "lockfile"


def test_lock_files_travel_with_the_code(tmp_path: Path) -> None:
    assert is_source("package-lock.json")
    assert is_source("apps/web/yarn.lock")
    assert not is_source("node_modules/x/package-lock.json")

    big = b"{" + b" " * (3 * 1024 * 1024) + b"}"
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as archive:
        for name, data in (("repo-abc/package-lock.json", big), ("repo-abc/big.js", big)):
            info = tarfile.TarInfo(name)
            info.size = len(data)
            archive.addfile(info, io.BytesIO(data))
    written = extract_source(buffer.getvalue(), tmp_path, (".js", "package-lock.json"))
    # a 3 MB lock file is kept; a 3 MB source file is still skipped
    assert written == 1
    assert (tmp_path / "package-lock.json").exists()
