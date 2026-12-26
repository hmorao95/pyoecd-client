# Agent guide

Instructions for AI coding agents working in this repository. Human contributors
may find it useful too.

## What this is

`pyoecd-client` is a small, typed Python wrapper for the OECD Data Explorer API,
the OECD's SDMX REST web service (`https://sdmx.oecd.org/public/rest`). The
import package is `pyoecd`. It mirrors the design of
[`ecb-api`](https://github.com/hmorao95/ecb-api) (another SDMX wrapper) and
[`eia-api`](https://github.com/hmorao95/eia-api): one client class (`OECD`),
typed pandas DataFrames with an opt-in tidy shape and polars output,
CSV/Excel/Parquet/JSON export, incremental CSV updates and a python-fire CLI.
There is no response cache.

Layout:

- `src/pyoecd/`: the package.
  - `__init__.py`: re-exports the public API and holds `__version__`.
  - `__main__.py`: only enables `python -m pyoecd` (runs `cli.cli`).
  - `cli.py`: the Fire CLI (`_Cli`, `main()`) and the console-script entry
    point `cli()`.
  - `client.py`: `OECD`, the only module that makes HTTP requests, a
    subclass of wrapkit's `BaseClient` (which brings the session, `close`
    and `with`, the User-Agent, the timeout, the retries and the throttle);
    the OECD's own parts are settings and the `_check` hook (error answers,
    the bot-challenge check), with `_request`, `BASE_URL` and `RATE_LIMIT`.
  - `exceptions.py`: `OECDError`, `BotChallengeError` and wrapkit's
    `RateLimitError`.
  - `periods.py`: `parse_period` and the `start`/`end` bounds.
  - `keys.py`: `KeySpec`, `build_key`, dataflow references and
    `RESTRICTED_N_OBSERVATIONS`.
  - `structure.py`: structure messages (dataflows, dimensions, codes,
    `Availability`) and the code checks.
  - `frames.py`: SDMX-CSV answers to long, tidy and wide frames.
  - `incremental.py`: the look-back and the update (wrapkit's `update_frame`) behind `update_csv`.
- `tests/`: network-mocked pytest suite, one `test_<module>.py` per module,
  plus `test_live.py` (one test marked `live`). `fakes.py` holds the fake
  service and session; `conftest.py` the shared fixtures.
  `tests/fixtures/` holds small OECD answers, trimmed, and two adapted files
  (see its `NOTICE.md`; the OECD's terms allow redistribution with credit).
- `docs/`: Sphinx site (the Docs workflow builds it; Pages deploys only once
  the repo is public).
- `outputs/`: default destination for CLI extracts (contents gitignored).

Shared plumbing comes from [`wrapkit`](https://github.com/hmorao95/wrapkit),
a PyPI dependency (`wrapkit>=0.11,<0.12`): the client base class
(`wrapkit.client.BaseClient`); the package logger and CLI log handlers;
retries, the throttle and the User-Agent; the tidy frame and
polars conversion; the incremental helpers; the file writer, the Fire
helpers and the `main()` runner. Fix shared bugs there, release it to PyPI, then
bump the requirement here.

What stays here: the period-label parser, dataflow-reference and key
handling, the SDMX-ML structure and content-constraint parsers, the SDMX-CSV
reader (`_columns`, `_typed`), the wide and tidy reshapes and unit label, the
look-back update, the OECD error handling (bot challenge, 429, 413) and the
CLI.

## Setup

```bash
uv sync
uv run pyoecd-client --help
```

No API key is needed, and the test suite needs no network.

## Quality gate (must pass before every commit)

CI runs exactly these; run them locally first:

```bash
uv run ruff check .
uv run ruff format --check .
uv run codespell src tests README.md CHANGELOG.md
uv run deptry src
uv run interrogate -c pyproject.toml src tests         # docstring coverage >= 95%
uv run mypy                                             # strict
uv run ty check
uv run pytest                                           # also checks pyproject == CITATION == README
uv run --group docs sphinx-build -W --keep-going -b html docs docs/_build/html
```

`uv run pytest` also enforces test coverage >= 95% (`fail_under` in
`[tool.coverage.report]`). CI runs the checks and the docs build on
Python 3.12.

`uv run pytest -m live` runs one smoke test against the real API (two
requests, a minute apart); CI does not.

Do not weaken the gate to make it pass. Fix the code, or if a rule is genuinely
wrong for a case, add a narrowly-scoped ignore with a comment explaining why.

`uvx pre-commit run --all-files` runs the hooks in `.pre-commit-config.yaml`
(install them once with `uvx pre-commit install`). Besides ruff, codespell,
mypy and ty, they check `pyproject.toml` (validate-pyproject), that `uv.lock`
matches it (uv-lock), and the workflows (zizmor, actionlint,
check-github-workflows). mypy and ty run through `uv run` at the locked
versions; every other hook is pinned to a commit SHA. Update them with
`uvx pre-commit autoupdate --freeze`, then set ruff and codespell back to the
versions in `uv.lock` if it moved them past those.

`.python-version` pins the local environment to Python 3.12, the supported
floor. CI runs the checks there by setting `UV_PYTHON` for the job. Keep that
variable.

## The API, as found

Checked live on 5 December 2026 with eleven small, sequential requests.

### Limits and terms

- **60 data downloads per hour**; beyond that requests are "temporarily
  blocked" (API best-practices page, updated 5 November 2026). The count also
  covers CSV downloads from the Data Explorer web pages. VPN and anonymised
  requests are not permitted; automated-looking addresses may get a bot
  challenge.
- `RATE_LIMIT = RateLimit(per_hour=60)` with throttle key `sdmx.oecd.org`.
  The page counts data downloads; the client counts every request (structure
  queries and retries too), so the spacing is 60 s. Keep every request behind
  the throttle, and keep live exploration to a handful of requests.
- A bot challenge is the CDN's (Cloudflare) "Just a moment..." page or a
  `cf-mitigated: challenge` header. `_is_challenge` detects it and the client
  raises `BotChallengeError`. Never add code that tries to pass it.
- `www.oecd.org` pages (the docs) sit behind a Cloudflare challenge for
  scripts; read them in a browser.
- Restricted parameters (page updated 12 March 2026): `firstNObservations`
  and `lastNObservations` give HTTP 413 for twelve large dataflows of the
  public space (`RESTRICTED_N_OBSERVATIONS`; refused client-side) and for the
  whole `sti-public` (TiVA) and `dcd-public` (CRS) spaces, which this client
  does not use. Keep the set in step with the page.
- The OECD recommends caching locally. This client deliberately does not
  (owner's rule); `last_updated()` is the way to skip downloads.

### Endpoints

- **Dataflow list:** `dataflow/all` is 9 MB (1,555 dataflows, with
  descriptions and layout annotations); `dataflow/all?detail=allstubs` is
  740 kB with id, agency, version and names. The client uses the stubs.
- **Structure:** `dataflow/{agency}/{id}/latest?references=all` (1.8 MB for
  the CLI) brings the dataflow, its DSD, concept scheme, code lists (whole,
  not constrained: CL_AREA has 469 codes, 57 with CLI data) and two content
  constraints: `CR_A_...` (type Actual: codes with data, time range,
  `validFrom`, `obs_count`) and `CR_...` (type Allowed). `all` works as the
  agency (`dataflow/all/{id}/latest`), which is how a bare id is resolved.
- **One message can hold two versions of a code list** (CL_MEASURE 1.0 and
  1.1 in the CLI structure): code lists are keyed by agency, id and version.
- **Dimensions:** `str:Dimension` under `str:DimensionList`, by `position`;
  `TIME_PERIOD` is the `str:TimeDimension`. `UNIT_MEASURE` is often a
  dimension, not an attribute.
- **Availability:** `contentconstraint/{agency}/CR_A_{id}` (8 kB) gives
  `validFrom` (last update), the `obs_count` annotation, the per-dimension
  codes with data and the time range. `all` works as the agency here too.
- **Data:** `data/{agency},{id},{version}/{key}` with an empty version for
  the latest; `all` or an empty key for everything. Keys need exactly one
  part per dimension.
  - `format=csvfilewithlabels` is SDMX-CSV 2.0: `STRUCTURE`, `STRUCTURE_ID`,
    `STRUCTURE_NAME`, `ACTION` (`I`), then every component (dimensions,
    `TIME_PERIOD`, `OBS_VALUE`, attributes), each followed by a label column
    headed by the concept name (empty for the period and value).
  - `format=csvfile` is SDMX-CSV 1.0: `DATAFLOW`, then the components alone.
  - Rows are not sorted; the client sorts by key, then date.
  - Bodies are UTF-8 (`charset=utf-8` in Content-Type); decoded as
    `utf-8-sig` in case of a BOM.
  - `startPeriod`/`endPeriod` take `2015`, `2015-Q1`, `2015-01`,
    `2015-M01`, `2015-01-01` and the like. A period is served only when it
    lies wholly within the bounds: `2023-01-02` as the start leaves out the
    year 2023 and its first quarter, and `2024-06-01` as the end leaves out
    June 2024 (the client asks further and drops the later rows).
  - Some 50 dataflows declare text values (`OBS_VALUE` holds `yes`, a name, a
    link) and some 60 have no `TIME_PERIOD` column; nine have neither numbers
    nor a period.
- Answers carry `Cache-Control: public,max-age=7200` and come through
  Cloudflare (`cf-cache-status` HIT/MISS/BYPASS).

### Errors (plain text bodies)

- **404 `NoRecordsFound`:** nothing matches the key. The client returns an
  empty frame.
- **403 `Not enough key values in query, expecting 9 got 3`:** wrong number
  of key parts. Not a block.
- **404 `Could not find Dataflow and/or DSD related with this data request`:**
  unknown dataflow.
- **413:** a restricted parameter on a large dataflow.
- **429:** not seen; it would mean the hourly limit was exceeded. Never
  retried (`RetryPolicy.statuses` is 5xx only).

## Conventions

- **Docstrings**: Google style with typed `Args:` / `Returns:` / `Raises:`;
  `interrogate` and the ruff `D`/`DOC` rules enforce this.
- **Typing**: `mypy --strict` and `ty` must pass; annotate everything.
- **Exceptions**: assign the message to a `msg` variable, then `raise` (ruff
  `EM`). Service errors are `OECDError` (a `RuntimeError`).
- **HTTP**: every request goes through the single `OECD._request` choke
  point. It calls `BaseClient._send`, which waits on the throttle, retries
  (`_RETRY_POLICY`: 5xx and dropped connections, never 429) and runs
  `OECD._check`: a bot challenge is `BotChallengeError`, every HTTP error but
  the 404 `NoRecordsFound` is a short `OECDError`. `_request` then reads that
  404 (`missing_ok`) and decodes the body itself (UTF-8, no byte-order mark;
  `response_encoding = None`). The base class adds the User-Agent only when
  the session has none or requests' stock one (`force_user_agent = False`),
  so a caller's session keeps its own; the client's own session carries it.
  No `cache_dir` is passed, so `BaseClient`'s cache stays off. Tests mock that method
  (or put a fake session underneath); never hit the network in the default
  test run.
- **XML**: structure messages are parsed with the standard library (`_xml`);
  the docstring there explains why that is safe.
- **No caching**: never store API answers on disk; do not add a response
  cache. The only memos are in-memory, per client: the dataflow list and the
  structures.
- **Imports**: this package never imports fire directly; wrapkit's CLI helpers
  import it lazily.

## Tests

- Feed the fake service in `tests/fakes.py` (`FakeOecd.request`, which
  routes paths to fixtures and treats unknown data paths as "no records"; it
  ignores `startPeriod`, so assert on the parameters sent) by monkeypatching
  `OECD._request` (the `client` fixture), or pass a `FakeSession`.
- `tests/conftest.py` loads `wrapkit.testing` (`pytest_plugins`); its autouse
  `sleeps` fixture turns on `wrapkit_sleeps` (sleeps recorded, not slept; the
  clock moves only by them) and `wrapkit_fresh_throttles` (fresh throttle
  state), so the 60 s spacing costs nothing in tests; `cli_logger_fixture`
  undoes any CLI logging setup after each test.
- New fixtures: keep them small, credit the OECD and list them in
  `tests/fixtures/NOTICE.md`, saying whether they were trimmed or adapted.
- CLI tests drive fire directly: `fire.Fire(cli._Cli, command=[...])`.
- Add tests for every new behavior; keep coverage healthy.

## Citation and data terms

Keep `CITATION.cff` and the README citation in step with each release (the
author e-mail is the GitHub no-reply address), and keep the README "Data and
terms" section true: the MIT License covers the code only, the OECD's terms
(section 3, Data) and credit line are stated, and nothing that the OECD's terms
forbid redistributing is committed or shipped in the package.

## Writing for human readers

- Code comments, docstrings, docs, changelog entries, commit messages and PR
  descriptions are read later by someone who was not in the session that
  wrote them. Write for that person.
- Describe the final code and what you verified, not what you tried. Start
  with the behaviour a user sees, or the problem being fixed, then the
  implementation. Name functions, files and parameters as they are spelled
  in the code.
- Leave out rejected approaches, intermediate edits, the tools and local
  commands you used, branch or draft status and the history of the session,
  unless the reader needs them to understand the change.
- A PR description says what changed and why. It does not list the checks CI
  runs; it does mention what a reviewer cannot see from CI, such as a run
  against the live service or a decision about the source's data terms.
- Keep existing comments that are still useful; change them only when the
  change makes them wrong.
- Before you finish, reread each text you changed as a reader who has none of
  the session's context.

## Code review

- Review thoroughly: report bugs, regressions, missing or weak tests, unclear
  code, needless complexity and anything that departs from this guide.
- Number the findings and order them from most to least severe. Give the file
  and line for each, and say whether it blocks the merge.
- Review the change itself: leave pre-existing problems in code it does not
  touch out of the review, and do not hold human authors to rules meant only
  for agents (committing as the repo owner, for example).

## Git and releases

- Work on a branch (`feature/…`, `fix/…`, `chore/…`), open a PR, and squash-merge
  once CI is green.
- **Commit as the repo owner.** Do not skip hooks or bypass signing.
- **Releasing** (SemVer):
  1. Move the `[Unreleased]` changelog items under a new version.
  2. Bump the version in `pyproject.toml`, `__version__` in
     `src/pyoecd/__init__.py`, `CITATION.cff`, the README
     citation and `uv.lock` (`uv lock`).
  3. Commit, push and wait for CI.
  4. Run `git tag -a vX.Y.Z` and `gh release create vX.Y.Z`.
- The package is on PyPI as `pyoecd-client`. Publishing a GitHub release runs
  `.github/workflows/publish.yml` (Trusted Publishing), which checks that the
  tag, `pyproject.toml`, `__version__` and `CITATION.cff` agree and uploads
  the build.
