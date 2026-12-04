"""Follow an options object from a package call to where its keys are written.

Many projects do not pass an object literal to a package. They build the
options somewhere else and pass a name:

.. code-block:: js

    // scripts/start.js
    import WebpackDevServer from "webpack-dev-server";
    import createDevServerConfig from "../config/webpackDevServer.config.js";
    const serverConfig = { ...createDevServerConfig(proxy, host), host };
    new WebpackDevServer(serverConfig, compiler);

    // config/webpackDevServer.config.js
    export default function config(proxy, allowedHost) {
      return { https: getHttpsConfig(), host, ... };
    }

When webpack-dev-server 5 removed ``https``, the line to change was in the
config module, which never imports the package. :class:`OptionResolver`
resolves a call argument through:

- object literals, including their spreads (``{ ...base, port }``);
- ``const``/``let``/``var`` bindings and function declarations in the same
  file, as long as the name is declared once;
- calls to local functions that return an object literal (``return { ... }``
  or ``() => ({ ... })``);
- ESM imports and ``require`` of a relative module, to its default or named
  exports (``export default``, ``export function``, ``export const``,
  ``export { a as b }``, ``module.exports``, ``exports.x``).

It stops (and says the object may hold more keys) at anything else:
parameters, member expressions, calls into other packages, names declared
more than once, cycles, and after :data:`MAX_HOPS` steps. It never executes
code. Everything it returns is a key *written* in the source, with its
location, so a claim about a removed option can point at that line.
"""

from __future__ import annotations

import posixpath
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, field

from tree_sitter import Node

from upgrade_impact.index._ts import string_value, text, walk

MAX_OPTION_DEPTH = 3
"""Nested option objects followed inside one literal (``{ server: { options: { ca } } }``)."""

MAX_HOPS = 8
"""Bindings, calls and modules followed from one call argument."""

MAX_SNIPPET = 200

_FUNCTIONS = frozenset(
    {
        "function_declaration",
        "generator_function_declaration",
        "function_expression",
        "function",
        "generator_function",
        "arrow_function",
    }
)
_WRAPPERS = frozenset(
    {
        "parenthesized_expression",
        "as_expression",
        "satisfies_expression",
        "non_null_expression",
        "type_assertion",
    }
)


@dataclass(frozen=True, slots=True)
class OptionKey:
    """One key of an options object, where it is written."""

    path: str
    line: int
    column: int
    key: str
    snippet: str


@dataclass(frozen=True, slots=True)
class Resolved:
    """The keys an expression is known to hold.

    ``complete`` is false when the object may hold keys that could not be
    seen (an unresolved spread, a parameter, a call into another package).
    ``hops`` names the bindings and calls followed, for the explanation.
    """

    keys: tuple[OptionKey, ...] = ()
    complete: bool = False
    hops: tuple[str, ...] = ()


UNKNOWN = Resolved()

_Seen = frozenset[tuple[str, int, int]]


@dataclass(slots=True)
class _Scope:
    declarations: dict[str, Node] = field(default_factory=dict)
    ambiguous: set[str] = field(default_factory=set)
    imports: dict[str, tuple[str, str]] = field(default_factory=dict)
    exports: dict[str, Node] = field(default_factory=dict)


def _unwrap(node: Node | None) -> Node | None:
    while node is not None and node.type in _WRAPPERS:
        node = node.named_children[0] if node.named_children else None
    return node


def _require_source(node: Node | None) -> str | None:
    """``require("./x")`` -> ``./x``."""
    node = _unwrap(node)
    if node is None or node.type != "call_expression":
        return None
    func = node.child_by_field_name("function")
    if func is None or text(func) != "require":
        return None
    args = node.child_by_field_name("arguments")
    first = args.named_children[0] if args is not None and args.named_children else None
    return string_value(first)


def _parameter_names(node: Node) -> Iterator[Node]:
    """Identifiers bound by a parameter list (or an arrow's single parameter)."""
    single = node.child_by_field_name("parameter") if node.type == "arrow_function" else None
    if single is not None:
        if single.type == "identifier":
            yield single
        return
    for child in node.named_children:
        param = child
        if param.type in ("required_parameter", "optional_parameter"):
            param = param.child_by_field_name("pattern") or param
        if param.type == "assignment_pattern":
            param = param.child_by_field_name("left") or param
        if param.type == "rest_pattern" and param.named_children:
            param = param.named_children[0]
        if param.type == "identifier":
            yield param


def _returns(body: Node) -> Iterator[Node]:
    """``return`` statements of a function body, not of functions nested in it."""
    stack = list(reversed(body.named_children))
    while stack:
        node = stack.pop()
        if node.type in _FUNCTIONS or node.type in ("class_declaration", "class"):
            continue
        if node.type == "return_statement":
            yield node
            continue
        stack.extend(reversed(node.named_children))


class OptionResolver:
    """Resolves call arguments to the option keys written for them, across files."""

    def __init__(self, sources: Mapping[str, tuple[bytes, Node]], suffixes: Sequence[str]) -> None:
        self._sources = sources
        self._suffixes = tuple(suffixes)
        self._scopes: dict[str, _Scope] = {}
        self._lines: dict[str, list[str]] = {}

    # -- public ------------------------------------------------------------------

    def resolve(self, path: str, node: Node | None) -> Resolved:
        """The option keys ``node`` (an expression in ``path``) is known to hold."""
        if path not in self._sources:
            return UNKNOWN
        return self._object(path, node, 0, frozenset())

    # -- scopes ------------------------------------------------------------------

    def _module(self, path: str, specifier: str) -> str | None:
        if not specifier.startswith("."):
            return None
        base = posixpath.normpath(posixpath.join(posixpath.dirname(path), specifier))
        for suffix in self._suffixes:
            if f"{base}{suffix}" in self._sources:
                return f"{base}{suffix}"
        return None

    def _scope(self, path: str) -> _Scope:
        scope = self._scopes.get(path)
        if scope is None:
            scope = self._build_scope(path)
            self._scopes[path] = scope
        return scope

    def _declare(self, scope: _Scope, name: str, node: Node) -> None:
        if name in scope.declarations:
            scope.ambiguous.add(name)
        scope.declarations[name] = node

    def _build_scope(self, path: str) -> _Scope:
        scope = _Scope()
        root = self._sources[path][1]
        for node in walk(root):
            kind = node.type
            if kind == "variable_declarator":
                self._declarator(path, scope, node)
            elif kind in ("function_declaration", "generator_function_declaration"):
                name = node.child_by_field_name("name")
                if name is not None:
                    self._declare(scope, text(name), node)
            elif kind == "import_statement":
                self._import(path, scope, node)
            elif kind == "export_statement":
                self._export(scope, node)
            elif kind == "assignment_expression":
                self._commonjs_export(scope, node)
            elif kind == "formal_parameters" or (
                kind == "arrow_function" and node.child_by_field_name("parameter") is not None
            ):
                for name in _parameter_names(node):
                    # A parameter shadows any declaration of the same name; recording it
                    # as one makes such names ambiguous instead of wrongly resolved.
                    self._declare(scope, text(name), name)
        return scope

    def _declarator(self, path: str, scope: _Scope, node: Node) -> None:
        name = node.child_by_field_name("name")
        value = node.child_by_field_name("value")
        if name is None:
            return
        source = _require_source(value)
        module = self._module(path, source) if source is not None else None
        if module is not None:
            if name.type == "identifier":
                scope.imports[text(name)] = (module, "default")
            elif name.type == "object_pattern":
                for prop in name.named_children:
                    if prop.type == "shorthand_property_identifier_pattern":
                        scope.imports[text(prop)] = (module, text(prop))
                    elif prop.type == "pair_pattern":
                        key = prop.child_by_field_name("key")
                        val = prop.child_by_field_name("value")
                        if key is not None and val is not None and val.type == "identifier":
                            scope.imports[text(val)] = (module, text(key))
            return
        if name.type == "identifier" and value is not None:
            self._declare(scope, text(name), value)

    def _import(self, path: str, scope: _Scope, node: Node) -> None:
        source = string_value(node.child_by_field_name("source"))
        module = self._module(path, source) if source is not None else None
        if module is None:
            return
        clause = next((c for c in node.named_children if c.type == "import_clause"), None)
        for child in clause.named_children if clause is not None else []:
            if child.type == "identifier":
                scope.imports[text(child)] = (module, "default")
            elif child.type == "named_imports":
                for spec in child.named_children:
                    if spec.type != "import_specifier":
                        continue
                    imported = text(spec.child_by_field_name("name"))
                    alias = text(spec.child_by_field_name("alias")) or imported
                    scope.imports[alias] = (module, imported)

    def _export(self, scope: _Scope, node: Node) -> None:
        if node.child_by_field_name("source") is not None:
            return  # re-exports of other modules are not followed
        is_default = any(c.type == "default" for c in node.children)
        declaration = node.child_by_field_name("declaration")
        value = node.child_by_field_name("value")
        if is_default:
            target = declaration if declaration is not None else value
            if target is not None:
                scope.exports["default"] = target
            return
        if declaration is not None:
            self._exported_declaration(scope, declaration)
            return
        clause = next((c for c in node.named_children if c.type == "export_clause"), None)
        for spec in clause.named_children if clause is not None else []:
            if spec.type != "export_specifier":
                continue
            name = spec.child_by_field_name("name")
            alias = text(spec.child_by_field_name("alias")) or text(name)
            if name is not None:
                scope.exports[alias] = name  # an identifier, looked up when used

    def _exported_declaration(self, scope: _Scope, declaration: Node) -> None:
        if declaration.type in ("function_declaration", "generator_function_declaration"):
            name = declaration.child_by_field_name("name")
            if name is not None:
                scope.exports[text(name)] = declaration
            return
        for declarator in declaration.named_children:
            if declarator.type != "variable_declarator":
                continue
            name = declarator.child_by_field_name("name")
            value = declarator.child_by_field_name("value")
            if name is not None and name.type == "identifier" and value is not None:
                scope.exports[text(name)] = value

    def _commonjs_export(self, scope: _Scope, node: Node) -> None:
        left, right = node.child_by_field_name("left"), node.child_by_field_name("right")
        if left is None or right is None or left.type != "member_expression":
            return
        target = text(left)
        if target == "module.exports":
            scope.exports["default"] = right
        elif target.startswith(("module.exports.", "exports.")) and target.count(".") <= 2:
            scope.exports[target.rsplit(".", 1)[1]] = right

    # -- resolution --------------------------------------------------------------

    def _lookup(self, path: str, name: str, depth: int) -> tuple[str, Node] | None:
        """The node a name refers to: a value expression or a function."""
        if depth > MAX_HOPS:
            return None
        scope = self._scope(path)
        if name in scope.ambiguous:
            return None
        found = _unwrap(scope.declarations.get(name))
        if found is not None:
            if found.type == "identifier":
                if text(found) == name:
                    return None  # a parameter: its value is not in the source
                return self._lookup(path, text(found), depth + 1)
            return path, found
        imported = scope.imports.get(name)
        if imported is None:
            return None
        module, export = imported
        exported = _unwrap(self._scope(module).exports.get(export))
        if exported is None:
            return None
        if exported.type == "identifier":
            return self._lookup(module, text(exported), depth + 1)
        return module, exported

    def _hop(self, label: str, path: str, target: str) -> str:
        return label if target == path else f"{label} ({target})"

    def _object(self, path: str, node: Node | None, depth: int, seen: _Seen) -> Resolved:
        node = _unwrap(node)
        if node is None or depth > MAX_HOPS:
            return UNKNOWN
        marker = (path, node.start_byte, node.end_byte)
        if marker in seen:
            return UNKNOWN
        seen = seen | {marker}
        if node.type == "object":
            return self._literal(path, node, depth, seen, 1)
        if node.type == "identifier":
            target = self._lookup(path, text(node), depth)
            if target is None or target[1].type in _FUNCTIONS:
                return UNKNOWN
            found = self._object(target[0], target[1], depth + 1, seen)
            return _prefixed(found, self._hop(text(node), path, target[0]))
        if node.type == "call_expression":
            callee = _unwrap(node.child_by_field_name("function"))
            if callee is None or callee.type != "identifier":
                return UNKNOWN
            target = self._lookup(path, text(callee), depth)
            if target is None or target[1].type not in _FUNCTIONS:
                return UNKNOWN
            found = self._returned(target[0], target[1], depth + 1, seen)
            return _prefixed(found, self._hop(f"{text(callee)}()", path, target[0]))
        return UNKNOWN

    def _returned(self, path: str, function: Node, depth: int, seen: _Seen) -> Resolved:
        body = function.child_by_field_name("body")
        if body is None:
            return UNKNOWN
        if body.type != "statement_block":  # () => ({ ... })
            return self._object(path, body, depth, seen)
        found = [
            self._object(path, ret.named_children[0] if ret.named_children else None, depth, seen)
            for ret in _returns(body)
        ]
        return _merge(found) if found else UNKNOWN

    def _literal(self, path: str, node: Node, depth: int, seen: _Seen, level: int) -> Resolved:
        keys: list[OptionKey] = []
        hops: list[str] = []
        complete = True
        for child in node.named_children:
            if child.type == "pair":
                key = child.child_by_field_name("key")
                if key is not None:
                    keys.append(self._key(path, key))
                value = _unwrap(child.child_by_field_name("value"))
                if value is not None and value.type == "object" and level < MAX_OPTION_DEPTH:
                    # Nested keys are reported, but a nested spread does not make the
                    # top-level options incomplete (as for literal call arguments).
                    keys.extend(self._literal(path, value, depth, seen, level + 1).keys)
            elif child.type == "shorthand_property_identifier":
                keys.append(self._key(path, child))
            elif child.type == "method_definition":
                name = child.child_by_field_name("name")
                if name is not None:
                    keys.append(self._key(path, name))
            elif child.type == "spread_element":
                inner = child.named_children[0] if child.named_children else None
                found = self._object(path, inner, depth + 1, seen)
                keys.extend(found.keys)
                hops.extend(h for h in found.hops if h not in hops)
                complete = complete and found.complete
        return Resolved(keys=tuple(keys), complete=complete, hops=tuple(hops))

    def _key(self, path: str, node: Node) -> OptionKey:
        value = string_value(node)
        row, column = node.start_point
        lines = self._lines.get(path)
        if lines is None:
            lines = self._sources[path][0].decode("utf-8", errors="replace").splitlines()
            self._lines[path] = lines
        snippet = lines[row].strip()[:MAX_SNIPPET] if row < len(lines) else ""
        return OptionKey(
            path=path,
            line=row + 1,
            column=column + 1,
            key=value if value is not None else text(node),
            snippet=snippet,
        )


def _prefixed(found: Resolved, hop: str) -> Resolved:
    if not found.keys and not found.complete:
        return UNKNOWN
    return Resolved(keys=found.keys, complete=found.complete, hops=(hop, *found.hops))


def _merge(found: Sequence[Resolved]) -> Resolved:
    keys: list[OptionKey] = []
    hops: list[str] = []
    for item in found:
        keys.extend(k for k in item.keys if k not in keys)
        hops.extend(h for h in item.hops if h not in hops)
    return Resolved(keys=tuple(keys), complete=all(f.complete for f in found), hops=tuple(hops))
