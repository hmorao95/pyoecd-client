"""
Client and helpers for the OECD Data Explorer API (SDMX REST).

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

The module also defines a small :class:`_Cli` facade that `python-fire
<https://github.com/google/python-fire>`_ turns into a command-line interface.

Data source (no API key needed):
    https://data-explorer.oecd.org/

Example:
    >>> from pyoecd import OECD
    >>> oecd = OECD()
    >>> oecd.data("OECD.SDD.STES,DSD_STES@DF_CLI", "USA.M.LI...AA...H", start="2020")
    >>> oecd.data("DSD_STES@DF_CLI", {"ref_area": ["USA", "DEU"], "measure": "LI"})
    >>> oecd.last_updated("DSD_STES@DF_CLI")

Command line:
    oecd-api dataflows --search "leading indicator"
    oecd-api data DSD_STES@DF_CLI USA.M.LI...AA...H --start 2024 --out cli.csv
    oecd-api update-csv cli.csv DSD_STES@DF_CLI USA.M.LI...AA...H --tidy
"""

from __future__ import annotations

import datetime as dt  # Period bounds and update times.
import io  # Reads CSV answers from text.
import math  # Tells NaN cells apart.
import numbers  # Accepts numpy integers where ints are.
import re  # Validates keys, flows and period labels.

# Structure messages are XML only; see _xml for why the standard library is safe here.
import xml.etree.ElementTree as ET  # ruff: ignore[suspicious-xml-etree-import] - safe for this input; see _xml
from collections.abc import Iterable, Mapping, Sequence  # Keys and code lists.
from itertools import starmap  # Pairs each unit with its multiplier.
from pathlib import Path  # Cross-platform paths for the outputs.
from typing import TYPE_CHECKING, Any, Literal, NamedTuple, Union, overload

import pandas as pd  # The tabular data type returned throughout.
import requests  # HTTP client for the OECD web service.

# Shared plumbing of the wrappers (logging, retries, frames, CLI).
from wrapkit.cli import as_text, resolve_out, run, set_parse_fns
from wrapkit.frames import as_polars as _to_polars
from wrapkit.frames import empty_tidy, tidy_frame
from wrapkit.http import (
    RateLimit,
    RateLimitError,
    RetryPolicy,
    Throttle,
    get_with_retries,
    user_agent,
)
from wrapkit.incremental import read_existing, select_new, upsert
from wrapkit.io import write_frame
from wrapkit.log import configure_logging, loggable, package_logger

if TYPE_CHECKING:
    # Imported only for type checking; these names are used purely in annotations.
    from collections.abc import Callable

    import polars as pl
    from wrapkit.io import FrameFormat

# Only the public surface is exported; helpers and the CLI facade stay private.
__all__ = [
    "BASE_URL",
    "OECD",
    "RATE_LIMIT",
    "RESTRICTED_N_OBSERVATIONS",
    "Availability",
    "BotChallengeError",
    "KeySpec",
    "OECDError",
    "RateLimitError",
    "build_key",
    "main",
    "parse_period",
]

# Package name, also the logger name.
_PACKAGE = "pyoecd"

# Distribution name, for the polars install hint.
_DIST = "oecd-api"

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

#: Dataflows (``AGENCY,ID``) for which the OECD blocks ``firstNObservations``
#: and ``lastNObservations`` (HTTP 413), as listed on its "restricted API
#: parameters" page (updated 12 March 2026, read 2026-12-05). The client
#: refuses ``first_n``/``last_n`` for them before sending anything.
RESTRICTED_N_OBSERVATIONS = frozenset(
    {
        "OECD.SDD.TPS,DSD_BATIS@DF_BATIS",
        "OECD.ENV.EPI,DSD_ECH@EXT_TEMP_P",
        "OECD.STI.PIE,DSD_TIM_2023@DF_TIM_2023",
        "OECD.SDD.STES,DSD_STES_REVISIONS@DF_STES_REVISIONS",
        "OECD.STI.PIE,DSD_TIM_2021@DF_TIM_2021",
        "OECD.SDD.TPS,DSD_BIMTS@DF_BIMTS_HS2017_2D",
        "OECD.SDD.TPS,DSD_BIMTS@DF_BIMTS_CPA_2_1",
        "OECD.CFE.EDS,DSD_LA_EXTREME_TEMP_DDOWN@DF_EXTREME_TEMP_DDOWN",
        "OECD.STI.PIE,DSD_TIMBC_2023@DF_TIMBC_2023",
        "OECD.EDU.IMEP,DSD_EAG_UOE_FIN@DF_UOE_FIN_INDIC_SOURCE_NATURE",
        "OECD.CFE.EDS,DSD_LA_DEMO_POP_AGE_DDOWN@DF_POP_AGE_DDOWN",
        "OECD.SDD.TPS,DSD_SDBSBSC_ISIC4@DF_SDBS_ISIC4",
    }
)

# Browser-like User-Agent naming this project.
_USER_AGENT = user_agent("oecd-api", "0.1", "https://github.com/hmorao95/oecd-api")

#: What a series key argument accepts: a key string (``USA+DEU.M.LI...AA...H``;
#: empty parts are wildcards, ``+`` joins alternatives), a mapping of
#: dimension ids to a code, a list of codes or ``None`` (wildcard), or
#: ``None`` for every series of the dataflow. ``Union`` keeps it valid at
#: runtime on Python 3.10.
KeySpec = Union[str, Mapping[str, Union[str, Sequence[str], None]], None]  # ruff: ignore[non-pep604-annotation-union]

# The columns the long frame always has besides the dimensions and attributes.
_KEY = "key"
_PERIOD = "time_period"
_DATE = "date"
_VALUE = "obs_value"

# Suffix of the label column next to each code column.
_LABEL = "_label"

# The leading columns of an SDMX-CSV 2.0 answer, before the components.
_HEADER = ("STRUCTURE", "STRUCTURE_ID", "STRUCTURE_NAME", "ACTION")

# The tidy shape's compared columns.
_TIDY_VALUES = ("value", "unit")

# Days re-fetched before the earliest last stored date on an update. Most
# OECD datasets are revised once or twice a year, so two years covers them.
_LOOKBACK_DAYS = 730

# A dataflow reference: ``ID``, ``AGENCY,ID`` or ``AGENCY,ID,VERSION``.
_ID = r"[A-Za-z0-9_@$\-]+(?:\.[A-Za-z0-9_@$\-]+)*"
_FLOW = re.compile(rf"^(?:({_ID}),)?({_ID})(?:,([0-9][0-9.]*|latest)?)?$")

# A series key: codes, ``+`` alternatives and dots between dimensions.
_KEY_TEXT = re.compile(r"^[A-Za-z0-9_@$\-+.]*$")

# Period labels, by frequency.
_YEAR = re.compile(r"^(\d{4})(?:-A1)?$")
_HALF = re.compile(r"^(\d{4})-S([12])$")
_QUARTER = re.compile(r"^(\d{4})-Q([1-4])$")
_MONTH = re.compile(r"^(\d{4})-M?(0[1-9]|1[0-2])$")
_WEEK = re.compile(r"^(\d{4})-W(\d{2})$")
_DAY = re.compile(r"^\d{4}-\d{2}-\d{2}$")

# Each label pattern with the first day of its period.
_PERIODS: tuple[tuple[re.Pattern[str], Callable[[re.Match[str]], dt.date]], ...] = (
    (_YEAR, lambda m: dt.date(int(m[1]), 1, 1)),
    (_HALF, lambda m: dt.date(int(m[1]), 6 * int(m[2]) - 5, 1)),
    (_QUARTER, lambda m: dt.date(int(m[1]), 3 * int(m[2]) - 2, 1)),
    (_MONTH, lambda m: dt.date(int(m[1]), int(m[2]), 1)),
    (_WEEK, lambda m: dt.date.fromisocalendar(int(m[1]), int(m[2]), 1)),
    (_DAY, lambda m: dt.date.fromisoformat(m[0])),
)

# Each label pattern with the length of its period.
_LENGTHS: tuple[tuple[re.Pattern[str], pd.DateOffset], ...] = (
    (_YEAR, pd.DateOffset(years=1)),
    (_HALF, pd.DateOffset(months=6)),
    (_QUARTER, pd.DateOffset(months=3)),
    (_MONTH, pd.DateOffset(months=1)),
    (_WEEK, pd.DateOffset(days=7)),
    (_DAY, pd.DateOffset(days=1)),
)

# The body of a 404 that means "the query matched nothing".
_NO_RECORDS = "NoRecordsFound"

# The words for common UNIT_MULT powers of ten.
_MULTIPLIERS = {
    "1": "tens",
    "2": "hundreds",
    "3": "thousands",
    "6": "millions",
    "9": "billions",
    "12": "trillions",
    "-2": "hundredths",
    "-3": "thousandths",
}

# Columns the CLI prints for the long shape, when present.
_MAIN_COLUMNS = (_KEY, _PERIOD, _VALUE, "obs_status", "unit_measure", "unit_mult")

# SDMX-ML 2.1 namespaces of the structure messages.
_NS = {
    "mes": "http://www.sdmx.org/resources/sdmxml/schemas/v2_1/message",
    "str": "http://www.sdmx.org/resources/sdmxml/schemas/v2_1/structure",
    "com": "http://www.sdmx.org/resources/sdmxml/schemas/v2_1/common",
}
_XML_LANG = "{http://www.w3.org/XML/1998/namespace}lang"

# The package logger. As a library it only emits records; the NullHandler keeps
# them silent until an application (or the CLI) attaches a handler.
_log = package_logger(_PACKAGE)

# Marks the handlers the CLI installs, so reconfiguring replaces them.
_CLI_HANDLER_FLAG = "_pyoecd_cli_handler"


class OECDError(RuntimeError):
    """The OECD service answered with an error."""


class BotChallengeError(OECDError):
    """
    The OECD's content-delivery network answered with a bot challenge.

    The client never tries to pass one: the request was refused, and
    repeating it from the same address will likely be refused too.
    """


# --------------------------------------------------------------------------- #
# Periods
# --------------------------------------------------------------------------- #
def _period_start(label: object) -> pd.Timestamp | None:
    """
    Return the first day of a period label, or ``None`` if it is not one.

    Args:
        label (object): A label such as ``2024``, ``2024-S2``, ``2024-Q3``,
            ``2024-07``, ``2024-M07``, ``2024-W27`` or ``2024-07-01``.

    Returns:
        pd.Timestamp | None: The period's first day (a week starts on its ISO
        Monday), or ``None``.
    """
    text = str(label).strip().upper()
    for pattern, first_day in _PERIODS:
        if m := pattern.match(text):
            try:
                return pd.Timestamp(first_day(m))
            except ValueError:  # week 53 of a 52-week year, 2024-02-30
                return None
    return None


def parse_period(label: str) -> pd.Timestamp:
    """
    Turn an SDMX period label into the first day of the period.

    The labels follow the frequency: ``2024`` (annual), ``2024-S1``
    (half-year), ``2024-Q2`` (quarter), ``2024-06`` or ``2024-M06`` (month),
    ``2024-W23`` (ISO week, which starts on Monday) and ``2024-06-03`` (day).

    Args:
        label (str): The label.

    Returns:
        pd.Timestamp: The period start.

    Raises:
        ValueError: If ``label`` is not a period label.
    """
    start = _period_start(label)
    if start is None:
        msg = (
            f"Cannot parse period {label!r}; use 2024, 2024-S1, 2024-Q2, "
            "2024-06, 2024-W23 or 2024-06-03."
        )
        raise ValueError(msg)
    return start


def _period_after(label: str) -> pd.Timestamp:
    """
    Return the first day after the period of a label.

    An end bound covers its whole period: ``end="2024"`` runs to the end of
    2024, so the day after is 2025-01-01.

    Args:
        label (str): A period label, already checked (see :func:`_bound`).

    Returns:
        pd.Timestamp: The first day of the next period.
    """
    start = parse_period(label)
    text = label.strip().upper()
    length = next(step for pattern, step in _LENGTHS if pattern.match(text))
    return start + length


def _bound(value: str | dt.date | None, name: str) -> str | None:
    """
    Check a ``start``/``end`` argument and return it as the service expects it.

    Args:
        value (str | dt.date | None): A period label or a date.
        name (str): The argument name, for the error message.

    Returns:
        str | None: The label (dates in ISO form), or ``None``.

    Raises:
        ValueError: If the value is not a period label.
    """
    if value is None:
        return None
    if isinstance(value, dt.date):
        day = value.date() if isinstance(value, dt.datetime) else value
        return day.isoformat()
    label = str(value).strip().upper()
    if _period_start(label) is None:
        msg = (
            f"{name}={value!r} is not a period; use 2024, 2024-S1, 2024-Q2, "
            "2024-06, 2024-W23 or 2024-06-03."
        )
        raise ValueError(msg)
    return label


# --------------------------------------------------------------------------- #
# Dataflows and keys
# --------------------------------------------------------------------------- #
class _Flow(NamedTuple):
    """A dataflow reference: agency (if known), id and version (if pinned)."""

    agency: str | None
    id: str
    version: str | None

    def data_ref(self) -> str:
        """
        Return the reference a data query takes.

        Returns:
            str: ``AGENCY,ID,VERSION`` (an empty version means the latest).
        """
        return f"{self.agency},{self.id},{self.version or ''}"

    def text(self) -> str:
        """
        Return the reference as a user writes it.

        Returns:
            str: ``AGENCY,ID`` or ``ID``, with ``,VERSION`` when pinned.
        """
        head = f"{self.agency},{self.id}" if self.agency else self.id
        return f"{head},{self.version}" if self.version else head


def _flow(flow: str) -> _Flow:
    """
    Parse and check a dataflow reference.

    Args:
        flow (str): ``DSD_STES@DF_CLI``, ``OECD.SDD.STES,DSD_STES@DF_CLI`` or
            ``OECD.SDD.STES,DSD_STES@DF_CLI,4.1``. Case is kept: the service
            matches identifiers exactly.

    Returns:
        _Flow: The parts.

    Raises:
        ValueError: If it is not a dataflow reference.
    """
    text = re.sub(r"\s+", "", str(flow))
    m = _FLOW.match(text)
    if not m:
        msg = (
            f"{flow!r} is not a dataflow reference; use the id "
            "(DSD_STES@DF_CLI) or AGENCY,ID (OECD.SDD.STES,DSD_STES@DF_CLI)."
        )
        raise ValueError(msg)
    version = m[3] if m[3] and m[3] != "latest" else None
    return _Flow(m[1], m[2], version)


def _codes_text(value: object) -> str:
    """
    Render one dimension's value in a key: a code, ``+`` alternatives or a wildcard.

    Args:
        value (object): A code (``"USA"`` or ``"USA+DEU"``), several codes,
            or ``None`` for any. Any other scalar (such as the int ``5``) is
            one code.

    Returns:
        str: The key part (empty for a wildcard).
    """
    if value is None:
        return ""
    if isinstance(value, str) or not isinstance(value, Iterable):
        return str(value).strip()
    return "+".join(str(v).strip() for v in value if str(v).strip())


def build_key(dimensions: Sequence[str], values: Mapping[str, Any]) -> str:
    """
    Build a series key from dimension values, in the data structure's order.

    Dimension ids match ignoring case (``ref_area`` or ``REF_AREA``). A
    dimension left out, or given ``None`` or an empty list, is a wildcard.
    Codes are kept as given: the service matches them exactly.

    Args:
        dimensions (Sequence[str]): The dimension ids in key order (see
            :meth:`OECD.dimensions`).
        values (Mapping[str, Any]): Dimension id to a code, a ``+``-joined
            string of codes, a list of codes or ``None``.

    Returns:
        str: The key, such as ``USA+DEU.M.LI......``.

    Raises:
        ValueError: If a name is not one of the dimensions.
    """
    order = [d.upper() for d in dimensions]
    given = {str(k).strip().upper(): v for k, v in values.items()}
    if unknown := sorted(set(given) - set(order)):
        msg = (
            f"Unknown dimension(s) {', '.join(unknown)}; the key's dimensions "
            f"are {', '.join(order)}."
        )
        raise ValueError(msg)
    return ".".join(_codes_text(given.get(d)) for d in order)


def _key_text(key: str) -> str:
    """
    Normalise and check a key string.

    Args:
        key (str): Such as ``USA.M.LI...AA...H``; ``all`` for every series.

    Returns:
        str: The key without blanks (``all`` for an empty one).

    Raises:
        ValueError: If it holds characters a key cannot have.
    """
    text = re.sub(r"\s+", "", str(key))
    if not text or text.lower() == "all":
        return "all"
    if not _KEY_TEXT.match(text):
        msg = f"{key!r} is not a series key (codes joined by dots, such as USA.M.LI...AA...H)."
        raise ValueError(msg)
    return text


def _restricted(flow: _Flow) -> bool:
    """
    Tell whether ``first_n``/``last_n`` are blocked for a dataflow.

    Args:
        flow (_Flow): The dataflow, with its agency.

    Returns:
        bool: True for the large dataflows on the OECD's restricted list.
    """
    return f"{flow.agency},{flow.id}" in RESTRICTED_N_OBSERVATIONS


# --------------------------------------------------------------------------- #
# Structure messages
# --------------------------------------------------------------------------- #
class _Component(NamedTuple):
    """A dimension or attribute of a data structure."""

    id: str
    position: int | None
    codelist: tuple[str, str, str] | None  # (agency, id, version)
    concept: tuple[str, str]  # (scheme id, concept id)


class Availability(NamedTuple):
    """
    What a dataflow holds, from its "actual" content constraint.

    Attributes:
        flow (str): The dataflow, ``AGENCY,ID``.
        updated (pd.Timestamp | None): When the data last changed (the
            constraint's ``validFrom``, UTC).
        observations (int | None): The number of observations.
        start (pd.Timestamp | None): The first period with data.
        end (pd.Timestamp | None): The last period with data.
        codes (dict[str, tuple[str, ...]]): Each dimension's codes that have
            data.
    """

    flow: str
    updated: pd.Timestamp | None
    observations: int | None
    start: pd.Timestamp | None
    end: pd.Timestamp | None
    codes: dict[str, tuple[str, ...]]


class _Structure(NamedTuple):
    """The parts of a dataflow's structure message this package uses."""

    flow: _Flow
    name: str
    dimensions: tuple[_Component, ...]
    attributes: tuple[_Component, ...]
    concepts: dict[tuple[str, str], str]
    codelists: dict[tuple[str, str, str], dict[str, str]]
    availability: Availability | None


def _xml(text: str) -> ET.Element:
    """
    Parse a structure message.

    The message comes from the OECD over HTTPS. The standard-library parser
    (expat >= 2.4.1, bundled with every supported Python) never resolves
    external entities and caps entity expansion, which covers the attacks
    ``defusedxml`` guards against.

    Args:
        text (str): The XML document.

    Returns:
        ET.Element: The root element.

    Raises:
        OECDError: If the text is not XML.
    """
    try:
        return ET.fromstring(text)  # ruff: ignore[suspicious-xml-element-tree-usage] - see docstring
    except ET.ParseError as exc:
        msg = f"Unexpected answer from the OECD (not XML): {text[:200]!r}"
        raise OECDError(msg) from exc


def _name(element: ET.Element) -> str:
    """
    Return an element's English name (or its first name, or its id).

    Args:
        element (ET.Element): A dataflow, concept, codelist or code.

    Returns:
        str: The name.
    """
    names = element.findall("com:Name", _NS)
    for name in names:
        if name.get(_XML_LANG) == "en" and name.text:
            return name.text.strip()
    if names and names[0].text:
        return names[0].text.strip()
    return element.get("id", "")


def _parse_dataflows(text: str) -> pd.DataFrame:
    """
    Read the dataflow list.

    Args:
        text (str): A ``dataflow/all`` structure message (stubs suffice).

    Returns:
        pd.DataFrame: Columns ``[agency, flow, version, name]``, sorted by
        agency and flow.
    """
    rows = [
        {
            "agency": flow.get("agencyID", ""),
            "flow": flow.get("id", ""),
            "version": flow.get("version", ""),
            "name": _name(flow),
        }
        for flow in _xml(text).iter(f"{{{_NS['str']}}}Dataflow")
    ]
    frame = pd.DataFrame(rows, columns=["agency", "flow", "version", "name"])
    return frame.sort_values(["agency", "flow"]).reset_index(drop=True)


def _component(element: ET.Element) -> _Component:
    """
    Read a dimension or attribute definition.

    Args:
        element (ET.Element): A ``str:Dimension`` or ``str:Attribute``.

    Returns:
        _Component: Its id, key position, code list and concept.
    """
    ref = element.find("str:LocalRepresentation/str:Enumeration/Ref", _NS)
    concept = element.find("str:ConceptIdentity/Ref", _NS)
    position = element.get("position")
    cid = element.get("id", "")
    return _Component(
        cid,
        int(position) if position else None,
        (ref.get("agencyID", ""), ref.get("id", ""), ref.get("version", ""))
        if ref is not None
        else None,
        (concept.get("maintainableParentID", ""), concept.get("id", cid))
        if concept is not None
        else ("", cid),
    )


def _timestamp(text: str | None) -> pd.Timestamp | None:
    """
    Parse a timestamp from a structure message.

    Args:
        text (str | None): Such as ``2026-11-09T11:29:45Z``.

    Returns:
        pd.Timestamp | None: The time (UTC when no zone is given), or ``None``.
    """
    if not text:
        return None
    try:
        stamp = pd.Timestamp(text.strip())
    except ValueError:
        return None
    return stamp.tz_localize("UTC") if stamp.tzinfo is None else stamp.tz_convert("UTC")


def _availability(constraint: ET.Element) -> Availability:
    """
    Read an "actual" content constraint.

    Args:
        constraint (ET.Element): A ``str:ContentConstraint`` of type Actual.

    Returns:
        Availability: The update time, observation count, period range and
        codes with data.
    """
    ref = constraint.find("str:ConstraintAttachment/str:Dataflow/Ref", _NS)
    flow = f"{ref.get('agencyID', '')},{ref.get('id', '')}" if ref is not None else ""
    count = None
    for note in constraint.findall("com:Annotations/com:Annotation", _NS):
        if note.get("id") == "obs_count":
            title = note.findtext("com:AnnotationTitle", "", _NS).strip()
            count = int(title) if title.isdigit() else None
    codes: dict[str, tuple[str, ...]] = {}
    start = end = None
    for kv in constraint.findall("str:CubeRegion/com:KeyValue", _NS):
        values = tuple((v.text or "").strip() for v in kv.findall("com:Value", _NS))
        if values:
            codes[kv.get("id", "")] = values
        if (span := kv.find("com:TimeRange", _NS)) is not None:
            start = _timestamp(span.findtext("com:StartPeriod", None, _NS))
            end = _timestamp(span.findtext("com:EndPeriod", None, _NS))
    return Availability(
        flow=flow,
        updated=_timestamp(constraint.get("validFrom")),
        observations=count,
        start=start.tz_localize(None) if start is not None else None,
        end=end.tz_localize(None) if end is not None else None,
        codes=codes,
    )


def _actual_constraints(root: ET.Element) -> list[ET.Element]:
    """
    Return the "actual" content constraints of a structure message.

    Args:
        root (ET.Element): The message.

    Returns:
        list[ET.Element]: The ``str:ContentConstraint`` elements of type
        Actual.
    """
    return [
        c
        for c in root.iter(f"{{{_NS['str']}}}ContentConstraint")
        if c.get("type") == "Actual"
    ]


def _parse_structure(text: str, flow: _Flow) -> _Structure:
    """
    Read a dataflow's structure message (with ``references=all``).

    Only the dimensions of the dimension list count: ``str:Dimension`` also
    appears inside attribute relationships. Code lists are keyed by agency,
    id and version, because one message can hold two versions of a list.

    Args:
        text (str): The structure message.
        flow (_Flow): The dataflow asked for (its agency may be unknown).

    Returns:
        _Structure: The dataflow (with its agency), dimensions in key order,
        attributes, concept names, code lists and availability.

    Raises:
        OECDError: If the message has no such dataflow or no data structure.
        ValueError: If a bare id matches dataflows of several agencies.
    """
    root = _xml(text)
    flows = [
        d
        for d in root.iter(f"{{{_NS['str']}}}Dataflow")
        if d.get("id") == flow.id and (flow.agency is None or d.get("agencyID") == flow.agency)
    ]  # fmt: skip
    if not flows:
        msg = f"The OECD sent no dataflow {flow.text()}."
        raise OECDError(msg)
    if len(agencies := sorted({d.get("agencyID", "") for d in flows})) > 1:
        msg = (
            f"{flow.id} exists for several agencies ({', '.join(agencies)}); "
            f"use AGENCY,{flow.id}."
        )
        raise ValueError(msg)
    dataflow = flows[0]
    dsd_ref = dataflow.find("str:Structure/Ref", _NS)
    dsds = root.findall(".//str:DataStructures/str:DataStructure", _NS)
    wanted = [
        d
        for d in dsds
        if dsd_ref is None or (d.get("id"), d.get("version")) == (dsd_ref.get("id"), dsd_ref.get("version"))
    ]  # fmt: skip
    candidates = wanted or dsds
    if not candidates:
        msg = f"The OECD sent no data structure for {flow.text()}."
        raise OECDError(msg)
    dsd = candidates[0]
    dims = dsd.findall(".//str:DimensionList/str:Dimension", _NS)
    attrs = dsd.findall(".//str:AttributeList/str:Attribute", _NS)
    concepts = {
        (scheme.get("id", ""), c.get("id", "")): _name(c)
        for scheme in root.iter(f"{{{_NS['str']}}}ConceptScheme")
        for c in scheme.findall("str:Concept", _NS)
    }
    codelists = {
        (cl.get("agencyID", ""), cl.get("id", ""), cl.get("version", "")): {
            c.get("id", ""): _name(c) for c in cl.findall("str:Code", _NS)
        }
        for cl in root.iter(f"{{{_NS['str']}}}Codelist")
    }
    actual = _actual_constraints(root)
    return _Structure(
        flow=_Flow(dataflow.get("agencyID", ""), flow.id, flow.version),
        name=_name(dataflow),
        dimensions=tuple(sorted(map(_component, dims), key=lambda d: d.position or 0)),
        attributes=tuple(map(_component, attrs)),
        concepts=concepts,
        codelists=codelists,
        availability=_availability(actual[0]) if actual else None,
    )


def _concept_name(spec: _Structure, component: _Component) -> str:
    """
    Return a component's concept name.

    Args:
        spec (_Structure): The structure.
        component (_Component): A dimension or attribute.

    Returns:
        str: The name, or the id when the concept is not in the message.
    """
    if name := spec.concepts.get(component.concept):
        return name
    by_id = [n for (_, cid), n in spec.concepts.items() if cid == component.concept[1]]
    return by_id[0] if by_id else component.id


# --------------------------------------------------------------------------- #
# Frames
# --------------------------------------------------------------------------- #
def _read_csv(text: str) -> pd.DataFrame:
    """
    Read an SDMX-CSV 2.0 answer as text, keeping its header as written.

    Only empty cells count as missing: ``NA`` is a code (Namibia).

    Args:
        text (str): The CSV body; empty for a query without observations.

    Returns:
        pd.DataFrame: Every column as text (missing cells as NaN); the header
        row is the first row, so repeated label names survive.
    """
    if not text.strip():
        return pd.DataFrame()
    return pd.read_csv(
        io.StringIO(text), dtype=str, keep_default_na=False, na_values=[""],
        header=None,
    )  # fmt: skip


def _columns(header: Sequence[str]) -> tuple[list[str], list[str], bool]:
    """
    Name the columns of an SDMX-CSV answer.

    ``csvfilewithlabels`` is SDMX-CSV 2.0: after ``STRUCTURE``,
    ``STRUCTURE_ID``, ``STRUCTURE_NAME`` and ``ACTION`` come the components
    (the dimensions, ``TIME_PERIOD``, ``OBS_VALUE``, then the attributes),
    each followed by a column of its labels headed by the concept's name.
    ``csvfile`` is SDMX-CSV 1.0: ``DATAFLOW``, then the components alone.

    Args:
        header (Sequence[str]): The header row.

    Returns:
        tuple[list[str], list[str], bool]: The new column names (lower-case
        ids, ``<id>_label`` for label columns, ``""`` for the leading
        columns), the dimension ids in key order, and whether labels are
        present.

    Raises:
        OECDError: If the header is not SDMX-CSV.
    """
    cells = [str(c).strip() for c in header]
    if (
        not cells
        or cells[0] not in {_HEADER[0], "DATAFLOW"}
        or "TIME_PERIOD" not in cells
    ):
        msg = (
            f"Unexpected answer from the OECD (not SDMX-CSV): {','.join(cells)[:200]!r}"
        )
        raise OECDError(msg)
    labels = _HEADER[2] in cells[:3]
    lead = cells.index(_HEADER[3]) + 1 if _HEADER[3] in cells[:4] else 1
    names = [""] * lead
    dims: list[str] = []
    in_dims = True
    step = 2 if labels else 1
    for i in range(lead, len(cells), step):
        cid = cells[i]
        if cid == "TIME_PERIOD":
            in_dims = False
        elif in_dims:
            dims.append(cid.lower())
        names.append(cid.lower())
        if labels:
            names.append(f"{cid.lower()}{_LABEL}")
    return names[: len(cells)], dims, labels


def _typed(text: str) -> tuple[pd.DataFrame, list[str]]:
    """
    Build the typed long frame from an SDMX-CSV 2.0 answer.

    One row per series and observation: ``key`` (the dimension codes joined
    by dots), each dimension's code and (with labels) its label, the raw
    ``time_period``, ``date`` (the period start), ``obs_value`` (float) and
    every attribute's code and label, as text. Rows are sorted by key, then
    date.

    Args:
        text (str): The CSV body.

    Returns:
        tuple[pd.DataFrame, list[str]]: The rows (empty, without columns, for
        no observations) and the dimension columns.
    """
    raw = _read_csv(text)
    if raw.empty:
        return raw, []
    names, dims, _ = _columns(raw.iloc[0].fillna("").tolist())
    frame = raw.iloc[1:].copy()
    frame.columns = pd.Index(names)
    frame = frame.loc[
        :,
        [
            n
            for n in names
            if n and n not in {f"{_PERIOD}{_LABEL}", f"{_VALUE}{_LABEL}"}
        ],
    ]
    if frame.empty:
        return pd.DataFrame(), dims
    key = frame[dims].fillna("").astype(str).agg(".".join, axis=1) if dims else ""
    frame.insert(0, _KEY, key)
    labels = frame[_PERIOD].astype(str)
    starts = {label: _period_start(label) for label in labels.unique()}
    dates = pd.to_datetime(labels.map(starts)).astype("datetime64[ns]")
    frame.insert(list(frame.columns).index(_PERIOD) + 1, _DATE, dates)
    frame[_VALUE] = pd.to_numeric(frame[_VALUE], errors="coerce").astype("float64")
    frame = frame.sort_values([_KEY, _DATE], kind="stable").reset_index(drop=True)
    return frame, dims


def _cell(value: object) -> str:
    """
    Return a cell as trimmed text, with missing values as ``""``.

    Args:
        value (object): A cell (text, NaN, ``pd.NA`` or ``None``).

    Returns:
        str: The text.
    """
    if (
        value is None
        or value is pd.NA
        or (isinstance(value, float) and math.isnan(value))
    ):
        return ""
    return str(value).strip()


def _unit_label(unit: object, mult: object) -> object:
    """
    Combine ``UNIT_MEASURE`` and ``UNIT_MULT`` into the tidy ``unit``.

    Args:
        unit (object): The ``UNIT_MEASURE`` code (``USD``, ``IX``) or NaN.
        mult (object): The ``UNIT_MULT`` power of ten (``6``) or NaN.

    Returns:
        object: ``USD`` for a multiplier of 0 or none, ``USD millions`` for
        6, ``USD x 10^5`` for a power without a word; NA without a unit.
    """
    code, power = _cell(unit), _cell(mult)
    if not code:
        return pd.NA
    if power in {"", "0"}:
        return code
    word = _MULTIPLIERS.get(power, f"x 10^{power}")
    return f"{code} {word}"


def _dimension_columns(frame: pd.DataFrame) -> list[str]:
    """
    Return a long frame's dimension columns.

    They sit between ``key`` and ``time_period``, each code column possibly
    followed by its label column.

    Args:
        frame (pd.DataFrame): A long frame.

    Returns:
        list[str]: The dimension code columns in key order (empty without
        rows).
    """
    if frame.empty or _KEY not in frame.columns or _PERIOD not in frame.columns:
        return []
    cols = list(frame.columns)
    middle = cols[cols.index(_KEY) + 1 : cols.index(_PERIOD)]
    return [c for c in middle if not c.endswith(_LABEL)]


def _to_tidy(frame: pd.DataFrame) -> pd.DataFrame:
    """
    Reshape a long frame to the tidy shape.

    Columns ``date``, the key's dimensions (their codes), ``value`` and
    ``unit`` (``UNIT_MEASURE`` with ``UNIT_MULT`` folded in, see
    :func:`_unit_label`). Rows are sorted by the dimensions, then date.

    Args:
        frame (pd.DataFrame): The typed long frame.

    Returns:
        pd.DataFrame: The tidy frame.
    """
    dims = _dimension_columns(frame)
    if frame.empty:
        return empty_tidy(dims)
    mult = (
        frame["unit_mult"]
        if "unit_mult" in frame.columns
        else pd.Series(pd.NA, index=frame.index)
    )
    units = (
        list(starmap(_unit_label, zip(frame["unit_measure"], mult, strict=True)))
        if "unit_measure" in frame.columns
        else [pd.NA] * len(frame)
    )
    long = pd.DataFrame(
        {
            _DATE: frame[_DATE].to_numpy(),
            **{d: frame[d].to_numpy() for d in dims},
            "value": frame[_VALUE].to_numpy(),
            "unit": units,
        }
    )
    return tidy_frame(long, dims)


def _to_wide(frame: pd.DataFrame) -> pd.DataFrame:
    """
    Pivot a long frame to one column per series key.

    Args:
        frame (pd.DataFrame): The typed long frame.

    Returns:
        pd.DataFrame: ``date`` and one float column per key, sorted by date.
    """
    if frame.empty:
        return pd.DataFrame({_DATE: pd.Series(dtype="datetime64[ns]")})
    wide = frame.pivot_table(
        index=_DATE, columns=_KEY, values=_VALUE, aggfunc="last", dropna=False
    )
    wide.columns.name = None
    return wide.reset_index()


def _main_columns(frame: pd.DataFrame) -> list[str]:
    """
    Pick the columns the CLI prints for a long frame.

    Args:
        frame (pd.DataFrame): A long frame.

    Returns:
        list[str]: Key, period, value, status, unit and multiplier, when
        present.
    """
    return [c for c in _MAIN_COLUMNS if c in frame.columns]


def _error_text(resp: requests.Response) -> str:
    """
    Extract a short error message from an OECD error answer.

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
    Tell whether an answer is the content-delivery network's bot challenge.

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
class OECD:
    """
    Client for the OECD Data Explorer API.

    One instance lists dataflows, describes their dimensions and codes, builds
    series keys and pulls data into typed DataFrames. Network access and
    retries are handled internally; every call goes to the service and no
    answer is stored on disk. No API key is needed.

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

    def __init__(
        self,
        timeout: float = 120.0,
        requests_per_second: float | None = None,
        max_retries: int = 2,
        session: requests.Session | None = None,
    ) -> None:
        """
        Initialise the client; performs no network access.

        Args:
            timeout (float): Per-request timeout in seconds.
            requests_per_second (float | None): Rate of network requests;
                ``None`` or ``0`` for :data:`RATE_LIMIT`. A faster rate raises
                :class:`RateLimitError` (from the throttle).
            max_retries (int): Retries for 5xx answers and transport errors.
            session (requests.Session | None): Optional pre-built HTTP session.
        """
        self.timeout = timeout
        # A 429 means the hourly quota is spent: retrying would only extend
        # the block, so only server errors are retried.
        self._policy = RetryPolicy(
            max_retries=max_retries, statuses=frozenset({500, 502, 503, 504})
        )
        if session is None:
            session = requests.Session()
            session.headers["User-Agent"] = _USER_AGENT
        self.session = session
        self._throttle = Throttle(
            requests_per_second, _log, limit=RATE_LIMIT, key=_THROTTLE_KEY
        )
        # Per-client, in-memory memos of the dataflow list and structure
        # messages (reference metadata); nothing is written to disk.
        self._flows: pd.DataFrame | None = None
        self._structures: dict[tuple[str | None, str, str | None], _Structure] = {}

    def __repr__(self) -> str:
        """
        Describe the client.

        Returns:
            str: ``OECD(timeout=...)``.
        """
        return f"OECD(timeout={self.timeout!r})"

    # ------------------------------------------------------------------ #
    # HTTP
    # ------------------------------------------------------------------ #
    def _request(
        self,
        path: str,
        params: Sequence[tuple[str, str]] = (),
        *,
        missing_ok: bool = False,
    ) -> str:
        """
        Perform one GET below :data:`BASE_URL` and return the body as text.

        Waits its turn under :data:`RATE_LIMIT`, calls the service (retrying
        5xx answers and dropped connections) and turns an HTTP error into a
        short message. Nothing is stored on disk.

        Args:
            path (str): Path below the base URL, e.g. ``"dataflow/all"``.
            params (Sequence[tuple[str, str]]): Query parameters.
            missing_ok (bool): Answer ``""`` when the service says no data
                matched (a 404 ``NoRecordsFound``), instead of raising.

        Returns:
            str: The body.

        Raises:
            BotChallengeError: If the answer is a bot challenge.
            OECDError: If the service answers with an HTTP error.
        """
        url = f"{BASE_URL}/{path}"
        _log.debug("GET %s %s", path, loggable(params, ()))
        resp = get_with_retries(
            self.session,
            url,
            policy=self._policy,
            throttle=self._throttle,
            logger=_log,
            label=path,
            params=list(params),
            timeout=self.timeout,
        )
        if _is_challenge(resp):
            msg = (
                f"The OECD answered {path} with a bot challenge (HTTP "
                f"{resp.status_code}). This client does not try to pass it. "
                "Requests through VPNs or anonymising services are not "
                "permitted; try later from your usual connection, or download "
                "the data from https://data-explorer.oecd.org/."
            )
            raise BotChallengeError(msg)
        if resp.status_code >= 400:  # ruff: ignore[magic-value-comparison] - HTTP error statuses
            detail = _error_text(resp)
            not_found = resp.status_code == 404  # ruff: ignore[magic-value-comparison] - HTTP 404
            if missing_ok and not_found and detail.startswith(_NO_RECORDS):
                _log.debug("No records for %s", path)
                return ""
            msg = f"OECD API error (HTTP {resp.status_code}) for {path}: {detail}"
            if resp.status_code == 429:  # ruff: ignore[magic-value-comparison] - HTTP 429
                msg += (
                    f". The OECD allows {RATE_LIMIT.per_hour} downloads an "
                    "hour and blocks an address that sends more for a while; "
                    "wait before trying again."
                )
            elif resp.status_code == 413:  # ruff: ignore[magic-value-comparison] - HTTP 413
                msg += f". The query is too large or uses a restricted parameter ({_RESTRICTED_PAGE})."
            raise OECDError(msg)
        return resp.content.decode("utf-8-sig", errors="replace")

    # ------------------------------------------------------------------ #
    # Browsing
    # ------------------------------------------------------------------ #
    def dataflows(self, search: str | None = None) -> pd.DataFrame:
        """
        List the dataflows of the OECD Data Explorer.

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
        Fetch (once per client) a dataflow's structure with its references.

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
        Describe a dataflow's key: its dimensions in order.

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
        List the codes of a dimension (or a coded attribute such as ``UNIT_MULT``).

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
        Build a series key for a dataflow from dimension values.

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
        Resolve a dataflow and a key argument.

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
        Ask when a dataflow was last updated, and what it holds.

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
        Return when a dataflow's data last changed.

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
    ) -> pd.DataFrame:
        """
        Run one data query and return the typed long frame.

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
        frame, _ = _typed(body)
        _log.info("%s/%s: fetched %d rows", ref.id, text_key, len(frame))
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
        Fetch data of a dataflow into a DataFrame.

        The default (long) frame has one row per series and observation:
        ``key`` (the dimension codes joined by dots, ``USA.M.LI.IX._Z.AA.IX._Z.H``),
        each dimension's code and its label (``ref_area``,
        ``ref_area_label``, ...), the raw ``time_period`` label, ``date``
        (the first day of the period), ``obs_value`` (float) and each
        attribute's code and label (``obs_status``, ``unit_mult``,
        ``decimals``, ...), all as text under the OECD's ids in lower case.
        Rows are sorted by key, then date.

        ``wide=True`` pivots to ``date`` plus one column per series key;
        ``tidy=True`` returns the long shape shared with the other wrappers:
        ``date``, the key's dimensions, ``value`` and ``unit``
        (``UNIT_MEASURE`` with ``UNIT_MULT`` folded in: ``USD millions``).

        A query that matches nothing returns an empty frame. Both period
        bounds are inclusive; a coarser label covers its whole period
        (``end="2024"`` includes 2024-Q4 and 2024-12).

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
        Run :meth:`data` for a pandas result, ignoring ``as_polars``.

        Args:
            flow (str): The dataflow.
            key (KeySpec): The key.
            kwargs (Mapping[str, Any]): Further :meth:`data` arguments.

        Returns:
            pd.DataFrame: The rows.
        """
        options = {k: v for k, v in kwargs.items() if k != "as_polars"}
        return self.data(flow, key, **options, as_polars=False)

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
        Fetch with :meth:`data` and write the result.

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
        Fetch with :meth:`data` and write a CSV.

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
        Fetch with :meth:`data` and write an Excel workbook (sheet ``data``).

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
        Fetch with :meth:`data` and write a Parquet file.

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
        Fetch with :meth:`data` and write JSON records (ISO dates).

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
        Fetch only the observations missing from an already-extracted set.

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
        fresh = self._fetch(flow, key, kwargs)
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
            _checked(prior, source, tidy=tidy)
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
        Incrementally update a CSV with new and revised observations.

        On the first run the full extract is written. Later runs re-fetch a
        look-back window: from ``lookback_days`` (730 by default) before the
        earliest of the series' last stored dates. The rows are upserted on
        the key (series key and date; in the tidy shape the dimensions and
        date): new rows are appended, changed values overwrite stale ones,
        and stored history is kept. An unchanged file is left untouched. An
        explicit ``start`` replaces the look-back. Use the same key and
        filters on every run.

        Each run is one download. To save it when nothing changed, check
        :meth:`last_updated` first.

        Args:
            path (str | Path): CSV to create or update in place.
            flow (str): The dataflow.
            key (KeySpec): The key.
            lookback_days (int): Days re-fetched before the earliest of the
                series' last stored dates.
            **kwargs (Any): Further :meth:`data` arguments (``start``,
                ``end``, ``tidy``, ``labels``, ...); not ``wide``.

        Returns:
            pd.DataFrame: The rows newly added or revised; empty when the file
            was already up to date.
        """
        path = Path(path)
        tidy = bool(kwargs.get("tidy"))
        _no_wide(kwargs)
        options = {k: v for k, v in kwargs.items() if k not in {"tidy", "as_polars"}}
        stored = path.exists() and path.stat().st_size > 0
        if stored and options.get("start") is None:
            options["start"] = _lookback_start(path, lookback_days, tidy=tidy)
        long = self.data(flow, key, **options)
        fresh = _to_tidy(long) if tidy else long
        if not stored:
            if fresh.empty:
                _log.info("Nothing to write to %s", path)
                return fresh
            write_frame(fresh, path, "csv")
            _log.info("Created %s with %d rows", path, len(fresh))
            return fresh
        return _apply_update(path, fresh, tidy=tidy)


def _find_component(spec: _Structure, name: str) -> _Component:
    """
    Find a dimension or attribute by id, ignoring case.

    Args:
        spec (_Structure): The structure.
        name (str): The id.

    Returns:
        _Component: The component.

    Raises:
        ValueError: If there is none.
    """
    wanted = name.strip().upper()
    found = {c.id.upper(): c for c in (*spec.attributes, *spec.dimensions)}.get(wanted)
    if found is None:
        dims = ", ".join(d.id for d in spec.dimensions)
        msg = f"{spec.flow.id} has no dimension {name!r}; its dimensions are {dims}."
        raise ValueError(msg)
    return found


def _check_codes(spec: _Structure, key: str) -> None:
    """
    Check every code of a key against its dimension's code list.

    Args:
        spec (_Structure): The structure.
        key (str): The key, one part per dimension.

    Raises:
        ValueError: If a code is not in its dimension's code list (with a
            hint when only its case differs).
    """
    for dim, part in zip(spec.dimensions, key.split("."), strict=True):
        listing = spec.codelists.get(dim.codelist) if dim.codelist else None
        if not listing:
            continue
        for code in filter(None, part.split("+")):
            if code in listing:
                continue
            close = [c for c in listing if c.lower() == code.lower()]
            hint = f" Did you mean {close[0]!r}?" if close else ""
            msg = (
                f"{code!r} is not a code of {spec.flow.id}'s {dim.id}.{hint} "
                f"See codes({spec.flow.id!r}, {dim.id!r})."
            )
            raise ValueError(msg)


def _lookback_start(path: Path, days: int, *, tidy: bool) -> dt.date | None:
    """
    Return where a look-back re-fetch of a stored extract starts.

    Each series' last stored date is found (by ``key`` in the long shape, by
    the dimensions in the tidy one); the earliest of them, less ``days``, is
    the start, so a series that lags the others is re-read too.

    Args:
        path (Path): The stored CSV (it exists and is not empty).
        days (int): The look-back in days.
        tidy (bool): Whether the extract is in the tidy shape.

    Returns:
        dt.date | None: The start, or ``None`` when no dates are stored.

    Raises:
        TypeError: If ``days`` is not a whole number.
        ValueError: If ``days`` is negative.
    """
    if isinstance(days, bool) or not isinstance(days, numbers.Integral):
        msg = f"lookback_days must be a whole number of days, got {days!r}."
        raise TypeError(msg)
    if days < 0:
        msg = f"lookback_days must be zero or more, got {days!r}."
        raise ValueError(msg)
    stored = _checked(pd.read_csv(path, dtype=str), path, tidy=tidy)
    series = (
        [c for c in stored.columns if c not in {_DATE, *_TIDY_VALUES}]
        if tidy
        else [_KEY]
    )
    dates = pd.to_datetime(stored[_DATE], format="ISO8601")
    last = dates.groupby([stored[c].fillna("") for c in series]).max().dropna()
    if last.empty:
        return None
    return (last.min() - pd.Timedelta(days=days)).date()


def _apply_update(path: Path, fresh: pd.DataFrame, *, tidy: bool) -> pd.DataFrame:
    """
    Merge fetched rows into a stored CSV extract.

    Args:
        path (Path): The stored CSV (it exists and is not empty).
        fresh (pd.DataFrame): The re-fetched observations.
        tidy (bool): Whether the extract is in the tidy shape.

    Returns:
        pd.DataFrame: The rows added or revised.
    """
    if fresh.empty:
        _log.info("%s is already up to date", path)
        return fresh
    keys, values = _key_value(fresh, tidy=tidy)
    prior = _checked(read_existing(path, fresh, _numeric(values)), path, tidy=tidy)
    delta = select_new(fresh, prior, keys, values)
    if delta.empty:
        _log.info("%s is already up to date", path)
        return delta
    combined = upsert(prior, fresh, keys)
    write_frame(combined, path, "csv")
    _log.info(
        "Upserted %d new/revised rows into %s (%d rows total)",
        len(delta), path, len(combined),
    )  # fmt: skip
    return delta


def _count(value: int | None, name: str) -> str | None:
    """
    Check an observation count.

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


def _no_wide(kwargs: Mapping[str, Any]) -> None:
    """
    Refuse the wide shape for incremental updates.

    Args:
        kwargs (Mapping[str, Any]): The :meth:`OECD.data` arguments.

    Raises:
        ValueError: If ``wide`` is set.
    """
    if kwargs.get("wide"):
        msg = "Incremental updates keep the long or tidy shape, not wide=True."
        raise ValueError(msg)


def _key_value(fresh: pd.DataFrame, *, tidy: bool) -> tuple[list[str], list[str]]:
    """
    Return the key and compared columns of an extract.

    Args:
        fresh (pd.DataFrame): A freshly fetched frame.
        tidy (bool): Whether it is in the tidy shape.

    Returns:
        tuple[list[str], list[str]]: Key columns and value columns.
    """
    if tidy:
        dims = [c for c in fresh.columns if c not in {_DATE, *_TIDY_VALUES}]
        return [*dims, _DATE], list(_TIDY_VALUES)
    dims = _dimension_columns(fresh)
    fixed = {_KEY, _PERIOD, _DATE, *dims, *(f"{d}{_LABEL}" for d in dims)}
    return [_KEY, _DATE], [c for c in fresh.columns if c not in fixed]


def _numeric(values: Sequence[str]) -> list[str]:
    """
    Return the value columns to parse as numbers when reading a stored CSV.

    Args:
        values (Sequence[str]): The compared value columns.

    Returns:
        list[str]: ``obs_value`` or ``value``; attributes stay text.
    """
    return [c for c in values if c in {_VALUE, "value"}]


def _checked(prior: pd.DataFrame, path: str | Path, *, tidy: bool) -> pd.DataFrame:
    """
    Check that a stored extract has the shape being updated.

    Args:
        prior (pd.DataFrame): The stored rows.
        path (str | Path): Their file (or a description of them).
        tidy (bool): Whether the update is in the tidy shape.

    Returns:
        pd.DataFrame: ``prior`` unchanged.

    Raises:
        ValueError: If the file is in the other shape.
    """
    column = "value" if tidy else _VALUE
    if column not in prior.columns:
        shape = "tidy" if tidy else "long"
        msg = f"{path} has no {column!r} column; is it a {shape} extract?"
        raise ValueError(msg)
    return prior


# --------------------------------------------------------------------------- #
# Command line
# --------------------------------------------------------------------------- #
# Bare boolean flags pinned to True by main(), so ``--tidy`` works anywhere.
_BOOL_FLAGS = ("tidy", "wide", "no_labels", "all_codes")

# CLI arguments kept as typed: python-fire would read ``2024-06`` as a
# subtraction, ``001`` as 1 and ``USA,DEU`` as a tuple.
_RAW_TEXT_ARGS = (
    "flow",
    "key",
    "dims",
    "dimension",
    "search",
    "start",
    "end",
    "path",
    "out",
)


def _dims(value: str | None) -> dict[str, str] | None:
    """
    Parse the CLI's ``--dims`` argument.

    Args:
        value (str | None): ``REF_AREA=USA+DEU;MEASURE=LI``.

    Returns:
        dict[str, str] | None: Dimension id to its key part, or ``None``.

    Raises:
        ValueError: If a pair has no ``=``.
    """
    if value is None:
        return None
    pairs: dict[str, str] = {}
    for part in str(value).split(";"):
        if not part.strip():
            continue
        name, sep, codes = part.partition("=")
        if not sep:
            msg = f"--dims takes DIMENSION=CODE pairs separated by ';', got {part!r}."
            raise ValueError(msg)
        pairs[name.strip()] = codes.strip()
    return pairs


def _availability_text(avail: Availability) -> str:
    """
    Render an :class:`Availability` for the CLI.

    Args:
        avail (Availability): The availability.

    Returns:
        str: One line per field, then one per dimension.
    """

    def day(stamp: pd.Timestamp | None) -> str:
        """
        Format a period bound.

        Args:
            stamp (pd.Timestamp | None): The bound.

        Returns:
            str: The ISO day, or ``-``.
        """
        return stamp.date().isoformat() if stamp is not None else "-"

    lines = [
        f"flow          {avail.flow}",
        f"last updated  {avail.updated.isoformat() if avail.updated is not None else '-'}",
        f"observations  {avail.observations if avail.observations is not None else '-'}",
        f"periods       {day(avail.start)} to {day(avail.end)}",
    ]
    lines.extend(
        f"{dim:<13} {len(codes)} codes: {' '.join(codes[:12])}{' ...' if len(codes) > 12 else ''}"  # ruff: ignore[magic-value-comparison] - codes shown per line
        for dim, codes in avail.codes.items()
    )
    return "\n".join(lines)


class _Cli:
    """
    Command-line facade over :class:`OECD`, exposed through python-fire.

    Each method becomes a subcommand. Tables are returned as text; with
    ``--out`` the result is written instead (the suffix picks CSV, Excel,
    Parquet or JSON) and a bare filename goes into ``outputs/``. A series is
    chosen by a key string or by ``--dims "REF_AREA=USA+DEU;MEASURE=LI"``.

    The constructor's parameters become global flags, accepted with any
    command: ``--log-level`` and ``--log-file``.
    """

    def __init__(self, log_level: str = "WARNING", log_file: str | None = None) -> None:
        """
        Set up CLI logging and a default :class:`OECD` client.

        Tests replace ``OECD`` with a client fed by a fake service.

        Args:
            log_level (str): Console log threshold: ``DEBUG``, ``INFO``,
                ``WARNING`` (default, quiet) or ``ERROR``. Log lines go to
                stderr, so command output on stdout stays clean.
            log_file (str | None): Append a full DEBUG log with timestamps to
                this file. A bare filename is written into ``outputs/``.
        """
        configure_logging(
            _log,
            log_level,
            resolve_out(log_file) if log_file else None,
            flag=_CLI_HANDLER_FLAG,
        )
        self._oecd = OECD()

    @staticmethod
    def _show(frame: pd.DataFrame, out: str | None, *, long: bool = False) -> str:
        """
        Render a frame as text, or write it to ``out``.

        Args:
            frame (pd.DataFrame): The result.
            out (str | None): Destination; the suffix picks the format.
            long (bool): A long frame: print only its main columns.

        Returns:
            str: The table, or a status line naming the file written.
        """
        if out:
            written = write_frame(frame, resolve_out(out))
            _log.info("Wrote %d rows to %s", len(frame), written)
            return f"Wrote {len(frame):,} rows -> {written}"
        if frame.empty:
            return "No observations."
        if long:
            frame = frame[_main_columns(frame)]
        return frame.to_string(index=False)

    def dataflows(self, search: str | None = None, out: str | None = None) -> str:
        """
        List the OECD's dataflows.

        Args:
            search (str | None): Text to look for in the agency, id or name.
            out (str | None): Write here instead of printing.

        Returns:
            str: The listing, or a status line when ``out`` is used.
        """
        return self._show(self._oecd.dataflows(search), out)

    def dimensions(self, flow: str) -> str:
        """
        Describe a dataflow's key dimensions.

        Args:
            flow (str): The dataflow.

        Returns:
            str: The table rendered as text.
        """
        return self._oecd.dimensions(flow).to_string(index=False)

    def codes(
        self,
        flow: str,
        dimension: str,
        search: str | None = None,
        out: str | None = None,
        *,
        all_codes: bool = False,
    ) -> str:
        """
        List the codes of a dimension or coded attribute.

        Args:
            flow (str): The dataflow.
            dimension (str): The dimension or attribute id.
            search (str | None): Text to look for in the code or name.
            out (str | None): Write here instead of printing.
            all_codes (bool): List the whole code list, not only the codes
                with data.

        Returns:
            str: The listing, or a status line when ``out`` is used.
        """
        frame = self._oecd.codes(flow, dimension, search, with_data=not all_codes)
        return self._show(frame, out)

    def build_key(self, flow: str, dims: str | None = None) -> str:
        """
        Build a series key from dimension values.

        Args:
            flow (str): The dataflow.
            dims (str | None): ``DIMENSION=CODE`` pairs separated by ``;``.

        Returns:
            str: The key.
        """
        return self._oecd.build_key(flow, _dims(dims))

    def availability(self, flow: str) -> str:
        """
        Show when a dataflow was last updated and what it holds.

        Args:
            flow (str): The dataflow.

        Returns:
            str: Update time, observation count, periods and codes with data.
        """
        return _availability_text(self._oecd.availability(flow))

    def last_updated(self, flow: str) -> str:
        """
        Show when a dataflow's data last changed.

        Args:
            flow (str): The dataflow.

        Returns:
            str: The UTC timestamp, or ``unknown``.
        """
        stamp = self._oecd.last_updated(flow)
        return stamp.isoformat() if stamp is not None else "unknown"

    def data(
        self,
        flow: str,
        key: str | None = None,
        start: str | None = None,
        end: str | None = None,
        dims: str | None = None,
        first_n: int | None = None,
        last_n: int | None = None,
        out: str | None = None,
        *,
        tidy: bool = False,
        wide: bool = False,
        no_labels: bool = False,
    ) -> str:
        """
        Fetch data and print them or write them to ``out``.

        Args:
            flow (str): The dataflow.
            key (str | None): The key string; or use ``--dims``.
            start (str | None): Inclusive first period.
            end (str | None): Inclusive last period.
            dims (str | None): ``DIMENSION=CODE`` pairs separated by ``;``.
            first_n (int | None): Observations per series from the first.
            last_n (int | None): Observations per series from the latest.
            out (str | None): Write here instead of printing.
            tidy (bool): Return the tidy long shape.
            wide (bool): Return one column per series.
            no_labels (bool): Leave the label columns out.

        Returns:
            str: The rendered table (main columns of the long shape), or a
            status line when ``out`` is used.
        """
        frame = self._oecd.data(
            flow, _dims(dims) if dims else key, as_text(start), as_text(end),
            first_n=first_n, last_n=last_n, labels=not no_labels, wide=wide,
            tidy=tidy,
        )  # fmt: skip
        return self._show(frame, out, long=not (tidy or wide))

    def update_csv(
        self,
        path: str,
        flow: str,
        key: str | None = None,
        start: str | None = None,
        end: str | None = None,
        dims: str | None = None,
        lookback_days: int = _LOOKBACK_DAYS,
        *,
        tidy: bool = False,
        no_labels: bool = False,
    ) -> str:
        """
        Incrementally update a CSV and report the row count.

        Args:
            path (str): CSV to create or update; a bare name goes to ``outputs/``.
            flow (str): The dataflow.
            key (str | None): The key string; or use ``--dims``.
            start (str | None): Inclusive first period.
            end (str | None): Inclusive last period.
            dims (str | None): ``DIMENSION=CODE`` pairs separated by ``;``.
            lookback_days (int): Days re-fetched before the earliest of the
                series' last stored dates.
            tidy (bool): Keep the CSV in the tidy long shape.
            no_labels (bool): Leave the label columns out of a long CSV.

        Returns:
            str: A status line with the number of rows added or revised.
        """
        path = resolve_out(path)
        changed = self._oecd.update_csv(
            path, flow, _dims(dims) if dims else key, start=as_text(start),
            end=as_text(end), lookback_days=lookback_days, tidy=tidy,
            labels=not no_labels,
        )  # fmt: skip
        return f"Wrote {len(changed):,} new/revised rows -> {path}"


# Fire stores parse functions on the methods themselves; registering them here
# means fire.Fire(_Cli, ...) behaves the same in tests as through main().
set_parse_fns(_Cli, dict.fromkeys(_RAW_TEXT_ARGS, str))


def main() -> None:
    """
    Run the Fire-generated command-line interface.

    An expected error (bad key, period or argument type, unknown dimension,
    missing output folder, HTTP failure, bot challenge) prints a concise
    ``Error: ...`` message on stderr and exits with code 1 (a
    :class:`SystemExit`); the traceback goes to the log.
    """
    run(
        _Cli,
        name="oecd-api",
        logger=_log,
        expected=(
            ValueError,
            TypeError,
            RuntimeError,
            OSError,
            requests.RequestException,
        ),
        bool_flags=_BOOL_FLAGS,
    )


if __name__ == "__main__":
    main()
