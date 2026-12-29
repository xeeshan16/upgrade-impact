"""Find where Python code uses a package: imports, calls (with keyword names),
attribute references and bare names, each resolved to a qualified symbol.

``import httpx as h`` then ``h.AsyncClient(timeout=5)`` is recorded as a call
to ``httpx.AsyncClient`` with keyword ``timeout``. Method calls on instances are
resolved when the instance's class is visible in the same file:
``c = httpx.Client()`` / ``with httpx.Client() as c`` / ``def f(c: httpx.Client)``
make ``c.get(url)`` a call to ``httpx.Client.get``. Local modules that re-export
package names (``from .compat import Client``) are followed one hop.

Instances shared between modules are followed too: when ``app/deps.py`` has
``client = httpx.AsyncClient()`` at module level, or a top-level
``def get_client() -> httpx.AsyncClient``, then ``from app.deps import client``,
``from app import deps`` (``deps.client.get``) and ``c = get_client()`` in
another module make its method calls package calls, with the defining line in
``via``. Modules that import such a name at top level re-export it (barrels),
and chains of modules are followed up to ``MAX_SHARE_HOPS`` deep.
"""

from __future__ import annotations

import ast
import logging
import re
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass, field
from pathlib import Path

from packaging.utils import canonicalize_name

from upgrade_impact.models import IndexStats, Usage, UsageKind

log = logging.getLogger(__name__)

SKIP_DIRS = frozenset(
    {
        ".git",
        ".hg",
        ".svn",
        ".venv",
        "venv",
        "env",
        ".env",
        ".tox",
        ".nox",
        "node_modules",
        "site-packages",
        "__pycache__",
        ".mypy_cache",
        ".ruff_cache",
        ".pytest_cache",
        "build",
        "dist",
        ".eggs",
        ".cache",
    }
)
MAX_FILE_BYTES = 1_000_000
MAX_FILES = 20_000
MAX_SNIPPET = 200
MAX_SHARE_HOPS = 3

# Distributions whose import name differs from the project name.
KNOWN_IMPORT_NAMES: dict[str, list[str]] = {
    "pyyaml": ["yaml"],
    "beautifulsoup4": ["bs4"],
    "pillow": ["PIL"],
    "scikit-learn": ["sklearn"],
    "scikit-image": ["skimage"],
    "python-dateutil": ["dateutil"],
    "opencv-python": ["cv2"],
    "opencv-python-headless": ["cv2"],
    "protobuf": ["google.protobuf"],
    "attrs": ["attr", "attrs"],
    "pyjwt": ["jwt"],
    "python-dotenv": ["dotenv"],
    "psycopg2-binary": ["psycopg2"],
    "psycopg-binary": ["psycopg"],
    "djangorestframework": ["rest_framework"],
    "python-multipart": ["multipart", "python_multipart"],
    "pycryptodome": ["Crypto"],
    "pycryptodomex": ["Cryptodome"],
    "pyopenssl": ["OpenSSL"],
    "websocket-client": ["websocket"],
    "pyserial": ["serial"],
    "pyzmq": ["zmq"],
    "faiss-cpu": ["faiss"],
    "faiss-gpu": ["faiss"],
    "google-cloud-storage": ["google.cloud.storage"],
    "google-cloud-bigquery": ["google.cloud.bigquery"],
    "google-api-python-client": ["googleapiclient"],
    "msgpack-python": ["msgpack"],
    "python-jose": ["jose"],
    "python-magic": ["magic"],
    "python-slugify": ["slugify"],
    "ruamel.yaml": ["ruamel.yaml"],
    "typing-extensions": ["typing_extensions"],
    "importlib-metadata": ["importlib_metadata"],
    "pymupdf": ["fitz", "pymupdf"],
    "discord.py": ["discord"],
    "python-telegram-bot": ["telegram"],
    "sentry-sdk": ["sentry_sdk"],
    "grpcio": ["grpc"],
    "mysqlclient": ["MySQLdb"],
    "pywin32": ["win32api", "win32con", "pywintypes"],
    "setuptools": ["setuptools", "pkg_resources"],
    "cyclonedx-python-lib": ["cyclonedx"],
}


def import_names_for(package: str) -> list[str]:
    """Likely import names for a PyPI distribution (override with ``--import-name``)."""
    canonical = canonicalize_name(package)
    if canonical in KNOWN_IMPORT_NAMES:
        return KNOWN_IMPORT_NAMES[canonical]
    names = [canonical.replace("-", "_")]
    for prefix in ("python-", "py-"):
        if canonical.startswith(prefix):
            names.append(canonical[len(prefix) :].replace("-", "_"))
    if "-" in canonical:
        names.append(canonical.replace("-", "."))
    return list(dict.fromkeys(names))


def iter_python_files(root: Path) -> Iterator[Path]:
    count = 0
    for path in sorted(root.rglob("*.py")):
        relative = path.relative_to(root)
        if any(part in SKIP_DIRS or part.endswith(".egg-info") for part in relative.parts[:-1]):
            continue
        if not path.is_file() or path.stat().st_size > MAX_FILE_BYTES:
            continue
        count += 1
        if count > MAX_FILES:
            log.warning("stopping after %d Python files", MAX_FILES)
            return
        yield path


def _within(qualified: str, prefixes: Iterable[str]) -> bool:
    return any(qualified == p or qualified.startswith(f"{p}.") for p in prefixes)


def _shares_root(module: str, prefixes: Iterable[str]) -> bool:
    root = module.split(".", 1)[0]
    return any(p.split(".", 1)[0] == root for p in prefixes)


def _looks_like_class(symbol: str) -> bool:
    last = symbol.rsplit(".", 1)[-1]
    return last[:1].isupper()


def _annotation_target(node: ast.expr | None) -> ast.expr | None:
    """``httpx.Client``, ``Optional[httpx.Client]``, ``httpx.Client | None`` and
    ``"httpx.Client"`` all name the class ``httpx.Client``."""
    if node is None:
        return None
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        try:
            return _annotation_target(ast.parse(node.value, mode="eval").body)
        except SyntaxError:
            return None
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.BitOr):
        for side in (node.left, node.right):
            if not (isinstance(side, ast.Constant) and side.value is None):
                return _annotation_target(side)
        return None
    if isinstance(node, ast.Subscript):
        head = node.value
        name = head.attr if isinstance(head, ast.Attribute) else getattr(head, "id", "")
        if name == "Optional":
            return _annotation_target(node.slice)
        return None
    if isinstance(node, ast.Attribute | ast.Name):
        return node
    return None


def _target_key(node: ast.expr) -> str | None:
    """``client`` or ``self.client``: the names an instance can be bound to."""
    if isinstance(node, ast.Name):
        return node.id
    if (
        isinstance(node, ast.Attribute)
        and isinstance(node.value, ast.Name)
        and node.value.id in ("self", "cls")
    ):
        return f"{node.value.id}.{node.attr}"
    return None


@dataclass(frozen=True, slots=True)
class _Shared:
    """A module-level instance of a package class, or a top-level function
    annotated to return one, that other modules can import."""

    symbol: str
    factory: bool
    path: str
    line: int


Shared = Mapping[str, Mapping[str, _Shared]]


def _top_level(body: list[ast.stmt]) -> Iterator[ast.stmt]:
    """Module-level statements, including those under ``if`` and ``try``."""
    for node in body:
        yield node
        if isinstance(node, ast.If):
            yield from _top_level(node.body)
            yield from _top_level(node.orelse)
        elif isinstance(node, ast.Try | ast.TryStar):
            for block in (node.body, node.orelse, node.finalbody):
                yield from _top_level(block)
            for handler in node.handlers:
                yield from _top_level(handler.body)


@dataclass(slots=True)
class _FileIndexer:
    path: str
    lines: list[str]
    prefixes: tuple[str, ...]
    aliases: dict[str, str] = field(default_factory=dict)
    alias_via: dict[str, str] = field(default_factory=dict)
    # Names bound to an instance of a package class, and how we know.
    instances: dict[str, tuple[str, str]] = field(default_factory=dict)
    # Local functions whose return annotation is a package class.
    returns: dict[str, str] = field(default_factory=dict)
    # Where imported factories are defined, for ``via``.
    factory_origin: dict[str, str] = field(default_factory=dict)
    # Shared objects imported by plain name, which this module re-exports.
    imported_shared: dict[str, _Shared] = field(default_factory=dict)
    usages: list[Usage] = field(default_factory=list)

    def snippet(self, line: int) -> str:
        if 1 <= line <= len(self.lines):
            return self.lines[line - 1].strip()[:MAX_SNIPPET]
        return ""

    def add(
        self,
        node: ast.AST,
        symbol: str,
        kind: UsageKind,
        keywords: list[str],
        *,
        via: str | None = None,
        module: str | None = None,
    ) -> None:
        line = getattr(node, "lineno", 0)
        self.usages.append(
            Usage(
                path=self.path,
                line=line,
                column=getattr(node, "col_offset", 0) + 1,
                symbol=symbol,
                kind=kind,
                keywords=keywords,
                snippet=self.snippet(line),
                via=via,
                module=module,
                import_style="import" if module is not None else None,
            )
        )

    @property
    def binds_anything(self) -> bool:
        return bool(self.aliases or self.instances or self.returns)

    def collect_imports(
        self,
        nodes: Iterable[ast.AST],
        local_exports: Mapping[str, Mapping[str, tuple[str, str]]],
        shared: Shared | None = None,
    ) -> None:
        shared = shared or {}
        for node in nodes:
            if isinstance(node, ast.Import):
                self._import(node, shared)
            elif isinstance(node, ast.ImportFrom):
                module = _absolute_module(self.path, node)
                if module is None:
                    continue
                if node.level == 0 and _shares_root(module, self.prefixes):
                    self._import_from(node, module)
                    continue
                if module in local_exports:
                    self._import_reexport(node, module, local_exports[module])
                for alias in node.names:
                    local = alias.asname or alias.name
                    if module in shared and alias.name in shared[module]:
                        self._share(local, shared[module][alias.name])
                    elif (submodule := f"{module}.{alias.name}") in shared:
                        # from app import deps; deps.client.get(...)
                        for name, obj in shared[submodule].items():
                            self._share(f"{local}.{name}", obj)

    def _share(self, key: str, obj: _Shared) -> None:
        where = f"{obj.path}:{obj.line}"
        if "." not in key:
            self.imported_shared[key] = obj
        if obj.factory:
            self.returns[key] = obj.symbol
            self.factory_origin[key] = f"{key}() defined at {where}"
        else:
            self.instances[key] = (obj.symbol, f"{key} is the {obj.symbol} imported from {where}")

    def _import(self, node: ast.Import, shared: Shared) -> None:
        for alias in node.names:
            if alias.asname and alias.name in shared:
                # import app.deps as deps; deps.client.get(...)
                for name, obj in shared[alias.name].items():
                    self._share(f"{alias.asname}.{name}", obj)
                continue
            if not _shares_root(alias.name, self.prefixes):
                continue
            if alias.asname:
                self.aliases[alias.asname] = alias.name
            else:
                root = alias.name.split(".", 1)[0]
                self.aliases.setdefault(root, root)
            if _within(alias.name, self.prefixes):
                self.add(node, alias.name, UsageKind.IMPORT, [], module=alias.name)

    def _import_from(self, node: ast.ImportFrom, module: str) -> None:
        for alias in node.names:
            if alias.name == "*":
                if _within(module, self.prefixes):
                    self.add(node, f"{module}.*", UsageKind.IMPORT, [], module=module)
                continue
            qualified = f"{module}.{alias.name}"
            self.aliases[alias.asname or alias.name] = qualified
            if _within(qualified, self.prefixes):
                self.add(node, qualified, UsageKind.IMPORT, [], module=module)

    def _import_reexport(
        self, node: ast.ImportFrom, module: str, exports: Mapping[str, tuple[str, str]]
    ) -> None:
        """``from .compat import Client`` where compat.py did ``from httpx import Client``."""
        for alias in node.names:
            if alias.name not in exports:
                continue
            qualified, origin = exports[alias.name]
            local = alias.asname or alias.name
            via = f"re-exported by {origin}"
            self.aliases[local] = qualified
            self.alias_via[local] = via
            self.add(node, qualified, UsageKind.IMPORT, [], via=via)

    def resolve(self, node: ast.expr, *, through_instance: bool = True) -> tuple[str, str | None]:
        """The qualified package symbol an expression names, and how it was resolved.

        Returns ``("", None)`` when the expression is not the package's.
        """
        parts: list[str] = []
        current: ast.expr = node
        while isinstance(current, ast.Attribute):
            parts.append(current.attr)
            current = current.value
        parts.reverse()
        base: str | None = None
        via: str | None = None
        if isinstance(current, ast.Name):
            if through_instance and parts:
                key2 = f"{current.id}.{parts[0]}"
                if key2 in self.instances and len(parts) > 1:
                    base, via = self.instances[key2]
                    parts = parts[1:]
                elif current.id in self.instances:
                    base, via = self.instances[current.id]
            if base is None and current.id in self.aliases:
                base = self.aliases[current.id]
                via = self.alias_via.get(current.id)
        elif isinstance(current, ast.Call) and through_instance and parts:
            # httpx.Client().get(...)
            made, made_via = self.resolve(current.func, through_instance=False)
            if made and _looks_like_class(made):
                base, via = made, made_via or f"instance created at line {current.lineno}"
        if base is None:
            return "", None
        qualified = ".".join([base, *parts])
        return (qualified, via) if _within(qualified, self.prefixes) else ("", None)

    def _instance_of(self, value: ast.expr | None) -> tuple[str, str] | None:
        """The package class a call creates, and where that is known from
        (empty unless the call is to a factory imported from another module)."""
        if isinstance(value, ast.Await):
            value = value.value
        if not isinstance(value, ast.Call):
            return None
        symbol, _ = self.resolve(value.func, through_instance=False)
        if symbol and _looks_like_class(symbol):
            return symbol, ""
        func = value.func
        key: str | None = None
        if isinstance(func, ast.Name):
            key = func.id
        elif isinstance(func, ast.Attribute) and isinstance(func.value, ast.Name):
            key = f"{func.value.id}.{func.attr}"
        if key is not None and key in self.returns:
            origin = self.factory_origin.get(key)
            return self.returns[key], f" ({origin})" if origin else ""
        return None

    def _bind(self, target: ast.expr, made: tuple[str, str], how: str, line: int) -> None:
        key = _target_key(target)
        if key is not None:
            symbol, origin = made
            self.instances[key] = (symbol, f"{key} {how} {symbol} at line {line}{origin}")

    def _annotated_class(self, annotation: ast.expr | None) -> str | None:
        target = _annotation_target(annotation)
        symbol = self.resolve(target, through_instance=False)[0] if target else ""
        return symbol if symbol and _looks_like_class(symbol) else None

    def collect_instances(self, tree: ast.AST) -> None:
        """Bind names to package classes, file-wide (no flow or scope analysis).

        ``c = httpx.Client()``, ``with httpx.Client() as c``, ``self.c = ...``,
        ``def f(c: httpx.Client)``, ``c: httpx.Client = ...`` and
        ``c = make_client()`` where ``def make_client() -> httpx.Client``.
        """
        functions = [
            n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef | ast.AsyncFunctionDef)
        ]
        for func in functions:
            if made := self._annotated_class(func.returns):
                self.returns[func.name] = made
        for func in functions:
            args = func.args
            for arg in [*args.posonlyargs, *args.args, *args.kwonlyargs]:
                if made := self._annotated_class(arg.annotation):
                    self.instances[arg.arg] = (
                        made,
                        f"{arg.arg} is annotated {made} at line {arg.lineno}",
                    )
        for node in ast.walk(tree):
            self._bind_statement(node)

    def _bind_statement(self, node: ast.AST) -> None:
        if isinstance(node, ast.Assign):
            if made := self._instance_of(node.value):
                for target in node.targets:
                    self._bind(target, made, "=", node.lineno)
        elif isinstance(node, ast.AnnAssign):
            made = self._instance_of(node.value)
            if made is None and (annotated := self._annotated_class(node.annotation)):
                made = (annotated, "")
            if made:
                self._bind(node.target, made, "is", node.lineno)
        elif isinstance(node, ast.With | ast.AsyncWith):
            for item in node.items:
                made = self._instance_of(item.context_expr)
                if made and item.optional_vars is not None:
                    self._bind(item.optional_vars, made, "is a", node.lineno)

    def shared_objects(self, tree: ast.Module) -> dict[str, _Shared]:
        """Module-level names other modules can import an instance from.

        Only module-level statements are read: call after ``collect_imports``
        of the module-level imports."""
        statements = list(_top_level(tree.body))
        for node in statements:
            if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef) and (
                made := self._annotated_class(node.returns)
            ):
                self.returns.setdefault(node.name, made)
        found: dict[str, _Shared] = {}
        for node in statements:
            if isinstance(node, ast.ImportFrom):
                # Barrels: ``from .deps import client`` in ``app/__init__.py``.
                for alias in node.names:
                    local = alias.asname or alias.name
                    if local in self.imported_shared:
                        found[local] = self.imported_shared[local]
            elif isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
                if made := self._annotated_class(node.returns):
                    found[node.name] = _Shared(made, True, self.path, node.lineno)
            elif isinstance(node, ast.Assign | ast.AnnAssign):
                found.update(self._shared_assignment(node))
        return found

    def _shared_assignment(self, node: ast.Assign | ast.AnnAssign) -> dict[str, _Shared]:
        if isinstance(node, ast.Assign):
            targets, instance = node.targets, self._instance_of(node.value)
        else:
            targets = [node.target]
            instance = self._instance_of(node.value)
            if instance is None and (annotated := self._annotated_class(node.annotation)):
                instance = (annotated, "")
        if instance is None:
            return {}
        return {
            target.id: _Shared(instance[0], False, self.path, node.lineno)
            for target in targets
            if isinstance(target, ast.Name)
        }

    def collect_usages(self, tree: ast.AST) -> None:
        parents: dict[int, ast.AST] = {}
        for parent in ast.walk(tree):
            for child in ast.iter_child_nodes(parent):
                parents[id(child)] = parent
        for node in ast.walk(tree):
            if isinstance(node, ast.Call):
                symbol, via = self.resolve(node.func)
                if symbol:
                    keywords = [kw.arg if kw.arg else "**" for kw in node.keywords]
                    if any(isinstance(arg, ast.Starred) for arg in node.args):
                        keywords.append("*")
                    self.add(node, symbol, UsageKind.CALL, keywords, via=via)
                continue
            if not isinstance(node, ast.Attribute | ast.Name):
                continue
            if isinstance(node, ast.Name) and not isinstance(node.ctx, ast.Load):
                continue
            owner = parents.get(id(node))
            if isinstance(owner, ast.Attribute) and owner.value is node and self.resolve(owner)[0]:
                continue
            if isinstance(owner, ast.Call) and owner.func is node:
                continue
            if isinstance(node, ast.Attribute) and not isinstance(node.ctx, ast.Load):
                continue
            # A bare instance (passing `client` around) is not a use of the class name.
            symbol, via = self.resolve(node, through_instance=isinstance(node, ast.Attribute))
            if symbol:
                kind = UsageKind.ATTRIBUTE if isinstance(node, ast.Attribute) else UsageKind.NAME
                self.add(node, symbol, kind, [], via=via)


def _module_name(path: str) -> list[str]:
    """``app/compat.py`` -> ``["app", "compat"]``; ``app/__init__.py`` -> ``["app"]``."""
    parts = path.removesuffix(".pyi").removesuffix(".py").split("/")
    if parts and parts[-1] == "__init__":
        parts = parts[:-1]
    return parts


def _absolute_module(path: str, node: ast.ImportFrom) -> str | None:
    if node.level == 0:
        return node.module
    parts = _module_name(path)
    package = parts if path.endswith(("__init__.py", "__init__.pyi")) else parts[:-1]
    if node.level - 1 > len(package):
        return None
    base = package[: len(package) - (node.level - 1)]
    if node.module:
        base = [*base, *node.module.split(".")]
    return ".".join(base) if base else None


def _module_keys(path: str) -> list[str]:
    """Dotted names a file can be imported as (``src/`` layouts included)."""
    parts = _module_name(path)
    keys = [".".join(parts)] if parts else []
    if len(parts) > 1 and parts[0] in ("src", "lib"):
        keys.append(".".join(parts[1:]))
    return keys


def _module_exports(tree: ast.Module, prefixes: tuple[str, ...]) -> dict[str, str]:
    """Top-level ``from pkg import X`` / ``import pkg as p`` bindings of one module."""
    exports: dict[str, str] = {}
    for node in tree.body:
        if isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            for alias in node.names:
                qualified = f"{node.module}.{alias.name}"
                if alias.name != "*" and _within(qualified, prefixes):
                    exports[alias.asname or alias.name] = qualified
        elif isinstance(node, ast.Import):
            for alias in node.names:
                if alias.asname and _within(alias.name, prefixes):
                    exports[alias.asname] = alias.name
    return exports


@dataclass(slots=True)
class PythonIndex:
    usages: list[Usage]
    stats: IndexStats


def _parse(source: str, name: str, stats: IndexStats) -> ast.Module | None:
    try:
        return ast.parse(source, filename=name)
    except (SyntaxError, ValueError):
        stats.parse_errors += 1
        return None


def _read_sources(
    root: Path, roots: set[str], stats: IndexStats
) -> tuple[dict[str, tuple[str, ast.Module]], list[tuple[str, str]]]:
    """Parsed files that mention the package, and the unparsed rest."""
    parsed: dict[str, tuple[str, ast.Module]] = {}
    others: list[tuple[str, str]] = []
    for path in iter_python_files(root):
        stats.files_scanned += 1
        relative = path.relative_to(root).as_posix()
        try:
            source = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            stats.parse_errors += 1
            continue
        if not any(r in source for r in roots):
            others.append((relative, source))
        elif (tree := _parse(source, relative, stats)) is not None:
            parsed[relative] = (source, tree)
    return parsed, others


def _parse_wanted(
    others: list[tuple[str, str]],
    names: set[str],
    parsed: dict[str, tuple[str, ast.Module]],
    stats: IndexStats,
) -> list[tuple[str, str]]:
    """Parse the files that may import one of ``names``; return the rest."""
    if not names:
        return others
    rest: list[tuple[str, str]] = []
    for relative, source in others:
        if "import" in source and any(n in source for n in names):
            if (tree := _parse(source, relative, stats)) is not None:
                parsed[relative] = (source, tree)
        else:
            rest.append((relative, source))
    return rest


def _parse_importers(
    others: list[tuple[str, str]],
    modules: set[str],
    parsed: dict[str, tuple[str, ast.Module]],
    stats: IndexStats,
) -> list[tuple[str, str]]:
    """Parse the files with an import statement that names one of ``modules``
    (last components of module names, such as ``deps``); return the rest.

    A plain substring test would parse every file that says ``utils``."""
    if not modules:
        return others
    name = "|".join(sorted(re.escape(m) for m in modules))
    statement = re.compile(
        rf"^[ \t]*(?:from[ \t]+[\w.]*\b(?:{name})\b[\w.]*[ \t]+import\b"
        rf"|import[ \t][^\n]*\b(?:{name})\b"
        rf"|from[ \t]+[\w.]+[ \t]+import[ \t]*(?:\([^)]*|[^\n(]*)\b(?:{name})\b)",
        re.MULTILINE,
    )
    rest: list[tuple[str, str]] = []
    for relative, source in others:
        if statement.search(source) and (tree := _parse(source, relative, stats)) is not None:
            parsed[relative] = (source, tree)
        else:
            rest.append((relative, source))
    return rest


def _shared_objects(
    parsed: Mapping[str, tuple[str, ast.Module]],
    prefixes: tuple[str, ...],
    local_exports: Mapping[str, Mapping[str, tuple[str, str]]],
    shared: Shared,
) -> dict[str, dict[str, _Shared]]:
    """Module key -> the instances and factories that module defines at top level."""
    found: dict[str, dict[str, _Shared]] = {}
    for relative, (_, tree) in parsed.items():
        indexer = _FileIndexer(path=relative, lines=[], prefixes=prefixes)
        indexer.collect_imports(_top_level(tree.body), local_exports, shared)
        if not indexer.binds_anything:
            continue
        if objects := indexer.shared_objects(tree):
            for key in _module_keys(relative):
                found[key] = objects
    return found


def index_repository(root: Path, import_names: Iterable[str]) -> PythonIndex:
    prefixes = tuple(dict.fromkeys(import_names))
    stats = IndexStats(import_names=list(prefixes))
    parsed, others = _read_sources(root, {p.split(".", 1)[0] for p in prefixes}, stats)

    # Local modules that re-export package names (compat shims, __init__ barrels).
    local_exports: dict[str, dict[str, tuple[str, str]]] = {}
    for relative, (_, tree) in parsed.items():
        if exports := _module_exports(tree, prefixes):
            for key in _module_keys(relative):
                local_exports[key] = {k: (v, relative) for k, v in exports.items()}
    names = {n for exports in local_exports.values() for n in exports}
    others = _parse_wanted(others, names, parsed, stats)

    # Instances and factories shared between modules, followed hop by hop.
    shared: dict[str, dict[str, _Shared]] = {}
    for _ in range(MAX_SHARE_HOPS):
        found = _shared_objects(parsed, prefixes, local_exports, shared)
        if found == shared:
            break
        shared = found
        others = _parse_importers(others, {k.rsplit(".", 1)[-1] for k in shared}, parsed, stats)

    usages: list[Usage] = []
    for relative in sorted(parsed):
        source, tree = parsed[relative]
        indexer = _FileIndexer(path=relative, lines=source.splitlines(), prefixes=prefixes)
        indexer.collect_imports(ast.walk(tree), local_exports, shared)
        if indexer.binds_anything:
            indexer.collect_instances(tree)
            indexer.collect_usages(tree)
        if indexer.usages:
            stats.files_importing += 1
            indexer.usages.sort(key=lambda u: (u.line, u.column))
            usages.extend(indexer.usages)
    stats.usages = len(usages)
    return PythonIndex(usages=usages, stats=stats)
