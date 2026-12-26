"""
This module provides fakes shared by the tests.

The tests never touch the network: a small in-memory OECD service answers the
client with structure messages and SDMX-CSV answers trimmed from the live
service (``tests/fixtures``, see its ``NOTICE.md``). It is fed to the client
by monkeypatching :meth:`OECD._request` (the single HTTP choke point), or a
fake ``requests.Session`` is put underneath it.
"""

from __future__ import annotations  # For postponed evaluation of annotations

from pathlib import Path  # For the fixtures folder
from typing import Any, cast  # For loose fake types and the session cast

import requests  # For the session type the client is given

from pyoecd import (
    OECD,  # For the client under test
    OECDError,  # For its error
    periods,  # For reading period labels
)

FIXTURES = Path(__file__).parent / "fixtures"

CLI = "OECD.SDD.STES,DSD_STES@DF_CLI"
CLI_KEY = "USA+DEU.M.LI...AA...H"
DIMS = [
    "REF_AREA",
    "FREQ",
    "MEASURE",
    "UNIT_MEASURE",
    "ACTIVITY",
    "ADJUSTMENT",
    "TRANSFORMATION",
    "TIME_HORIZ",
    "METHODOLOGY",
]


def load_fixture(name: str) -> str:
    """This function reads one fixture as text."""
    return (FIXTURES / name).read_text("utf-8")


# --------------------------------------------------------------------------- #
# A fake OECD service
# --------------------------------------------------------------------------- #
class FakeOecd:
    """This class is an in-memory stand-in for the OECD Data Explorer API."""

    def __init__(self) -> None:
        """This method sets up the fake."""
        self.data: dict[str, str] = {
            f"data/{CLI},/{CLI_KEY}": "cli_monthly.csv",
            f"data/{CLI},/USA.Q+A.LI...AA...H": "cli_mixed.csv",
        }
        self.revised = False
        self.calls: list[tuple[str, dict[str, str]]] = []

    def data_calls(self) -> list[tuple[str, dict[str, str]]]:
        """This method returns the data requests so far."""
        return [(p, q) for p, q in self.calls if p.startswith("data/")]

    def request(self, path: str, params: Any = (), *, missing_ok: bool = False) -> str:
        """This method answers one request like the service would."""
        query = dict(params)
        self.calls.append((path, query))
        if path == "dataflow/all":
            return load_fixture("dataflows_stubs.xml")
        if path in {
            "dataflow/all/DSD_STES@DF_CLI/latest",
            "dataflow/OECD.SDD.STES/DSD_STES@DF_CLI/latest",
        }:
            return load_fixture("structure_cli.xml")
        if path.startswith("contentconstraint/") and "DF_CLI" in path:
            return load_fixture("constraint_cli.xml")
        if path in self.data:
            name = self.data[path]
            if self.revised and name == "cli_monthly.csv":
                name = "cli_revised.csv"
            if query.get("format") == "csvfile" and name == "cli_monthly.csv":
                name = "cli_monthly_codes.csv"
            return load_fixture(name)
        if path.startswith("data/") and missing_ok:
            return ""
        msg = f"OECD API error (HTTP 404) for {path}: Could not find Dataflow"
        raise OECDError(msg)


# --------------------------------------------------------------------------- #
# HTTP layer
# --------------------------------------------------------------------------- #
class FakeResponse:
    """This class is a minimal stand-in for :class:`requests.Response`."""

    def __init__(
        self, status: int, text: str = "", headers: dict[str, str] | None = None
    ) -> None:
        """This method sets up the fake."""
        self.status_code = status
        self.text = text
        self.content = text.encode("utf-8")
        self.reason = "Reason"
        self.headers: dict[str, str] = headers or {}


class FakeSession:
    """This class answers GETs from a queue of responses and records the calls."""

    def __init__(self, *responses: FakeResponse) -> None:
        """This method sets up the fake."""
        self.responses = list(responses)
        self.calls: list[dict[str, Any]] = []
        self.headers: dict[str, str] = {}

    def get(self, url: str, **kwargs: Any) -> FakeResponse:
        """This method returns the next queued response."""
        self.calls.append({"url": url, **kwargs})
        return self.responses.pop(0)


def session_client(session: FakeSession, **kwargs: Any) -> OECD:
    """This function builds a client on a fake session (the throttle's sleeps are recorded)."""
    return OECD(session=cast("requests.Session", session), **kwargs)


# --------------------------------------------------------------------------- #
# A dataflow that applies the query
# --------------------------------------------------------------------------- #
class FakeFlow:
    """
    This class is one made-up dataflow whose answers follow the query, as the OECD's do.

    It keeps the series the key asks for, the periods that lie wholly within
    ``startPeriod`` and ``endPeriod``, and the first or last observations of
    each series. The answer is SDMX-CSV 1.0 (codes only) whatever format is
    asked for; the client tells the two by their header.

    Args:
        columns (str): The header after ``DATAFLOW``, comma-separated: the
            dimensions, ``TIME_PERIOD`` (unless the dataflow has none),
            ``OBS_VALUE``, then the attributes.
        rows (list[str]): The rows, comma-separated, in the same order.
    """

    def __init__(self, columns: str, rows: list[str]) -> None:
        """This method sets up the fake."""
        self.columns = columns.split(",")
        self.rows = rows
        self.calls: list[tuple[str, dict[str, str]]] = []

    def request(self, path: str, params: Any = (), *, missing_ok: bool = False) -> str:
        """This method answers one data request like the service would."""
        query = dict(params)
        key = path.rsplit("/", 1)[1]
        self.calls.append((key, query))
        dims = self.columns[: self.columns.index("OBS_VALUE")]
        timed = "TIME_PERIOD" in dims
        asked = [] if key == "all" else key.split(".")
        series: dict[str, list[str]] = {}
        for row in self.rows:
            cells = row.split(",")
            codes = cells[: len(dims) - timed]
            wanted = all(
                not part or code in part.split("+")
                for part, code in zip(asked, codes, strict=False)
            )
            if wanted and (not timed or _within(cells[len(codes)], query)):
                series.setdefault(".".join(codes), []).append(row)
        kept = [r for rows in series.values() for r in _counted(rows, query)]
        if not kept and missing_ok:
            return ""
        lines = [
            ",".join(["DATAFLOW", *self.columns]),
            *(f"X:Y(1.0),{r}" for r in kept),
        ]
        return "\n".join(lines) + "\n"


def _within(label: str, query: dict[str, str]) -> bool:
    """This function tells whether a period lies wholly within a query's bounds."""
    first, after = periods.parse_period(label), periods._period_after(label)
    start, end = query.get("startPeriod"), query.get("endPeriod")
    return (start is None or first >= periods.parse_period(start)) and (
        end is None or after <= periods._period_after(end)
    )


def _counted(rows: list[str], query: dict[str, str]) -> list[str]:
    """This function keeps the first and last observations of one series that a query asks for."""
    first, last = query.get("firstNObservations"), query.get("lastNObservations")
    if first is None and last is None:
        return rows
    keep = set(range(int(first or 0)))
    keep |= set(range(len(rows) - int(last or 0), len(rows)))
    return [r for i, r in enumerate(rows) if i in keep]


def flow_client(monkeypatch: Any, flow: FakeFlow) -> OECD:
    """This function returns a client whose requests are answered by a made-up dataflow."""
    monkeypatch.setattr(
        OECD,
        "_request",
        lambda self, path, params=(), *, missing_ok=False: flow.request(
            path, params, missing_ok=missing_ok
        ),
    )
    return OECD()
