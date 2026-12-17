"""Fakes shared by the tests.

The tests never touch the network: a small in-memory OECD service answers the
client with structure messages and SDMX-CSV answers trimmed from the live
service (``tests/fixtures``, see its ``NOTICE.md``). It is fed to the client
by monkeypatching :meth:`OECD._request` (the single HTTP choke point), or a
fake ``requests.Session`` is put underneath it.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, cast

import requests

from pyoecd import OECD, OECDError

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
    """Read one fixture as text."""
    return (FIXTURES / name).read_text("utf-8")


# --------------------------------------------------------------------------- #
# A fake OECD service
# --------------------------------------------------------------------------- #
class FakeOecd:
    """An in-memory stand-in for the OECD Data Explorer API."""

    def __init__(self) -> None:
        """Set up the fake."""
        self.data: dict[str, str] = {
            f"data/{CLI},/{CLI_KEY}": "cli_monthly.csv",
            f"data/{CLI},/USA.Q+A.LI...AA...H": "cli_mixed.csv",
        }
        self.revised = False
        self.calls: list[tuple[str, dict[str, str]]] = []

    def data_calls(self) -> list[tuple[str, dict[str, str]]]:
        """The data requests so far."""
        return [(p, q) for p, q in self.calls if p.startswith("data/")]

    def request(self, path: str, params: Any = (), *, missing_ok: bool = False) -> str:
        """Answer one request like the service would."""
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
    """A minimal stand-in for :class:`requests.Response`."""

    def __init__(
        self, status: int, text: str = "", headers: dict[str, str] | None = None
    ) -> None:
        """Set up the fake."""
        self.status_code = status
        self.text = text
        self.content = text.encode("utf-8")
        self.reason = "Reason"
        self.headers: dict[str, str] = headers or {}


class FakeSession:
    """Answers GETs from a queue of responses and records the calls."""

    def __init__(self, *responses: FakeResponse) -> None:
        """Set up the fake."""
        self.responses = list(responses)
        self.calls: list[dict[str, Any]] = []
        self.headers: dict[str, str] = {}

    def get(self, url: str, **kwargs: Any) -> FakeResponse:
        """Return the next queued response."""
        self.calls.append({"url": url, **kwargs})
        return self.responses.pop(0)


def session_client(session: FakeSession, **kwargs: Any) -> OECD:
    """Build a client on a fake session (the throttle's sleeps are recorded)."""
    return OECD(session=cast("requests.Session", session), **kwargs)
