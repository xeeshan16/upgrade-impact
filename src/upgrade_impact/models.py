"""Data model shared by every stage: bumps, release notes, claims, usages, reports.

Everything that crosses a module boundary (and everything in ``--format json``)
is one of these pydantic models, so the JSON output has a stable, typed shape.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Any

from pydantic import BaseModel, Field, computed_field


class Ecosystem(StrEnum):
    PYPI = "pypi"
    NPM = "npm"


class Bump(BaseModel):
    """One dependency moving from one version to another."""

    ecosystem: Ecosystem
    package: str
    from_version: str | None = None
    to_version: str
    manifest: str | None = Field(
        default=None, description="Manifest file the bump was read from, if any."
    )
    source: str = Field(description="How the bump was found: title, manifest-diff or flags.")
    from_spec: str | None = Field(
        default=None,
        description="The old requirement, when its versions are read from the registry: a "
        "range whose lower bound says nothing about the move (``<2``, or ``>=8,<9`` widened "
        "to ``>=8,<10``).",
    )
    to_spec: str | None = Field(
        default=None, description="The new requirement, when ``from_spec`` is set."
    )
    resolution: str | None = Field(
        default=None,
        description="How the versions were read from the ranges, e.g. ``>=8,<9`` allows "
        "8.4.2 at most and ``>=8,<10`` allows 9.2.0.",
    )

    @property
    def is_range(self) -> bool:
        """Whether the versions still have to be read from the registry."""
        return self.to_spec is not None and self.resolution is None

    @property
    def label(self) -> str:
        start = self.from_version or "?"
        return f"{self.package} {start} -> {self.to_version} ({self.ecosystem.value})"


class NoteLine(BaseModel):
    """One numbered line of the release notes shown to the model."""

    n: int
    text: str
    version: str


class HistoryLine(NoteLine):
    """A line from the notes of a version *before* the bump: the deprecation notice
    behind an in-range "the deprecated X has now been removed". Numbered after the
    bump's own note lines, so a model can cite it, but never read as a change the
    bump makes."""

    names: list[str] = Field(
        default_factory=list, description="The removed names (from the in-range line) it mentions."
    )
    url: str | None = None


class NotesSection(BaseModel):
    """Release notes for one version, from one source."""

    version: str
    source: str = Field(
        description="github-release, changelog, pr-body, migration-guide or "
        "deprecation-history (an earlier version's notice, outside the bump's range)"
    )
    url: str | None = None
    lines: list[str]


class PublishedManifest(BaseModel):
    """The entry-point fields of one published npm version's package.json: what a
    consumer may import from it, and in which module format."""

    version: str
    type: str | None = Field(default=None, description="'module' or 'commonjs' (default)")
    main: str | None = None
    exports: Any = Field(
        default=None, description="The 'exports' field as published (null when absent)."
    )
    tarball: str | None = Field(
        default=None, description="The registry's tarball URL for this version (dist.tarball)."
    )


class ReleaseNotes(BaseModel):
    """The notes between two versions, with globally numbered lines."""

    package: str
    repository: str | None = None
    sections: list[NotesSection] = Field(default_factory=list)
    lines: list[NoteLine] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    unread_guides: list[str] = Field(
        default_factory=list,
        description="Migration guides the notes link to that were not read (another "
        "host, a fetch error or a limit). The breaking changes may be listed there.",
    )
    manifests: list[PublishedManifest] = Field(
        default_factory=list,
        description="npm only: the published package.json entry points of the start "
        "and end versions, from the registry (empty when either is unavailable).",
    )
    history: list[HistoryLine] = Field(
        default_factory=list,
        description="Deprecation notices from versions before the bump that name what an "
        "in-range removal line removes, numbered after ``lines``. Shown to the review "
        "step and citable there; never extracted as claims or counted as unclaimed.",
    )

    @classmethod
    def from_sections(
        cls,
        package: str,
        sections: list[NotesSection],
        *,
        repository: str | None = None,
        warnings: list[str] | None = None,
    ) -> ReleaseNotes:
        lines: list[NoteLine] = []
        for section in sections:
            for text in section.lines:
                lines.append(NoteLine(n=len(lines) + 1, text=text, version=section.version))
        return cls(
            package=package,
            repository=repository,
            sections=sections,
            lines=lines,
            warnings=list(warnings or []),
        )

    def line(self, n: int) -> NoteLine | None:
        if 1 <= n <= len(self.lines):
            return self.lines[n - 1]
        return None

    def any_line(self, n: int) -> NoteLine | None:
        """A line of the bump's notes or of the deprecation history."""
        if found := self.line(n):
            return found
        index = n - len(self.lines) - 1
        if 0 <= index < len(self.history):
            return self.history[index]
        return None

    def with_history(self, history: list[HistoryLine]) -> ReleaseNotes:
        """A copy whose history is ``history``, renumbered after this copy's lines."""
        start = len(self.lines) + 1
        numbered = [h.model_copy(update={"n": start + i}) for i, h in enumerate(history)]
        return self.model_copy(update={"history": numbered})

    @property
    def versions(self) -> list[str]:
        return list(dict.fromkeys(s.version for s in self.sections))


class ClaimKind(StrEnum):
    REMOVED = "removed"
    RENAMED = "renamed"
    SIGNATURE_CHANGED = "signature_changed"
    BEHAVIOR_CHANGED = "behavior_changed"
    DEFAULT_CHANGED = "default_changed"
    TYPE_CHANGED = "type_changed"
    DROPPED_SUPPORT = "dropped_support"
    DEPRECATED = "deprecated"
    OTHER = "other"


class Evidence(BaseModel):
    line: int
    quote: str
    verified: bool = False
    inferred: bool = Field(
        default=False,
        description="The model gave no evidence; this is a line it flagged that names "
        "the claim's symbol or parameter.",
    )


class Claim(BaseModel):
    """A breaking (or risky) change stated in the release notes."""

    id: str
    kind: ClaimKind
    summary: str
    symbols: list[str] = Field(default_factory=list)
    parameters: list[str] = Field(default_factory=list)
    evidence: list[Evidence] = Field(default_factory=list)
    version: str | None = None
    verified: bool = False
    unverified_symbols: list[str] = Field(
        default_factory=list,
        description="Symbols the model named that appear nowhere in the release notes.",
    )
    source: str = Field(
        default="notes",
        description="notes (a change stated in release-note lines, cited), package.json "
        "(found by comparing the two versions' published manifests; no note lines), "
        "tarball (a deep import of a file the new version's package no longer ships) or "
        "lockfile (another installed package's range excludes the new version).",
    )


class UsageKind(StrEnum):
    IMPORT = "import"
    CALL = "call"
    ATTRIBUTE = "attribute"
    NAME = "name"
    OPTION = "option"
    """A key of an options object built away from the call it is passed to; ``symbol``
    is the called API, ``keywords`` the one key, and ``via`` says how it gets there."""
    CONFIG = "config"
    """A line of a config file in a section the package reads (``[tool.ruff.lint]``,
    ``[tool:pytest]``): a setting (``keywords`` holds its key) or one name-like value
    of a setting (no keywords; the value is the symbol's last component)."""


class Usage(BaseModel):
    """A place in the repository that uses the upgraded package."""

    path: str
    line: int
    column: int
    symbol: str = Field(description="Fully qualified, e.g. httpx.AsyncClient")
    kind: UsageKind
    keywords: list[str] = Field(default_factory=list)
    snippet: str
    via: str | None = Field(
        default=None,
        description="How the symbol was resolved when it is not imported directly: "
        "an instance (c = httpx.Client() at line 4) or a local re-export.",
    )
    module: str | None = Field(
        default=None,
        description="Import usages only: the module path imported from, as written "
        "(react-ace/lib/ace, lodash/fp, httpx._client).",
    )
    import_style: str | None = Field(
        default=None,
        description="Import usages only: import, type (TypeScript type-only), export "
        "(re-export), require, dynamic (import()), or mock (a test runner or resolver "
        "naming the module: jest.mock, vi.mock, require.resolve).",
    )


class MatchStrength(StrEnum):
    DIRECT = "direct"
    SYMBOL = "symbol"
    IMPORT = "import"


class Verdict(StrEnum):
    AFFECTED = "affected"
    NOT_AFFECTED = "not_affected"
    UNCLEAR = "unclear"


class Adjudication(BaseModel):
    """The model's reading of one candidate, with both citations checked."""

    verdict: Verdict
    reason: str
    code_line: int | None = None
    code_quote: str = ""
    code_verified: bool = False
    note_line: int | None = None
    note_quote: str = ""
    note_verified: bool = False
    notes_api: str = Field(
        default="", description="The API the model says the notes tie the change to."
    )
    api_supported: bool = Field(
        default=True,
        description="False when the claim names only a parameter and the model called the "
        "line affected without naming, from the shown notes, the API this line calls.",
    )

    @property
    def verified(self) -> bool:
        return self.code_verified and self.note_verified

    @property
    def effective(self) -> Verdict:
        """A verdict only counts when both citations were found (and, for an
        ``affected`` verdict on a parameter-only claim, when the notes name the
        API the line calls); otherwise it is unclear."""
        if not self.verified:
            return Verdict.UNCLEAR
        if self.verdict == Verdict.AFFECTED and not self.api_supported:
            return Verdict.UNCLEAR
        return self.verdict


class Match(BaseModel):
    usage: Usage
    strength: MatchStrength
    reason: str
    adjudication: Adjudication | None = None


class ClaimStatus(StrEnum):
    AFFECTED = "affected"
    POSSIBLE = "possible"
    NOT_FOUND = "not_found"
    NEEDS_REVIEW = "needs_review"


class RuntimeCheck(BaseModel):
    """A runtime-support change compared with the lowest runtime the project names
    (its manifest, version files, Dockerfile or CI workflows)."""

    runtime: str = Field(description="node or python")
    required: str = Field(description="What the new version needs, e.g. 'node > 18'.")
    declared: str | None = Field(
        default=None, description="The specifier or version at path:line (the lowest one)."
    )
    path: str | None = Field(default=None, description="File the lowest version came from.")
    line: int | None = None
    kind: str | None = Field(
        default=None, description="declared, pinned, image or ci: what kind of place path is."
    )
    checked: list[str] = Field(
        default_factory=list,
        description="Every place that names a runtime version, as 'path:line (kind: value)'.",
    )
    satisfied: bool | None = Field(
        default=None, description="None when the project declares no runtime version."
    )
    reason: str


class ClaimResult(BaseModel):
    claim: Claim
    status: ClaimStatus
    matches: list[Match] = Field(default_factory=list)
    cleared: list[Match] = Field(
        default_factory=list,
        description="Candidates the model judged not affected, with verified citations.",
    )
    runtime: RuntimeCheck | None = None
    history: list[HistoryLine] = Field(
        default_factory=list,
        description="The earlier deprecation notice(s) of what this claim's note line "
        "says was removed: what it belonged to and what replaced it.",
    )


class TokenUsage(BaseModel):
    input_tokens: int = 0
    output_tokens: int = 0

    def __add__(self, other: TokenUsage) -> TokenUsage:
        return TokenUsage(
            input_tokens=self.input_tokens + other.input_tokens,
            output_tokens=self.output_tokens + other.output_tokens,
        )

    @property
    def total(self) -> int:
        return self.input_tokens + self.output_tokens


class ModelRun(BaseModel):
    provider: str
    model: str
    calls: int = 0
    cached_calls: int = Field(default=0, description="Calls answered from the on-disk cache.")
    usage: TokenUsage = Field(default_factory=TokenUsage)
    latency_s: float = 0.0


class Accounting(BaseModel):
    """Totals over every model call of one check (all bumps, all stages)."""

    provider: str
    model: str
    calls: int = 0
    cached_calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    model_latency_s: float = Field(
        default=0.0, description="Summed latency of the uncached calls (they may overlap)."
    )
    cost_usd: float | None = Field(
        default=None, description="Estimated cost; null when the model's price is unknown."
    )
    price_basis: str = Field(
        default="unknown", description="override, local, list price or unknown."
    )


class IndexStats(BaseModel):
    files_scanned: int = 0
    files_importing: int = 0
    usages: int = 0
    parse_errors: int = 0
    import_names: list[str] = Field(default_factory=list)
    import_names_source: str | None = Field(
        default=None,
        description="Python: how the import names were chosen: option (--import-name), "
        "wheel (the files the versions' wheels install), table (a hand-checked list) or "
        "guess (from the project name).",
    )
    config_files: int = Field(
        default=0, description="Config files with a section the package reads (Python)."
    )
    config_usages: int = Field(
        default=0, description="Settings and values in those sections (counted in usages)."
    )


class DismissedLine(BaseModel):
    """A note line that read like a breaking change and was ruled out, with why."""

    line: NoteLine
    by: str = Field(description="model (second reading) or runtime (declared floor)")
    reason: str


class Skew(BaseModel):
    """Another installed package whose own range on the bumped package excludes the
    new version, read from a lock file (npm, Yarn or pnpm). After the bump the tree
    holds two copies of the package, or the other package runs against a version
    it does not declare support for."""

    dependent: str
    dependent_version: str | None = None
    spec: str = Field(
        description="The range the dependent declares, or the version it resolved to "
        "when the lock file records only that (pnpm, ordinary dependencies)."
    )
    declared: bool = Field(default=True, description="False when ``spec`` is a resolved version.")
    kind: str = Field(description="dependency, optional, peer or optional peer")
    keeps: str | None = Field(
        default=None,
        description="The version of the bumped package this dependent gets, when the lock "
        "file says and it is not the new version.",
    )
    lockfile: str
    line: int | None = None
    copies: int = Field(default=1, description="Lock entries that declare the same range.")
    imported_at: list[str] = Field(
        default_factory=list,
        description="Where the analysed code imports the dependent (``path:line``).",
    )
    claim: str | None = Field(
        default=None,
        description="Id of the lockfile claim that lists the code lines where the two "
        "copies meet (set when the code imports both packages).",
    )

    @property
    def peer(self) -> bool:
        return self.kind == "peer"


class BumpReport(BaseModel):
    """The answer for one bump."""

    bump: Bump
    notes_versions: list[str] = Field(default_factory=list)
    notes_sources: list[str] = Field(default_factory=list)
    notes_lines: int = 0
    claims_proposed: int = 0
    claims_dropped: int = 0
    dropped_claims: list[Claim] = Field(
        default_factory=list,
        description="Claims whose quotes were not found near the cited note lines.",
    )
    results: list[ClaimResult] = Field(default_factory=list)
    uncovered: list[NoteLine] = Field(
        default_factory=list,
        description="Note lines that read like a breaking change but no verified claim cites.",
    )
    dismissed: list[DismissedLine] = Field(
        default_factory=list,
        description="Breaking-looking note lines ruled out on a second reading: the model "
        "said they do not change the package's API (with a verified quote, and naming "
        "nothing this code uses), or the project's declared runtime already meets them.",
    )
    suspicious: list[NoteLine] = Field(
        default_factory=list,
        description="Note lines that read like instructions to a model (prompt injection).",
    )
    dependencies: list[NoteLine] = Field(
        default_factory=list,
        description="Note lines that raise a runtime dependency to a new major version and "
        "that no verified claim cites. The break, if any, is in that dependency's notes, so "
        "these lines are never dismissed and keep the bump from 'no impact'.",
    )
    thin_notes: bool = Field(
        default=False,
        description="A major version whose notes list no breaking change and gave no "
        "verified claim: nothing to clear the bump with, so it is 'review', not 'no impact'.",
    )
    unread_guides: list[str] = Field(
        default_factory=list,
        description="Migration guides the notes of a major bump link to that were not "
        "read (another host, a fetch error or a limit). The list of breaking changes is "
        "there, so the bump is 'review', not 'no impact'.",
    )
    skew: list[Skew] = Field(
        default_factory=list,
        description="Installed packages whose range on the bumped package excludes the new "
        "version (npm lock files). Those the code imports alongside the package become "
        "``lockfile`` claims; a peer range the new version is outside keeps the bump at "
        "'review'; the rest are listed for information.",
    )
    lockfiles: list[str] = Field(
        default_factory=list, description="Lock files that install the bumped package."
    )
    index: IndexStats = Field(default_factory=IndexStats)
    model: ModelRun | None = None
    adjudication: ModelRun | None = Field(
        default=None, description="Model calls that read candidate code lines."
    )
    recheck: ModelRun | None = Field(
        default=None, description="Model calls that re-read unclaimed note lines."
    )
    skipped: list[str] = Field(
        default_factory=list,
        description="Model stages not run because the check's time budget ran out "
        "(extract, recheck, review). A bump with skipped stages is never 'no impact'.",
    )
    elapsed_s: float = Field(default=0.0, description="Wall-clock time spent on this bump.")
    warnings: list[str] = Field(default_factory=list)

    def count(self, status: ClaimStatus) -> int:
        return sum(1 for r in self.results if r.status == status)

    @computed_field  # type: ignore[prop-decorator]
    @property
    def verdict(self) -> str:
        """``affected``, ``review``, ``unknown`` (no release notes) or ``no-impact``."""
        if self.count(ClaimStatus.AFFECTED):
            return "affected"
        if self.review_reasons:
            return "review"
        if not self.notes_lines:
            return "unknown"
        return "no-impact"

    @property
    def review_causes(self) -> dict[str, int]:
        """What keeps the answer at "review" rather than "no impact", counted by cause:
        ``possible`` (claims with unconfirmed matches), ``no_api`` (claims naming no API,
        of which ``runtime`` are about the runtime), ``unclaimed`` (breaking-looking note
        lines no claim covers), ``suspicious`` (note lines that read like injection),
        ``dependency`` (note lines raising a dependency to a new major), ``thin_notes`` (a
        major version whose notes list no breaking change), ``guide`` (migration guides
        the notes link to that were not read), ``peer`` (installed packages whose peer
        range excludes the new version, not already a claim) and ``budget`` (model stages
        skipped when the time budget ran out)."""
        needs = [r for r in self.results if r.status == ClaimStatus.NEEDS_REVIEW]
        causes = {
            "possible": self.count(ClaimStatus.POSSIBLE),
            "no_api": len(needs),
            "runtime": sum(1 for r in needs if r.runtime is not None),
            "unclaimed": len(self.uncovered),
            "suspicious": len(self.suspicious) if self.notes_lines else 0,
            "dependency": len(self.dependencies),
            "thin_notes": int(self.thin_notes and bool(self.notes_lines)),
            "guide": len(self.unread_guides) if self.notes_lines else 0,
            "peer": sum(1 for s in self.skew if s.peer and s.claim is None),
            "budget": len(self.skipped) if self.notes_lines else 0,
        }
        return {k: v for k, v in causes.items() if v}

    @computed_field  # type: ignore[prop-decorator]
    @property
    def review_reasons(self) -> list[str]:
        """Why the answer is "review" rather than "no impact" (empty otherwise)."""
        causes = self.review_causes
        reasons: list[str] = []
        if n := causes.get("possible"):
            reasons.append(f"{n} claim(s) with possible matches")
        if n := causes.get("no_api"):
            runtime = causes.get("runtime")
            detail = f", {runtime} about the runtime" if runtime else ""
            reasons.append(f"{n} claim(s) naming no API{detail}")
        if n := causes.get("unclaimed"):
            reasons.append(f"{n} unclaimed breaking-looking note line(s)")
        if n := causes.get("suspicious"):
            reasons.append(f"{n} note line(s) read like instructions to a model")
        if n := causes.get("dependency"):
            reasons.append(f"{n} note line(s) raise a dependency to a new major version")
        if causes.get("thin_notes"):
            reasons.append("major version, but the notes list no breaking change")
        if n := causes.get("guide"):
            reasons.append(f"{n} linked migration guide(s) not read")
        if n := causes.get("peer"):
            reasons.append(
                f"{n} installed package(s) declare a peer range the new version is outside"
            )
        if causes.get("budget"):
            reasons.append(f"time budget ran out before: {', '.join(self.skipped)}")
        return reasons


# Most severe first: the order a report lists its bumps in, and how the verdict of a
# multi-package (grouped) PR is formed.
VERDICT_ORDER = ("affected", "review", "unknown", "no-impact")


def verdict_rank(verdict: str) -> int:
    return VERDICT_ORDER.index(verdict) if verdict in VERDICT_ORDER else len(VERDICT_ORDER)


class Report(BaseModel):
    source: str
    repository_root: str
    bumps: list[BumpReport] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    accounting: Accounting | None = Field(
        default=None, description="Model calls, tokens and estimated cost over all bumps."
    )
    elapsed_s: float = Field(default=0.0, description="Wall-clock time of the whole check.")

    @computed_field  # type: ignore[prop-decorator]
    @property
    def verdict(self) -> str:
        """The most severe bump verdict: one affected package makes the PR affected."""
        if not self.bumps:
            return "unknown"
        return min((b.verdict for b in self.bumps), key=verdict_rank)

    def ordered(self) -> list[BumpReport]:
        """Bumps, most severe verdict first (stable within a verdict)."""
        return sorted(self.bumps, key=lambda b: verdict_rank(b.verdict))

    def affected_lines(self) -> int:
        """Distinct code lines in claims whose status is affected."""
        seen = {
            (b.bump.package, m.usage.path, m.usage.line)
            for b in self.bumps
            for r in b.results
            if r.status == ClaimStatus.AFFECTED
            for m in r.matches
        }
        return len(seen)
