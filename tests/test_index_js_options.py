"""Options objects built away from the package call (index/js_options.py)."""

from __future__ import annotations

from pathlib import Path

import pytest

from upgrade_impact.index.javascript import index_js_repository
from upgrade_impact.match import match_claims
from upgrade_impact.models import (
    Claim,
    ClaimKind,
    ClaimStatus,
    Evidence,
    MatchStrength,
    Usage,
    UsageKind,
)

PACKAGE = "webpack-dev-server"


@pytest.fixture
def usages(fixtures: Path) -> list[Usage]:
    return index_js_repository(fixtures / "repos" / "jsoptions", [PACKAGE]).usages


def _calls(usages: list[Usage], path: str) -> dict[int, Usage]:
    return {u.line: u for u in usages if u.path == path and u.kind == UsageKind.CALL}


def _options(usages: list[Usage]) -> dict[tuple[str, int], Usage]:
    return {(u.path, u.line): u for u in usages if u.kind == UsageKind.OPTION}


def _claim(kind: ClaimKind, parameters: list[str], symbols: list[str] | None = None) -> Claim:
    return Claim(
        id="C1",
        kind=kind,
        summary="s",
        symbols=symbols or [],
        parameters=parameters,
        evidence=[Evidence(line=1, quote="q")],
    )


def test_a_config_module_reached_through_a_spread_and_a_default_export(
    usages: list[Usage],
) -> None:
    call = _calls(usages, "scripts/start.js")[11]
    assert call.symbol == PACKAGE
    # Keys of the object, including those written in the config module. Every spread
    # was resolved, so the call is not treated as forwarding unknown options.
    assert call.keywords == ["compress", "https", "proxy", "client", "overlay", "port"]

    options = _options(usages)
    https = options[("config/devServer.config.js", 10)]
    assert https.symbol == PACKAGE
    assert https.keywords == ["https"]
    assert https.snippet == "https: httpsOptions(),"
    assert https.via == (
        "option passed to webpack-dev-server at scripts/start.js:11 through "
        "serverConfig -> createDevServerConfig() (config/devServer.config.js)"
    )
    # Nested keys, and the keys written next to the call, are recorded too.
    assert ("config/devServer.config.js", 13) in options  # overlay
    assert options[("scripts/start.js", 9)].keywords == ["port"]
    # httpsOptions() returns objects too, but it is a value, not the options.
    assert ("config/devServer.config.js", 4) not in options


def test_arguments_that_are_not_options_add_nothing(usages: list[Usage]) -> None:
    calls = _calls(usages, "scripts/start.js")
    assert calls[13].keywords == []  # new DevServer(port, compiler): a number
    assert calls[12].keywords == []  # a callback is not an options object


def test_commonjs_modules_and_unresolved_spreads(usages: list[Usage]) -> None:
    calls = _calls(usages, "legacy/serve.cjs")
    # `...defaults()` cannot be seen, so the call may pass more than it shows.
    assert calls[6].keywords == ["**", "open", "magicHtml"]
    assert calls[7].keywords == ["onAfterSetupMiddleware"]
    options = _options(usages)
    assert options[("legacy/options.cjs", 2)].keywords == ["magicHtml"]
    assert "base -> makeOptions() (legacy/options.cjs)" in (
        options[("legacy/options.cjs", 2)].via or ""
    )
    assert options[("legacy/serve.cjs", 5)].keywords == ["onAfterSetupMiddleware"]


def test_a_name_that_is_also_a_parameter_is_not_followed(usages: list[Usage]) -> None:
    call = _calls(usages, "src/shadowed.js")[6]
    assert call.keywords == []
    assert not any(u.path == "src/shadowed.js" for u in _options(usages).values())


def test_typescript_named_exports_and_nested_keys(usages: list[Usage]) -> None:
    call = _calls(usages, "src/serve.ts")[4]
    assert call.keywords == ["server", "type", "options", "cacert"]
    written = [
        (u.line, u.column, u.keywords[0])
        for u in usages
        if u.kind == UsageKind.OPTION and u.path == "src/devserver.config.ts"
    ]
    assert written == [(4, 3, "server"), (4, 13, "type"), (4, 28, "options"), (4, 39, "cacert")]


def test_a_removed_option_points_at_the_line_that_sets_it(usages: list[Usage]) -> None:
    # webpack-dev-server 5: "the `https` option was removed in favor of `server`".
    [result] = match_claims([_claim(ClaimKind.REMOVED, ["https"])], usages, [PACKAGE])
    assert result.status == ClaimStatus.POSSIBLE  # the notes name no API
    places = {(m.usage.path, m.usage.line): m for m in result.matches}
    assert set(places) == {
        ("scripts/start.js", 11),  # the call: it passes https
        ("config/devServer.config.js", 10),  # the line to change
        ("legacy/serve.cjs", 6),  # forwards options it cannot show
    }
    # `const options = { https: true }` in src/shadowed.js is never passed: the
    # call there takes a parameter of the same name.
    written = places[("config/devServer.config.js", 10)]
    assert written.strength == MatchStrength.SYMBOL
    assert written.reason.startswith("sets https for webpack-dev-server")
    assert "through serverConfig" in written.reason


def test_option_usages_never_stand_for_the_call(usages: list[Usage]) -> None:
    # A changed default applies to calls that do not set the option; the option
    # lines themselves are not calls.
    [result] = match_claims([_claim(ClaimKind.DEFAULT_CHANGED, ["compress"])], usages, [PACKAGE])
    assert all(m.usage.kind != UsageKind.OPTION for m in result.matches)
    lines = {(m.usage.path, m.usage.line) for m in result.matches}
    assert ("scripts/start.js", 11) not in lines  # sets compress in the config module
    assert ("legacy/serve.cjs", 7) in lines
    # A claim with no parameter is about the API, not about option keys.
    [result] = match_claims([_claim(ClaimKind.REMOVED, [], ["close"])], usages, [PACKAGE])
    assert all(m.usage.kind != UsageKind.OPTION for m in result.matches)
