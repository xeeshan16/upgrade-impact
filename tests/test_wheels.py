from __future__ import annotations

import io
import json
import re
import zipfile
from collections.abc import Iterable
from pathlib import Path
from typing import Any

import httpx
import pytest

from upgrade_impact.config import Settings
from upgrade_impact.import_names import newest_wheel_version, resolve_import_names
from upgrade_impact.models import (
    Bump,
    ClaimStatus,
    Ecosystem,
    NotesSection,
    ReleaseNotes,
)
from upgrade_impact.pipeline import Target, check_bump
from upgrade_impact.providers.fake import ScriptedChat
from upgrade_impact.sources.registry import PackageInfo, RegistryClient, RegistryError, pypi_info
from upgrade_impact.sources.wheels import (
    TAIL_BYTES,
    WheelError,
    directory_names,
    find_directory,
    import_names_from_files,
    wheel_preference,
)

FILES = "https://files.pythonhosted.org/packages/ab/cd"


def wheel(names: Iterable[str], *, comment: int = 0) -> bytes:
    """A real zip archive with these members; a ``comment`` of that many bytes (it
    follows the end record) puts the central directory before the last 64 KB."""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name in names:
            archive.writestr(name, "")
        archive.comment = b"c" * comment
    return buffer.getvalue()


def _tail_names(data: bytes) -> list[str]:
    where = find_directory(data, 0)
    return directory_names(data[where.offset : where.offset + where.size], where.entries)


# -- reading the zip ----------------------------------------------------------


def test_central_directory_names_of_a_real_zip() -> None:
    data = wheel(["acme/__init__.py", "acme-1.0.dist-info/RECORD", "ünïcode/__init__.py"])
    assert _tail_names(data) == [
        "acme/__init__.py",
        "acme-1.0.dist-info/RECORD",
        "ünïcode/__init__.py",
    ]


def test_the_end_record_is_found_behind_the_longest_comment() -> None:
    data = wheel(["acme/__init__.py"], comment=65_535)
    tail_start = max(0, len(data) - TAIL_BYTES)
    where = find_directory(data[tail_start:], tail_start)
    assert where.entries == 1


def test_zip64_end_records_are_followed(monkeypatch: pytest.MonkeyPatch) -> None:
    # zipfile writes zip64 end records once the entry count passes this limit.
    monkeypatch.setattr(zipfile, "ZIP_FILECOUNT_LIMIT", 2)
    data = wheel(["a/__init__.py", "b/__init__.py", "c.py"])
    assert b"PK\x06\x06" in data
    assert _tail_names(data) == ["a/__init__.py", "b/__init__.py", "c.py"]


def test_not_a_zip() -> None:
    with pytest.raises(WheelError):
        find_directory(b"<html>not found</html>", 0)
    with pytest.raises(WheelError):
        directory_names(b"garbage that is not a directory entry at all" * 2)


# -- file list to import names --------------------------------------------------


@pytest.mark.parametrize(
    ("files", "expected"),
    [
        (["cyclonedx/__init__.py", "cyclonedx/model/bom.py"], ["cyclonedx"]),
        (["six.py", "six-1.17.0.dist-info/METADATA"], ["six"]),
        (["_cffi_backend.cpython-312-x86_64-linux-gnu.so", "cffi/__init__.py"], ["cffi"]),
        (["yaml/__init__.py", "_yaml/__init__.py"], ["yaml"]),
        # namespace packages are followed to the package inside
        (["google/protobuf/__init__.py", "google/_upb/_message.abi3.so"], ["google.protobuf"]),
        (
            ["google/cloud/storage/__init__.py", "google/cloud/_storage_v2/__init__.py"],
            ["google.cloud.storage"],
        ),
        (
            ["opentelemetry/exporter/otlp/proto/http/__init__.py"],
            ["opentelemetry.exporter.otlp.proto.http"],
        ),
        # PEP 561 stub-only packages are imported without the suffix
        (["requests-stubs/__init__.pyi", "requests-stubs/api.pyi"], ["requests"]),
        # a tests package shipped by mistake is not the library's import name
        (["acme/__init__.py", "tests/__init__.py", "tests/test_acme.py"], ["acme"]),
        (["cron_descriptor/__init__.py", "tools/__init__.py"], ["cron_descriptor"]),
        # private names only when nothing else is there
        (["_pytest/__init__.py", "pytest/__init__.py", "py.py"], ["py", "pytest"]),
        (["_private/__init__.py"], ["_private"]),
        # modules installed from the .data folder
        (["acme-1.0.data/purelib/acme/__init__.py", "acme-1.0.data/scripts/acme"], ["acme"]),
        # not installed as modules, or unsafe
        (["acme-1.0.dist-info/top_level.txt", "acme.pth", "README.md"], []),
        (["../evil/__init__.py", "/abs/__init__.py", "bad-name/__init__.py"], []),
        (["data/x.json", "data/y.json"], []),
    ],
)
def test_import_names_from_files(files: list[str], expected: list[str]) -> None:
    assert import_names_from_files(files) == expected


def test_wheel_preference() -> None:
    assert wheel_preference("acme-1.0-py3-none-any.whl") == 0
    assert wheel_preference("acme-1.0-cp312-cp312-manylinux_2_17_x86_64.whl") == 1
    assert wheel_preference("acme-1.0-cp312-cp312-win_amd64.whl") == 2
    assert wheel_preference("acme-1.0.tar.gz") == 9


def test_pypi_info_keeps_one_usable_wheel_per_version() -> None:
    def file(name: str, **extra: Any) -> dict[str, Any]:
        return {
            "filename": name,
            "packagetype": "bdist_wheel" if name.endswith(".whl") else "sdist",
            "url": f"{FILES}/{name}",
            **extra,
        }

    data = {
        "info": {"name": "acme"},
        "releases": {
            "1.0": [
                file("acme-1.0-cp312-cp312-win_amd64.whl"),
                file("acme-1.0-py3-none-any.whl"),
                file("acme-1.0.tar.gz"),
            ],
            "1.1": [file("acme-1.1-py3-none-any.whl", yanked=True), file("acme-1.1.tar.gz")],
            "1.2": [file("acme-1.2.tar.gz")],
        },
    }
    info = pypi_info(data, "acme")
    assert info.wheels == {"1.0": f"{FILES}/acme-1.0-py3-none-any.whl"}


# -- range requests -------------------------------------------------------------


class RangeServer:
    """Serves files the way files.pythonhosted.org does, or worse."""

    def __init__(self, files: dict[str, bytes], *, mode: str = "ranges") -> None:
        self.files = files
        self.mode = mode
        self.ranges: list[str] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        data = self.files.get(str(request.url))
        if data is None:
            return httpx.Response(404)
        spec = request.headers.get("range", "")
        self.ranges.append(spec)
        if self.mode == "ignore":
            return httpx.Response(200, content=data)
        match = re.fullmatch(r"bytes=(\d*)-(\d*)", spec)
        assert match is not None
        first, last = match.groups()
        if not first:
            if self.mode == "strict" and int(last) > len(data):
                return httpx.Response(416, headers={"content-range": f"bytes */{len(data)}"})
            start, end = max(0, len(data) - int(last)), len(data) - 1
        else:
            start, end = int(first), min(int(last), len(data) - 1)
        body = data[start : end + 1]
        if self.mode == "overlong":
            body += b"x" * 10
        return httpx.Response(
            206,
            content=body,
            headers={"content-range": f"bytes {start}-{end}/{len(data)}"},
        )


def _client(server: RangeServer, cache: Path | None = None) -> RegistryClient:
    return RegistryClient(
        transport=httpx.MockTransport(server), sleep=lambda _: None, cache_dir=cache
    )


def test_a_small_wheel_is_read_in_one_request(tmp_path: Path) -> None:
    url = f"{FILES}/acme-1.0-py3-none-any.whl"
    server = RangeServer({url: wheel(["acme/__init__.py", "acme-1.0.dist-info/RECORD"])})
    assert _client(server).wheel_import_names(url) == ["acme"]
    assert server.ranges == [f"bytes=-{TAIL_BYTES}"]


def test_a_large_wheel_fetches_only_its_directory(tmp_path: Path) -> None:
    url = f"{FILES}/big-1.0-py3-none-any.whl"
    modules = [f"big/module_{i:03d}.py" for i in range(100)]
    data = wheel(["big/__init__.py", *modules], comment=65_000)
    server = RangeServer({url: data})
    client = _client(server, tmp_path)
    assert client.wheel_import_names(url) == ["big"]
    assert len(server.ranges) == 2
    start, end = map(int, server.ranges[1].removeprefix("bytes=").split("-"))
    # the central directory alone: after the local entries, before the end record
    assert start > 0
    assert end < len(data) - 65_000
    # cached on disk: no request the second time
    assert _client(server, tmp_path).wheel_import_names(url) == ["big"]
    assert len(server.ranges) == 2


def test_a_416_for_a_suffix_longer_than_the_file_asks_again_by_offset() -> None:
    url = f"{FILES}/types_requests-2.33.0-py3-none-any.whl"
    server = RangeServer({url: wheel(["requests-stubs/__init__.pyi"])}, mode="strict")
    assert _client(server).wheel_import_names(url) == ["requests"]
    assert server.ranges[0] == f"bytes=-{TAIL_BYTES}"
    assert server.ranges[1].startswith("bytes=0-")


@pytest.mark.parametrize("mode", ["ignore", "overlong"])
def test_servers_that_do_not_honour_ranges_are_refused(mode: str) -> None:
    url = f"{FILES}/acme-1.0-py3-none-any.whl"
    server = RangeServer({url: wheel(["acme/__init__.py"])}, mode=mode)
    with pytest.raises(RegistryError):
        _client(server).wheel_import_names(url)


# -- choosing the names -----------------------------------------------------------


class FakeRegistry:
    def __init__(self, wheels: dict[str, list[str] | Exception], package_error: bool = False):
        self.info = PackageInfo(
            ecosystem=Ecosystem.PYPI,
            name="x",
            wheels={v: f"{FILES}/{v}.whl" for v in wheels},
            unavailable=set(),
        )
        self.wheels = wheels
        self.package_error = package_error
        self.read: list[str] = []

    def package(self, ecosystem: Ecosystem, name: str) -> PackageInfo:
        if self.package_error:
            raise RegistryError("offline")
        return self.info

    def wheel_import_names(self, url: str) -> list[str]:
        version = url.rsplit("/", 1)[-1].removesuffix(".whl")
        self.read.append(version)
        names = self.wheels[version]
        if isinstance(names, Exception):
            raise names
        return names


def _resolve(registry: FakeRegistry | None, package: str, *versions: str | None) -> Any:
    return resolve_import_names(package, versions, registry)  # type: ignore[arg-type]


def test_given_names_win_and_touch_no_network() -> None:
    registry = FakeRegistry({"1.0": ["other"]})
    chosen = resolve_import_names("acme", ["1.0"], registry, ["acme_x"])  # type: ignore[arg-type]
    assert (chosen.names, chosen.source, registry.read) == (["acme_x"], "option", [])


def test_both_versions_wheels_are_read_so_a_rename_is_seen() -> None:
    registry = FakeRegistry({"1.0": ["oldname"], "2.0": ["newname"]})
    chosen = _resolve(registry, "acme-lib", "1.0", "2.0")
    assert chosen.names == ["oldname", "newname"]
    assert (chosen.source, chosen.wheels, chosen.warnings) == ("wheel", ["1.0", "2.0"], [])


def test_the_table_adds_names_the_wheel_does_not_show() -> None:
    # pywin32 puts win32api on sys.path through a .pth file
    registry = FakeRegistry({"311": ["pythoncom", "win32"]})
    chosen = _resolve(registry, "pywin32", "310", "311")
    assert chosen.names == ["pythoncom", "win32", "win32api", "win32con", "pywintypes"]


def test_no_wheel_falls_back_to_the_table_then_a_reported_guess() -> None:
    table = _resolve(FakeRegistry({}), "PyYAML", "6.0", "6.1")
    assert (table.names, table.source, table.warnings) == (["yaml"], "table", [])
    guess = _resolve(FakeRegistry({}, package_error=True), "acme-lib", "1.0", "2.0")
    assert guess.source == "guess"
    assert guess.names == ["acme_lib", "acme.lib"]
    assert "--import-name" in guess.warnings[0]
    assert _resolve(None, "acme-lib", "1.0").source == "guess"


def test_an_unreadable_wheel_is_reported_and_the_other_one_used() -> None:
    registry = FakeRegistry({"1.0": RegistryError("HTTP 500"), "2.0": ["acme"]})
    chosen = _resolve(registry, "acme-lib", "1.0", "2.0")
    assert (chosen.names, chosen.source, chosen.wheels) == (["acme"], "wheel", ["2.0"])
    assert "1.0" in chosen.warnings[0]


def test_versions_written_short_find_their_release() -> None:
    # a title's "6.33 -> 7.34" is PyPI's 6.33.0 and 7.34.0
    registry = FakeRegistry({"6.33.0": ["google.protobuf"], "7.34.0": ["google.protobuf"]})
    chosen = _resolve(registry, "protobuf", "6.33", "7.34")
    assert (chosen.source, chosen.wheels) == ("wheel", ["6.33", "7.34"])


def test_a_wheel_with_no_modules_is_said_to_be_one() -> None:
    # fastmcp 4 is a wheel of metadata only; the distribution it depends on installs
    # the module, so the guess stands, with the reason
    chosen = _resolve(FakeRegistry({"4.2.11": []}), "fastmcp", "4.2.9", "4.2.11")
    assert (chosen.names, chosen.source) == (["fastmcp"], "guess")
    assert "installs no modules" in chosen.warnings[0]


def test_no_version_reads_the_newest_final_release() -> None:
    info = PackageInfo(
        ecosystem=Ecosystem.PYPI,
        name="x",
        wheels={v: "u" for v in ["1.9", "1.10", "2.0rc1", "bogus", "1.11"]},
        unavailable={"1.11"},
    )
    assert newest_wheel_version(info) == "1.10"
    registry = FakeRegistry({"1.0": ["acme"], "0.9": ["old"]})
    assert _resolve(registry, "acme-lib").names == ["acme"]


def test_long_name_lists_are_shortened_in_text() -> None:
    from upgrade_impact.render import _names_text

    assert _names_text(["a", "b", "c", "d"]) == "a, b, c, d"
    assert _names_text([f"otel.{n}" for n in "abcdefg"]) == "otel.a, otel.b, otel.c and 4 more"


# -- end to end -------------------------------------------------------------------


def test_a_package_imported_under_another_name_is_found_end_to_end(tmp_path: Path) -> None:
    """Before the wheel was read, ``acme-widgets`` was looked for as ``acme_widgets``
    and ``acme.widgets``, found nowhere, and a verified removal settled as no impact."""
    project = tmp_path / "project"
    project.mkdir()
    (project / "app.py").write_text("import widgets\n\nwidgets.make_widget(size=3)\n")
    urls = {v: f"{FILES}/acme_widgets-{v}-py3-none-any.whl" for v in ("1.0.0", "2.0.0")}
    document = {
        "info": {"name": "acme-widgets"},
        "releases": {
            v: [{"filename": u.rsplit("/", 1)[-1], "packagetype": "bdist_wheel", "url": u}]
            for v, u in urls.items()
        },
    }
    files = {u: wheel(["widgets/__init__.py", "widgets/core.py"]) for u in urls.values()}
    server = RangeServer(files)

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "pypi.org":
            assert request.url.path == "/pypi/acme-widgets/json"
            return httpx.Response(200, text=json.dumps(document))
        return server(request)

    registry = RegistryClient(transport=httpx.MockTransport(handler), sleep=lambda _: None)
    notes = ReleaseNotes.from_sections(
        "acme-widgets",
        [
            NotesSection(
                version="2.0.0",
                source="github-release",
                lines=["## Breaking", "- Removed `make_widget`; use `build_widget`."],
            )
        ],
    )
    claim = {
        "evidence": [{"line": 2, "quote": "Removed `make_widget`"}],
        "summary": "make_widget was removed",
        "kind": "removed",
        "symbols": ["widgets.make_widget"],
        "parameters": [],
    }
    bump = Bump(
        ecosystem=Ecosystem.PYPI,
        package="acme-widgets",
        from_version="1.0.0",
        to_version="2.0.0",
        source="title",
    )
    report = check_bump(
        bump,
        target=Target(source="test", bumps=[bump]),
        code_root=project,
        chat=ScriptedChat([json.dumps({"breaking_lines": [2], "claims": [claim]})]),
        registry=registry,
        github=None,  # type: ignore[arg-type]
        settings=Settings(llm_cache="off", recheck="off"),
        notes=notes,
    )
    assert report.index.import_names == ["widgets"]
    assert report.index.import_names_source == "wheel"
    assert report.verdict == "affected"
    (result,) = [r for r in report.results if r.status == ClaimStatus.AFFECTED]
    assert {(m.usage.path, m.usage.line) for m in result.matches} == {("app.py", 3)}
    assert not any("guessed" in w for w in report.warnings)
