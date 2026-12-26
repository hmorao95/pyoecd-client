"""
This module provides the client and helpers for the OECD Data Explorer API (SDMX REST).

The OECD publishes its statistics (national accounts, prices, labour,
leading indicators, trade, education, health, tax and some 1,500 other
datasets) through the OECD Data Explorer. Its web service,
``https://sdmx.oecd.org/public/rest``, speaks SDMX REST: data are grouped in
dataflows owned by an agency (``OECD.SDD.STES,DSD_STES@DF_CLI`` is the
composite leading indicators), each series is addressed by a dot-separated
key with one code per dimension of the dataflow's data structure
(``USA.M.LI...AA...H``), and structure queries describe the dimensions and
their code lists. No key is needed.

This module hides that behind a small, typed client. :class:`OECD`:

  * lists the dataflows (:meth:`~OECD.dataflows`), a dataflow's dimensions
    (:meth:`~OECD.dimensions`) and the codes of a dimension or attribute
    (:meth:`~OECD.codes`), by default only the codes that have data,
  * builds series keys from a mapping of dimension values
    (:meth:`~OECD.build_key`), checking every code,
  * fetches data into a typed long DataFrame, one row per series and
    observation with every code's label and every attribute
    (:meth:`~OECD.data`), or a wide one (``wide=True``), or the tidy long
    shape shared with the other wrappers (``tidy=True``),
  * tells when a dataflow was last updated (:meth:`~OECD.last_updated`,
    :meth:`~OECD.availability`), so a download can be skipped,
  * writes CSV/Excel/Parquet/JSON and keeps a CSV current by re-fetching a
    look-back window and upserting (:meth:`~OECD.update_csv`),
  * keeps to the OECD's limit of 60 downloads an hour and stores nothing on
    disk unless you export it.

Data source (no API key needed):
    https://data-explorer.oecd.org/

Example:
    >>> from pyoecd import OECD
    >>> oecd = OECD()
    >>> oecd.data("OECD.SDD.STES,DSD_STES@DF_CLI", "USA.M.LI...AA...H", start="2020")
    >>> oecd.data("DSD_STES@DF_CLI", {"ref_area": ["USA", "DEU"], "measure": "LI"})
    >>> oecd.last_updated("DSD_STES@DF_CLI")
"""

from __future__ import annotations  # For postponed evaluation of annotations

import numbers  # For accepting numpy integers as counts
from collections.abc import Mapping  # For key values given as a mapping
from pathlib import Path  # For the output paths
from typing import (
    TYPE_CHECKING,  # For imports needed only by the type checker
    Any,  # For loose argument and value types
    Literal,  # For the as_polars overload flags
    overload,  # For the pandas and polars signatures of data
    override,  # For marking the BaseClient hook
)

import pandas as pd  # For the data frames returned

# Shared plumbing of the wrappers (client base, retries, frames, CLI).
from wrapkit.client import BaseClient  # For the shared HTTP client base
from wrapkit.frames import as_polars as _to_polars  # For the polars conversion
from wrapkit.http import RateLimit, RetryPolicy  # For the rate limit and retry rules
from wrapkit.incremental import read_existing, select_new  # For new observations
from wrapkit.io import write_frame  # For writing extracts to files
from wrapkit.log import package_logger  # For the package's logger

from pyoecd.exceptions import BotChallengeError, OECDError  # For the service's errors
from pyoecd.frames import (
    _TEXT,  # For naming the text column in a warning
    _TIDY_TEXT,  # For its name in the tidy shape
    _texts,  # For counting the values that are not numbers
    _to_tidy,  # For the tidy shape
    _to_wide,  # For the wide shape
    _typed,  # For the long frame
    _until,  # For the rows dated up to an end day
)
from pyoecd.incremental import (
    _apply_update,  # For merging into the stored CSV
    _checked,  # For checking the stored extract's shape
    _checked_text,  # For checking it has a column for text values
    _cut_short,  # For the series that need more than the look-back window
    _dates,  # For the stored extract's first date
    _keeps_text,  # For whether the extract has a column for text values
    _key_value,  # For the key and compared columns
    _left_behind,  # For stored rows that stay in an old unit
    _lookback_start,  # For where the look-back window starts
    _names,  # For naming series in a log message
    _no_wide,  # For refusing the wide shape
    _numeric,  # For the value columns read as numbers
    _series,  # For the series of each row
    _series_key,  # For asking for several series at once
    _stored_rows,  # For reading the stored extract
    _warn_cut_short,  # For reporting series that a chosen start cuts
    _withdrawn,  # For stored series the query no longer finds
)
from pyoecd.keys import (
    _Flow,  # For dataflow references
    _flow,  # For parsing a dataflow reference
    _key_text,  # For checking a key string
    _restricted,  # For dataflows that block first_n/last_n
    build_key,  # For building a key from values
)
from pyoecd.periods import (
    _all_over_by,  # For how far to ask when the end is a day
    _bound,  # For checking start and end bounds
    _end_day,  # For telling a day from a longer period
    _period_after,  # For the day after the end period
    parse_period,  # For the first day of the start period
)
from pyoecd.structure import (
    _actual_constraints,  # For the actual content constraints
    _availability,  # For reading a constraint's availability
    _check_codes,  # For checking a key's codes
    _concept_name,  # For a dimension's concept name
    _find_component,  # For finding a dimension by id
    _parse_dataflows,  # For reading the dataflow list
    _parse_structure,  # For reading a structure message
    _xml,  # For parsing XML answers
)

if TYPE_CHECKING:
    import datetime as dt  # For date bounds in annotations
    from collections.abc import Sequence  # For the query parameters in annotations

    import polars as pl  # For the polars return type
    import requests  # For the session and response types
    from wrapkit.io import FrameFormat  # For the output format type

    from pyoecd.keys import KeySpec  # For the key argument type
    from pyoecd.structure import Availability, _Structure  # For the structure types

# Package name, also the logger name.
_PACKAGE = "pyoecd"

# Distribution name, for the polars install hint.
_DIST = "pyoecd-client"

#: Root of the OECD Data Explorer web service (the public dissemination space).
BASE_URL = "https://sdmx.oecd.org/public/rest"

# Where the OECD states its limit and its restricted parameters.
_LIMITS_PAGE = (
    "https://www.oecd.org/en/data/insights/data-explainers/2024/11/"
    "Api-best-practices-and-recommendations.html"
)
_RESTRICTED_PAGE = (
    "https://www.oecd.org/en/data/insights/data-explainers/2026/03/"
    "Restricted-API-parameter.html"
)

#: The request limit this client keeps to: the OECD's "60 data downloads per
#: hour" (exceeding it gets the address temporarily blocked). The client
#: counts every request to the host, structure queries included, so the
#: spacing is one request a minute. Every client in the process shares it.
RATE_LIMIT = RateLimit(
    per_hour=60,
    source=f"{_LIMITS_PAGE}, read 2026-12-05",
)

# Throttle key: every client in the process shares one request budget.
_THROTTLE_KEY = "sdmx.oecd.org"

# Retries: a 429 means the hourly quota is spent, and retrying would only
# extend the block, so only server errors (and dropped connections) are
# retried.
_RETRY_POLICY = RetryPolicy(max_retries=2, statuses=frozenset({500, 502, 503, 504}))

# Days re-fetched before the earliest last stored date on an update. Most
# OECD datasets are revised once or twice a year, so two years covers them.
# Every 365 days count as one calendar year (see _lookback_start).
_LOOKBACK_DAYS = 730

# The body of a 404 that means "the query matched nothing".
_NO_RECORDS = "NoRecordsFound"

# The package logger. As a library it only emits records; the NullHandler keeps
# them silent until an application (or the CLI) attaches a handler.
_log = package_logger(_PACKAGE)


def _error_text(resp: requests.Response) -> str:
    """
    This function extracts a short error message from an OECD error answer.

    The service answers errors in plain text (``NoRecordsFound``, ``Not
    enough key values in query, expecting 9 got 3``).

    Args:
        resp (requests.Response): The failed answer.

    Returns:
        str: The message.
    """
    text = resp.content.decode("utf-8-sig", errors="replace").strip()
    return text[:300] or resp.reason or "no details"


def _is_challenge(resp: requests.Response) -> bool:
    """
    This function tells whether an answer is the content-delivery network's bot challenge.

    Args:
        resp (requests.Response): An answer.

    Returns:
        bool: True for a Cloudflare challenge page.
    """
    if resp.headers.get("cf-mitigated", "").lower() == "challenge":
        return True
    if resp.status_code not in {403, 429, 503}:
        return False
    head = resp.content[:4000].decode("utf-8", errors="replace")
    return "challenges.cloudflare.com" in head or "<title>Just a moment" in head


# --------------------------------------------------------------------------- #
# Client
# --------------------------------------------------------------------------- #
class OECD(BaseClient):
    """
    This class is the client for the OECD Data Explorer API.

    One instance lists dataflows, describes their dimensions and codes, builds
    series keys and pulls data into typed DataFrames. Network access and
    retries are handled internally; every call goes to the service and no
    answer is stored on disk. No API key is needed. Use it as a context
    manager, or call :meth:`close`, to close a session the client created.

    The OECD allows 60 downloads an hour per address. The client counts every
    request, structure queries included, so requests go out one a minute:
    pass ``AGENCY,ID`` with a key string to fetch data in one request, and
    use :meth:`last_updated` to skip downloads of unchanged data.

    Args:
        timeout (float): Per-request timeout in seconds.
        requests_per_second (float | None): Rate of network requests.
            ``None`` or ``0`` means :data:`RATE_LIMIT`, one a minute; a
            slower rate is allowed, a faster one raises
            :class:`RateLimitError`. It cannot be turned off. Every client in
            the process shares one budget.
        max_retries (int): Retries after a 5xx answer or a dropped
            connection, with exponential back-off (each retry also waits its
            turn under the limit). A 429 is never retried.
        session (requests.Session | None): Optional pre-configured session.
    """

    distribution = _DIST
    project_url = "https://github.com/hmorao95/pyoecd-client"
    default_base_url = BASE_URL
    default_timeout = 120.0
    rate_limit = RATE_LIMIT
    throttle_key = _THROTTLE_KEY
    retry_policy = _RETRY_POLICY
    logger = _log
    error_class = OECDError
    # Bodies are decoded here (UTF-8, without a byte-order mark).
    response_encoding = None
    # A caller's session keeps its own User-Agent, as it always has; the
    # client's is sent only when the session has requests' stock one.
    force_user_agent = False

    def __init__(
        self,
        timeout: float = 120.0,
        requests_per_second: float | None = None,
        max_retries: int = 2,
        session: requests.Session | None = None,
    ) -> None:
        """
        This method initialises the client; it performs no network access.

        Args:
            timeout (float): Per-request timeout in seconds.
            requests_per_second (float | None): Rate of network requests;
                ``None`` or ``0`` for :data:`RATE_LIMIT`. A faster rate raises
                :class:`RateLimitError` (from the throttle).
            max_retries (int): Retries for 5xx answers and transport errors.
            session (requests.Session | None): Optional pre-built HTTP session.
        """
        # BaseClient owns the session (closed by close() and ``with`` when it
        # created it), the User-Agent, the timeout, the retries and the
        # throttle. It is given no cache folder: nothing is stored on disk.
        super().__init__(
            timeout=timeout,
            requests_per_second=requests_per_second,
            max_retries=max_retries,
            session=session,
        )
        if session is None:
            # The client's own session carries the User-Agent itself.
            self.session.headers["User-Agent"] = self.user_agent
        # Per-client, in-memory memos of the dataflow list and structure
        # messages (reference metadata); nothing is written to disk.
        self._flows: pd.DataFrame | None = None
        self._structures: dict[tuple[str | None, str, str | None], _Structure] = {}

    # ------------------------------------------------------------------ #
    # HTTP
    # ------------------------------------------------------------------ #
    @override
    def _check(self, resp: requests.Response, label: str) -> None:
        """
        This method turns a bot challenge or an HTTP error into an exception.

        A 404 ``NoRecordsFound`` means the query matched nothing; it is left
        to :meth:`_request`, which answers ``""`` for it when asked to.

        Args:
            resp (requests.Response): The answer.
            label (str): The path, for the message.

        Raises:
            BotChallengeError: If the answer is a bot challenge.
            OECDError: If the service answers with another HTTP error.
        """
        if _is_challenge(resp):
            msg = (
                f"The OECD answered {label} with a bot challenge (HTTP "
                f"{resp.status_code}). This client does not try to pass it. "
                "Requests through VPNs or anonymising services are not "
                "permitted; try later from your usual connection, or download "
                "the data from https://data-explorer.oecd.org/."
            )
            raise BotChallengeError(msg)
        if resp.status_code < 400:  # ruff: ignore[magic-value-comparison] - HTTP error statuses
            return
        detail = _error_text(resp)
        if resp.status_code == 404 and detail.startswith(_NO_RECORDS):  # ruff: ignore[magic-value-comparison] - HTTP 404
            return
        msg = f"OECD API error (HTTP {resp.status_code}) for {label}: {detail}"
        if resp.status_code == 429:  # ruff: ignore[magic-value-comparison] - HTTP 429
            msg += (
                f". The OECD allows {RATE_LIMIT.per_hour} downloads an "
                "hour and blocks an address that sends more for a while; "
                "wait before trying again."
            )
        elif resp.status_code == 413:  # ruff: ignore[magic-value-comparison] - HTTP 413
            msg += f". The query is too large or uses a restricted parameter ({_RESTRICTED_PAGE})."
        raise OECDError(msg)

    def _request(
        self,
        path: str,
        params: Sequence[tuple[str, str]] = (),
        *,
        missing_ok: bool = False,
    ) -> str:
        """
        This method performs one GET below :data:`BASE_URL` and returns the body as text.

        Waits its turn under :data:`RATE_LIMIT`, calls the service (retrying
        5xx answers and dropped connections) and turns an HTTP error into a
        short message. Nothing is stored on disk.

        Args:
            path (str): Path below the base URL, e.g. ``"dataflow/all"``.
            params (Sequence[tuple[str, str]]): Query parameters.
            missing_ok (bool): Answer ``""`` when the service says no data
                matched (a 404 ``NoRecordsFound``), instead of raising.

        An answer that is a bot challenge raises :class:`BotChallengeError`
        (see :meth:`_check`).

        Returns:
            str: The body.

        Raises:
            OECDError: If the service answers with an HTTP error.
        """
        resp = self._send("GET", path, params=list(params), label=path)
        if resp.status_code == 404:  # ruff: ignore[magic-value-comparison] - HTTP 404 NoRecordsFound (see _check)
            if missing_ok:
                _log.debug("No records for %s", path)
                return ""
            msg = f"OECD API error (HTTP 404) for {path}: {_error_text(resp)}"
            raise OECDError(msg)
        return resp.content.decode("utf-8-sig", errors="replace")

    # ------------------------------------------------------------------ #
    # Browsing
    # ------------------------------------------------------------------ #
    def dataflows(self, search: str | None = None) -> pd.DataFrame:
        """
        This method lists the dataflows of the OECD Data Explorer.

        The list (about 1,500 dataflows) is fetched once per client.

        Args:
            search (str | None): Keep the dataflows whose agency, id or name
                contains this text, ignoring case.

        Returns:
            pd.DataFrame: Columns ``[agency, flow, version, name]``.
        """
        if self._flows is None:
            text = self._request("dataflow/all", [("detail", "allstubs")])
            self._flows = _parse_dataflows(text)
        flows = self._flows
        if search:
            needle = search.strip().lower()
            text_cols = flows["agency"] + " " + flows["flow"] + " " + flows["name"]
            flows = flows[
                text_cols.str.lower().str.contains(needle, regex=False).to_numpy()
            ]
        return flows.reset_index(drop=True)

    def _structure(self, flow: str | _Flow) -> _Structure:
        """
        This method fetches (once per client) a dataflow's structure with its references.

        One request brings the data structure, the concept names, the code
        lists and the "actual" content constraint (the codes with data). A
        bare id is looked up across agencies (``dataflow/all/ID``).

        Args:
            flow (str | _Flow): The dataflow.

        Returns:
            _Structure: The parsed structure.
        """
        ref = flow if isinstance(flow, _Flow) else _flow(flow)
        memo = (ref.agency, ref.id, ref.version)
        if memo not in self._structures:
            text = self._request(
                f"dataflow/{ref.agency or 'all'}/{ref.id}/{ref.version or 'latest'}",
                [("references", "all")],
            )
            spec = _parse_structure(text, ref)
            self._structures[memo] = spec
            self._structures[spec.flow.agency, spec.flow.id, spec.flow.version] = spec
        return self._structures[memo]

    def dimensions(self, flow: str) -> pd.DataFrame:
        """
        This method describes a dataflow's key: its dimensions in order.

        Args:
            flow (str): The dataflow, ``DSD_STES@DF_CLI`` or
                ``OECD.SDD.STES,DSD_STES@DF_CLI``.

        Returns:
            pd.DataFrame: Columns ``[position, dimension, name, codelist,
            codes, with_data]``: the dimension id, its concept name, its code
            list, the number of codes in the list and the number of them that
            have data in this dataflow (``<NA>`` when the OECD sends no
            availability).
        """
        spec = self._structure(flow)
        avail = spec.availability.codes if spec.availability else None
        frame = pd.DataFrame(
            [
                {
                    "position": d.position,
                    "dimension": d.id,
                    "name": _concept_name(spec, d),
                    "codelist": d.codelist[1] if d.codelist else None,
                    "codes": len(spec.codelists.get(d.codelist, {})) if d.codelist else 0,
                    "with_data": len(avail.get(d.id, ())) if avail is not None else None,
                }
                for d in spec.dimensions
            ],
            columns=["position", "dimension", "name", "codelist", "codes", "with_data"],
        )  # fmt: skip
        frame["with_data"] = frame["with_data"].astype("Int64")
        return frame

    def codes(
        self,
        flow: str,
        dimension: str,
        search: str | None = None,
        *,
        with_data: bool = True,
    ) -> pd.DataFrame:
        """
        This method lists the codes of a dimension (or a coded attribute such as ``UNIT_MULT``).

        Args:
            flow (str): The dataflow.
            dimension (str): A dimension or attribute id, ignoring case.
            search (str | None): Keep the codes whose code or name contains
                this text, ignoring case.
            with_data (bool): Keep only the codes that have data in this
                dataflow (the code lists are shared, and can hold hundreds of
                codes a dataflow does not use). Attributes, and dataflows
                without availability, list every code.

        Returns:
            pd.DataFrame: Columns ``[code, name]``.

        Raises:
            ValueError: If the dataflow has no such dimension or attribute, or
                it is not coded.
        """
        spec = self._structure(flow)
        found = _find_component(spec, dimension)
        if found.codelist is None:
            msg = f"{spec.flow.id}'s {found.id} is free text, without a code list."
            raise ValueError(msg)
        listing = spec.codelists.get(found.codelist, {})
        frame = pd.DataFrame(list(listing.items()), columns=["code", "name"])
        avail = spec.availability.codes.get(found.id) if spec.availability else None
        if with_data and avail is not None:
            frame = frame[frame["code"].isin(avail).to_numpy()]
        if search:
            needle = search.strip().lower()
            text = frame["code"].str.lower() + " " + frame["name"].str.lower()
            frame = frame[text.str.contains(needle, regex=False).to_numpy()]
        return frame.reset_index(drop=True)

    def build_key(self, flow: str, values: Mapping[str, Any] | None = None) -> str:
        """
        This method builds a series key for a dataflow from dimension values.

        Reads the dimension order from the dataflow's structure (one request,
        then remembered) and checks every code against the dimension's code
        list; see :func:`build_key`.

        Args:
            flow (str): The dataflow.
            values (Mapping[str, Any] | None): Dimension id (any case) to a
                code, ``+``-joined codes, a list of codes or ``None``; missing
                dimensions are wildcards.

        Returns:
            str: The key, such as ``USA+DEU.M.LI......``.
        """
        spec = self._structure(flow)
        key = build_key([d.id for d in spec.dimensions], values or {})
        _check_codes(spec, key)
        return key

    def _target(self, flow: str, key: KeySpec) -> tuple[_Flow, str]:
        """
        This method resolves a dataflow and a key argument.

        The structure is fetched only when it is needed: for a bare dataflow
        id (to learn its agency) or a mapping of dimension values.

        Args:
            flow (str): The dataflow.
            key (KeySpec): A key string, a mapping or ``None``.

        Returns:
            tuple[_Flow, str]: The dataflow with its agency, and the key.
        """
        ref = _flow(flow)
        if isinstance(key, Mapping):
            spec = self._structure(ref)
            return spec.flow, self.build_key(flow, key)
        text = _key_text(key) if key is not None else "all"
        if ref.agency is None:
            ref = self._structure(ref).flow
        return ref, text

    # ------------------------------------------------------------------ #
    # Availability
    # ------------------------------------------------------------------ #
    def availability(self, flow: str) -> Availability:
        """
        This method asks when a dataflow was last updated, and what it holds.

        One small request (the dataflow's "actual" content constraint, a few
        kilobytes), never remembered. The OECD recommends it to decide
        whether a dataset needs downloading again.

        Args:
            flow (str): The dataflow.

        Returns:
            Availability: Update time (UTC), observation count, first and
            last period, and the codes with data per dimension.

        Raises:
            OECDError: If the OECD sends no availability for the dataflow.
        """
        ref = _flow(flow)
        text = self._request(
            f"contentconstraint/{ref.agency or 'all'}/CR_A_{ref.id}/latest"
        )
        found = [_availability(c) for c in _actual_constraints(_xml(text))]
        mine = [a for a in found if a.flow.split(",")[-1] == ref.id] or found
        if not mine:
            msg = f"The OECD sent no availability for {ref.text()}."
            raise OECDError(msg)
        return mine[0]

    def last_updated(self, flow: str) -> pd.Timestamp | None:
        """
        This method returns when a dataflow's data last changed.

        Compare it with the time of your last download and skip the download
        when nothing changed (see :meth:`availability`).

        Args:
            flow (str): The dataflow.

        Returns:
            pd.Timestamp | None: The update time (UTC), or ``None`` when the
            OECD gives none.
        """
        return self.availability(flow).updated

    # ------------------------------------------------------------------ #
    # Data
    # ------------------------------------------------------------------ #
    def _fetch_long(
        self,
        flow: str,
        key: KeySpec = None,
        start: str | dt.date | None = None,
        end: str | dt.date | None = None,
        *,
        first_n: int | None = None,
        last_n: int | None = None,
        labels: bool = True,
        keep_text: bool = False,
    ) -> pd.DataFrame:
        """
        This method runs one data query and returns the typed long frame.

        The service serves only periods that lie wholly within the bounds.
        With a day as the end it would leave out the month, quarter or year
        that contains the day, so the query reaches to the end of that year
        and the rows dated after the day are dropped here.

        Values that are not numbers are announced by a warning in the log.

        Args:
            flow (str): The dataflow.
            key (KeySpec): The series key.
            start (str | dt.date | None): Inclusive first period.
            end (str | dt.date | None): Inclusive last period.
            first_n (int | None): At most this many observations per series,
                from the first.
            last_n (int | None): At most this many observations per series,
                from the latest.
            labels (bool): Ask for the labels of the codes as well.
            keep_text (bool): Return ``obs_value_text`` even when every value
                is a number.

        Returns:
            pd.DataFrame: The rows.

        Raises:
            ValueError: For a bad bound, a start after the end, a bad count or
                a count on a dataflow where the OECD blocks it.
        """
        lo, hi = _bound(start, "start"), _bound(end, "end")
        # The end covers its whole period: 2024-07 to 2024 is a valid range.
        if lo and hi and parse_period(lo) >= _period_after(hi):
            msg = f"start={start!r} is after end={end!r}."
            raise ValueError(msg)
        firsts, lasts = _count(first_n, "first_n"), _count(last_n, "last_n")
        ref, text_key = self._target(flow, key)
        if (firsts or lasts) and _restricted(ref):
            msg = (
                f"The OECD blocks first_n/last_n for {ref.agency},{ref.id} "
                f"(see {_RESTRICTED_PAGE}); use start/end instead."
            )
            raise ValueError(msg)
        if day := _end_day(hi):
            reach = _all_over_by(day)
            hi = reach.isoformat()
            if lasts:
                # A series has at most one observation a day after the end.
                lasts = str(int(lasts) + (reach - day).days)
        params = [("format", "csvfilewithlabels" if labels else "csvfile")]
        for name, value in (
            ("startPeriod", lo),
            ("endPeriod", hi),
            ("firstNObservations", firsts),
            ("lastNObservations", lasts),
        ):
            if value is not None:
                params.append((name, value))
        body = self._request(
            f"data/{ref.data_ref()}/{text_key}", params, missing_ok=True
        )
        frame, _ = _typed(body, keep_text=keep_text)
        if day:
            frame = _until(frame, day, int(first_n or 0), int(last_n or 0))
        _log.info("%s/%s: fetched %d rows", ref.id, text_key, len(frame))
        if texts := int(_texts(frame).sum()):
            _log.warning(
                "%s/%s: %d of %d values are not numbers; they are kept as "
                "published in the column %s (%s in the tidy shape)",
                ref.id, text_key, texts, len(frame), _TEXT, _TIDY_TEXT,
            )  # fmt: skip
        return frame

    @overload
    def data(
        self,
        flow: str,
        key: KeySpec = ...,
        start: str | dt.date | None = ...,
        end: str | dt.date | None = ...,
        *,
        first_n: int | None = ...,
        last_n: int | None = ...,
        labels: bool = ...,
        wide: bool = ...,
        tidy: bool = ...,
        as_polars: Literal[False] = ...,
    ) -> pd.DataFrame: ...

    @overload
    def data(
        self,
        flow: str,
        key: KeySpec = ...,
        start: str | dt.date | None = ...,
        end: str | dt.date | None = ...,
        *,
        first_n: int | None = ...,
        last_n: int | None = ...,
        labels: bool = ...,
        wide: bool = ...,
        tidy: bool = ...,
        as_polars: Literal[True],
    ) -> pl.DataFrame: ...

    def data(
        self,
        flow: str,
        key: KeySpec = None,
        start: str | dt.date | None = None,
        end: str | dt.date | None = None,
        *,
        first_n: int | None = None,
        last_n: int | None = None,
        labels: bool = True,
        wide: bool = False,
        tidy: bool = False,
        as_polars: bool = False,
    ) -> pd.DataFrame | pl.DataFrame:
        """
        This method fetches data of a dataflow into a DataFrame.

        The default (long) frame has one row per series and observation:
        ``key`` (the dimension codes joined by dots, ``USA.M.LI.IX._Z.AA.IX._Z.H``),
        each dimension's code and its label (``ref_area``,
        ``ref_area_label``, ...), the raw ``time_period`` label, ``date``
        (the first day of the period), ``obs_value`` (float) and each
        attribute's code and label (``obs_status``, ``unit_mult``,
        ``decimals``, ...), all as text under the OECD's ids in lower case.
        Rows are sorted by key, then date.

        Some dataflows publish text (yes or no, a name, a link, a customs
        code). When an answer holds a value that is not a number, the frame
        has one more column with every value as published: ``obs_value_text``
        next to ``obs_value``, or ``value_text`` in the tidy shape. In the
        wide shape such a series is a column of text. A few dataflows (time
        use, teachers' salaries) have no time dimension: their
        ``time_period`` and ``date`` are empty.

        ``wide=True`` pivots to ``date`` plus one column per series key;
        ``tidy=True`` returns the long shape shared with the other wrappers:
        ``date``, the key's dimensions, ``value`` and ``unit``
        (``UNIT_MEASURE`` with ``UNIT_MULT`` folded in: ``USD millions``).

        A query that matches nothing returns an empty frame. Both period
        bounds are inclusive; a coarser label covers its whole period
        (``end="2024"`` includes 2024-Q4 and 2024-12). A day as ``end`` keeps
        the rows dated up to it: 1 June 2024 includes the month 2024-06, the
        quarter 2024-Q2 and the year 2024, whose dates are not later.

        Each call is one download, counted against the OECD's 60 an hour. A
        bare dataflow id or a mapping key adds one structure request the
        first time a client sees the dataflow.

        Args:
            flow (str): The dataflow: ``OECD.SDD.STES,DSD_STES@DF_CLI``
                (fastest), ``OECD.SDD.STES,DSD_STES@DF_CLI,4.1`` (a pinned
                version) or the bare id ``DSD_STES@DF_CLI``.
            key (KeySpec): A key string (``USA+DEU.M.LI...AA...H``; empty
                parts are wildcards, ``+`` joins alternatives), a mapping of
                dimension values (``{"ref_area": ["USA", "DEU"],
                "measure": "LI"}``, checked against the code lists) or
                ``None`` for every series of the dataflow.
            start (str | dt.date | None): Inclusive first period.
            end (str | dt.date | None): Inclusive last period.
            first_n (int | None): At most this many observations per series,
                counting from the first.
            last_n (int | None): At most this many observations per series,
                counting back from the latest. The OECD blocks both counts for
                a few very large dataflows (:data:`RESTRICTED_N_OBSERVATIONS`).
            labels (bool): Include the label columns; ``False`` asks for the
                codes only (a smaller answer).
            wide (bool): Return one column per series.
            tidy (bool): Return the tidy long shape.
            as_polars (bool): Return a polars DataFrame (needs the ``polars``
                extra).

        A bad argument raises ``ValueError``; an error answer from the service
        raises :class:`OECDError`.

        Returns:
            pd.DataFrame | pl.DataFrame: The observations.

        Raises:
            ValueError: If both ``wide`` and ``tidy`` are asked for.
        """
        if wide and tidy:
            msg = "Pick one of wide=True and tidy=True."
            raise ValueError(msg)
        frame = self._fetch_long(
            flow, key, start, end, first_n=first_n, last_n=last_n, labels=labels
        )
        if tidy:
            frame = _to_tidy(frame)
        elif wide:
            frame = _to_wide(frame)
        return _to_polars(frame, _DIST) if as_polars else frame

    def _fetch(
        self, flow: str, key: KeySpec, kwargs: Mapping[str, Any]
    ) -> pd.DataFrame:
        """
        This method runs :meth:`data` for a pandas result, ignoring ``as_polars``.

        Args:
            flow (str): The dataflow.
            key (KeySpec): The key.
            kwargs (Mapping[str, Any]): Further :meth:`data` arguments.

        Returns:
            pd.DataFrame: The rows.
        """
        options = {k: v for k, v in kwargs.items() if k != "as_polars"}
        return self.data(flow, key, **options, as_polars=False)

    def _extract(
        self, flow: str, key: KeySpec, kwargs: Mapping[str, Any], *, keep_text: bool
    ) -> pd.DataFrame:
        """
        This method fetches rows in the shape of a stored extract, long or tidy.

        Args:
            flow (str): The dataflow.
            key (KeySpec): The key.
            kwargs (Mapping[str, Any]): Further :meth:`data` arguments;
                ``wide`` and ``as_polars`` are ignored.
            keep_text (bool): Return the values as published even when every
                one is a number, for an extract that has the column.

        Returns:
            pd.DataFrame: The rows.
        """
        shape = {"tidy", "wide", "as_polars"}
        options = {k: v for k, v in kwargs.items() if k not in shape}
        long = self._fetch_long(flow, key, **options, keep_text=keep_text)
        return _to_tidy(long) if kwargs.get("tidy") else long

    # ------------------------------------------------------------------ #
    # Export
    # ------------------------------------------------------------------ #
    def _write(
        self,
        path: str | Path,
        fmt: FrameFormat,
        flow: str,
        key: KeySpec,
        kwargs: Mapping[str, Any],
    ) -> Path:
        """
        This method fetches with :meth:`data` and writes the result.

        Args:
            path (str | Path): Destination.
            fmt (FrameFormat): Output format.
            flow (str): The dataflow.
            key (KeySpec): The key.
            kwargs (Mapping[str, Any]): Further :meth:`data` arguments.

        Returns:
            Path: The path written.
        """
        frame = self._fetch(flow, key, kwargs)
        written = write_frame(frame, path, fmt)
        _log.info("Wrote %d rows to %s", len(frame), written)
        return written

    def to_csv(
        self, path: str | Path, flow: str, key: KeySpec = None, **kwargs: Any
    ) -> Path:
        """
        This method fetches with :meth:`data` and writes a CSV.

        Args:
            path (str | Path): Destination ``.csv`` path.
            flow (str): The dataflow.
            key (KeySpec): The key.
            **kwargs (Any): Further :meth:`data` arguments.

        Returns:
            Path: The path written.
        """
        return self._write(path, "csv", flow, key, kwargs)

    def to_excel(
        self, path: str | Path, flow: str, key: KeySpec = None, **kwargs: Any
    ) -> Path:
        """
        This method fetches with :meth:`data` and writes an Excel workbook (sheet ``data``).

        Args:
            path (str | Path): Destination ``.xlsx`` path.
            flow (str): The dataflow.
            key (KeySpec): The key.
            **kwargs (Any): Further :meth:`data` arguments.

        Returns:
            Path: The path written.
        """
        return self._write(path, "excel", flow, key, kwargs)

    def to_parquet(
        self, path: str | Path, flow: str, key: KeySpec = None, **kwargs: Any
    ) -> Path:
        """
        This method fetches with :meth:`data` and writes a Parquet file.

        Args:
            path (str | Path): Destination ``.parquet`` path.
            flow (str): The dataflow.
            key (KeySpec): The key.
            **kwargs (Any): Further :meth:`data` arguments.

        Returns:
            Path: The path written.
        """
        return self._write(path, "parquet", flow, key, kwargs)

    def to_json(
        self, path: str | Path, flow: str, key: KeySpec = None, **kwargs: Any
    ) -> Path:
        """
        This method fetches with :meth:`data` and writes JSON records (ISO dates).

        Args:
            path (str | Path): Destination ``.json`` path.
            flow (str): The dataflow.
            key (KeySpec): The key.
            **kwargs (Any): Further :meth:`data` arguments.

        Returns:
            Path: The path written.
        """
        return self._write(path, "json", flow, key, kwargs)

    # ------------------------------------------------------------------ #
    # Incremental update
    # ------------------------------------------------------------------ #
    def new_observations(
        self,
        existing: pd.DataFrame | str | Path,
        flow: str,
        key: KeySpec = None,
        *,
        include_revisions: bool = True,
        **kwargs: Any,
    ) -> pd.DataFrame:
        """
        This method fetches only the observations missing from an already-extracted set.

        The file-free building block behind :meth:`update_csv`: it fetches with
        :meth:`data` and returns the rows whose key (series key and date; in
        the tidy shape the dimensions and date) is not in ``existing``, plus,
        with ``include_revisions``, rows whose values have since changed. Pass
        ``start`` to limit the fetch.

        Args:
            existing (pd.DataFrame | str | Path): The prior extract (long or
                tidy), or a path to its CSV (a missing file counts as empty).
            flow (str): The dataflow.
            key (KeySpec): The key.
            include_revisions (bool): Also return revised rows.
            **kwargs (Any): Further :meth:`data` arguments (``start``,
                ``tidy``, ...); not ``wide``.

        Returns:
            pd.DataFrame: The new (and revised) rows.
        """
        tidy = bool(kwargs.get("tidy"))
        _no_wide(kwargs)
        fresh = self._extract(flow, key, kwargs, keep_text=_keeps_text(existing))
        if fresh.empty:
            return fresh
        keys, values = _key_value(fresh, tidy=tidy)
        prior = read_existing(existing, fresh, _numeric(values))
        if len(prior.columns):  # an empty DataFrame() means nothing stored yet
            source = (
                "The existing extract"
                if isinstance(existing, pd.DataFrame)
                else existing
            )
            _checked_text(_checked(prior, source, tidy=tidy), fresh, source)
            added, converted = _cut_short(prior, fresh, _first_day(kwargs), tidy=tidy)
            _warn_cut_short(source, prior, [*added, *converted])
        new = select_new(
            fresh, prior, keys, values, include_revisions=include_revisions
        )
        _log.info("%s: %d new/revised rows versus the existing extract", flow, len(new))
        return new

    def update_csv(
        self,
        path: str | Path,
        flow: str,
        key: KeySpec = None,
        *,
        lookback_days: int = _LOOKBACK_DAYS,
        **kwargs: Any,
    ) -> pd.DataFrame:
        """
        This method updates a CSV incrementally with new and revised observations.

        On the first run the full extract is written. Later runs re-fetch a
        look-back window: from ``lookback_days`` (730 by default, two calendar
        years) before the earliest of the series' last stored dates. A file
        that holds projections (periods later than the day it was last
        written) is re-read from its first date, since a new edition revises
        all of it. So is a series that is new to the file, or whose unit,
        currency or base year has changed: a second download reads those
        series from the file's first date. A warning in the log names the
        stored series that the query no longer finds. The rows are upserted on
        the key (series key and date; in the tidy shape the dimensions and
        date): new rows are appended, changed values overwrite stale ones,
        and stored history is kept. An unchanged file is left untouched. An
        explicit ``start`` replaces the look-back. The update is wrapkit's
        ``update_frame``, so the file is sorted by the key and has the same
        bytes on every run. Use the same key, filters and options on every
        run: a stored file with other columns (labels switched on or off, for
        example) raises ``wrapkit.incremental.SchemaChangeError``.

        Each run is one download, or two when series have to be read from the
        file's first date. To save it when nothing changed, check
        :meth:`last_updated` first.

        Args:
            path (str | Path): CSV to create or update in place.
            flow (str): The dataflow.
            key (KeySpec): The key.
            lookback_days (int): Days re-fetched before the earliest of the
                series' last stored dates; every 365 days are one calendar
                year.
            **kwargs (Any): Further :meth:`data` arguments (``start``,
                ``end``, ``tidy``, ``labels``, ...); not ``wide``.

        Returns:
            pd.DataFrame: The rows newly added or revised; empty when nothing
            changed or the query found nothing.
        """
        path = Path(path)
        tidy = bool(kwargs.get("tidy"))
        _no_wide(kwargs)
        options = dict(kwargs)
        stored = path.exists() and path.stat().st_size > 0
        if stored and options.get("start") is None:
            options["start"] = _lookback_start(path, lookback_days, tidy=tidy)
        fresh = self._extract(flow, key, options, keep_text=_keeps_text(path))
        if stored:
            chosen = kwargs.get("start") is not None
            fresh = self._completed(path, flow, fresh, options, chosen=chosen)
        if fresh.empty:
            # Nothing fetched: a first run writes no file, a later one leaves
            # the stored file as it is.
            if stored:
                _log.info("No observations found; %s is left as it is", path)
            else:
                _log.info("Nothing to write to %s", path)
            return fresh
        return _apply_update(path, fresh, tidy=tidy, stored=stored)

    def _completed(
        self,
        path: Path,
        flow: str,
        fresh: pd.DataFrame,
        options: Mapping[str, Any],
        *,
        chosen: bool,
    ) -> pd.DataFrame:
        """
        This method adds what the rows of a look-back window miss about a stored extract.

        Series that are new to the file, or that the OECD moved to another
        unit, currency or base year, are fetched once more from the file's
        first date: the window alone would store a cut history, or one series
        in two units. Stored series that the query no longer finds are named
        in a warning.

        Args:
            path (Path): The stored CSV.
            flow (str): The dataflow.
            fresh (pd.DataFrame): The rows of the window.
            options (Mapping[str, Any]): The :meth:`data` arguments they were
                fetched with.
            chosen (bool): Whether the caller chose the start. It is then
                kept, and a warning names the series it cuts.

        Returns:
            pd.DataFrame: The rows to store.
        """
        tidy = bool(options.get("tidy"))
        prior = _checked_text(
            _checked(_stored_rows(path), path, tidy=tidy), fresh, path
        )
        start = _first_day(options)
        end = _bound(options.get("end"), "end")
        after = _period_after(end) if end else None
        if gone := _withdrawn(prior, fresh, (start, after), tidy=tidy):
            _log.warning(
                "The query no longer finds these series of %s: %s. The file keeps "
                "their rows as they are. If the OECD renamed a code, ask for the "
                "new one (codes() lists them). Delete the rows of these series "
                "from the file to end this warning.",
                path, _names(gone),
            )  # fmt: skip
        new, converted = _cut_short(prior, fresh, start, tidy=tidy)
        wanted = [*new, *converted]
        if chosen:
            _warn_cut_short(path, prior, wanted)
        if chosen or not wanted:
            return fresh
        first = _dates(prior).min().date()
        if new:
            _log.info(
                "Series new to %s: %s. Reading them from %s on",
                path, _names(new), first,
            )  # fmt: skip
        if converted:
            _log.warning(
                "Series of %s with another unit or base, or whose values all moved "
                "by one factor: %s. Reading them again from %s on",
                path, _names(converted), first,
            )  # fmt: skip
        more = self._extract(
            flow, _series_key(wanted), {**options, "start": first},
            keep_text=_keeps_text(path),
        )  # fmt: skip
        more = more[_series(more, tidy=tidy).isin(wanted)]
        fresh = pd.concat([fresh, more], ignore_index=True)
        if left := _left_behind(prior, fresh, converted, tidy=tidy):
            _log.warning(
                "%d stored rows of %s are not in the OECD's answer and stay in "
                "the old unit or base",
                len(left), _names(sorted(set(left))),
            )  # fmt: skip
        return fresh


def _first_day(options: Mapping[str, Any]) -> pd.Timestamp | None:
    """
    This function returns the first day that the ``start`` of a query asks for.

    Args:
        options (Mapping[str, Any]): The :meth:`OECD.data` arguments.

    Returns:
        pd.Timestamp | None: The day, or ``None`` without a start.
    """
    label = _bound(options.get("start"), "start")
    return parse_period(label) if label else None


def _count(value: int | None, name: str) -> str | None:
    """
    This function checks an observation count.

    Args:
        value (int | None): The count.
        name (str): The argument name.

    Returns:
        str | None: The count as text, or ``None``.

    Raises:
        ValueError: If the count is not a positive whole number.
    """
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, numbers.Integral) or value < 1:
        msg = f"{name} must be a positive whole number, got {value!r}."
        raise ValueError(msg)
    return str(int(value))
