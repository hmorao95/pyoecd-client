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

from pyoecd import OECD, OECDError  # For the client and its error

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
