from __future__ import annotations

from pathlib import Path

import pytest

from upgrade_impact.entrypoints import _floor_blocks_require
from upgrade_impact.models import Bump, BumpReport, ClaimStatus, Ecosystem, Report
from upgrade_impact.render import render_annotations
from upgrade_impact.runtime import (
    Floor,
    Requirement,
    apply_runtime,
    check_requirement,
    declared_floor,
    project_floor,
    runtime_dismissals,
)
from upgrade_impact.runtime_pins import is_runtime_file, pinned_version, runtime_pins

from .test_runtime import NOTES, _runtime_result


def _write(root: Path, path: str, text: str) -> None:
    target = root / path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text, encoding="utf-8")


# The shape of expressjs/express's legacy.yml (MIT): Node 16 and 17 are still
# tested on every pull request although package.json declares ">= 18".
EXPRESS_LEGACY = """\
name: legacy
on:
  pull_request:
jobs:
  test:
    strategy:
      fail-fast: false
      matrix:
        os: [ubuntu-latest, windows-latest]
        node-version: [16, 17]
    runs-on: ${{ matrix.os }}
    steps:
      - uses: actions/checkout@v4
      - name: Setup Node.js ${{ matrix.node-version }}
        uses: actions/setup-node@v4
        with:
          node-version: ${{ matrix.node-version }}
      - run: npm install
      - run: npm test
"""

# The shape of pallets/flask's tests.yaml (BSD-3-Clause): versions in `include`.
FLASK_TESTS = """\
on: [push]
jobs:
  tests:
    strategy:
      matrix:
        include:
          - {python: '3.14'}
          - {python: '3.13'}
          - {python: '3.12'}
          - {python: '3.11'}
          - {name: PyPy, python: 'pypy-3.11', tox: pypy3.11}
    steps:
      - uses: actions/setup-python@v5
        with:
          python-version: ${{ matrix.python }}
      - run: pip install -U tox
      - run: tox run -e ${{ matrix.tox || format('py{0}', matrix.python) }}
"""


@pytest.mark.parametrize(
    ("text", "runtime", "expected"),
    [
        ("20", "node", (20,)),
        ("v20.11.1", "node", (20, 11, 1)),
        ("20.x", "node", (20,)),
        ("lts/iron", "node", (20,)),
        ("lts/*", "node", None),
        ("node", "node", None),
        ("'3.12'", "python", (3, 12)),
        ("3.10", "python", (3, 10)),  # not 3.1, as yaml.safe_load would give
        ("3.13-dev", "python", (3, 13)),
        ("3.14t", "python", (3, 14)),
        ("pypy-3.10", "python", (3, 10)),
        ("pypy3.9", "python", (3, 9)),
        ("python-3.11.4", "python", (3, 11, 4)),
        (">=3.9", "python", (3, 9)),
        ("3.x", "python", None),
        ("3", "python", None),
        ("system", "python", None),
        ("${{ matrix.python }}", "python", None),
    ],
)
def test_pinned_version(text: str, runtime: str, expected: tuple[int, ...] | None) -> None:
    assert pinned_version(text, runtime) == expected


def test_is_runtime_file() -> None:
    assert is_runtime_file(".nvmrc")
    assert is_runtime_file(".python-version")
    assert is_runtime_file("Dockerfile")
    assert is_runtime_file(".github/workflows/ci.yml")
    assert is_runtime_file(".github/workflows/tests.yaml")
    assert not is_runtime_file("docs/.nvmrc")
    assert not is_runtime_file(".github/dependabot.yml")
    assert not is_runtime_file(".github/workflows/scripts/x.yml")


def test_matrix_values_with_their_lines(tmp_path: Path) -> None:
    _write(tmp_path, ".github/workflows/legacy.yml", EXPRESS_LEGACY)
    floors = runtime_pins(tmp_path, "node")
    assert [(f.version, f.path, f.line, f.kind) for f in floors] == [
        ((16,), ".github/workflows/legacy.yml", 10, "ci"),
        ((17,), ".github/workflows/legacy.yml", 10, "ci"),
    ]
    assert runtime_pins(tmp_path, "python") == []


def test_matrix_include_entries(tmp_path: Path) -> None:
    _write(tmp_path, ".github/workflows/tests.yaml", FLASK_TESTS)
    floors = runtime_pins(tmp_path, "python")
    assert [f.version for f in floors] == [(3, 14), (3, 13), (3, 12), (3, 11), (3, 11)]
    assert [f.line for f in floors] == [7, 8, 9, 10, 11]


def test_env_scalars_block_lists_and_exclude(tmp_path: Path) -> None:
    _write(
        tmp_path,
        ".github/workflows/ci.yml",
        """\
env:
  PYTHON_VERSION: "3.10"
jobs:
  lint:
    steps:
      - uses: actions/setup-python@v5
        with:
          python-version: ${{ env.PYTHON_VERSION }}
      - run: uv sync
  test:
    strategy:
      matrix:
        py: ["3.9", "3.12"]
        os: [ubuntu-latest]
        exclude:
          - py: "3.9"
    steps:
      - uses: actions/setup-python@v5
        with:
          python-version: ${{ matrix.py }}
      - run: python -m pip install -e ".[test]"
  multi:
    steps:
      - uses: actions/setup-python@v5
        with:
          python-version: |
            3.11
            3.13
      - run: nox -s tests
  dynamic:
    strategy:
      matrix:
        py: ${{ fromJSON(needs.plan.outputs.versions) }}
    steps:
      - uses: astral-sh/setup-uv@v6
        with:
          python-version: ${{ matrix.py }}
""",
    )
    floors = runtime_pins(tmp_path, "python")
    assert [(f.version, f.line) for f in floors] == [
        ((3, 10), 2),
        ((3, 12), 13),
        ((3, 11), 27),
        ((3, 13), 28),
    ]


def test_pin_files_and_dockerfile(tmp_path: Path) -> None:
    _write(tmp_path, ".nvmrc", "v18.20.4\n")
    _write(tmp_path, ".tool-versions", "# tools\nnodejs 20.11.0\npython 3.12.1 3.11.7\n")
    _write(tmp_path, ".python-version", "3.12\n")
    _write(tmp_path, "runtime.txt", "python-3.11.4\n")
    _write(tmp_path, "docs/runtime.txt", "3.8\n")  # not the root: never read
    _write(
        tmp_path,
        "Dockerfile",
        "FROM --platform=linux/amd64 node:18-alpine AS build\nRUN npm ci\n"
        "FROM docker.io/library/python:3.11-slim\n",
    )
    node = runtime_pins(tmp_path, "node")
    assert [(f.version, f.path, f.line, f.kind) for f in node] == [
        ((18, 20, 4), ".nvmrc", 1, "pinned"),
        ((20, 11, 0), ".tool-versions", 2, "pinned"),
        ((18,), "Dockerfile", 1, "image"),
    ]
    python = runtime_pins(tmp_path, "python")
    assert [(f.version, f.path) for f in python] == [
        ((3, 12), ".python-version"),
        ((3, 12, 1), ".tool-versions"),
        ((3, 11, 7), ".tool-versions"),
        ((3, 11, 4), "runtime.txt"),
        ((3, 11), "Dockerfile"),
    ]
    assert node[2].spec == "node:18-alpine"


def test_netlify_runtime_txt_is_not_a_runtime(tmp_path: Path) -> None:
    """fastapi-pagination's runtime.txt says "3.8" for its Netlify docs build while
    pyproject.toml requires >=3.10: only Heroku's "python-3.x" form is read."""
    _write(tmp_path, "runtime.txt", "3.8\n")
    assert runtime_pins(tmp_path, "python") == []


# The shape of alphagov/govuk-frontend's sass.yaml and tests.yml (MIT): old Node
# versions that only run a globally installed Sass, or require.resolve the built
# package, never the project's dependencies.
GOVUK_COMPAT = """\
jobs:
  lib-sass:
    steps:
      - uses: actions/checkout@v4
      - uses: actions/setup-node@v4
        with:
          cache: npm
          node-version: 4 # Node.js 4 supported by Node Sass v3.4.0
      - run: |
          npm install -g node-sass@v3.4.0
          node-sass --version
  package:
    strategy:
      matrix:
        node-version: [12, 18, 20]
        include:
          - conditions: require
            node-version: 12.18
    steps:
      - uses: ./.github/workflows/actions/build
      - uses: actions/setup-node@v4
        with:
          node-version: ${{ matrix.node-version }}
      - run: node --eval "console.log(require.resolve('govuk-frontend'))"
  tests:
    steps:
      - uses: actions/setup-node@v4
        with:
          node-version-file: .nvmrc
      - run: npm ci
  lint:
    steps:
      - uses: actions/setup-node@v4
        with:
          node-version: 22
      - run: npm run lint
      - run: npx --yes prettier --check .
"""


def test_jobs_that_do_not_install_the_dependencies_do_not_count(tmp_path: Path) -> None:
    _write(tmp_path, ".github/workflows/ci.yml", GOVUK_COMPAT)
    assert runtime_pins(tmp_path, "node") == []
    with_install = GOVUK_COMPAT.replace("      - run: npm run lint\n", "      - run: npm ci\n")
    _write(tmp_path, ".github/workflows/ci.yml", with_install)
    assert [f.version for f in runtime_pins(tmp_path, "node")] == [(22,)]


@pytest.mark.parametrize(
    ("command", "runtime", "installs"),
    [
        ("npm ci", "node", True),
        ("npm install --no-audit", "node", True),
        ("npm i", "node", True),
        ("npm install -g sass@1", "node", False),
        ("npm install --global npm@10", "node", False),
        ("yarn", "node", True),
        ("yarn install --immutable", "node", True),
        ("yarn test", "node", False),
        ("pnpm install --frozen-lockfile", "node", True),
        ("bun install", "node", True),
        ("npx playwright install", "node", False),
        ("uv sync --all-extras", "python", True),
        ("pip install -e .[test]", "python", True),
        ("python -m pip install -r requirements.txt", "python", True),
        ("pip install .", "python", True),
        ("pip install twine build", "python", False),
        ("poetry install --with dev", "python", True),
        ("tox -e py", "python", True),
        ("hatch run test", "python", True),
        ("echo pip install", "python", False),
    ],
)
def test_install_commands(command: str, runtime: str, installs: bool) -> None:
    import yaml

    from upgrade_impact.runtime_pins import _installs

    steps = yaml.compose(f"- run: {json_quote(command)}\n", Loader=yaml.SafeLoader)
    assert isinstance(steps, yaml.SequenceNode)
    assert _installs(steps, runtime) is installs


def json_quote(text: str) -> str:
    import json

    return json.dumps(text)


def test_broken_or_odd_workflows_are_skipped(tmp_path: Path) -> None:
    _write(tmp_path, ".github/workflows/bad.yml", "jobs: [unclosed\n")
    _write(tmp_path, ".github/workflows/list.yml", "- just a list\n")
    _write(tmp_path, ".github/workflows/nojobs.yml", "on: push\n")
    _write(tmp_path, ".github/workflows/steps.yml", "jobs:\n  a:\n    steps: oops\n")
    assert runtime_pins(tmp_path, "node") == []


# -- the floor the check uses --------------------------------------------------------


def test_ci_below_the_declared_floor_is_what_counts(tmp_path: Path) -> None:
    _write(tmp_path, "package.json", '{\n  "engines": {"node": ">= 18"}\n}\n')
    _write(tmp_path, ".github/workflows/legacy.yml", EXPRESS_LEGACY)
    floor = project_floor(tmp_path, Ecosystem.NPM)
    assert floor is not None
    assert (floor.version, floor.kind, floor.path, floor.line) == (
        (16,),
        "ci",
        ".github/workflows/legacy.yml",
        10,
    )
    check = check_requirement(Requirement("node", above=(16,)), floor)
    assert check.satisfied is False
    assert check.reason == (
        "your CI (.github/workflows/legacy.yml) still tests node 16; "
        "the new version needs node > 16"
    )
    assert check.kind == "ci"
    assert "package.json:2 (declared: >= 18)" in check.checked
    # The declared floor alone would have settled it.
    declared = declared_floor(tmp_path, Ecosystem.NPM)
    assert check_requirement(Requirement("node", above=(16,)), declared).satisfied is True


def test_the_manifest_is_cited_when_ci_agrees(tmp_path: Path) -> None:
    _write(tmp_path, "pyproject.toml", '[project]\nrequires-python = ">=3.11"\n')
    _write(tmp_path, ".github/workflows/tests.yaml", FLASK_TESTS)
    floor = project_floor(tmp_path, Ecosystem.PYPI)
    assert floor is not None
    assert (floor.kind, floor.path) == ("declared", "pyproject.toml")  # a tie goes to it
    check = check_requirement(Requirement("python", above=(3, 10)), floor)
    assert check.satisfied is True
    assert check.reason == (
        "your pyproject.toml requires python >=3.11, which already meets python > 3.10; "
        "so does every other version named in .github/workflows/tests.yaml"
    )
    assert len(check.checked) == 6


def test_a_release_line_meets_a_minor_requirement(tmp_path: Path) -> None:
    """CI's `node-version: 22` installs the newest 22.x, so it is not 22.0.0."""
    _write(tmp_path, "package.json", '{"engines": {"node": ">=22.12.0"}}')
    _write(
        tmp_path,
        ".github/workflows/test.yml",
        "jobs:\n  t:\n    strategy:\n      matrix:\n        node: [22.x, 24.x]\n"
        "    steps:\n      - uses: actions/setup-node@v4\n        with:\n"
        "          node-version: ${{ matrix.node }}\n      - run: npm ci\n",
    )
    floor = project_floor(tmp_path, Ecosystem.NPM)
    assert floor is not None
    assert floor.kind == "declared"
    assert check_requirement(Requirement("node", at_least=(22, 12)), floor).satisfied is True
    ci_only = runtime_pins(tmp_path, "node")[0]
    assert check_requirement(Requirement("node", at_least=(22, 12)), ci_only).satisfied
    assert not check_requirement(Requirement("node", above=(22,)), ci_only).satisfied


def test_pins_give_a_floor_when_nothing_is_declared(tmp_path: Path) -> None:
    _write(tmp_path, "package.json", '{"name": "app"}')
    _write(tmp_path, ".nvmrc", "22\n")
    floor = project_floor(tmp_path, Ecosystem.NPM)
    assert floor is not None
    check = check_requirement(Requirement("node", above=(18,)), floor)
    assert check.satisfied is True
    assert check.reason == (
        "the project declares no node version, but your .nvmrc pins node 22, "
        "which already meets node > 18"
    )
    assert project_floor(tmp_path, Ecosystem.PYPI) is None


@pytest.mark.parametrize(
    "requirement",
    [
        Requirement("node", above=(16,)),
        Requirement("node", above=(18,)),
        Requirement("node", at_least=(20,)),
        Requirement("node", at_least=(20, 19)),
        Requirement("node", at_least=(22, 12)),
    ],
)
@pytest.mark.parametrize("declared", [">=16", ">= 18", ">=20.9.0", ">=22.12.0", "^20.19 || >=22"])
@pytest.mark.parametrize("pins", [["16"], ["18.x"], ["20", "22"], ["lts/jod"], ["22.12.0"], []])
def test_never_more_lenient_than_the_declared_floor(
    tmp_path: Path, requirement: Requirement, declared: str, pins: list[str]
) -> None:
    """With a declared floor, extra places can only turn "meets" into "does not"."""
    _write(tmp_path, "package.json", '{"engines": {"node": "%s"}}' % declared)  # noqa: UP031
    if pins:
        _write(
            tmp_path,
            ".github/workflows/ci.yml",
            "jobs:\n  t:\n    strategy:\n      matrix:\n"
            f"        node: [{', '.join(pins)}]\n"
            "    steps:\n      - with:\n          node-version: ${{ matrix.node }}\n"
            "      - run: pnpm install --frozen-lockfile\n",
        )
    alone = check_requirement(requirement, declared_floor(tmp_path, Ecosystem.NPM))
    combined = check_requirement(requirement, project_floor(tmp_path, Ecosystem.NPM))
    if combined.satisfied:
        assert alone.satisfied


# -- through the report --------------------------------------------------------------


def test_apply_runtime_keeps_review_for_a_ci_runtime(tmp_path: Path) -> None:
    """eventsource 4.0.0 drops Node 18; a project declaring >=20 that still tests 18."""
    _write(tmp_path, "package.json", '{"engines": {"node": ">=20"}}')
    _write(
        tmp_path,
        ".github/workflows/ci.yml",
        "jobs:\n  t:\n    steps:\n      - uses: actions/setup-node@v4\n        with:\n"
        "          node-version: 18\n      - run: yarn --frozen-lockfile\n",
    )
    floor = project_floor(tmp_path, Ecosystem.NPM)
    result = _runtime_result()
    apply_runtime([result], NOTES, floor, Ecosystem.NPM)
    assert result.status == ClaimStatus.NEEDS_REVIEW
    assert result.runtime is not None
    assert (result.runtime.path, result.runtime.line) == (".github/workflows/ci.yml", 6)
    assert runtime_dismissals(NOTES, [2], floor, Ecosystem.NPM) == []
    # Without the workflow the manifest settles it, as before.
    (tmp_path / ".github/workflows/ci.yml").unlink()
    result = _runtime_result()
    apply_runtime([result], NOTES, project_floor(tmp_path, Ecosystem.NPM), Ecosystem.NPM)
    assert result.status == ClaimStatus.NOT_FOUND


def test_annotation_on_the_line_naming_the_dropped_runtime(tmp_path: Path) -> None:
    _write(tmp_path, ".nvmrc", "18\n")
    result = _runtime_result()
    apply_runtime([result], NOTES, project_floor(tmp_path, Ecosystem.NPM), Ecosystem.NPM)
    bump = Bump(
        ecosystem=Ecosystem.NPM,
        package="eventsource",
        from_version="3.0.7",
        to_version="4.0.0",
        source="t",
    )
    report = Report(
        source="s", repository_root="/r", bumps=[BumpReport(bump=bump, results=[result])]
    )
    out = render_annotations(report)
    assert "::notice file=.nvmrc,line=1,title=eventsource 4.0.0%3A needs node > 18::" in out
    assert "your .nvmrc still pins node 18" in out


def test_require_of_esm_reads_a_ci_version_as_a_release_line() -> None:
    # setup-node's "20" installs the newest 20.x, which can require() an ES module...
    assert not _floor_blocks_require(Floor("node", (20,), "20", "ci.yml", 3, kind="ci"))
    # ...while a manifest's ">=20" allows 20.0.0, which cannot.
    assert _floor_blocks_require(Floor("node", (20,), ">=20", "package.json", 3))
    assert _floor_blocks_require(Floor("node", (18,), "18", "ci.yml", 3, kind="ci"))
    assert _floor_blocks_require(Floor("node", (21,), "21", ".nvmrc", 1, kind="pinned"))
    assert not _floor_blocks_require(Floor("node", (22,), "22", ".nvmrc", 1, kind="pinned"))
    ci = Floor("node", (18,), "18", ".github/workflows/ci.yml", 9, kind="ci")
    assert ci.says() == "tests node 18 in CI (.github/workflows/ci.yml)"
