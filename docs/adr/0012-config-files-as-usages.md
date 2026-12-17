# ADR 0012: Config files as usages (Python)

Status: accepted (maintenance, 2026-12-17)

## Context

The index has always meant "where the code imports and calls the package".
A large share of the bumps Dependabot and Renovate open are for packages
nobody imports: pytest plugins, ruff, mypy, black, isort, flake8, coverage,
pylint. They reach a project through its configuration:

- a rule the linter removed is still listed in `select` or `ignore`
  (`ANN101` in `[tool.ruff.lint]`);
- a setting is renamed or removed (`asyncio_mode` in
  `[tool.pytest.ini_options]`, an option in `[mypy]`);
- a flag in `addopts` no longer exists.

For such a bump the index found nothing, so every claim was "not found" and
a verified removal claim settled as **no impact**: the one answer the tool
must earn (ADR 0004). This is the "config files" roadmap item, Python side.

## Decision

1. **Read the files the tools read, line by line.** `pyproject.toml`,
   `setup.cfg`, `tox.ini`, and each tool's own file (`ruff.toml`,
   `.ruff.toml`, `pytest.ini`, `mypy.ini`, `.flake8`, `.coveragerc`,
   `.isort.cfg`, `pylintrc`), anywhere in the repository except virtualenvs,
   caches and build output, at most 200 files of at most 512 KB.
2. **Keep only the package's sections.** `[tool.<name>...]` and INI
   `[<name>]`, `[<name>:...]`, `[tool:<name>]`, `[mypy-<module>]`, where
   `<name>` is the package (canonicalised) or its import name, plus a few
   aliases (`hatchling` reads `[tool.hatch]`). Plugins of pytest, flake8,
   mypy, pylint and coverage read their host's section. A tool's own file
   belongs to it as a whole.
3. **Two kinds of `config` usage, at the line a person would edit:**
   a *setting* (`keywords` = its key) and a *value*: a name-like token in a
   string or INI value (`ANN101`, `E501`, `--strict-markers`, `auto`), whose
   symbol ends in the token. A string that is several plain words (a marker
   description, a log format) gives no values, so a word in a sentence never
   becomes a candidate.
4. **No parser of our own decides what a key is.** The scanner is line based
   (it must report lines), but a TOML key is kept only when `tomllib` finds
   the same key in the same table, so a key-looking line inside a multi-line
   string is never reported. A file that does not parse is counted as a
   parse error and skipped.
5. **Matching** (`match.py`): a setting matches a parameter claim by key
   (`-` and `_` are the same) or a symbol claim that names it; a value
   matches only a symbol claim that names it. Removals and renames are
   `direct`: the section belongs to the package, so there is none of the
   "which API lost this parameter" doubt that keeps parameter-only claims on
   calls at `symbol`. Other kinds are `possible` and go to the review step
   with the config file's lines as context. A changed default never matches
   a setting (the project sets the value explicitly). A claim that names
   nothing reviews the settings of a package the code never imports, rather
   than settling with no candidates.
6. **Snippets are redacted** like code windows: config files hold tokens
   (`env =` in pytest, URLs with credentials) more often than code does.

## Consequences

- A ruff bump that removes a rule listed in the project's config is
  "affected" at that line instead of "no impact" (tested end to end with a
  scripted model on a trimmed copy of home-assistant/supervisor's
  `pyproject.toml`).
- Candidate volume grows for tool bumps: supervisor's `pyproject.toml` gives
  123 ruff settings and values, 13 for pytest and its plugins, 9 for mypy.
  Only lines a claim names are matched, so this is reach, not noise, unless
  a claim names something generic.
- The labelled dataset cannot measure this. `upgrade-impact mine` keeps
  bumps whose package the code imports, so tool bumps that live only in
  config are not in it: on the dev split 3 of 61 PyPI bumps have a config
  section of the package (16 settings and values, all three labelled
  no-impact) and no labelled fix is in a config file. A dataset of
  config-only bumps is on the roadmap.
- Not covered: JavaScript and JSON configs (`tsconfig.json`, `package.json`
  tool keys, `.eslintrc*`, `jest.config.*` keys for a package not imported
  there), values in inline tables' keys, cross-package references in config
  (`plugins = ["pydantic.mypy"]` for a pydantic bump), and settings a new
  version *requires* (there is no line to point at).
