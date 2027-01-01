"""Find a package's source repository from the PyPI or npm registry."""

from __future__ import annotations

import hashlib
import io
import json
import re
import tarfile
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import quote

import httpx

from upgrade_impact import __version__
from upgrade_impact.models import Ecosystem, PublishedManifest
from upgrade_impact.sources.github import parse_github_repo
from upgrade_impact.sources.wheels import (
    MAX_DIRECTORY_BYTES,
    TAIL_BYTES,
    WheelError,
    directory_names,
    find_directory,
    import_names_from_files,
    wheel_preference,
)

# PyPI ``project_urls`` keys that usually point at the code, most specific first.
_SOURCE_KEYS = (
    "source",
    "source code",
    "sourcecode",
    "repository",
    "code",
    "github",
    "git",
    "homepage",
    "home",
)
_CHANGELOG_KEYS = ("changelog", "changes", "release notes", "releasenotes", "history", "news")

# A tarball is downloaded only to list its files (never extracted). The largest
# packages people deep-import from (antd, @mui/material, aws-sdk) are 5 to 20 MB.
MAX_TARBALL_BYTES = 50 * 1024 * 1024
# Bumped when what a cached listing holds changes.
_LISTING_CACHE_VERSION = "v1"


_CONTENT_RANGE = re.compile(r"bytes (\d+)-(\d+)/(\d+)\Z")
_UNSATISFIED = re.compile(r"bytes \*/(\d+)\Z")


class RegistryError(RuntimeError):
    pass


class _RangeTooLongError(RegistryError):
    """HTTP 416 to a suffix range: the file is shorter than the range asked for."""

    def __init__(self, total: int) -> None:
        super().__init__(f"file is {total} bytes")
        self.total = total


@dataclass(slots=True)
class PackageInfo:
    ecosystem: Ecosystem
    name: str
    repository: tuple[str, str] | None = None
    directory: str | None = None
    changelog_url: str | None = None
    versions: list[str] = field(default_factory=list)
    manifests: dict[str, PublishedManifest] = field(default_factory=dict)
    """npm only: each version's published entry-point fields."""
    unavailable: set[str] = field(default_factory=set)
    """Versions an installer would not pick: PyPI releases with no files or only
    yanked ones, npm versions marked deprecated."""
    wheels: dict[str, str] = field(default_factory=dict)
    """PyPI only: one wheel's URL per version (a pure wheel when there is one)."""


def _pick_repo(urls: dict[str, str]) -> tuple[str, str] | None:
    lowered = {k.strip().lower(): v for k, v in urls.items() if isinstance(v, str)}
    for key in _SOURCE_KEYS:
        repo = parse_github_repo(lowered.get(key))
        if repo:
            return repo
    for value in lowered.values():
        repo = parse_github_repo(value)
        if repo:
            return repo
    return None


def pypi_info(data: dict[str, Any], name: str) -> PackageInfo:
    info = data.get("info") or {}
    urls: dict[str, str] = dict(info.get("project_urls") or {})
    if info.get("home_page"):
        urls.setdefault("homepage", info["home_page"])
    changelog = next(
        (v for k, v in urls.items() if k.strip().lower() in _CHANGELOG_KEYS and v), None
    )
    releases: dict[str, Any] = dict(data.get("releases") or {})
    wheels: dict[str, str] = {}
    for version, files in releases.items():
        if not isinstance(files, list):
            continue
        candidates = [
            (wheel_preference(str(f.get("filename") or "")), str(f["url"]))
            for f in files
            if isinstance(f, dict)
            and f.get("packagetype") == "bdist_wheel"
            and not f.get("yanked")
            and isinstance(f.get("url"), str)
            and str(f["url"]).startswith("https://")
        ]
        if candidates:
            wheels[version] = min(candidates)[1]
    return PackageInfo(
        ecosystem=Ecosystem.PYPI,
        name=info.get("name") or name,
        repository=_pick_repo(urls),
        changelog_url=changelog,
        versions=list(releases.keys()),
        unavailable={
            version
            for version, files in releases.items()
            if not isinstance(files, list)
            or not files
            or all(isinstance(f, dict) and f.get("yanked") for f in files)
        },
        wheels=wheels,
    )


def npm_info(data: dict[str, Any], name: str) -> PackageInfo:
    repository = data.get("repository")
    url: str | None = None
    directory: str | None = None
    if isinstance(repository, str):
        url = repository
    elif isinstance(repository, dict):
        url = repository.get("url")
        directory = repository.get("directory")
    repo = parse_github_repo(url)
    if repo is None:
        repo = parse_github_repo(str(data.get("homepage") or ""))
    versions = data.get("versions") or {}
    return PackageInfo(
        ecosystem=Ecosystem.NPM,
        name=data.get("name") or name,
        repository=repo,
        directory=directory.strip("/") if isinstance(directory, str) else None,
        versions=list(versions.keys()),
        unavailable={
            v for v, doc in versions.items() if isinstance(doc, dict) and doc.get("deprecated")
        },
        manifests={
            v: manifest
            for v, doc in versions.items()
            if (manifest := npm_manifest(v, doc)) is not None
        },
    )


def npm_manifest(version: str, doc: Any) -> PublishedManifest | None:
    """The entry-point fields of one version document of an npm packument."""
    if not isinstance(doc, dict):
        return None
    kind = doc.get("type")
    main = doc.get("main")
    dist = doc.get("dist")
    tarball = dist.get("tarball") if isinstance(dist, dict) else None
    return PublishedManifest(
        version=version,
        type=kind if isinstance(kind, str) else None,
        main=main if isinstance(main, str) else None,
        exports=doc.get("exports"),
        tarball=tarball if isinstance(tarball, str) and tarball.startswith("https://") else None,
    )


def tarball_names(data: bytes) -> list[str]:
    """The regular files in an npm tarball, relative to the package root.

    npm packs everything under one top-level folder (``package/`` almost always,
    but some old tarballs use the package name), so that folder is dropped.
    Members are only listed, never extracted; absolute names, names with ``..``
    and members outside the package's folder are skipped all the same.
    """
    by_top: dict[str, set[str]] = {}
    try:
        with tarfile.open(fileobj=io.BytesIO(data), mode="r:*") as archive:
            for member in archive:
                name = member.name.replace("\\", "/")
                if not member.isfile() or name.startswith("/"):
                    continue
                parts = [p for p in name.split("/") if p not in ("", ".")]
                if len(parts) < 2 or ".." in parts:
                    continue
                by_top.setdefault(parts[0], set()).add("/".join(parts[1:]))
    except (tarfile.TarError, EOFError, OSError) as exc:
        raise RegistryError(f"could not read the tarball: {exc}") from exc
    if not by_top:
        return []
    top = max(by_top, key=lambda key: (len(by_top[key]), key == "package"))
    return sorted(by_top[top])


class RegistryClient:
    def __init__(
        self,
        *,
        pypi_url: str = "https://pypi.org",
        npm_url: str = "https://registry.npmjs.org",
        timeout_s: float = 30.0,
        transport: httpx.BaseTransport | None = None,
        sleep: Callable[[float], None] = time.sleep,
        cache_dir: Path | None = None,
        max_tarball_bytes: int = MAX_TARBALL_BYTES,
    ) -> None:
        self._pypi = pypi_url.rstrip("/")
        self._npm = npm_url.rstrip("/")
        self._cache_dir = cache_dir
        self._max_tarball_bytes = max_tarball_bytes
        self._client = httpx.Client(
            timeout=httpx.Timeout(timeout_s, connect=10.0),
            transport=transport,
            follow_redirects=True,
            headers={"User-Agent": f"upgrade-impact/{__version__}"},
        )
        self._sleep = sleep
        # One check reads a package's document for its versions and again for its
        # notes; keep it for the life of the client (one run).
        self._packages: dict[tuple[Ecosystem, str], PackageInfo] = {}
        self._packages_lock = threading.Lock()

    def _get_json(self, url: str, *, headers: dict[str, str] | None = None) -> dict[str, Any]:
        for attempt in range(3):
            try:
                response = self._client.get(url, headers=headers)
            except httpx.HTTPError as exc:
                if attempt == 2:
                    raise RegistryError(f"GET {url} failed: {exc}") from exc
                self._sleep(0.5 * 2**attempt)
                continue
            if response.status_code == 404:
                raise RegistryError(f"package not found: {url}")
            if response.status_code >= 500 and attempt < 2:
                self._sleep(0.5 * 2**attempt)
                continue
            if response.status_code >= 400:
                raise RegistryError(f"GET {url} returned HTTP {response.status_code}")
            data = response.json()
            if not isinstance(data, dict):
                raise RegistryError(f"unexpected payload from {url}")
            return data
        raise RegistryError(f"GET {url} failed")  # pragma: no cover - loop always returns

    def package(self, ecosystem: Ecosystem, name: str) -> PackageInfo:
        key = (ecosystem, name)
        with self._packages_lock:
            cached = self._packages.get(key)
        if cached is not None:
            return cached
        info = self._fetch_package(ecosystem, name)
        with self._packages_lock:
            self._packages.setdefault(key, info)
        return info

    def _fetch_package(self, ecosystem: Ecosystem, name: str) -> PackageInfo:
        if ecosystem == Ecosystem.PYPI:
            return pypi_info(self._get_json(f"{self._pypi}/pypi/{quote(name)}/json"), name)
        # The abbreviated document is much smaller than the full one but has no
        # "repository" field, so ask for the full one.
        encoded = quote(name, safe="@")
        encoded = encoded.replace("/", "%2F")
        return npm_info(self._get_json(f"{self._npm}/{encoded}"), name)

    def npm_tarball_url(self, name: str, version: str) -> str:
        """The registry's usual tarball URL, for manifests that do not carry one."""
        base = name.rsplit("/", 1)[-1]
        return f"{self._npm}/{name}/-/{base}-{version}.tgz"

    def tarball_files(self, url: str) -> list[str]:
        """The files one published version ships, from its tarball.

        Published versions are immutable, so a listing is cached on disk for good
        (when the client has a cache folder). Downloads larger than the limit are
        refused rather than read.
        """
        cached = self._listing_path(url)
        if cached is not None and cached.exists():
            try:
                data = json.loads(cached.read_text(encoding="utf-8"))
                if isinstance(data, list) and all(isinstance(n, str) for n in data):
                    return data
            except (OSError, ValueError):
                pass  # unreadable cache entry: download again
        names = tarball_names(self._download(url))
        if cached is not None:
            try:
                cached.parent.mkdir(parents=True, exist_ok=True)
                tmp = cached.with_suffix(".tmp")
                tmp.write_text(json.dumps(names), encoding="utf-8")
                tmp.replace(cached)
            except OSError:
                pass  # a cache that cannot be written only costs a download
        return names

    def _listing_path(self, url: str, kind: str = "tarballs") -> Path | None:
        if self._cache_dir is None:
            return None
        key = hashlib.sha256(f"{_LISTING_CACHE_VERSION}|{url}".encode()).hexdigest()[:24]
        return self._cache_dir / kind / f"{key}.json"

    def wheel_import_names(self, url: str) -> list[str]:
        """The top-level import names one wheel installs, from its file list.

        Only the zip's central directory is fetched, with one or two range requests
        (a server that ignores ``Range`` is refused, not downloaded from). Cached
        on disk for good, like tarball listings: a published file never changes.
        """
        cached = self._listing_path(url, "wheels")
        if cached is not None and cached.exists():
            try:
                data = json.loads(cached.read_text(encoding="utf-8"))
                if isinstance(data, list) and all(isinstance(n, str) for n in data):
                    return data
            except (OSError, ValueError):
                pass
        try:
            tail, tail_start, total = self._get_range(url, f"bytes=-{TAIL_BYTES}", TAIL_BYTES)
        except _RangeTooLongError as small:
            # Some CDNs answer a suffix range longer than the file with 416 instead
            # of the whole file; ask for all of it by offset.
            if small.total <= 0:
                raise RegistryError(f"GET {url}: empty file") from small
            tail, tail_start, total = self._get_range(
                url, f"bytes=0-{small.total - 1}", small.total
            )
        try:
            where = find_directory(tail, tail_start)
            if where.size > MAX_DIRECTORY_BYTES:
                raise RegistryError(f"wheel directory is larger than {MAX_DIRECTORY_BYTES} bytes")
            if where.offset + where.size > total:
                raise WheelError("central directory runs past the end of the file")
            if where.offset >= tail_start:
                rel = where.offset - tail_start
                directory = tail[rel : rel + where.size]
            else:
                end = where.offset + where.size - 1
                directory, _, _ = self._get_range(url, f"bytes={where.offset}-{end}", where.size)
            names = import_names_from_files(directory_names(directory, where.entries or None))
        except WheelError as exc:
            raise RegistryError(f"could not read the wheel {url}: {exc}") from exc
        if cached is not None:
            try:
                cached.parent.mkdir(parents=True, exist_ok=True)
                tmp = cached.with_suffix(".tmp")
                tmp.write_text(json.dumps(names), encoding="utf-8")
                tmp.replace(cached)
            except OSError:
                pass
        return names

    def _get_range(self, url: str, spec: str, expected: int) -> tuple[bytes, int, int]:
        """One byte range of ``url``: the bytes, their offset and the file's size."""
        for attempt in range(3):
            try:
                with self._client.stream("GET", url, headers={"Range": spec}) as response:
                    if response.status_code >= 500 and attempt < 2:
                        self._sleep(0.5 * 2**attempt)
                        continue
                    return _read_range(url, response, expected)
            except httpx.HTTPError as exc:
                if attempt == 2:
                    raise RegistryError(f"GET {url} failed: {exc}") from exc
                self._sleep(0.5 * 2**attempt)
        raise RegistryError(f"GET {url} failed")  # pragma: no cover - loop always returns

    def _download(self, url: str) -> bytes:
        limit = self._max_tarball_bytes
        for attempt in range(3):
            try:
                with self._client.stream("GET", url) as response:
                    if response.status_code == 404:
                        raise RegistryError(f"tarball not found: {url}")
                    if response.status_code >= 500 and attempt < 2:
                        self._sleep(0.5 * 2**attempt)
                        continue
                    if response.status_code >= 400:
                        raise RegistryError(f"GET {url} returned HTTP {response.status_code}")
                    declared = response.headers.get("content-length", "")
                    if declared.isdigit() and int(declared) > limit:
                        raise RegistryError(f"tarball is larger than {limit} bytes: {url}")
                    buffer = bytearray()
                    for chunk in response.iter_bytes():
                        buffer.extend(chunk)
                        if len(buffer) > limit:
                            raise RegistryError(f"tarball is larger than {limit} bytes: {url}")
                    return bytes(buffer)
            except httpx.HTTPError as exc:
                if attempt == 2:
                    raise RegistryError(f"GET {url} failed: {exc}") from exc
                self._sleep(0.5 * 2**attempt)
        raise RegistryError(f"GET {url} failed")  # pragma: no cover - loop always returns

    def close(self) -> None:
        self._client.close()


def _read_range(url: str, response: httpx.Response, expected: int) -> tuple[bytes, int, int]:
    """The body of a 206 answer, checked against its Content-Range and the size asked
    for; anything else (a 200 with the whole file, a short or long body) is refused."""
    if response.status_code == 404:
        raise RegistryError(f"file not found: {url}")
    if response.status_code == 416:
        unsatisfied = _UNSATISFIED.match(response.headers.get("content-range", ""))
        if unsatisfied is not None:
            raise _RangeTooLongError(int(unsatisfied.group(1)))
    if response.status_code != 206:
        raise RegistryError(f"GET {url} returned HTTP {response.status_code} to a range request")
    match = _CONTENT_RANGE.match(response.headers.get("content-range", ""))
    if match is None:
        raise RegistryError(f"GET {url}: no usable Content-Range header")
    start, end, total = (int(g) for g in match.groups())
    length = end - start + 1
    if length > expected or end >= total:
        raise RegistryError(f"GET {url} sent more than the range asked for")
    buffer = bytearray()
    for chunk in response.iter_bytes():
        buffer.extend(chunk)
        if len(buffer) > length:
            raise RegistryError(f"GET {url} sent more than its Content-Range")
    if len(buffer) != length:
        raise RegistryError(f"GET {url} sent less than its Content-Range")
    return bytes(buffer), start, total
