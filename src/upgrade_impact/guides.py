"""Follow the migration guides that release notes point to.

Many major releases keep their list of breaking changes out of the release
notes: webpack-dev-server 5.0.0's whole entry is
``[Migration Guide and Changes](.../migration-v5.md)``. Without the guide the
model has nothing concrete to check, and on the dev split that ended in a
"no impact" for a bump whose guide lists the very options the project's fix
then changed (``https`` -> ``server``, ``cacert`` -> ``ca``).

So a note line that links to a migration or upgrade guide is followed, with
limits that keep this a fetch of known text rather than a crawler:

* Only files in the package's **own GitHub repository** (``blob`` links, or
  relative links resolved against the repository root) are fetched, through
  ``raw.githubusercontent.com``. Docs sites and other hosts are not fetched:
  the tool does not send requests to hosts that untrusted notes name.
* At most :data:`MAX_GUIDES` guides per bump and :data:`MAX_GUIDE_LINES` lines
  each. Fenced code examples are left out (the prose around them names the
  options), and a guide with version headings is cut to the versions in the
  bump's range, like a changelog.
* A guide that is linked but not read (another host, a fetch error, an empty
  file) is recorded in :attr:`ReleaseNotes.unread_guides`. The pipeline holds
  such a bump at "review": the list of breaking changes exists and the tool
  did not see it.

A guide becomes one more :class:`NotesSection` (source ``migration-guide``)
after the section that linked it, so its lines are numbered, fenced as
untrusted, checked for injection and citable exactly like release notes.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Iterable
from dataclasses import dataclass
from urllib.parse import unquote, urlsplit

from upgrade_impact.models import Bump, NotesSection, ReleaseNotes
from upgrade_impact.notes import changelog_sections, clean_lines
from upgrade_impact.sources.github import GitHubClient, GitHubError
from upgrade_impact.versions import is_major_bump

log = logging.getLogger(__name__)

MAX_GUIDES = 2
MAX_GUIDE_LINES = 300

# The link's text or its target must name a guide. "upgrade" alone is too common
# ("upgrade to the latest version"), so it needs "guide", "-ing" or a file name.
_GUIDE_WORDS = re.compile(
    r"\bmigrat(?:ion|e|ing)\b|\bupgrad(?:e|ing)[ -]?(?:guide|notes|instructions)\b|"
    r"\bupgrading\b|\bbreaking[ -]changes?[ -]guide\b|\bporting[ -]guide\b",
    re.I,
)
# A guide's file or directory name: MIGRATION.md, migration-v5.md, UPGRADING.md,
# upgrade-guide.rst, migrating-to-v3.md, docs/migration/v5.md, /migrate/5/. Not
# "migrations" (database migrations are a feature, not a guide).
_GUIDE_STEM = r"(?:migration|migrating|migrate|upgrading|upgrade|porting)"
_GUIDE_FILE = re.compile(
    rf"(?:^|/){_GUIDE_STEM}"
    r"(?:[-_](?:guide|notes|to|from|v?\d[\w.]*))*(?:\.(?:md|markdown|rst|txt))?$|"
    rf"(?:^|/){_GUIDE_STEM}(?:[-_]guide)?/",
    re.I,
)
_DOC_SUFFIXES = (".md", ".markdown", ".rst", ".txt")
_MD_LINK = re.compile(r"\[(?P<text>[^\]]{0,200})\]\((?P<url><?[^)\s>]+>?)(?:\s+\"[^\"]*\")?\)")
_BARE_URL = re.compile(r"(?<![(<\[])\bhttps?://[^\s)>\]]+")
_BLOB = re.compile(r"^/(?P<owner>[^/]+)/(?P<repo>[^/]+)/(?:blob|raw)/(?P<ref>[^/]+)/(?P<path>.+)$")
_FENCE = re.compile(r"^\s*(?:```|~~~)")
# Links that are never a guide, whatever the line around them says.
_NOT_A_GUIDE = re.compile(
    r"/(?:issues|pull|pulls|commit|commits|compare|releases|discussions|actions)(?:/|$)|"
    r"\.(?:png|jpe?g|gif|svg|zip|tgz|gz|whl)$",
    re.I,
)


@dataclass(frozen=True, slots=True)
class GuideLink:
    """A guide linked from the notes. ``path`` is set when it is a file in the
    package's own repository (and can be fetched); otherwise only ``url`` is."""

    url: str
    version: str
    path: str | None = None
    ref: str = "HEAD"


def _is_guide(text: str, target: str) -> bool:
    path = unquote(urlsplit(target).path)
    if _NOT_A_GUIDE.search(path):
        return False
    return bool(_GUIDE_WORDS.search(text) or _GUIDE_FILE.search(path))


def _links(line: str) -> Iterable[tuple[str, str]]:
    """``(text, url)`` for markdown links and bare URLs on a note line."""
    for match in _MD_LINK.finditer(line):
        yield match.group("text"), match.group("url").strip("<>")
    for match in _BARE_URL.finditer(line):
        url = match.group(0).rstrip(".,;:")
        yield line, url


def _is_document(path: str, *, web: bool = False) -> bool:
    """A page or text file, not code or an archive: no extension, a markup extension,
    or (on another host) an HTML page."""
    name = path.rstrip("/").rsplit("/", 1)[-1].lower()
    if "." not in name:
        return True
    suffixes = _DOC_SUFFIXES + ((".html", ".htm") if web else ())
    return name.endswith(suffixes)


def _same_repo(owner: str, repo: str, repository: tuple[str, str] | None) -> bool:
    return repository is not None and (owner.lower(), repo.lower()) == (
        repository[0].lower(),
        repository[1].lower(),
    )


def _resolve(target: str, repository: tuple[str, str] | None, version: str) -> GuideLink | None:
    """Where a guide link points: a file in the package's repository (fetchable), a
    page elsewhere (recorded, not fetched), or nothing worth reading (``None``)."""
    parts = urlsplit(target)
    if parts.scheme in ("http", "https"):
        host = (parts.hostname or "").lower()
        path = unquote(parts.path)
        blob = _BLOB.match(parts.path) if host in ("github.com", "www.github.com") else None
        if blob and _same_repo(blob.group("owner"), blob.group("repo"), repository):
            file = unquote(blob.group("path"))
            if not _is_document(file):
                return None  # a source file, not a guide
            return GuideLink(url=target, version=version, path=file, ref=blob.group("ref"))
        if not _is_document(path, web=True):
            return None
        return GuideLink(url=target, version=version)
    if parts.scheme or target.startswith(("#", "mailto:", "//")):
        return None  # an anchor or an unusual scheme: nothing to read
    if repository is None:
        return None
    path = unquote(parts.path).lstrip("./")
    if not path or not _is_document(path):
        return None
    owner, repo = repository
    return GuideLink(
        url=f"https://github.com/{owner}/{repo}/blob/HEAD/{path}", version=version, path=path
    )


def find_guides(
    sections: Iterable[NotesSection], repository: tuple[str, str] | None
) -> list[GuideLink]:
    """Guide links in the notes, in note order, one per URL."""
    found: dict[str, GuideLink] = {}
    for section in sections:
        if section.source == "migration-guide":
            continue  # do not follow links inside a guide: one hop only
        for line in section.lines:
            for text, target in _links(line):
                if not _is_guide(text, target):
                    continue
                link = _resolve(target, repository, section.version)
                if link is not None:
                    key = link.url.split("#", 1)[0]
                    found.setdefault(key, link)
    return list(found.values())


def guide_lines(text: str, start: str | None, end: str) -> list[str]:
    """A guide's text as note lines: code fences left out, cut to the bump's range
    when the guide is organised by version, and capped."""
    prose: list[str] = []
    fenced = False
    for raw in (text or "").replace("\r\n", "\n").split("\n"):
        if _FENCE.match(raw):
            fenced = not fenced
            continue
        if not fenced:
            prose.append(raw)
    joined = "\n".join(prose)
    by_version = changelog_sections(joined, start, end)
    lines = (
        [line for _, section in by_version for line in section]
        if by_version
        else clean_lines(joined)
    )
    return lines[:MAX_GUIDE_LINES]


@dataclass(slots=True)
class GuideResult:
    sections: list[NotesSection]
    unread: list[str]
    warnings: list[str]


def follow_guides(
    sections: list[NotesSection],
    repository: tuple[str, str] | None,
    github: GitHubClient,
    *,
    start: str | None,
    end: str,
    max_guides: int = MAX_GUIDES,
) -> GuideResult:
    """The notes with each readable guide inserted after the section that linked it,
    and the URLs of guides that were linked but not read."""
    links = find_guides(sections, repository)
    if not links:
        return GuideResult(sections=sections, unread=[], warnings=[])
    unread: list[str] = []
    warnings: list[str] = []
    read: dict[str, list[NotesSection]] = {}
    fetched = 0
    for link in links:
        if link.path is None or repository is None:
            unread.append(link.url)
            continue
        if fetched >= max_guides:
            unread.append(link.url)
            warnings.append(f"migration guide not read (limit of {max_guides}): {link.url}")
            continue
        fetched += 1
        try:
            text = github.raw_file(repository[0], repository[1], link.path, link.ref)
        except GitHubError as exc:
            unread.append(link.url)
            warnings.append(f"could not read the migration guide {link.url}: {exc}")
            continue
        lines = guide_lines(text or "", start, end)
        if not lines:
            unread.append(link.url)
            warnings.append(f"the migration guide {link.url} was missing or empty")
            continue
        log.info("read migration guide %s (%d lines)", link.url, len(lines))
        read.setdefault(link.version, []).append(
            NotesSection(version=link.version, source="migration-guide", url=link.url, lines=lines)
        )
    out: list[NotesSection] = []
    for section in sections:
        out.append(section)
        if section.source != "migration-guide":
            out.extend(read.pop(section.version, []))
    for leftover in read.values():
        out.extend(leftover)
    return GuideResult(sections=out, unread=unread, warnings=warnings)


def with_guides(notes: ReleaseNotes, bump: Bump, github: GitHubClient) -> ReleaseNotes:
    """``notes`` plus the migration guides they link to, for a major bump.

    Minor and patch bumps are left alone: their notes rarely link a guide, and a
    guide that covers every version of a package would only add noise there."""
    if not notes.sections or not is_major_bump(bump.from_version, bump.to_version):
        return notes
    repository = _split(notes.repository)
    result = follow_guides(
        notes.sections, repository, github, start=bump.from_version, end=bump.to_version
    )
    if not result.unread and len(result.sections) == len(notes.sections):
        return notes
    out = ReleaseNotes.from_sections(
        notes.package,
        result.sections,
        repository=notes.repository,
        warnings=[*notes.warnings, *result.warnings],
    )
    out.unread_guides = result.unread
    return out


def _split(repository: str | None) -> tuple[str, str] | None:
    if not repository or "/" not in repository:
        return None
    owner, _, name = repository.partition("/")
    return owner, name
