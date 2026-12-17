"""Config-file usages: the settings and values of the bumped package's sections."""

from __future__ import annotations

import json
import textwrap
from pathlib import Path
from typing import Any

import pytest

from upgrade_impact.config import Settings
from upgrade_impact.index.pyconfig import index_config, section_tools
from upgrade_impact.match import match_claims
from upgrade_impact.models import (
    Bump,
    Claim,
    ClaimKind,
    ClaimStatus,
    Ecosystem,
    Evidence,
    MatchStrength,
    NotesSection,
    ReleaseNotes,
    Report,
    UsageKind,
)
from upgrade_impact.pipeline import Target, check_bump
from upgrade_impact.providers.fake import ScriptedChat
from upgrade_impact.render import render_text

# Trimmed from home-assistant/supervisor's pyproject.toml (Apache-2.0), plus a
# multi-line string whose content looks like a key.
PYPROJECT = textwrap.dedent(
    '''\
    [project]
    name = "supervisor"
    description = """
    select = ["not", "a", "setting"]
    """

    [tool.mypy]
    warn_unused_ignores = true
    disable_error_code = ["import-not-found", "import-untyped"]

    [tool.pytest.ini_options]
    testpaths = ["tests"]
    log_format = "%(asctime)s.%(msecs)03d %(levelname)-8s %(name)s %(message)s"
    asyncio_mode = "auto"
    addopts = "-ra --strict-markers --cov=supervisor"
    markers = [
        "no_mock_init_websession: disable the autouse mock of init_websession",
    ]

    [tool.ruff.lint]
    select = [
        "B002",    # Python does not support the unary prefix increment
        "ANN101",
        "UP",
    ]
    ignore = ["E501"]

    [tool.ruff.lint.per-file-ignores]
    "tests/*" = ["D"]
    '''
)

SETUP_CFG = textwrap.dedent(
    """\
    [metadata]
    name = demo

    [tool:pytest]
    addopts = -p no:cacheprovider
    filterwarnings =
        error
        ignore::DeprecationWarning

    [flake8]
    extend-ignore = E203, W503
    max-line-length = 100

    [coverage:run]
    branch = True

    [mypy-requests.*]
    ignore_missing_imports = True
    """
)


@pytest.fixture
def project(tmp_path: Path) -> Path:
    (tmp_path / "pyproject.toml").write_text(PYPROJECT)
    (tmp_path / "setup.cfg").write_text(SETUP_CFG)
    (tmp_path / "ruff.toml").write_text('[lint]\nextend-select = ["PT004"]\n')
    (tmp_path / ".venv").mkdir()
    (tmp_path / ".venv" / "pyproject.toml").write_text('[tool.ruff]\nselect = ["X1"]\n')
    return tmp_path


def _found(root: Path, package: str) -> list[tuple[str, int, str, list[str]]]:
    index = index_config(root, package, [package.replace("-", "_")])
    assert index.parse_errors == 0
    assert all(u.kind == UsageKind.CONFIG for u in index.usages)
    return [(u.path, u.line, u.symbol, u.keywords) for u in index.usages]


@pytest.mark.parametrize(
    ("package", "tools"),
    [
        ("ruff", {"ruff"}),
        ("pytest-asyncio", {"pytest-asyncio", "pytest"}),
        ("flake8-bugbear", {"flake8-bugbear", "flake8"}),
        ("hatchling", {"hatchling", "hatch"}),
        ("setuptools_scm", {"setuptools-scm"}),
    ],
)
def test_sections_a_package_reads(package: str, tools: set[str]) -> None:
    assert section_tools(package, [package.replace("-", "_")]) == tools


def test_ruff_settings_and_rule_codes_at_their_lines(project: Path) -> None:
    found = _found(project, "ruff")
    assert ("pyproject.toml", 21, "ruff.lint.select", ["select"]) in found
    assert ("pyproject.toml", 23, "ruff.lint.select.ANN101", []) in found
    assert ("pyproject.toml", 26, "ruff.lint.ignore.E501", []) in found
    assert ("pyproject.toml", 29, "ruff.lint.per-file-ignores.tests/*.D", []) in found
    # Its own file belongs to it as a whole; a virtualenv is skipped.
    assert ("ruff.toml", 2, "ruff.lint.extend-select.PT004", []) in found
    assert not [f for f in found if f[0].startswith(".venv")]
    # The multi-line description in [project] is not a setting.
    assert not [f for f in found if f[1] in (3, 4)]


def test_a_pytest_plugin_reads_the_pytest_sections(project: Path) -> None:
    found = _found(project, "pytest-asyncio")
    keys = {(path, line, kw[0]) for path, line, _, kw in found if kw}
    assert ("pyproject.toml", 14, "asyncio_mode") in keys
    assert ("setup.cfg", 5, "addopts") in keys
    values = {symbol.rsplit(".", 1)[-1] for _, _, symbol, kw in found if not kw}
    # Flags split from addopts (``--cov=x`` is ``--cov``), single values, INI
    # continuation lines; never the words of a log format or a marker description.
    assert {"-ra", "--strict-markers", "--cov", "auto", "-p", "no:cacheprovider"} <= values
    assert {"error", "ignore::DeprecationWarning"} <= values
    assert not values & {"asctime", "disable", "autouse", "message"}
    # Not ruff's or mypy's sections.
    assert not [f for f in found if "ruff" in f[2] or "mypy" in f[2]]


def test_ini_sections_by_tool(project: Path) -> None:
    flake8 = _found(project, "flake8")
    assert ("setup.cfg", 11, "flake8.extend-ignore.W503", []) in flake8
    assert ("setup.cfg", 12, "flake8.max-line-length", ["max-line-length"]) in flake8
    assert ("setup.cfg", 15, "coverage.run.branch", ["branch"]) in _found(project, "coverage")
    mypy = _found(project, "mypy")
    assert (
        "setup.cfg",
        18,
        "mypy-requests.*.ignore_missing_imports",
        ["ignore_missing_imports"],
    ) in mypy
    assert ("pyproject.toml", 9, "mypy.disable_error_code.import-untyped", []) in mypy
    assert ("setup.cfg", 2, "metadata.name", ["name"]) in _found(project, "setuptools")
    # A library nobody configures has no config usages.
    assert _found(project, "httpx") == []


def test_a_broken_toml_file_is_counted_not_fatal(tmp_path: Path) -> None:
    (tmp_path / "pyproject.toml").write_text("[tool.ruff\nselect = [")
    index = index_config(tmp_path, "ruff", ["ruff"])
    assert index.usages == []
    assert index.parse_errors == 1


def test_snippets_are_redacted(tmp_path: Path) -> None:
    (tmp_path / "pytest.ini").write_text(
        "[pytest]\nenv =\n    GITHUB_TOKEN=ghp_abcdefghijklmnopqrstuvwxyz0123456789\n"
    )
    index = index_config(tmp_path, "pytest-env", ["pytest_env"])
    assert index.usages
    assert all("ghp_" not in u.snippet for u in index.usages)


def _claim(kind: ClaimKind, symbols: list[str] = [], parameters: list[str] = []) -> Claim:  # noqa: B006
    return Claim(
        id="C1",
        kind=kind,
        summary="s",
        symbols=symbols,
        parameters=parameters,
        evidence=[Evidence(line=1, quote="q", verified=True)],
        verified=True,
    )


def _match(project: Path, package: str, claim: Claim) -> tuple[ClaimStatus, set[tuple[str, int]]]:
    usages = index_config(project, package, [package.replace("-", "_")]).usages
    (result,) = match_claims([claim], usages, [package.replace("-", "_")])
    places = {(m.usage.path, m.usage.line) for m in result.matches}
    if result.status == ClaimStatus.AFFECTED:
        assert all(m.strength == MatchStrength.DIRECT for m in result.matches)
    return result.status, places


def test_a_removed_rule_matches_every_list_that_names_it(project: Path) -> None:
    status, places = _match(project, "ruff", _claim(ClaimKind.REMOVED, symbols=["ANN101", "PT004"]))
    assert status == ClaimStatus.AFFECTED
    assert places == {("pyproject.toml", 23), ("ruff.toml", 2)}


def test_a_renamed_option_matches_the_line_that_sets_it(project: Path) -> None:
    claim = _claim(ClaimKind.RENAMED, parameters=["asyncio-mode"])  # '-' and '_' are one
    status, places = _match(project, "pytest-asyncio", claim)
    assert (status, places) == (ClaimStatus.AFFECTED, {("pyproject.toml", 14)})
    # A behaviour change of the setting is possible, not affected.
    behaviour = _claim(ClaimKind.BEHAVIOR_CHANGED, symbols=["asyncio_mode"])
    assert _match(project, "pytest-asyncio", behaviour) == (
        ClaimStatus.POSSIBLE,
        {("pyproject.toml", 14)},
    )


def test_settings_do_not_match_unrelated_claims(project: Path) -> None:
    # A changed default does not reach a project that sets the option explicitly.
    default = _claim(ClaimKind.DEFAULT_CHANGED, parameters=["asyncio_mode"])
    assert _match(project, "pytest-asyncio", default)[0] == ClaimStatus.NOT_FOUND
    # An API claim never matches a setting with the same name as its parameter.
    api = _claim(ClaimKind.REMOVED, symbols=["pytest_asyncio.fixture"], parameters=["scope"])
    assert _match(project, "pytest-asyncio", api)[0] == ClaimStatus.NOT_FOUND
    # A parameter claim does not match values.
    param = _claim(ClaimKind.REMOVED, parameters=["ANN101"])
    assert _match(project, "ruff", param)[0] == ClaimStatus.NOT_FOUND


def test_a_claim_naming_nothing_reviews_the_settings_of_an_unimported_tool(
    project: Path,
) -> None:
    status, places = _match(project, "flake8", _claim(ClaimKind.OTHER))
    assert status == ClaimStatus.NEEDS_REVIEW
    assert places == {("setup.cfg", 11), ("setup.cfg", 12)}


def test_a_removed_rule_makes_a_ruff_bump_affected_end_to_end(project: Path) -> None:
    """Before config usages, a ruff bump in a project that never imports ruff had no
    usages, and a verified removal claim settled as "no impact"."""
    notes = ReleaseNotes.from_sections(
        "ruff",
        [
            NotesSection(
                version="0.8.0",
                source="github-release",
                lines=[
                    "### Removed rules",
                    "The following deprecated rules have been removed:",
                    "- `missing-type-self` (`ANN101`)",
                    "- `missing-type-cls` (`ANN102`)",
                ],
            )
        ],
    )
    claim: dict[str, Any] = {
        "evidence": [
            {"line": 3, "quote": "`missing-type-self` (`ANN101`)"},
            {"line": 4, "quote": "`missing-type-cls` (`ANN102`)"},
        ],
        "summary": "Rules ANN101 and ANN102 were removed",
        "kind": "removed",
        "symbols": ["ANN101", "ANN102"],
        "parameters": [],
    }
    reply = json.dumps({"breaking_lines": [2, 3, 4], "claims": [claim]})
    bump = Bump(
        ecosystem=Ecosystem.PYPI,
        package="ruff",
        from_version="0.7.4",
        to_version="0.8.0",
        source="title",
    )
    report = check_bump(
        bump,
        target=Target(source="test", bumps=[bump]),
        code_root=project,
        chat=ScriptedChat([reply]),
        registry=None,  # type: ignore[arg-type]
        github=None,  # type: ignore[arg-type]
        settings=Settings(llm_cache="off", recheck="off"),
        notes=notes,
    )
    assert report.verdict == "affected"
    assert report.index.config_files == 2
    assert report.index.config_usages > 0
    (result,) = [r for r in report.results if r.status == ClaimStatus.AFFECTED]
    assert {(m.usage.path, m.usage.line) for m in result.matches} == {("pyproject.toml", 23)}
    text = render_text(Report(source="test", repository_root=".", bumps=[report]))
    assert "pyproject.toml:23" in text
    assert "config file(s)" in text
