from __future__ import annotations

import json
from pathlib import Path

from upgrade_impact.config import Settings
from upgrade_impact.index.python import import_names_for, index_repository
from upgrade_impact.models import (
    Bump,
    ClaimStatus,
    Ecosystem,
    NotesSection,
    ReleaseNotes,
    UsageKind,
)
from upgrade_impact.pipeline import Target, check_bump
from upgrade_impact.providers.fake import ScriptedChat


def test_index_resolves_aliases_calls_and_keywords(sample_repo: Path) -> None:
    index = index_repository(sample_repo, ["httpx"])
    by_place = {(u.path, u.line, u.symbol, u.kind): u for u in index.usages}

    proxies_call = by_place[("app/http.py", 9, "httpx.Client", UsageKind.CALL)]
    assert proxies_call.keywords == ["proxies", "timeout"]
    assert proxies_call.snippet == "return httpx.Client(proxies=proxy_url, timeout=10)"
    assert proxies_call.column == 12

    aliased = by_place[("app/http.py", 13, "httpx.AsyncClient", UsageKind.CALL)]
    assert aliased.keywords == ["**"]

    assert ("app/http.py", 4, "httpx.AsyncClient", UsageKind.IMPORT) in by_place
    assert ("app/http.py", 17, "httpx.HTTPStatusError", UsageKind.NAME) in by_place
    assert ("app/http.py", 8, "httpx.Client", UsageKind.ATTRIBUTE) in by_place  # annotation
    nested = by_place[("app/http.py", 23, "httpx.Timeout", UsageKind.CALL)]
    assert nested.keywords == []
    assert by_place[("app/http.py", 23, "httpx.get", UsageKind.CALL)].keywords == ["timeout"]

    module_alias = by_place[("tests/test_app.py", 8, "httpx.Client", UsageKind.CALL)]
    assert module_alias.keywords == ["transport"]

    # `async with AC(**options) as client` makes client.get a call to AsyncClient.get.
    method = by_place[("app/http.py", 14, "httpx.AsyncClient.get", UsageKind.CALL)]
    assert method.via == "client is a httpx.AsyncClient at line 13"


def test_index_skips_vendored_dirs_unrelated_files_and_reports_parse_errors(
    sample_repo: Path,
) -> None:
    index = index_repository(sample_repo, ["httpx"])
    paths = {u.path for u in index.usages}
    assert paths == {"app/http.py", "tests/test_app.py"}
    assert index.stats.parse_errors == 1  # app/broken.py
    assert index.stats.files_importing == 2
    assert index.stats.files_scanned == 4  # site-packages is skipped
    assert index.stats.usages == len(index.usages)


def test_dotted_import_names(tmp_path: Path) -> None:
    (tmp_path / "m.py").write_text(
        "import google.protobuf.message\n"
        "from google.protobuf import json_format as jf\n"
        "import google.auth\n"
        "jf.MessageToDict(google.protobuf.message.Message(), preserving_proto_field_name=True)\n"
        "google.auth.default()\n"
    )
    index = index_repository(tmp_path, ["google.protobuf"])
    calls = [(u.symbol, u.keywords) for u in index.usages if u.kind == UsageKind.CALL]
    assert ("google.protobuf.json_format.MessageToDict", ["preserving_proto_field_name"]) in calls
    assert ("google.protobuf.message.Message", []) in calls
    assert not any(u.symbol.startswith("google.auth") for u in index.usages)


def test_star_imports_relative_imports_and_shadowing(tmp_path: Path) -> None:
    (tmp_path / "a.py").write_text(
        "from yaml import *\nfrom . import yaml\nfrom .yaml import load\nload('x')\n"
    )
    index = index_repository(tmp_path, ["yaml"])
    assert [(u.symbol, u.kind) for u in index.usages] == [("yaml.*", UsageKind.IMPORT)]


def test_import_names_for() -> None:
    assert import_names_for("PyYAML") == ["yaml"]
    assert import_names_for("httpx") == ["httpx"]
    assert import_names_for("python-dateutil") == ["dateutil"]
    assert import_names_for("typing_extensions") == ["typing_extensions"]
    assert import_names_for("python-gitlab") == ["python_gitlab", "gitlab", "python.gitlab"]
    assert import_names_for("zope-interface") == ["zope_interface", "zope.interface"]
    # Found on pypa/pip-audit: the project is cyclonedx-python-lib, the package `cyclonedx`.
    assert import_names_for("cyclonedx-python-lib") == ["cyclonedx"]


def test_instance_method_calls_are_resolved_from_visible_classes(tmp_path: Path) -> None:
    (tmp_path / "svc.py").write_text(
        "import httpx\n"
        "from typing import Optional\n"
        "\n"
        "def make() -> httpx.Client:\n"
        "    return httpx.Client()\n"
        "\n"
        "class Api:\n"
        "    def __init__(self) -> None:\n"
        "        self.http = httpx.AsyncClient(base_url='x')\n"
        "\n"
        "    async def go(self, other: Optional[httpx.Client], third: 'httpx.Client | None'):\n"
        "        await self.http.post('/a', data={'k': 1})\n"
        "        other.get('/b', allow_redirects=True)\n"
        "        third.stream('GET', '/c')\n"
        "\n"
        "c = make()\n"
        "c.request('GET', '/d', **opts)\n"
        "httpx.Client().close()\n"
        "send(c)\n"
        "unrelated.get('/e')\n"
    )
    index = index_repository(tmp_path, ["httpx"])
    calls = {(u.line, u.symbol): u for u in index.usages if u.kind == UsageKind.CALL}
    assert calls[(12, "httpx.AsyncClient.post")].keywords == ["data"]
    assert calls[(12, "httpx.AsyncClient.post")].via == ("self.http = httpx.AsyncClient at line 9")
    assert calls[(13, "httpx.Client.get")].keywords == ["allow_redirects"]
    assert calls[(13, "httpx.Client.get")].via == "other is annotated httpx.Client at line 11"
    assert (14, "httpx.Client.stream") in calls
    assert calls[(17, "httpx.Client.request")].keywords == ["**"]
    assert calls[(17, "httpx.Client.request")].via == "c = httpx.Client at line 16"
    assert (18, "httpx.Client.close") in calls
    # Passing the instance around is not a use of the class name.
    assert not any(u.line == 19 for u in index.usages)
    assert not any(u.line == 20 for u in index.usages)


def test_local_reexports_are_followed(tmp_path: Path) -> None:
    pkg = tmp_path / "src" / "app"
    pkg.mkdir(parents=True)
    (pkg / "__init__.py").write_text("")
    (pkg / "compat.py").write_text("from httpx import Client as HttpClient, Timeout\n")
    (pkg / "service.py").write_text(
        "from .compat import HttpClient\n"
        "from app.compat import Timeout as T\n"
        "client = HttpClient(proxies='http://p', timeout=T(5))\n"
    )
    index = index_repository(tmp_path, ["httpx"])
    service = [u for u in index.usages if u.path == "src/app/service.py"]
    calls = {(u.symbol, tuple(u.keywords)) for u in service if u.kind == UsageKind.CALL}
    assert ("httpx.Client", ("proxies", "timeout")) in calls
    assert ("httpx.Timeout", ()) in calls
    imports = [u for u in service if u.kind == UsageKind.IMPORT]
    assert {u.via for u in imports} == {"re-exported by src/app/compat.py"}


def _write(root: Path, files: dict[str, str]) -> None:
    for name, text in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)


def _calls(index_root: Path, package: str = "httpx") -> dict[tuple[str, int], tuple[str, str]]:
    index = index_repository(index_root, [package])
    return {
        (u.path, u.line): (u.symbol, u.via or "") for u in index.usages if u.kind == UsageKind.CALL
    }


def test_instance_imported_from_another_module(tmp_path: Path) -> None:
    _write(
        tmp_path,
        {
            "app/__init__.py": "",
            "app/deps.py": "import httpx\n\nclient = httpx.AsyncClient(timeout=5)\n",
            "app/routes.py": (
                "from .deps import client\n"
                "from app.deps import client as http\n"
                "\n"
                "async def fetch(url):\n"
                "    await client.get(url, allow_redirects=True)\n"
                "    return await http.post(url)\n"
            ),
        },
    )
    calls = _calls(tmp_path)
    assert calls[("app/deps.py", 3)][0] == "httpx.AsyncClient"
    symbol, via = calls[("app/routes.py", 5)]
    assert symbol == "httpx.AsyncClient.get"
    assert via == "client is the httpx.AsyncClient imported from app/deps.py:3"
    assert calls[("app/routes.py", 6)][0] == "httpx.AsyncClient.post"
    index = index_repository(tmp_path, ["httpx"])
    get = next(u for u in index.usages if u.path == "app/routes.py" and u.line == 5)
    assert get.keywords == ["allow_redirects"]
    assert index.stats.files_importing == 2


def test_module_imported_as_a_name(tmp_path: Path) -> None:
    _write(
        tmp_path,
        {
            "src/svc/__init__.py": "",
            "src/svc/deps.py": (
                "import httpx\n"
                "try:\n"
                "    client: httpx.Client = httpx.Client()\n"
                "except ImportError:\n"
                "    client = None\n"
            ),
            "src/svc/a.py": "from svc import deps\n\ndeps.client.get('/a')\n",
            "src/svc/b.py": "import svc.deps as d\n\nd.client.stream('GET', '/b')\n",
        },
    )
    calls = _calls(tmp_path)
    assert calls[("src/svc/a.py", 3)][0] == "httpx.Client.get"
    assert calls[("src/svc/b.py", 3)] == (
        "httpx.Client.stream",
        "d.client is the httpx.Client imported from src/svc/deps.py:3",
    )


def test_factories_and_chains_of_modules(tmp_path: Path) -> None:
    _write(
        tmp_path,
        {
            "pkg/__init__.py": "",
            "pkg/factory.py": (
                "import httpx\n"
                "\n"
                "def make_client() -> httpx.Client:\n"
                "    return httpx.Client()\n"
                "\n"
                "async def make_async() -> 'httpx.AsyncClient':\n"
                "    return httpx.AsyncClient()\n"
            ),
            # Never mentions httpx: found only through what factory.py defines.
            "pkg/shared.py": "from pkg.factory import make_client\n\nCLIENT = make_client()\n",
            "pkg/use.py": (
                "from pkg import factory\n"
                "from pkg.factory import make_async\n"
                "from pkg.shared import CLIENT\n"
                "\n"
                "c = factory.make_client()\n"
                "c.get('/x')\n"
                "\n"
                "async def run():\n"
                "    ac = await make_async()\n"
                "    await ac.aclose()\n"
                "    CLIENT.close()\n"
            ),
        },
    )
    calls = _calls(tmp_path)
    assert calls[("pkg/use.py", 6)] == (
        "httpx.Client.get",
        "c = httpx.Client at line 5 (factory.make_client() defined at pkg/factory.py:3)",
    )
    assert calls[("pkg/use.py", 10)][0] == "httpx.AsyncClient.aclose"
    assert calls[("pkg/use.py", 11)] == (
        "httpx.Client.close",
        "CLIENT is the httpx.Client imported from pkg/shared.py:3",
    )


def test_shared_names_that_are_not_package_instances_are_ignored(tmp_path: Path) -> None:
    _write(
        tmp_path,
        {
            "app/__init__.py": "",
            "app/deps.py": (
                "import httpx\n"
                "\n"
                "settings = dict(timeout=httpx.Timeout(5))\n"
                "transport = make_transport()\n"
                "def helper(client: httpx.Client):\n"
                "    session = httpx.Client()\n"
                "    return session\n"
            ),
            "app/use.py": (
                "from app.deps import settings, transport, helper\n"
                "settings.get('timeout')\n"
                "transport.close()\n"
                "helper(None).get('/')\n"
            ),
        },
    )
    calls = _calls(tmp_path)
    assert not any(path == "app/use.py" for path, _ in calls)


def test_barrels_re_export_shared_instances_up_to_the_hop_limit(tmp_path: Path) -> None:
    files = {
        "m/__init__.py": "",
        "m/m0.py": "import httpx\n\nc0 = httpx.Client()\n",
    }
    for n in range(1, 6):
        files[f"m/m{n}.py"] = f"from m.m{n - 1} import c0\n\nc0.get('/')\n"
    _write(tmp_path, files)
    calls = _calls(tmp_path)
    reached = sorted(path for path, line in calls if line == 3 and path != "m/m0.py")
    assert reached == ["m/m1.py", "m/m2.py", "m/m3.py"]  # MAX_SHARE_HOPS == 3
    assert calls[("m/m3.py", 3)][1] == "c0 is the httpx.Client imported from m/m0.py:3"


def test_a_renamed_parameter_reaches_a_client_shared_between_modules(tmp_path: Path) -> None:
    """Before cross-module instances, ``client.get`` in routes.py was not a usage,
    so a verified rename claim found nothing and the bump settled as "no impact"."""
    _write(
        tmp_path,
        {
            "app/__init__.py": "",
            "app/deps.py": "import httpx\n\nclient = httpx.AsyncClient(timeout=5)\n",
            "app/routes.py": (
                "from .deps import client\n"
                "\n"
                "\n"
                "async def fetch(url):\n"
                "    return await client.get(url, allow_redirects=True)\n"
            ),
        },
    )
    notes = ReleaseNotes.from_sections(
        "httpx",
        [
            NotesSection(
                version="0.20.0",
                source="changelog",
                lines=[
                    "### Changed",
                    "* The `allow_redirects` flag is now `follow_redirects`"
                    " and defaults to `False`.",
                ],
            )
        ],
    )
    claim = {
        "evidence": [{"line": 2, "quote": "The `allow_redirects` flag is now `follow_redirects`"}],
        "summary": "allow_redirects was renamed to follow_redirects",
        "kind": "renamed",
        "symbols": ["httpx.AsyncClient.get"],
        "parameters": ["allow_redirects"],
    }
    bump = Bump(
        ecosystem=Ecosystem.PYPI,
        package="httpx",
        from_version="0.19.0",
        to_version="0.20.0",
        source="title",
    )
    decision = {
        "candidate": "K1",
        "verdict": "affected",
        "code_line": 5,
        "code_quote": "client.get(url, allow_redirects=True)",
        "note_line": 2,
        "note_quote": "The `allow_redirects` flag is now `follow_redirects`",
        "notes_api": "",
        "reason": "the call passes allow_redirects",
    }
    chat = ScriptedChat(
        [
            json.dumps({"breaking_lines": [2], "claims": [claim]}),
            json.dumps({"decisions": [decision]}),
        ]
    )
    report = check_bump(
        bump,
        target=Target(source="test", bumps=[bump]),
        code_root=tmp_path,
        chat=chat,
        registry=None,  # type: ignore[arg-type]
        github=None,  # type: ignore[arg-type]
        settings=Settings(llm_cache="off", recheck="off"),
        notes=notes,
    )
    # The notes do not say which API lost the flag, so the call is a lead for a
    # person, not a verdict: "review", where it used to be "no impact".
    assert report.verdict == "review"
    (result,) = report.results
    assert result.status == ClaimStatus.POSSIBLE
    (match,) = result.matches
    assert (match.usage.path, match.usage.line) == ("app/routes.py", 5)
    # The review step is told where the instance comes from.
    review_prompt = chat.requests[1][-1].content
    assert "client is the httpx.AsyncClient imported from app/deps.py:3" in review_prompt


def test_only_files_importing_a_sharing_module_are_parsed(tmp_path: Path) -> None:
    _write(
        tmp_path,
        {
            "app/__init__.py": "",
            "app/deps.py": "import httpx\n\nclient = httpx.Client()\n",
            "app/multi.py": "from app import (\n    other,\n    deps,\n)\n\ndeps.client.close()\n",
            # Mentions deps and imports something, but not the deps module.
            "app/notes.py": "import os\n\n# see deps for the client\n",
            "app/broken.py": "from app.deps import client\nclient.get(\n",
        },
    )
    index = index_repository(tmp_path, ["httpx"])
    assert {(u.path, u.symbol) for u in index.usages if u.kind == UsageKind.CALL} == {
        ("app/deps.py", "httpx.Client"),
        ("app/multi.py", "httpx.Client.close"),
    }
    assert index.stats.parse_errors == 1  # broken.py was parsed, notes.py was not
