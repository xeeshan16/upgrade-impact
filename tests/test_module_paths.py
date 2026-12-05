"""Import usages carry the module path they load, and claims about a module path
(a removed deep import, a moved submodule) match the lines that load it."""

from __future__ import annotations

from pathlib import Path

from upgrade_impact.index.javascript import index_js_repository
from upgrade_impact.index.python import index_repository
from upgrade_impact.match import match_claims, module_matches
from upgrade_impact.models import Claim, ClaimKind, ClaimStatus, MatchStrength, UsageKind


def _write(root: Path, rel: str, text: str) -> None:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


JS_EDITOR = """\
import AceEditor from "react-ace";
import ace from "react-ace/lib/ace";
import { split as Split } from "react-ace/lib/split";
import type { IAceEditorProps } from "react-ace/types";
const legacy = require("react-ace/lib/editorOptions");
export { default as Editor } from "react-ace";

async function later() {
  const mod = await import("react-ace/lib/ace");
  return mod;
}
"""

JS_TEST = """\
jest.mock("react-ace/lib/ace", () => ({ edit: jest.fn() }));
const actual = jest.requireActual("react-ace");
const where = require.resolve("react-ace/package.json");
vi.importActual("react-ace/lib/ace");
jest.mock("./local-module");
"""


def test_js_imports_record_module_path_and_style(tmp_path: Path) -> None:
    _write(tmp_path, "src/Editor.tsx", JS_EDITOR)
    _write(tmp_path, "src/Editor.test.js", JS_TEST)
    usages = index_js_repository(tmp_path, ["react-ace"]).usages
    imports = {
        (u.path, u.line, u.symbol): (u.module, u.import_style)
        for u in usages
        if u.kind == UsageKind.IMPORT
    }

    assert imports[("src/Editor.tsx", 1, "react-ace")] == ("react-ace", "import")
    assert imports[("src/Editor.tsx", 2, "react-ace/lib/ace")] == ("react-ace/lib/ace", "import")
    named = imports[("src/Editor.tsx", 3, "react-ace/lib/split.split")]
    assert named == ("react-ace/lib/split", "import")
    typed = imports[("src/Editor.tsx", 4, "react-ace/types.IAceEditorProps")]
    assert typed == ("react-ace/types", "type")
    assert imports[("src/Editor.tsx", 5, "react-ace/lib/editorOptions")] == (
        "react-ace/lib/editorOptions",
        "require",
    )
    assert imports[("src/Editor.tsx", 6, "react-ace")] == ("react-ace", "export")
    assert imports[("src/Editor.tsx", 9, "react-ace/lib/ace")] == ("react-ace/lib/ace", "dynamic")

    # Test runners and resolvers name module paths without importing them.
    assert imports[("src/Editor.test.js", 1, "react-ace/lib/ace")] == ("react-ace/lib/ace", "mock")
    assert imports[("src/Editor.test.js", 2, "react-ace")] == ("react-ace", "mock")
    assert imports[("src/Editor.test.js", 3, "react-ace/package.json")] == (
        "react-ace/package.json",
        "mock",
    )
    assert imports[("src/Editor.test.js", 4, "react-ace/lib/ace")] == ("react-ace/lib/ace", "mock")
    assert not any(u.module == "./local-module" for u in usages)
    # Non-import usages carry no module.
    assert all(u.module is None for u in usages if u.kind != UsageKind.IMPORT)


def test_python_imports_record_module_path(tmp_path: Path) -> None:
    _write(
        tmp_path,
        "app/views.py",
        "import pkg.contrib.auth\nfrom pkg.contrib.forms import Form\nfrom pkg import Client\n",
    )
    usages = index_repository(tmp_path, ["pkg"]).usages
    imports = {(u.line, u.symbol): u.module for u in usages if u.kind == UsageKind.IMPORT}
    assert imports[(1, "pkg.contrib.auth")] == "pkg.contrib.auth"
    assert imports[(2, "pkg.contrib.forms.Form")] == "pkg.contrib.forms"
    assert imports[(3, "pkg.Client")] == "pkg"
    assert all(u.import_style == "import" for u in usages if u.kind == UsageKind.IMPORT)


def test_module_matches_paths_at_or_below_the_claimed_one() -> None:
    names = ["react-ace"]
    assert module_matches("react-ace/lib/ace", "react-ace/lib/ace", names)
    assert module_matches("lib/ace", "react-ace/lib/ace", names)
    assert module_matches("react-ace/lib", "react-ace/lib/ace", names)
    assert not module_matches("react-ace/lib/ace", "react-ace/lib/split", names)
    assert not module_matches("react-ace/lib/ace", "react-ace", names)
    assert not module_matches("react-ace", "react-ace/lib/ace", names)  # the root is no path
    assert module_matches("pkg.contrib", "pkg.contrib.forms", ["pkg"])
    assert not module_matches("pkg.contrib.forms.Form", "pkg.contrib.forms", ["pkg"])


def test_claim_naming_a_deep_import_matches_the_lines_that_load_it(tmp_path: Path) -> None:
    _write(tmp_path, "src/Editor.tsx", JS_EDITOR)
    _write(tmp_path, "src/Editor.test.js", JS_TEST)
    usages = index_js_repository(tmp_path, ["react-ace"]).usages
    claim = Claim(
        id="C1",
        kind=ClaimKind.REMOVED,
        summary="The lib/ace entry point was removed",
        symbols=["react-ace/lib/ace"],
        verified=True,
    )
    [result] = match_claims([claim], usages, ["react-ace"])
    places = {(m.usage.path, m.usage.line): m for m in result.matches}

    assert result.status == ClaimStatus.AFFECTED
    assert set(places) == {
        ("src/Editor.tsx", 2),
        ("src/Editor.tsx", 9),
        ("src/Editor.tsx", 10),  # `return mod`: the module object itself, by symbol
        ("src/Editor.test.js", 1),
        ("src/Editor.test.js", 4),
    }
    assert all(m.strength == MatchStrength.DIRECT for m in places.values())
    reason = places[("src/Editor.tsx", 2)].reason
    assert reason == "imports from react-ace/lib/ace (react-ace/lib/ace)"
    assert places[("src/Editor.test.js", 1)].reason.startswith("names react-ace/lib/ace")


def test_python_claim_about_a_moved_submodule(tmp_path: Path) -> None:
    _write(
        tmp_path,
        "app/views.py",
        "from pkg.contrib.forms import Form\nfrom pkg import Client\n\nForm()\nClient()\n",
    )
    usages = index_repository(tmp_path, ["pkg"]).usages
    moved = Claim(
        id="C1",
        kind=ClaimKind.BEHAVIOR_CHANGED,
        summary="pkg.contrib now lazily imports its submodules",
        symbols=["pkg.contrib"],
        verified=True,
    )
    [result] = match_claims([moved], usages, ["pkg"])
    assert result.status == ClaimStatus.POSSIBLE  # not a removal: the model reads it
    assert [(m.usage.line, m.strength) for m in result.matches] == [(1, MatchStrength.SYMBOL)]


def test_parameter_claims_ignore_module_paths(tmp_path: Path) -> None:
    _write(tmp_path, "src/a.js", 'import ace from "react-ace/lib/ace";\nace.edit({ mode: 1 });\n')
    usages = index_js_repository(tmp_path, ["react-ace"]).usages
    claim = Claim(
        id="C1",
        kind=ClaimKind.REMOVED,
        summary="the theme option of lib/ace was removed",
        symbols=["react-ace/lib/ace"],
        parameters=["theme"],
        verified=True,
    )
    [result] = match_claims([claim], usages, ["react-ace"])
    assert result.status == ClaimStatus.NOT_FOUND
