"""Deep imports of files a package no longer ships, found by listing the two
versions' tarballs (ADR 0011)."""

from __future__ import annotations

import io
import json
import tarfile
from pathlib import Path

import httpx
import pytest

from upgrade_impact.config import Settings
from upgrade_impact.entrypoints import (
    PackageFiles,
    entry_point_results,
    needs_file_lists,
    ships,
)
from upgrade_impact.index.javascript import index_js_repository
from upgrade_impact.mcp_server.tools import assessment
from upgrade_impact.models import (
    Bump,
    ClaimStatus,
    Ecosystem,
    MatchStrength,
    PublishedManifest,
    ReleaseNotes,
    Report,
)
from upgrade_impact.pipeline import Target, check_bump
from upgrade_impact.render import render_markdown, render_text
from upgrade_impact.sources.registry import (
    RegistryClient,
    RegistryError,
    npm_manifest,
    tarball_names,
)

# Real entry-point fields and a real subset of the files in antd's tarballs: 5.0.0
# has no `exports` field, ships dist/reset.css instead of dist/antd.css, and its
# tarball has no lib/ folder.
ANTD_4 = PublishedManifest(
    version="4.24.16",
    main="lib/index.js",
    tarball="https://registry.npmjs.org/antd/-/antd-4.24.16.tgz",
)
ANTD_5 = PublishedManifest(
    version="5.0.0",
    main="dist/antd.js",
    tarball="https://registry.npmjs.org/antd/-/antd-5.0.0.tgz",
)
ANTD_4_FILES = frozenset(
    {
        "package.json",
        "dist/antd.css",
        "dist/antd.min.css",
        "dist/antd.js",
        "es/button/index.js",
        "es/button/index.d.ts",
        "es/locale/en_US.js",
        "lib/index.js",
        "lib/button/index.js",
        "lib/locale/en_US.js",
        "lib/locale/en_US.d.ts",
    }
)
ANTD_5_FILES = frozenset(
    {
        "package.json",
        "dist/reset.css",
        "dist/antd.js",
        "es/button/index.js",
        "es/button/index.d.ts",
        "es/locale/en_US.js",
    }
)
APP = """\
import { Button } from "antd";
import "antd/dist/antd.css";
import enUS from "antd/lib/locale/en_US";
import Btn from "antd/es/button";
"""
TYPES = 'import type { Locale } from "antd/lib/locale/en_US";\n'


def _write(root: Path, rel: str, text: str) -> None:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _notes(start: PublishedManifest = ANTD_4, end: PublishedManifest = ANTD_5) -> ReleaseNotes:
    return ReleaseNotes(package="antd", manifests=[start, end])


def _tgz(files: dict[str, bytes], top: str = "package") -> bytes:
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as archive:
        folder = tarfile.TarInfo(top)
        folder.type = tarfile.DIRTYPE
        archive.addfile(folder)
        for name, data in files.items():
            info = tarfile.TarInfo(f"{top}/{name}" if not name.startswith("/") else name)
            info.size = len(data)
            archive.addfile(info, io.BytesIO(data))
    return buffer.getvalue()


@pytest.mark.parametrize(
    ("subpath", "expected"),
    [
        ("./dist/antd.css", True),  # exact file
        ("./dist/antd.css?inline", True),  # a bundler query is not part of the file
        ("./lib/locale/en_US", True),  # extension added
        ("./lib/button", True),  # a folder with an index file
        ("./es/button/index", True),
        ("./dist/antd", True),  # dist/antd.js
        ("./dist/reset.css", False),
        ("./lib/nothing", False),
    ],
)
def test_ships_resolves_like_node_and_bundlers(subpath: str, expected: bool) -> None:
    assert ships(ANTD_4_FILES, ANTD_4, subpath) is expected


def test_ships_follows_exports_patterns_and_folder_packages() -> None:
    manifest = PublishedManifest(version="1.0.0", exports={"./*": "./build/*.js"})
    files = frozenset({"build/a.js", "sub/package.json"})
    assert ships(files, manifest, "./a")
    assert not ships(files, manifest, "./b")
    bare = PublishedManifest(version="1.0.0")
    assert ships(files, bare, "./sub")  # a folder with its own package.json
    assert not ships(files, bare, "./build")  # a folder without an index or package.json


def test_ships_appends_the_rest_of_the_path_to_a_folder_mapping() -> None:
    # react-toastify 9.1.3 and 10.0.1 (real `exports` entry): a deprecated folder
    # mapping. mozilla/fx-private-relay imports "react-toastify/scss/main.scss",
    # which both versions ship; resolving to the folder itself reported it missing.
    manifest = PublishedManifest(
        version="10.0.1",
        exports={".": "./dist/react-toastify.js", "./scss/": "./scss/"},
    )
    files = frozenset({"scss/main.scss", "scss/_toast.scss", "dist/react-toastify.js"})
    assert ships(files, manifest, "./scss/main.scss")
    assert not ships(files, manifest, "./scss/minimal.scss")


def test_only_deep_imports_both_maps_allow_need_the_files(tmp_path: Path) -> None:
    _write(tmp_path, "src/App.tsx", APP)
    usages = index_js_repository(tmp_path, ["antd"]).usages
    assert needs_file_lists(_notes(), usages, "antd") == [
        "antd/dist/antd.css",
        "antd/es/button",
        "antd/lib/locale/en_US",
    ]
    # A map that hides the paths: the exports check judges them, no download needed.
    mapped = ANTD_5.model_copy(update={"exports": {".": "./dist/antd.js"}})
    assert needs_file_lists(_notes(end=mapped), usages, "antd") == []
    assert needs_file_lists(ReleaseNotes(package="antd"), usages, "antd") == []


def test_a_deep_import_of_a_file_the_new_version_dropped_is_affected(tmp_path: Path) -> None:
    _write(tmp_path, "src/App.tsx", APP)
    _write(tmp_path, "src/types.ts", TYPES)
    usages = index_js_repository(tmp_path, ["antd"]).usages
    files = PackageFiles(start=ANTD_4_FILES, end=ANTD_5_FILES)

    [result] = entry_point_results(_notes(), usages, "antd", None, files)
    assert result.claim.source == "tarball"
    assert result.claim.id == "M1"
    assert result.status == ClaimStatus.AFFECTED
    assert result.claim.symbols == ["antd/dist/antd.css", "antd/lib/locale/en_US"]
    assert result.claim.summary == (
        "antd 5.0.0 no longer ships `./dist/antd.css`, `./lib/locale/en_US` "
        "(in the 4.24.16 package)"
    )
    lines = {(m.usage.path, m.usage.line): m for m in result.matches}
    assert set(lines) == {("src/App.tsx", 2), ("src/App.tsx", 3), ("src/types.ts", 1)}
    assert lines["src/App.tsx", 2].strength == MatchStrength.DIRECT
    assert "4.24.16 shipped that file, 5.0.0 does not" in lines["src/App.tsx", 2].reason
    typed = lines["src/types.ts", 1]
    assert typed.strength == MatchStrength.SYMBOL
    assert "type-only" in typed.reason


def test_nothing_is_reported_without_files_or_when_the_start_did_not_ship_it(
    tmp_path: Path,
) -> None:
    _write(tmp_path, "src/App.tsx", 'import x from "antd/lib/custom-alias";\n')
    usages = index_js_repository(tmp_path, ["antd"]).usages
    files = PackageFiles(start=ANTD_4_FILES, end=ANTD_5_FILES)
    # Not in the start version either (a path alias, a typo, a file a plugin adds):
    # it cannot be the bump that broke it.
    assert entry_point_results(_notes(), usages, "antd", None, files) == []
    _write(tmp_path, "src/App.tsx", APP)
    usages = index_js_repository(tmp_path, ["antd"]).usages
    assert entry_point_results(_notes(), usages, "antd", None, None) == []


def test_the_exports_check_and_the_files_check_number_their_claims(tmp_path: Path) -> None:
    _write(tmp_path, "src/a.js", 'require("pkg/old");\nrequire("pkg/kept/x");\n')
    usages = index_js_repository(tmp_path, ["pkg"]).usages
    start = PublishedManifest(version="1.0.0")
    end = PublishedManifest(version="2.0.0", exports={"./kept/*": "./kept/*.js"})
    files = PackageFiles(start=frozenset({"old.js", "kept/x.js"}), end=frozenset({"kept/y.js"}))
    notes = ReleaseNotes(package="pkg", manifests=[start, end])
    hidden, gone = entry_point_results(notes, usages, "pkg", None, files)
    assert (hidden.claim.id, hidden.claim.source, hidden.claim.symbols) == (
        "M1",
        "package.json",
        ["pkg/old"],
    )
    assert (gone.claim.id, gone.claim.source, gone.claim.symbols) == (
        "M2",
        "tarball",
        ["pkg/kept/x"],
    )


def test_tarball_names_lists_files_relative_to_the_package_root() -> None:
    data = _tgz({"index.js": b"x", "lib/a.js": b"y", "/etc/passwd": b"z", "../up.js": b"u"})
    assert tarball_names(data) == ["index.js", "lib/a.js"]
    # Some old tarballs are packed under the package's name instead of package/.
    assert tarball_names(_tgz({"main.js": b"x"}, top="left-pad")) == ["main.js"]
    with pytest.raises(RegistryError, match="could not read the tarball"):
        tarball_names(b"not a tarball")


def test_npm_manifest_keeps_the_tarball_url() -> None:
    doc = {"main": "x.js", "dist": {"tarball": "https://registry.npmjs.org/x/-/x-1.0.0.tgz"}}
    manifest = npm_manifest("1.0.0", doc)
    assert manifest is not None
    assert manifest.tarball == "https://registry.npmjs.org/x/-/x-1.0.0.tgz"
    insecure = npm_manifest("1.0.0", {"dist": {"tarball": "http://example.test/x.tgz"}})
    assert insecure is not None
    assert insecure.tarball is None
    client = RegistryClient()
    assert client.npm_tarball_url("@scope/pkg", "2.1.0") == (
        "https://registry.npmjs.org/@scope/pkg/-/pkg-2.1.0.tgz"
    )
    client.close()


def test_tarball_files_downloads_once_and_caches(tmp_path: Path) -> None:
    calls: list[str] = []
    data = _tgz({"index.js": b"x", "dist/antd.css": b"y"})

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(str(request.url))
        return httpx.Response(200, content=data)

    url = "https://registry.npmjs.org/antd/-/antd-4.24.16.tgz"
    for _ in range(2):
        client = RegistryClient(
            transport=httpx.MockTransport(handler), sleep=lambda _: None, cache_dir=tmp_path
        )
        assert client.tarball_files(url) == ["dist/antd.css", "index.js"]
        client.close()
    assert calls == [url]  # the second client read the listing from the cache


def test_tarball_files_refuses_large_downloads_and_reports_errors() -> None:
    big = _tgz({"a.js": b"x" * 4096})

    def handler(request: httpx.Request) -> httpx.Response:
        if "missing" in request.url.path:
            return httpx.Response(404)
        return httpx.Response(200, content=big)

    client = RegistryClient(
        transport=httpx.MockTransport(handler), sleep=lambda _: None, max_tarball_bytes=64
    )
    with pytest.raises(RegistryError, match="larger than 64 bytes"):
        client.tarball_files("https://registry.npmjs.org/a/-/a-1.0.0.tgz")
    with pytest.raises(RegistryError, match="tarball not found"):
        client.tarball_files("https://registry.npmjs.org/missing/-/missing-1.0.0.tgz")
    client.close()


def _check(tmp_path: Path, registry: RegistryClient) -> Report:
    bump = Bump(
        ecosystem=Ecosystem.NPM,
        package="antd",
        from_version="4.24.16",
        to_version="5.0.0",
        source="x",
    )
    bump_report = check_bump(
        bump,
        target=Target(source="test", bumps=[bump]),
        code_root=tmp_path,
        chat=None,
        registry=registry,
        github=None,  # type: ignore[arg-type]
        settings=Settings(llm_cache="off"),
        notes=_notes(),
    )
    return Report(source="test", repository_root=str(tmp_path), bumps=[bump_report])


def test_check_lists_the_tarballs_and_reports_the_dropped_files(tmp_path: Path) -> None:
    _write(tmp_path, "src/App.tsx", APP)
    tarballs = {
        ANTD_4.tarball: _tgz({name: b"" for name in ANTD_4_FILES}),
        ANTD_5.tarball: _tgz({name: b"" for name in ANTD_5_FILES}),
    }

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=tarballs[str(request.url)])

    registry = RegistryClient(transport=httpx.MockTransport(handler), sleep=lambda _: None)
    report = _check(tmp_path / "src", registry)
    [bump] = report.bumps
    assert bump.verdict == "affected"
    [result] = bump.results
    assert result.claim.source == "tarball"

    text = render_text(report)
    assert "[affected] M1 removed: antd 5.0.0 no longer ships `./dist/antd.css`" in text
    assert "source: files in the published antd 4.24.16 and 5.0.0" in text
    assert "1 deep import(s) of files the new version no longer ships" in text
    assert "files in the published antd 4.24.16 and 5.0.0" in render_markdown(report)
    [claim] = assessment(report)["bumps"][0]["claims"]
    assert (claim["source"], claim["notes"]) == ("tarball", [])


def test_check_warns_when_the_tarballs_cannot_be_listed(tmp_path: Path) -> None:
    _write(tmp_path, "src/App.tsx", APP)

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(403)

    registry = RegistryClient(transport=httpx.MockTransport(handler), sleep=lambda _: None)
    report = _check(tmp_path / "src", registry)
    [bump] = report.bumps
    assert bump.results == []
    assert any(
        "could not list the files antd ships" in w and "3 deep import(s)" in w
        for w in bump.warnings
    )
    assert json.loads(report.model_dump_json())["bumps"][0]["warnings"]
