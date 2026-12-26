# pyoecd-client
*This project is independent and not affiliated with or endorsed by the OECD.*
*It was built to make research data extraction from the OECD less burdensome and more reproducible: every request is rate-limited, logged and recorded with its provenance.*

[![PyPI](https://img.shields.io/pypi/v/pyoecd-client.svg)](https://pypi.org/project/pyoecd-client/)
[![Downloads](https://static.pepy.tech/badge/pyoecd-client/month)](https://pepy.tech/projects/pyoecd-client)
[![GitHub release](https://img.shields.io/github/v/release/hmorao95/pyoecd-client)](https://github.com/hmorao95/pyoecd-client/releases)
[![CI](https://github.com/hmorao95/pyoecd-client/actions/workflows/ci.yml/badge.svg)](https://github.com/hmorao95/pyoecd-client/actions/workflows/ci.yml)
[![Docs](https://github.com/hmorao95/pyoecd-client/actions/workflows/docs.yml/badge.svg)](https://github.com/hmorao95/pyoecd-client/actions/workflows/docs.yml)
[![Python](https://img.shields.io/badge/python-3.12%2B-blue.svg)](https://www.python.org/downloads/)
[![uv](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/astral-sh/uv/main/assets/badge/v0.json)](https://github.com/astral-sh/uv)
[![Ruff](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/astral-sh/ruff/main/assets/badge/v2.json)](https://github.com/astral-sh/ruff)
[![Checked with mypy](https://img.shields.io/badge/mypy-checked-2a6db2.svg)](https://mypy-lang.org/)
[![zizmor](https://img.shields.io/badge/%F0%9F%8C%88-zizmor-white?labelColor=white)](https://zizmor.sh/)
[![Keep a Changelog](https://img.shields.io/badge/changelog-Keep%20a%20Changelog-orange.svg)](https://keepachangelog.com)
[![License: MIT](https://img.shields.io/badge/license-MIT-green.svg)](https://opensource.org/license/mit)

A small, typed Python wrapper for the
[OECD Data Explorer](https://data-explorer.oecd.org/) API.

The OECD publishes its statistics through a keyless SDMX REST API
(`https://sdmx.oecd.org/public/rest`): national accounts, prices, labour,
leading indicators, trade, education, health, tax and some 1,500 other
datasets. Each dataset is a dataflow owned by an agency
(`OECD.SDD.STES,DSD_STES@DF_CLI` is the composite leading indicators). Each
series has a key, one code per dimension joined by dots: in that dataflow,
`USA.M.LI...AA...H` is the monthly, amplitude-adjusted US leading indicator.
This wrapper handles the service's habits for you:

- Lists and searches the dataflows, a dataflow's dimensions in key order and
  the codes of any dimension or coded attribute. By default it lists only the
  codes that have data in that dataflow; the shared code lists hold hundreds
  more.
- **Builds keys** from a mapping of dimension values
  (`{"ref_area": ["USA", "DEU"], "measure": "LI"}`) and checks every code. A
  raw key string works too.
- Returns data as a **typed long frame**, one row per series and observation,
  with each code's label and every attribute. Period labels (`2024`,
  `2024-S1`, `2024-Q3`, `2024-07`, `2024-W27`, `2024-07-01`) become dates at
  the period start.
- Keeps **values that are not numbers**. Some dataflows publish text (yes or
  no, names, links, customs codes); it stands in a column of its own next to
  the numbers.
- Also offers a **wide frame** (one column per series) and the **tidy long
  shape** shared by these wrappers (`date`, the key's dimensions, `value`,
  `unit`), plus polars output.
- Tells **when a dataflow last changed** (`last_updated`, `availability`), in
  one small request, so you can skip downloads of unchanged data.
- Exports to CSV/Excel/Parquet/JSON and keeps a CSV current by re-fetching a
  two-year look-back window.
- Keeps to the OECD's limit of **60 downloads an hour** and stops with a clear
  error on a bot challenge. Nothing is cached: every call goes to the
  service, and nothing is written to disk unless you export it.

No API key is needed.

## Quickstart

Install it from PyPI (Python 3.12 or newer).

```bash
uv add pyoecd-client        # or: pip install pyoecd-client
uv add "pyoecd-client[polars]"        # polars output; or: pip install "pyoecd-client[polars]"
```

The import name is `pyoecd` and the command is `pyoecd-client`.
In a uv project, run it with `uv run` (with pip, drop that prefix):

```bash
# Find a dataflow
uv run pyoecd-client dataflows --search "leading indicators"

# The US and German leading indicators since 2020, tidy, saved to outputs/
uv run pyoecd-client data OECD.SDD.STES,DSD_STES@DF_CLI USA+DEU.M.LI...AA...H --start 2020 --tidy --out cli.csv
```

A bare output filename is written into an `outputs/` folder in the current
directory. Pass a path with a directory to write elsewhere.

## Usage from Python

```python
from pyoecd import OECD

oecd = OECD()
CLI = "OECD.SDD.STES,DSD_STES@DF_CLI"

# What is there
oecd.dataflows(search="leading")  # agency, flow, version, name
oecd.dimensions(CLI)  # REF_AREA, FREQ, MEASURE, UNIT_MEASURE, ...
oecd.codes(CLI, "ref_area", search="united")  # codes with data in this dataflow
oecd.codes(CLI, "ref_area", with_data=False)  # the whole code list

# Keys: a string, or dimension values (missing dimensions are wildcards)
oecd.build_key(CLI, {"ref_area": ["USA", "DEU"], "freq": "M", "measure": "LI"})
# 'USA+DEU.M.LI......'

# Data: the long frame, one row per series and observation
cli = oecd.data(CLI, "USA+DEU.M.LI...AA...H", start="2020-01")

# Several series side by side, or the tidy shape
wide = oecd.data(CLI, "USA+DEU.M.LI...AA...H", start="2020", wide=True)
tidy = oecd.data(CLI, "USA+DEU.M.LI...AA...H", last_n=12, tidy=True)

# Skip the download when nothing changed
stamp = oecd.last_updated(CLI)  # Timestamp('2026-11-09 11:29:45+0000', tz='UTC')
oecd.availability(CLI)  # update time, observation count, periods, codes with data

# Export and incremental update
oecd.to_parquet("cli.parquet", CLI, "USA+DEU.M.LI...AA...H")
oecd.update_csv("cli.csv", CLI, "USA+DEU.M.LI...AA...H", tidy=True)
```

A dataflow can be named three ways. `AGENCY,ID` (as above) is the cheapest.
`AGENCY,ID,VERSION` pins a version. The bare id (`DSD_STES@DF_CLI`) costs one
extra structure request, the first time a client sees the dataflow, to look
up its agency. A key given as a mapping also needs the structure; a key
string with `AGENCY,ID` goes out as a single request.

In a key string an empty part is a wildcard and `+` joins alternatives:
`USA+DEU.M.LI...AA...H`; `all` (or no key) asks for every series. Codes are
matched exactly, so they are not upper-cased; a mapping key is checked
against the code lists, with a hint when only the case differs.

## Data

### Period labels and dates

`date` is the first day of the period. `time_period` keeps the OECD's label.

| Frequency | Label | `date` |
|---|---|---|
| annual | `2025` | 2025-01-01 |
| half-yearly | `2026-S1` | 2026-01-01 |
| quarterly | `2025-Q3` | 2025-07-01 |
| monthly | `2025-12` | 2025-12-01 |
| weekly | `2026-W43` | 2026-10-19 (the ISO week's Monday) |
| daily | `2026-11-03` | 2026-11-03 |

A few dataflows have no time dimension (time use, teachers' salaries, the
value of a statistical life). Their `time_period` and `date` are empty; where
the OECD gives a year, it stands in an attribute such as `ref_period`.

`start` and `end` take the same labels (or a `datetime.date`); both are
inclusive, and a coarser label covers its whole period: `end="2025"` includes
2025-Q4 and 2025-12. A day keeps the rows whose `date` lies within the bounds:
`end=date(2025, 6, 1)` includes the month 2025-06, the quarter 2025-Q2 and the
year 2025, which are dated 1 June, 1 April and 1 January. So the last `date` of
a frame, used as `end`, returns the same rows. `parse_period(label)` does the
conversion on its own.

### Units

OECD dataflows carry `UNIT_MEASURE` (a dimension or an attribute: `USD`,
`IX` index, `PC` percentage) and `UNIT_MULT` (a power of ten: `6` is
millions). The values are as published, not scaled. The tidy `unit` folds the
two codes together: `USD millions`, `IX`. The long frame keeps both codes
and their labels.

In the national accounts the national currency has one code for every country,
`XDC`. Which currency that is, and the reference year of a volume, stand in
attributes (`currency`, `base_per`, `ref_year_price`) that only the long frame
has. Use it when these matter: a tidy `unit` of `XDC millions` does not say
whether Bulgaria is in lev or in euros.

## Output shapes

### Long output (the default)

One row per series and observation, sorted by key, then date. The columns
use the OECD's ids in lower case:

| Column | Holds |
|---|---|
| `key` | the dimension codes joined by dots, `USA.M.LI.IX._Z.AA.IX._Z.H` |
| `ref_area`, `ref_area_label`, ... | each dimension's code and label, as text |
| `time_period` | the period label as published |
| `date` | the period start (`datetime64[ns]`) |
| `obs_value` | float; empty where the value is not a number |
| `obs_value_text` | every value as published, as text; only when some value is not a number |
| `obs_status`, `obs_status_label`, `unit_mult`, ... | each attribute's code and label, as text |

`labels=False` asks for the codes only (`format=csvfile`), a smaller answer.

Most dataflows publish numbers only, and then there is no `obs_value_text`.
About 50 of them publish text: export restrictions on critical raw materials,
services trade restrictiveness policies, tax rules, regulatory governance and
others. For these, read `obs_value_text`: it also keeps codes that look like
numbers as they are spelled (`0202300000`). A warning in the log says how many
values are not numbers.

### Wide output

`wide=True` gives `date` plus one float column per series key. A series with a
value that is not a number is a column of text, as published.

### Tidy output

`tidy=True` returns the long shape shared by these wrappers:

| Column | Holds |
|---|---|
| `date` | the period start (`datetime64[ns]`) |
| the key's dimensions | `ref_area`, `freq`, `measure`, ... (string codes) |
| `value` | float |
| `unit` | `UNIT_MEASURE` with `UNIT_MULT` folded in (`USD millions`), or `<NA>` |
| `value_text` | every value as published; only when some value is not a number |

Rows are sorted by the dimensions, then date.

### Polars

With the extra installed (`pyoecd-client[polars]`), `as_polars=True` on `data`
returns a `polars.DataFrame` in any shape.

### Incremental updates

`update_csv(path, flow, key, ...)` keeps a CSV of the long or tidy shape.

- The first run writes the full extract (from `start`, if given).
- Later runs re-fetch a look-back window. It starts `lookback_days` (730 by
  default) before the earliest of the series' last stored dates, so a series
  that lags the others is re-read too. Every 365 days are one calendar year,
  so 730 days are two whole years. Most OECD datasets are revised once or
  twice a year. Pass `start` to choose the window yourself, or a larger
  `lookback_days` for older revisions.
- A file that holds projections (the Economic Outlook, population
  projections) is re-read from its first stored date, whatever
  `lookback_days` is: a new edition revises the projections and the years
  before them. Projections are periods later than the day the file was last
  written. An explicit `start` still wins, and then the years before it stay
  as they are.
- A series that is new in the answer (a country the OECD added, a code it
  renamed) is read from the file's first stored date, in a second download
  a minute after the first. So is a series that the OECD moved to another unit,
  currency or base year under the same key: the file then holds the whole
  series in the new one. The long shape shows such a change in its
  attributes; in the tidy shape it is recognised when at least three values
  in the window all moved by one factor. An ordinary revision that looks like
  this costs a second download and does no harm. If you chose `start`
  yourself, it is kept and a warning in the log names the series it cuts.
- Stored series that the query no longer finds keep their rows, and a warning
  names them on every run: the OECD may have renamed or withdrawn a code. Ask
  for the new code, and delete the old rows from the file to end the warning.
  A series that has merely ended, and that the OECD still serves, gives none.
- Rows are upserted on the series key and date (in the tidy shape, the
  dimensions and date). A file with nothing to change is left untouched.
- The update is wrapkit's `update_frame`, so the file is sorted by that key
  and has the same bytes on every run. A stored file with other columns
  (labels switched on or off, other dimensions) raises
  `wrapkit.incremental.SchemaChangeError` instead of mixing rows.
- An extract without the column of text values (made by version 0.2.0 or
  earlier) raises a `ValueError` when the OECD sends text for it: delete it and
  fetch it again.

Each run is one download, or two when series are read from the first date. To
save it, check `last_updated()` first and run the update only when the
dataflow changed since your last run:

```python
last_run = pd.Timestamp("2026-11-01", tz="UTC")  # kept by your script
if oecd.last_updated(CLI) > last_run:
    oecd.update_csv("cli.csv", CLI, "USA+DEU.M.LI...AA...H", tidy=True)
```

It returns only the new or revised rows. Use the same key and filters on
every run. `new_observations(existing, flow, key, ...)` returns that delta
for a DataFrame or CSV path without writing anything.

## Request limits

The OECD allows **60 data downloads per hour** and temporarily blocks
requests beyond that; the count includes CSV downloads from the Data Explorer
web pages
([API best practices](https://www.oecd.org/en/data/insights/data-explainers/2024/11/Api-best-practices-and-recommendations.html),
updated 5 November 2026, read 5 December 2026). This client keeps to that
limit, defined as `pyoecd.RATE_LIMIT`:

- The page counts data downloads. This client counts **every request** to
  `sdmx.oecd.org` against the 60, structure queries included (the dataflow
  list, a dataflow's structure, `last_updated`), and every retry. So requests
  go out one at a time, at least **60 seconds apart**. The first request never
  waits; a session that fetches a structure and then data takes a minute.
- All clients in one Python process share this budget (one throttle per
  host). Separate processes do not coordinate, and neither do your browser
  downloads from the Data Explorer, which count against the same limit.
- To slow down, pass a lower rate: `OECD(requests_per_second=1/120)` sends
  one request every two minutes. `None` (the default) or `0` means the limit's
  rate; the throttle cannot be turned off. Asking for more raises
  `pyoecd.RateLimitError` when the client is built.
- There is no daily quota, so wrapkit's `QuotaExhausted` never applies here.
- A 500, 502, 503 or 504 answer or a dropped connection is retried with
  exponential back-off (`max_retries`, 2 by default), each retry waiting its
  turn. A 429 (limit exceeded) is never retried: it raises `pyoecd.OECDError`
  at once, since retrying would only extend the block.
- Requests from VPNs or anonymised sources are not permitted, and addresses
  that look automated may get a **bot challenge**. The client never tries to
  pass one: it raises `pyoecd.BotChallengeError`. Try later from your usual
  connection, or download from the Data Explorer by hand.
- The OECD blocks `firstNObservations` and `lastNObservations` for a dozen
  very large dataflows
  ([restricted parameters](https://www.oecd.org/en/data/insights/data-explainers/2026/03/Restricted-API-parameter.html),
  updated 12 March 2026). The client refuses `first_n`/`last_n` for them
  before sending anything (`pyoecd.RESTRICTED_N_OBSERVATIONS`); use `start`
  and `end` instead.

**No cache, by design.** The OECD recommends caching results locally. This
client deliberately keeps no copy of answers on disk (the owner's rule for
these wrappers); the dataflow list and structures are remembered in memory for
the life of a client only. Use `last_updated()` to skip unchanged dataflows
and `update_csv()` to keep your own copy current.

## Errors

- A key that matches nothing (HTTP 404 `NoRecordsFound`) returns an empty
  frame.
- A key with the wrong number of dimensions comes back as HTTP 403 with
  "Not enough key values in query"; it is not a ban. An unknown dataflow is a
  404. Both raise `pyoecd.OECDError` with the service's one-line reason.
- A 413 means the query is too large or uses a restricted parameter.

## Command line

Every method of the CLI is a subcommand; run `uv run pyoecd-client --help`.

```bash
uv run pyoecd-client dataflows --search "consumer prices"
uv run pyoecd-client dimensions OECD.SDD.STES,DSD_STES@DF_CLI
uv run pyoecd-client codes OECD.SDD.STES,DSD_STES@DF_CLI ref_area --search euro
uv run pyoecd-client codes OECD.SDD.STES,DSD_STES@DF_CLI ref_area --all-codes
uv run pyoecd-client build-key OECD.SDD.STES,DSD_STES@DF_CLI --dims "ref_area=USA+DEU;freq=M;measure=LI"
uv run pyoecd-client last-updated OECD.SDD.STES,DSD_STES@DF_CLI
uv run pyoecd-client availability OECD.SDD.STES,DSD_STES@DF_CLI

uv run pyoecd-client data OECD.SDD.STES,DSD_STES@DF_CLI USA.M.LI...AA...H --start 2024 --end 2024-06
uv run pyoecd-client data OECD.SDD.STES,DSD_STES@DF_CLI USA+DEU.M.LI...AA...H --wide --out cli.xlsx
uv run pyoecd-client data OECD.SDD.STES,DSD_STES@DF_CLI USA.M.LI...AA...H --last-n 1 --no-labels

uv run pyoecd-client update-csv cli.csv OECD.SDD.STES,DSD_STES@DF_CLI USA+DEU.M.LI...AA...H --start 2000 --tidy
```

`--dims` takes `DIMENSION=CODE` pairs separated by `;`, several codes joined with
`+`; a dimension named twice is an error. Printed long frames show the key,
period, value (and its text, if any), status, unit and multiplier; `--out` writes
every column and picks the format from the suffix (`.csv`, `.xlsx`, `.parquet`,
`.json`). A failed command prints a one-line `Error: ...` and exits with code 1.

## Logging

The library logs to the `pyoecd` logger and stays silent until you attach a
handler. Requests and throttle sleeps go out at `DEBUG`; retries after a 5xx
answer, values that are not numbers, and series that an update no longer
finds, finds converted or stores without their first years at `WARNING`; one
summary line per fetch, export or incremental update at `INFO`.

```python
import logging

logging.basicConfig(format="%(asctime)s %(name)s %(levelname)s %(message)s")
logging.getLogger("pyoecd").setLevel(logging.INFO)
```

On the command line, two flags work with any command (before or after it):

```bash
# Colored log lines on stderr; stdout keeps only the command's output
uv run pyoecd-client data OECD.SDD.STES,DSD_STES@DF_CLI USA.M.LI...AA...H --start 2024 --log-level info

# Also append a full DEBUG log with timestamps (bare names go to outputs/)
uv run pyoecd-client update-csv cli.csv OECD.SDD.STES,DSD_STES@DF_CLI USA.M.LI...AA...H --log-file oecd.log
```

`--log-level` takes `debug`, `info`, `warning` (the default, which keeps the
CLI quiet) or `error`. When a command fails, the full traceback goes to the log
(visible with `--log-level debug`, always kept in `--log-file`).

## Layout

<!-- docs-layout-start -->

The package follows the [layout shared by every wrapkit-based
wrapper](https://github.com/hmorao95/wrapkit#wrapper-layout): `client.py` is
the only module that makes HTTP requests and `cli.py` holds the command line
and its entry point `pyoecd.cli:cli`.

```text
src/pyoecd/
  __init__.py          Public package interface for `pyoecd`.
  __main__.py          Run the command-line interface as `python -m pyoecd`.
  cli.py               Command-line interface for `pyoecd`, built with
                       python-fire.
  client.py            Client and helpers for the OECD Data Explorer API (SDMX
                       REST).
  exceptions.py        Exception types raised by pyoecd.
  frames.py            Build the frames the client returns from SDMX-CSV
                       answers.
  incremental.py       The look-back window and the update behind `update_csv`.
  keys.py              Dataflow references and series keys.
  periods.py           Read SDMX period labels and `start`/`end` bounds.
  structure.py         Read SDMX structure messages: dataflows, dimensions,
                       codes and availability.
tests/
  conftest.py          Shared pytest fixtures: the fake service (`fake`) and a
                       client it answers (`client`).
  fakes.py             Fakes shared by the tests.
  test_cli.py          Tests for pyoecd.cli; the network is faked throughout.
  test_client.py       Tests for pyoecd.client; the network is faked
                       throughout.
  test_exceptions.py   Tests for pyoecd.exceptions.
  test_frames.py       Tests for pyoecd.frames.
  test_incremental.py  Tests for pyoecd.incremental.
  test_init.py         Tests for the package interface: exports and versions.
  test_keys.py         Tests for pyoecd.keys: dataflow references and keys.
  test_live.py         Live smoke test against the real OECD service (run with
                       -m live).
  test_main.py         Tests for python -m pyoecd.
  test_periods.py      Tests for pyoecd.periods: period labels and bounds.
  test_structure.py    Tests for pyoecd.structure: structure messages.
  fixtures/            Recorded or synthetic answers; NOTICE.md gives their
                       source.
docs/                  Sphinx site.
```

<!-- docs-layout-end -->

## Development

```bash
uv sync
uv run pytest               # network-mocked tests + coverage
uv run pytest -m live       # one smoke test against the real API (2 requests)
```

Full quality gate (mirrors CI):

```bash
uv run ruff check . && uv run ruff format --check .
uv run codespell src tests README.md CHANGELOG.md
uv run deptry src
uv run interrogate -c pyproject.toml src tests   # docstring coverage >= 95%
uv run mypy
uv run ty check
uv run pytest
uv run --group docs sphinx-build -W --keep-going -b html docs docs/_build/html
```

pyoecd-client requires Python 3.12 or newer. In a clone, `uv sync` uses Python 3.12,
set in `.python-version` (uv downloads it if needed).

## Citation

If you use this wrapper, please cite it (see `CITATION.cff` in the source distribution):

> Morão, H. (2026). *pyoecd-client* (v0.3.1) [Software].
> https://github.com/hmorao95/pyoecd-client

Please also credit the data as the OECD asks (below).

## Data and terms

The MIT License (`LICENSE` in the source distribution) covers this code only, not the data.

Data: [OECD](https://www.oecd.org/), [OECD Data Explorer](https://data-explorer.oecd.org/).
Under section 3, "Data", of the
[OECD Terms and Conditions](https://www.oecd.org/en/about/terms-conditions.html)
(last updated 1 July 2024, read 5 December 2026):

- Except where additional restrictions apply, you can extract from,
  download, copy, adapt, print, distribute, share and embed the data for any
  purpose, even for commercial use.
- Credit the OECD with the citation given for the dataset or, if there is
  none, in this form: "OECD (year), (dataset name), (data source) DOI or URL
  (accessed on (date))". For example: OECD (2026), Composite leading
  indicators, OECD Data Explorer, https://data-explorer.oecd.org/ (accessed on
  5 December 2026).
- When you share or license work made with the data, your sub-licences must
  carry the same acknowledgment requirement, and require further
  sub-licensees to do the same.
- Some data are owned by third parties or carry their own terms. Check each
  dataset's source metadata (the "source" tab in the Data Explorer) and ask
  the owner for permission where needed.
- The OECD may monitor use, change how much data one query or one period may
  request, and block addresses that strain the service. The APIs come "as
  is", without support, and may change or stop at any time.

The test fixtures are small OECD answers, trimmed, plus two adapted files;
see `tests/fixtures/NOTICE.md` in the source repository. This project is not
affiliated with or endorsed by the OECD.
