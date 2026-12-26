"""Where else a project says which runtime it runs on: pin files, images and CI.

A manifest's ``engines.node`` or ``requires-python`` is what a project
*declares*. Three other places say what it actually *runs* and *tests* on, and
they are often the only ones an application has:

- version files: ``.nvmrc``, ``.node-version``, ``.python-version``,
  ``.tool-versions`` (asdf / mise) and ``runtime.txt``;
- the root ``Dockerfile``'s ``FROM node:<tag>`` / ``FROM python:<tag>``;
- GitHub Actions workflows: every ``node-version`` / ``python-version`` a step
  is given, with ``${{ matrix.* }}`` and ``${{ env.* }}`` resolved against the
  job's matrix (``include`` and ``exclude`` too) and the workflow's ``env``.
  Only jobs that install the project's dependencies count (``npm ci``, ``pnpm
  install``, ``uv sync``, ``pip install -e .``, ``tox`` ...): a job that sets up
  Node 4 to try ``npm install -g node-sass@3`` against the stylesheets, or
  Node 12 to ``require.resolve`` the built package, never runs the bumped
  dependency on that Node.

Each version found becomes a :class:`~upgrade_impact.runtime.Floor` that cites
its file and line. Values are read from the YAML node tree, not the loaded
data, so ``3.10`` stays 3.10 (``yaml.safe_load`` reads it as the float 3.1)
and every value keeps its line number. Anything that is not a plain version
(``lts/*``, ``3.x``, ``${{ fromJSON(...) }}``, ``system``) is skipped rather
than guessed. Nothing here runs code or follows a path outside the root.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from pathlib import Path

import yaml

from upgrade_impact.runtime import Floor, spec_floor

PIN_FILES = (".nvmrc", ".node-version", ".python-version", ".tool-versions", "runtime.txt")
DOCKERFILE = "Dockerfile"
WORKFLOWS_DIR = ".github/workflows"
MAX_WORKFLOW_BYTES = 512 * 1024
MAX_WORKFLOWS = 100

# Node's LTS code names, as nvm and setup-node accept them (``lts/hydrogen``).
LTS_NAMES = {
    "argon": 4,
    "boron": 6,
    "carbon": 8,
    "dubnium": 10,
    "erbium": 12,
    "fermium": 14,
    "gallium": 16,
    "hydrogen": 18,
    "iron": 20,
    "jod": 22,
    "krypton": 24,
}
_INPUT_KEY = {"node": "node-version", "python": "python-version"}
_TOOL_NAMES = {"node": ("nodejs", "node"), "python": ("python",)}
# A ``run:`` line that installs the project's dependencies. Global installs
# (``npm install -g sass``) and single tools (``pip install twine``) do not.
_INSTALLS = {
    "node": re.compile(
        r"(?:^|[\s;&|(])(?:npm\s+(?:ci|install|i|it|install-test)(?![^\n]*\s(?:-g|--global)\b)"
        r"|yarn(?:\s+install)?(?:\s+--(?:frozen-lockfile|immutable)\S*)*\s*(?:$|[;&|)])"
        r"|pnpm\s+(?:install|i)\b|bun\s+install\b)",
        re.M,
    ),
    "python": re.compile(
        r"(?:^|[\s;&|(])(?:uv\s+(?:sync|run)\b|poetry\s+install\b|pdm\s+(?:install|sync)\b"
        r"|pipenv\s+(?:install|sync)\b|tox\b|nox\b|hatch\s+(?:run|test|env)\b"
        r"|(?:uv\s+)?pip3?\s+install(?=\s)[^\n]*?(?:-r\s|--requirement|-e\s|--editable"
        r"|\s\.(?:\s|$|\[)|\s\.\[|requirements|dist/|\.whl))",
        re.M,
    ),
}
_INSTALLER_ACTIONS = {"node": ("bahmutov/npm-install",), "python": ()}
_EXPRESSION = re.compile(r"^\$\{\{\s*(matrix|env)\.([\w-]+)\s*\}\}$")
_IMAGE = re.compile(
    r"^\s*FROM\s+(?:--platform=\S+\s+)?(?:(?:docker\.io|index\.docker\.io)/)?(?:library/)?"
    r"(node|python):([\w.-]+)",
    re.I,
)


def is_runtime_file(path: str) -> bool:
    """Files this module reads, as repository-relative POSIX paths (for downloads
    and dataset snapshots)."""
    if path in PIN_FILES or path == DOCKERFILE:
        return True
    head, _, name = path.rpartition("/")
    return head == WORKFLOWS_DIR and name.endswith((".yml", ".yaml"))


def pinned_version(text: str, runtime: str) -> tuple[int, ...] | None:
    """A runtime version as a pin, image tag or CI input writes it.

    ``20`` / ``v20.11.1`` / ``20.x`` / ``lts/iron`` -> node 20 (and 20.11.1);
    ``3.12`` / ``3.13-dev`` / ``pypy3.10`` / ``python-3.11.4`` / ``>=3.9`` ->
    python 3.12, 3.13, 3.10, 3.11.4, 3.9. A Python version needs its minor
    number (``3`` or ``3.x`` says nothing about 3.8 against 3.9).
    """
    value = text.strip().strip("\"'").strip().lower()
    if not value:
        return None
    if runtime == "node":
        lts = re.fullmatch(r"lts/([a-z]+)", value)
        if lts:
            major = LTS_NAMES.get(lts.group(1))
            return (major,) if major is not None else None
        value = value.removeprefix("node-").removeprefix("v")
    else:
        value = re.sub(r"^(?:python-|cpython-|pypy-?|graalpy-?)", "", value)
        value = re.sub(r"^pypy(?=\d)", "", value)
    if value[:1] in "<>=~^":
        version = spec_floor(value)
    else:
        match = re.match(r"^(\d+)((?:\.\d+){0,2})(?![\d])", value)
        version = None
        if match:
            version = tuple(int(n) for n in (match.group(1) + match.group(2)).split("."))
    if version is None:
        return None
    if runtime == "python":
        return version if len(version) >= 2 and version[0] in (2, 3) else None
    return version if 0 < version[0] <= 60 else None


def _read(path: Path, limit: int = MAX_WORKFLOW_BYTES) -> str | None:
    try:
        if not path.is_file() or path.stat().st_size > limit:
            return None
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None


# -- pin files and the image ------------------------------------------------------


def _pin_floors(root: Path, runtime: str) -> Iterator[Floor]:
    wanted: tuple[str, ...]
    if runtime == "node":
        wanted = (".nvmrc", ".node-version", ".tool-versions")
    else:
        # runtime.txt in Heroku's form only ("python-3.12.4"): a bare "3.8" there
        # is Netlify's docs-build pin, not where the code runs.
        wanted = (".python-version", ".tool-versions", "runtime.txt")
    for name in wanted:
        text = _read(root / name, limit=64 * 1024)
        if text is None:
            continue
        for number, raw in enumerate(text.splitlines(), start=1):
            line = raw.split("#", 1)[0].strip()
            if not line:
                continue
            values = [line]
            if name == "runtime.txt" and not line.lower().startswith("python-"):
                continue
            if name == ".tool-versions":
                tool, *values = line.split()
                if tool.lower() not in _TOOL_NAMES[runtime]:
                    continue
            for value in values:
                version = pinned_version(value, runtime)
                if version is not None:
                    yield Floor(runtime, version, value, name, number, kind="pinned")


def _image_floors(root: Path, runtime: str) -> Iterator[Floor]:
    text = _read(root / DOCKERFILE, limit=256 * 1024)
    if text is None:
        return
    for number, line in enumerate(text.splitlines(), start=1):
        match = _IMAGE.match(line)
        if not match or match.group(1).lower() != runtime:
            continue
        version = pinned_version(match.group(2), runtime)
        if version is not None:
            image = f"{match.group(1).lower()}:{match.group(2)}"
            yield Floor(runtime, version, image, DOCKERFILE, number, kind="image")


# -- GitHub Actions -----------------------------------------------------------------


def _get(node: yaml.Node | None, key: str) -> yaml.Node | None:
    if not isinstance(node, yaml.MappingNode):
        return None
    for k, v in node.value:
        if isinstance(k, yaml.ScalarNode) and k.value == key:
            found: yaml.Node = v
            return found
    return None


def _scalars(node: yaml.Node | None) -> list[yaml.ScalarNode]:
    """A scalar, or the scalars of a flat sequence."""
    if isinstance(node, yaml.ScalarNode):
        return [node]
    if isinstance(node, yaml.SequenceNode):
        return [item for item in node.value if isinstance(item, yaml.ScalarNode)]
    return []


def _matrix_values(matrix: yaml.Node | None, key: str) -> list[yaml.ScalarNode]:
    """The values ``matrix.<key>`` takes: the key's list plus ``include`` entries,
    minus values an ``exclude`` entry removes on its own (``- node: 16``)."""
    values = list(_scalars(_get(matrix, key)))
    include = _get(matrix, "include")
    if isinstance(include, yaml.SequenceNode):
        for entry in include.value:
            values.extend(_scalars(_get(entry, key)))
    exclude = _get(matrix, "exclude")
    if isinstance(exclude, yaml.SequenceNode):
        removed: set[str] = set()
        for entry in exclude.value:
            if isinstance(entry, yaml.MappingNode) and len(entry.value) == 1:
                removed.update(s.value for s in _scalars(_get(entry, key)))
        values = [v for v in values if v.value not in removed]
    return values


def _resolve(
    value: yaml.ScalarNode, matrix: yaml.Node | None, envs: list[yaml.Node | None]
) -> list[yaml.ScalarNode]:
    """The literal values behind a ``with:`` input (one level of indirection)."""
    expression = _EXPRESSION.match(value.value.strip())
    if expression is None:
        if "${{" in value.value:
            return []  # an expression we do not evaluate
        return [value]
    scope, name = expression.groups()
    if scope == "matrix":
        found = _matrix_values(matrix, name)
    else:
        found = next((s for env in envs if (s := _scalars(_get(env, name)))), [])
    return [s for s in found if "${{" not in s.value]


def _installs(steps: yaml.SequenceNode, runtime: str) -> bool:
    """Whether a job's steps install the project's dependencies."""
    for step in steps.value:
        run = _get(step, "run")
        if isinstance(run, yaml.ScalarNode) and _INSTALLS[runtime].search(run.value):
            return True
        uses = _get(step, "uses")
        if isinstance(uses, yaml.ScalarNode) and uses.value.startswith(_INSTALLER_ACTIONS[runtime]):
            return True
    return False


def _workflow_floors(root: Path, workflow: Path, runtime: str) -> Iterator[Floor]:
    text = _read(workflow)
    if text is None:
        return
    try:
        document = yaml.compose(text, Loader=yaml.SafeLoader)
    except yaml.YAMLError:
        return
    jobs = _get(document, "jobs")
    if not isinstance(jobs, yaml.MappingNode):
        return
    relative = workflow.relative_to(root).as_posix()
    input_key = _INPUT_KEY[runtime]
    workflow_env = _get(document, "env")
    for _, job in jobs.value:
        matrix = _get(_get(job, "strategy"), "matrix")
        envs = [_get(job, "env"), workflow_env]
        steps = _get(job, "steps")
        if not isinstance(steps, yaml.SequenceNode) or not _installs(steps, runtime):
            continue
        for step in steps.value:
            given = _get(_get(step, "with"), input_key)
            if not isinstance(given, yaml.ScalarNode):
                continue
            for literal in _resolve(given, matrix, [_get(step, "env"), *envs]):
                # setup-python and setup-node accept several versions, one per line.
                for offset, part in enumerate(literal.value.splitlines()):
                    version = pinned_version(part, runtime)
                    if version is None:
                        continue
                    line = literal.start_mark.line + 1
                    if literal.style in ("|", ">"):
                        line += 1 + offset
                    yield Floor(runtime, version, part.strip(), relative, line, kind="ci")


def _workflow_files(root: Path) -> list[Path]:
    directory = root / WORKFLOWS_DIR
    try:
        if not directory.is_dir():
            return []
        files = [p for p in directory.iterdir() if p.suffix in (".yml", ".yaml") and p.is_file()]
    except OSError:
        return []
    return sorted(files)[:MAX_WORKFLOWS]


def runtime_pins(root: Path, runtime: str) -> list[Floor]:
    """Every pinned, image and CI runtime version in the project at ``root``, in
    file order (pins, then the Dockerfile, then workflows by name)."""
    floors = [*_pin_floors(root, runtime), *_image_floors(root, runtime)]
    for workflow in _workflow_files(root):
        floors.extend(_workflow_floors(root, workflow, runtime))
    return floors
