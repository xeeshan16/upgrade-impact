# ADR 0013: Instances shared between Python modules

Status: accepted (maintenance, 2026-12-21)

## Context

The Python index resolves method calls on instances only within one file:
`c = httpx.Client()` then `c.get(url)` is a call to `httpx.Client.get`. A
common layout breaks that. An application creates its client once and
imports it everywhere:

```python
# app/deps.py
client = httpx.AsyncClient(timeout=5)

# app/routes.py
from .deps import client

await client.get(url, allow_redirects=True)
```

`routes.py` never mentions `httpx`, so it was not even parsed, and its calls
were not usages. A verified claim about `AsyncClient.get` then found nothing
and the bump could settle as **no impact**, the answer the tool has to earn
(ADR 0004). The same happens with factories (`def get_client() ->
httpx.Client` in one module, `c = get_client()` in another) and with
helpers that return framework objects (`def request() -> Request`). This is
the roadmap's "cross-module instance types" item.

## Decision

1. **Modules export what they define at top level.** After a file's imports
   and instances are resolved, its module-level assignments whose value
   creates a package class (`client = httpx.AsyncClient()`, `c: httpx.Client
   = ...`, `c = make_client()` where `make_client` is annotated) and its
   top-level functions annotated to return one are recorded under the
   module's import names (`app.deps`, and `svc.deps` for `src/svc/deps.py`).
   Statements under top-level `if` and `try` count; function bodies and
   classes do not.
2. **Importers bind them like local instances.** `from .deps import client`
   binds `client`; `from app import deps` and `import app.deps as d` bind
   `deps.client` and `d.client`, which the resolver already treats like
   `self.client`. An imported factory joins the file's annotated functions,
   so `c = get_client()` and `c = deps.get_client()` bind `c`.
3. **Barrels re-export.** A module that imports a shared name at top level
   (`from .deps import client` in `app/__init__.py`) exports it too, still
   pointing at the defining line.
4. **Hop by hop, bounded.** Each round re-derives every module's exports
   with what the previous round found, reading only module-level statements,
   and files with an import statement that names one of the exporting
   modules are parsed. It stops when nothing changes or
   after `MAX_SHARE_HOPS` (3) rounds, enough for a factory, the instance
   made from it and one barrel.
5. **Provenance in `via`.** `client is the httpx.AsyncClient imported from
   app/deps.py:3`, or `c = httpx.Client at line 5 (get_client() defined at
   app/deps.py:8)`. Matching appends `via` to the match reason and the
   review step shows it to the model, so neither the model nor a person has
   to guess why a line that never names the package is a candidate.

## Alternatives considered

- **A type checker** (pyright or mypy as a library) would resolve far more:
  attributes of classes, return types inferred from bodies, flow. It needs
  the project's dependencies installed to know the package's types, which a
  CI step reviewing a Dependabot PR usually does not have, and it costs
  seconds to minutes per repository. The index stays dependency-free and
  syntactic.
- **Infer factories from their bodies** (`return httpx.Client()` without an
  annotation). Cheap for one return, but functions with several returns,
  conditionals or caching wrappers make it guesswork; annotated factories
  are the common, reliable case.
- **Follow assignments of shared names** (`c1 = c0`). Plain aliasing at
  module level is rare and each extra rule widens what an unrelated name
  can be mistaken for.

## Consequences

- On the dev split (61 PyPI bumps, `scripts/reach_scan.py`, no model) the
  index finds 13 more usages in 5 bumps, all in uriyyo/fastapi-pagination:
  `fastapi.Request.url` and `fastapi.Response.headers` through the
  library's `request()` and `response()` helpers, and `faker.Faker.name`
  through a `faker = Faker()` shared from `tests/utils.py`. All 13 were
  checked by hand and are correct. No labelled fix line is newly reached:
  the dev split's missed fix lines are in files that do not use the bumped
  package at all, so this measures reach and precision, not recall.
- Cost is unchanged. Indexing the dev split's 61 PyPI snapshots took 96.1 s
  before and 95.5 s after (one local run each, same machine). A first
  version took 181.5 s: it re-read whole files on every round and parsed
  every file whose text mentioned a sharing module's name (`utils`, `deps`).
  Now a round reads only module-level statements, and a file is parsed only
  when one of its import statements names a sharing module.
- Not covered: instances stored on class attributes and used through
  another module's object (`api.http.get()` where `Api.__init__` sets
  `self.http`), unannotated factories, generator dependencies
  (`AsyncIterator[httpx.AsyncClient]`), and `import app.deps` used as
  `app.deps.client` without an alias. A name rebound to something else in
  the importing file still keeps the shared class, as within one file.
