# ADR 0017: A Python package's import names come from its wheels

Status: accepted (maintenance, 2027-01-01)

## Context

To find where code uses a PyPI package, the index needs the names it is
imported by. Those came from a hand-checked table of about forty packages
(`KNOWN_IMPORT_NAMES`: PyYAML is `yaml`, Pillow is `PIL`) and otherwise from
the project name (`markdown-it-py` guessed as `markdown_it_py` and
`markdown.it.py`).

A wrong guess is not a small error. It finds no usage at all, so every claim
settles against nothing and the bump reads as "no impact", which is the
outcome ADR 0004 says has to be earned. On 2026-12-29 the live test on
pypa/pip-audit#920 found 0 usages of cyclonedx-python-lib until `cyclonedx`
was added to the table by hand. The table cannot keep up.

The wheel knows. It is a zip archive, and the zip's central directory (at the
end of the file, usually a few KB) lists every file it installs. PyPI's file
host answers HTTP range requests, so that list can be read without
downloading the wheel.

## Decision

- `PackageInfo.wheels` keeps one wheel URL per release from the PyPI document
  the check already reads: a pure (`none-any`) wheel when there is one, then
  Linux x86-64, then any. Yanked files are skipped.
- `RegistryClient.wheel_import_names` fetches the last 66 KB (the end record
  is at most 22 + 65,535 bytes from the end), finds the central directory
  (zip64 records included), fetches it with a second range request if it
  starts earlier, and lists the names. A server that ignores `Range`, sends
  more or less than its `Content-Range`, or a directory over 16 MB is refused,
  not downloaded from. A suffix longer than a small file can get HTTP 416
  (types-requests' wheel is 8 KB); the file is then asked for by offset.
  Listings are cached on disk for good, like tarball listings: a published
  file never changes.
- `sources/wheels.import_names_from_files` turns the list into import names:
  a top-level module file (`six.py`, `_cffi_backend.*.so`) or a folder with
  modules in it is a name; a folder without any is a namespace and is
  followed down (`google/protobuf` is `google.protobuf`,
  `opentelemetry/exporter/otlp/proto/http` too). `foo-stubs` is imported as
  `foo` (PEP 561). `.dist-info` and non-library `.data` folders are skipped;
  `.data/purelib` and `platlib` count. Private names (`_pytest`,
  `google.cloud._storage`) and folders some wheels ship by mistake (`tests`,
  `tools`, `utils`, `src`, …) are left out, because a project's own `tests`
  package would otherwise count as a usage.
- `import_names.resolve_import_names` decides, in order: `--import-name`;
  the names of **both** versions' wheels (a module renamed between them is a
  break, and code on the old version imports the old name), plus any the
  table adds (pywin32 puts `win32api` on `sys.path` through a `.pth` file);
  the table; a guess. Versions written short match PyPI's release
  (PEP 440: a title's `6.33` is `6.33.0`). A guess is reported as a warning
  that names `--import-name`, with the reason: no wheel, or a wheel that
  installs no module (fastmcp 4 only depends on the distribution that does).
- The report's index stats carry `import_names_source` (option, wheel,
  table or guess). The text report shortens long name lists.
- The MCP `find_usages` tool reads the newest final release's wheel when it
  is not given `import_names`, and is now marked as reaching the network.
- `eval` is unchanged: it passes the names its snapshot was mined with, so
  earlier measurements stay comparable. So is `mine`, which still keeps only
  bumps whose package the old names find (see Consequences).

## Consequences

- Measured with `scripts/import_name_scan.py` on the 300 real Dependabot
  "requirement" titles of ADR 0016 (no model, PyPI as of 2027-01-01): of 136
  packages on PyPI, 14 (15 bumps) had no old name that matched anything the
  package installs, so their usages were never found (`markdown-it-py` is
  `markdown_it`, `pytest-xdist` is `xdist`, `pymdown-extensions` is
  `pymdownx`, `PyQt6` is case-sensitive, `types-PyYAML` checks `yaml`), and
  10 more install names the old lookup missed (`slack-sdk` also installs
  `slack`, `google-auth` also `google.oauth2`, `torch` also `functorch`).
- On the labelled cases no package is newly found, by construction: the
  miner dropped every bump whose package the old names did not find. The
  labelled set cannot show this gain until `mine` uses the new names
  (roadmap).
- A check of a PyPI bump makes one or two small range requests per version,
  once per machine.
- A stub package's bump (`types-PyYAML`) now reports the code that uses the
  checked package (`yaml`): that is the code whose type checking it changes.
- Modules installed only through a `.pth` path, meta-packages and sdist-only
  releases still depend on the table or the guess, and the report says when
  it guessed.
