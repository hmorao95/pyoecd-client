# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com),
and this project adheres to [Semantic Versioning](https://semver.org).

## [Unreleased]

## [0.3.1] - 2026-12-26

### Fixed

- `--dims` with the same dimension twice, such as `"REF_AREA=USA;REF_AREA=DEU"`,
  is an error. It kept the last one without a message (since 0.1.0), so the
  output lacked what was asked for first. Give several codes as
  `"REF_AREA=USA+DEU"`. **Files to make again:** output of a command with a
  repeated dimension lacks every value but the last. Run the command again with
  the codes joined by `+`. For a CSV kept with `update-csv`, add `--start` with
  the first period you want: without it the missing series are read from the
  file's first date only, and a series that begins earlier lacks its first
  years without a message.

## [0.3.0] - 2026-12-26

### Fixed

- Values that are not numbers are kept. `data`, the writers, `update_csv` and
  the command line replaced every text value by an empty one without a word,
  in all versions so far. About 50 dataflows publish text: some 40 lost it
  this way (in "Export restrictions on critical raw materials" almost every
  value), the others stopped with the error of the next entry. When an
  answer holds a value that is not a number, the long frame now has a column
  `obs_value_text` (tidy: `value_text`) with every value as published, the
  wide frame gives that series as text, and a warning in the log says how many
  values are concerned. `obs_value` and `value` stay numeric, and frames that
  hold numbers only are unchanged.
  **Files to fetch again:** any stored extract of a dataflow that publishes
  text: delete it and run `update_csv` again. `update_csv` and
  `new_observations` refuse such a file with a `ValueError` as soon as the
  rows they fetch hold text.
- Dataflows without a time dimension (time use, teachers' salaries, teaching
  time, the value of a statistical life; some 60 dataflows) can be downloaded.
  They stopped with "Unexpected answer from the OECD (not SDMX-CSV)". Their
  `time_period` and `date` are empty.
- `update_csv` re-reads the whole file when it holds projections. The two-year
  look-back was counted from the last projected year, so a new edition of the
  population projections (2024 to 2070) would have renewed only 2069 and
  2070, and a new Economic Outlook would have left older years at the previous
  edition, all in all versions so far. **Files to fetch again:** none known.
  The present editions (Economic Outlook No 120 of 4 December 2026, population
  projections of 29 June 2026) are older than the first version of this
  package. If another extract with projections was updated across editions,
  the next `update_csv` reads it again from its first date.
- The look-back of `update_csv` goes back by calendar years. When it crossed a
  29 February it started one day late, on 2 January 2023 for a file that ends
  in 2025, and the OECD then left out the year 2023 (or the quarter or month
  that began the day before). **Files to repair:** one run of `update_csv`
  with `start` a period earlier (`start="2023"`) reads that period again.
- `update_csv` stores the whole history of a series that is new to the file.
  When the OECD added a country or renamed a code (the euro area went from
  `EA20` to `EA` in the quarterly national accounts), the new series got the
  two-year window only. It is now read from the file's first stored date in a
  second download. With a `start` of your own, a warning names the series
  instead. **Files to repair:** those in which a series begins about two years
  before the run that added it: run `update_csv` once with `start` set to the
  file's first date.
- `update_csv` no longer leaves one series in two units. When the OECD
  converts a series under an unchanged key (Bulgaria's accounts from lev to
  euros, a new reference year for volumes), the converted series is read again
  from the file's first date, and a warning names it. No extract of this
  package is known to be mixed: the last such changes are older than its first
  version.
- `update_csv` no longer says "already up to date" when the query finds
  nothing. A warning names the stored series that the query no longer finds,
  also when it still finds others, on every run until their rows are deleted
  from the file. The file and the returned frame are as before.
- A day as `end` (a `datetime.date`, a timestamp or `"2024-06-01"`) includes
  the month, quarter, half-year or year whose `date` is not later than that
  day, with `last_n` as well. The OECD serves only periods that end by the
  day, so `end=date(2024, 6, 1)` stopped at May in monthly data, and the same
  date as `start` and `end` returned nothing, although both bounds are
  documented as inclusive. **This changes answers:** annual data with
  `end=date(2024, 6, 30)` now include 2024. Use a label (`end="2023"`) to
  keep whole periods only. Extracts written with a day as `end` may lack
  their last period: fetch them again.

### Changed

- `update_csv` runs on wrapkit's shared update, `update_frame`, instead of
  chaining `read_existing`, `select_new` and `upsert` itself. What it adds,
  keeps and returns is unchanged, and the first run goes through the same
  sort as later runs (the key, then date), the order the fetched rows already
  come in. A stored file in the other shape (long against tidy) still raises
  the same `ValueError`; a stored file with other columns besides (labels
  switched on or off, other dimensions) now raises
  `wrapkit.incremental.SchemaChangeError` instead of being merged into a
  mixed file.
- Require wrapkit 0.11 (`wrapkit>=0.11,<0.12`). Nothing changes for users of this package: 0.11 adds a shared update engine (`wrapkit.incremental.update_frame`) that a later release may use.
- Require wrapkit 0.10 (`wrapkit>=0.10,<0.11`). Every answer the client
  receives is now recorded with its time and hashes, and the client can record
  and replay snapshots; files written through `wrapkit.io.write_frame` are now
  the same bytes on every run and OS (CSV with `\n` line endings).

## [0.2.0] - 2026-12-19

The first release on PyPI (`pip install pyoecd-client`).

### Changed

- Every import carries a comment on what the module uses it for, and every
  docstring summary starts with "This module", "This class", "This method" or
  "This function".
- Require wrapkit 0.9 (`wrapkit>=0.9,<0.10`).
- Require wrapkit 0.8 (`wrapkit>=0.8,<0.9`).
- `OECD` is built on wrapkit's `BaseClient` (`wrapkit.client`), which now
  provides the session handling, the User-Agent, the timeout, the retries
  and the throttle. The OECD's error handling (bot challenge, 429, 413) is
  the `_check` hook; the 404 `NoRecordsFound` is still read by `_request`
  (`missing_ok`). No cache folder is passed, so nothing is stored on disk.
  The constructor, methods, return values, exceptions and their messages,
  the limit, `repr` and the CLI are unchanged. Small differences:
  - `OECD` can be used as a context manager and has `close()`, which closes
    a session the client created; `session` is now a read-only property,
    and the client gains `base_url`, `user_agent` and `retries` attributes;
  - a caller's session that still has requests' stock User-Agent
    (`python-requests/...`) now sends the client's instead; a session with
    its own User-Agent keeps it, as before;
  - the User-Agent names the installed version (`pyoecd-client/0.2.0`, was
    `pyoecd-client/0.1`);
  - a connection error is re-raised as the same `requests` exception type,
    without the original chained to it.
- Require wrapkit 0.7 (`wrapkit>=0.7,<0.8`).
- Require wrapkit 0.6 (`wrapkit>=0.6,<0.7`), whose `write_frame`
  refuses Excel output to a `.xls` name instead of writing an `.xlsx`
  workbook under it.
- Renamed to `pyoecd-client` (was `oecd-api`): the PyPI distribution and the repository (and the console command, where it carried the old name). The import package is unchanged.
- Published to PyPI as `pyoecd-client`; wrapkit now comes from PyPI.
- **Breaking:** Python 3.12 is now the minimum supported version (3.10 reached
  end of life in October 2026); 3.10 and 3.11 users keep the last release that
  supports them (0.1.0). CI runs on 3.12.
- Lock refreshed; soupsieve 4.x (security fixes).
- `KeySpec` is written as a PEP 604 union.
- Pre-commit hooks are pinned to commit SHAs and also check `pyproject.toml`,
  the lockfile and the GitHub workflows (validate-pyproject, uv-lock, zizmor,
  actionlint, check-github-workflows).
- `CLAUDE.md` now only points to `AGENTS.md`, which gains guidance on writing
  for human readers and on code review. An `.editorconfig` and a
  pull-request template are added.
- Code moved to the standard wrapper layout: `core.py` is split into
  `cli.py` (the Fire CLI and `main`, plus a new `cli` entry point),
  `client.py` (`OECD`, `BASE_URL`, `RATE_LIMIT`), `exceptions.py`
  (`OECDError`, `BotChallengeError`, `RateLimitError`), `periods.py`
  (`parse_period`), `keys.py` (`KeySpec`, `build_key`,
  `RESTRICTED_N_OBSERVATIONS`), `structure.py` (`Availability`), `frames.py`
  and `incremental.py`; `__version__` is defined in `pyoecd/__init__.py`.
  The `pyoecd-client` console script now targets `pyoecd.cli:cli`. Public
  imports from `pyoecd` are unchanged.

### Security

- `OECD.to_excel` and the CLI's `--out` with an `.xlsx` file store text that
  starts with `=`, in a cell or a column header, as text rather than as a
  live formula, so a value such as `=HYPERLINK(...)` in the API's data
  cannot run when the workbook is opened. The sheet name (`data`) and the
  columns are unchanged. wrapkit is now required at `>=0.5,<0.6` (was
  `>=0.4,<0.5`); its `write_frame` carries the fix.
- GitHub Actions are pinned to commit SHAs, checkouts no longer keep the
  token, workflows default to read-only permissions (write access only in
  the job that needs it), and Dependabot waits seven days before proposing
  a new release.

## [0.1.0] - 2026-12-05

### Added

- `OECD` client for the OECD Data Explorer API
  (`sdmx.oecd.org/public/rest`, no key): `dataflows` (with search),
  `dimensions` and `codes` (by default only the codes with data in the
  dataflow), `build_key` (codes checked against the code lists), `data`,
  `availability` and `last_updated` (from the dataflow's content constraint),
  the `to_csv`/`to_excel`/`to_parquet`/`to_json` writers, `new_observations`
  and `update_csv`.
- Dataflows named as `AGENCY,ID`, `AGENCY,ID,VERSION` or a bare id (its
  agency looked up with one structure request); keys as strings or mappings
  of dimension values (`build_key`, `KeySpec`).
- The typed long frame (key, each dimension's code and label, `time_period`,
  `date` at the period start, `obs_value`, each attribute's code and label),
  `labels=False` for codes only, a wide frame and the tidy shape (`date`, the
  key's dimensions, `value`, and `unit` with `UNIT_MULT` folded in); polars
  output (`as_polars=True`, `polars` extra).
- `RATE_LIMIT`: the OECD's 60 downloads an hour, counted over every request
  (one a minute), shared by every client in the process; a faster
  `requests_per_second` raises `RateLimitError`. 5xx answers are retried; a
  429 is not.
- `RESTRICTED_N_OBSERVATIONS`: `first_n`/`last_n` are refused for the
  dataflows where the OECD blocks them.
- `BotChallengeError` for a bot challenge, which the client never tries to
  pass; `OECDError` for other error answers. "No records" answers are empty
  frames.
- Incremental CSV updates (long or tidy) that re-fetch a look-back window
  (`lookback_days`, 730 by default) and upsert.
- python-fire CLI (`oecd-api`) with `dataflows`, `dimensions`, `codes`,
  `build-key`, `availability`, `last-updated`, `data` and `update-csv`.
- No response cache: nothing is stored on disk unless exported.
- Shared plumbing from [wrapkit](https://github.com/hmorao95/wrapkit) v0.3.1.
- Network-mocked test suite on trimmed OECD answers, one opt-in live test,
  Sphinx docs.

[Unreleased]: https://github.com/hmorao95/pyoecd-client/compare/v0.3.1...HEAD
[0.3.1]: https://github.com/hmorao95/pyoecd-client/compare/v0.3.0...v0.3.1
[0.3.0]: https://github.com/hmorao95/pyoecd-client/compare/v0.2.0...v0.3.0
[0.2.0]: https://github.com/hmorao95/pyoecd-client/compare/v0.1.0...v0.2.0
[0.1.0]: https://github.com/hmorao95/pyoecd-client/releases/tag/v0.1.0
