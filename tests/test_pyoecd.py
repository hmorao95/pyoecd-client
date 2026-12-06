"""Unit tests for :mod:`pyoecd`.

The tests never touch the network: a small in-memory OECD service answers the
client with structure messages and SDMX-CSV answers trimmed from the live
service (``tests/fixtures``, see its ``NOTICE.md``). It is fed to the client
by monkeypatching :meth:`OECD._request` (the single HTTP choke point), or a
fake ``requests.Session`` is put underneath it.
"""

from __future__ import annotations

import builtins
import datetime as dt
import json
import logging
import sys
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

import fire
import numpy as np
import pandas as pd
import polars as pl
import pytest
import requests

from pyoecd import (
    BASE_URL,
    OECD,
    RATE_LIMIT,
    RESTRICTED_N_OBSERVATIONS,
    BotChallengeError,
    OECDError,
    RateLimitError,
    build_key,
    core,
    parse_period,
)

if TYPE_CHECKING:
    from collections.abc import Iterator

FIXTURES = Path(__file__).parent / "fixtures"

CLI = "OECD.SDD.STES,DSD_STES@DF_CLI"
CLI_KEY = "USA+DEU.M.LI...AA...H"
_DIMS = [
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


def _load(name: str) -> str:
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
            return _load("dataflows_stubs.xml")
        if path in {
            "dataflow/all/DSD_STES@DF_CLI/latest",
            "dataflow/OECD.SDD.STES/DSD_STES@DF_CLI/latest",
        }:
            return _load("structure_cli.xml")
        if path.startswith("contentconstraint/") and "DF_CLI" in path:
            return _load("constraint_cli.xml")
        if path in self.data:
            name = self.data[path]
            if self.revised and name == "cli_monthly.csv":
                name = "cli_revised.csv"
            if query.get("format") == "csvfile" and name == "cli_monthly.csv":
                name = "cli_monthly_codes.csv"
            return _load(name)
        if path.startswith("data/") and missing_ok:
            return ""
        msg = f"OECD API error (HTTP 404) for {path}: Could not find Dataflow"
        raise OECDError(msg)


@pytest.fixture(autouse=True)
def _close_cli_log_handlers() -> Iterator[None]:
    """Remove the handlers a CLI run attached, so no log file stays open."""
    yield
    logger = logging.getLogger("pyoecd")
    for handler in list(logger.handlers):
        if getattr(handler, core._CLI_HANDLER_FLAG, False):
            logger.removeHandler(handler)
            handler.close()
    logger.setLevel(logging.NOTSET)


@pytest.fixture
def fake() -> FakeOecd:
    """The fake service behind the ``client`` fixture."""
    return FakeOecd()


@pytest.fixture
def client(monkeypatch: pytest.MonkeyPatch, fake: FakeOecd) -> OECD:
    """A client answered by the fake service."""
    monkeypatch.setattr(
        OECD,
        "_request",
        lambda self, path, params=(), *, missing_ok=False: fake.request(
            path, params, missing_ok=missing_ok
        ),
    )
    return OECD()


# --------------------------------------------------------------------------- #
# Periods
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize(
    ("label", "expected"),
    [
        ("2025", "2025-01-01"),
        ("2025-A1", "2025-01-01"),
        ("2026-S1", "2026-01-01"),
        ("2026-s2", "2026-07-01"),
        ("2024-Q3", "2024-07-01"),
        ("2025-12", "2025-12-01"),
        ("2025-M03", "2025-03-01"),
        ("2026-W43", "2026-10-19"),
        ("2026-11-03", "2026-11-03"),
    ],
)
def test_parse_period(label: str, expected: str) -> None:
    """Each frequency's label maps to the first day of its period."""
    assert parse_period(label) == pd.Timestamp(expected)


@pytest.mark.parametrize("label", ["2024-13", "2024Q2", "2025-W53", "2024-02-30", "24"])
def test_parse_period_rejects(label: str) -> None:
    """Labels that are not periods are rejected."""
    with pytest.raises(ValueError, match="Cannot parse period"):
        parse_period(label)


def test_bounds() -> None:
    """Bounds keep their labels; dates become ISO days."""
    assert core._bound(None, "start") is None
    assert core._bound(" 2024-q2 ", "start") == "2024-Q2"
    assert core._bound(dt.date(2024, 6, 3), "start") == "2024-06-03"
    assert (
        core._bound(dt.datetime(2024, 6, 3, 15, 0, tzinfo=dt.UTC), "end")
        == "2024-06-03"
    )
    with pytest.raises(ValueError, match=r"end='June' is not a period"):
        core._bound("June", "end")
    assert core._period_after("2024-Q4") == pd.Timestamp("2025-01-01")


# --------------------------------------------------------------------------- #
# Dataflows and keys
# --------------------------------------------------------------------------- #
def test_flow_references() -> None:
    """Bare ids, AGENCY,ID and AGENCY,ID,VERSION; case is kept."""
    assert core._flow("DSD_STES@DF_CLI") == core._Flow(None, "DSD_STES@DF_CLI", None)
    bare = core._flow(" OECD.SDD.STES , DSD_STES@DF_CLI ")
    assert bare == core._Flow("OECD.SDD.STES", "DSD_STES@DF_CLI", None)
    assert bare.data_ref() == "OECD.SDD.STES,DSD_STES@DF_CLI,"
    assert bare.text() == CLI
    pinned = core._flow(f"{CLI},4.1")
    assert pinned.version == "4.1"
    assert pinned.data_ref() == f"{CLI},4.1"
    assert pinned.text() == f"{CLI},4.1"
    assert core._flow(f"{CLI},latest").version is None
    assert core._flow("DF_CLI").text() == "DF_CLI"
    with pytest.raises(ValueError, match="is not a dataflow reference"):
        core._flow("OECD/DF_CLI")


def test_build_key() -> None:
    """Keys follow the dimension order; missing dimensions are wildcards."""
    assert build_key(_DIMS, {"ref_area": ["USA", "DEU"], "Measure": "LI"}) == (
        "USA+DEU..LI......"
    )
    assert build_key(_DIMS, {"freq": "M", "adjustment": None}) == ".M......."
    assert build_key(_DIMS, {"ref_area": 5, "freq": np.int64(7)}) == "5.7......."
    assert build_key(_DIMS, {}) == "........"
    with pytest.raises(ValueError, match=r"Unknown dimension\(s\) COUNTRY"):
        build_key(_DIMS, {"country": "USA"})


def test_key_text() -> None:
    """Key strings lose blanks; empty or 'all' means every series."""
    assert core._key_text(" USA.M.LI ") == "USA.M.LI"
    assert core._key_text("") == "all"
    assert core._key_text("ALL") == "all"
    assert core._key_text("_T.@X.a-b") == "_T.@X.a-b"
    with pytest.raises(ValueError, match="is not a series key"):
        core._key_text("USA/../M")


def test_dataflows(client: OECD, fake: FakeOecd) -> None:
    """The stubbed dataflow list, with search, fetched once."""
    flows = client.dataflows()
    assert list(flows.columns) == ["agency", "flow", "version", "name"]
    assert len(flows) == 6
    cli = flows[flows["flow"].eq("DSD_STES@DF_CLI").to_numpy()].iloc[0]
    assert cli["agency"] == "OECD.SDD.STES"
    assert cli["name"] == "Composite leading indicators"
    assert client.dataflows("leading")["flow"].tolist() == ["DSD_STES@DF_CLI"]
    assert "DSD_STES@DF_CLI" in client.dataflows("OECD.SDD.STES")["flow"].tolist()
    assert fake.calls == [("dataflow/all", {"detail": "allstubs"})]


def test_dimensions(client: OECD, fake: FakeOecd) -> None:
    """Dimensions in key order, with concept names and code counts."""
    dims = client.dimensions("DSD_STES@DF_CLI")
    assert dims["dimension"].tolist() == _DIMS
    assert dims["position"].tolist() == list(range(1, 10))
    first = dims.iloc[0].to_dict()
    assert first == {
        "position": 1,
        "dimension": "REF_AREA",
        "name": "Reference area",
        "codelist": "CL_AREA",
        "codes": 5,
        "with_data": 4,
    }
    # The bare id was looked up across agencies, then remembered under both.
    client.dimensions(CLI)
    assert fake.calls == [
        ("dataflow/all/DSD_STES@DF_CLI/latest", {"references": "all"})
    ]


def test_codelist_versions(client: OECD) -> None:
    """The DSD's code list version is the one used (CL_MEASURE 1.1, not 1.0)."""
    spec = client._structure(CLI)
    measure = spec.dimensions[2]
    assert measure.codelist == ("OECD.SDD.STES", "CL_MEASURE", "1.1")
    assert ("OECD.SDD.STES", "CL_MEASURE", "1.0") in spec.codelists
    assert spec.name == "Composite leading indicators"


def test_codes(client: OECD) -> None:
    """Codes with data by default; every code on request; attributes too."""
    areas = client.codes(CLI, "ref_area")
    assert areas["code"].tolist() == ["FRA", "DEU", "USA", "G7"]
    assert len(client.codes(CLI, "REF_AREA", with_data=False)) == 5
    assert client.codes(CLI, "ref_area", search="united")["name"].tolist() == [
        "United States"
    ]
    assert "6" in client.codes(CLI, "unit_mult")["code"].tolist()
    with pytest.raises(ValueError, match="has no dimension 'country'"):
        client.codes(CLI, "country")
    with pytest.raises(ValueError, match="free text"):
        client.codes(CLI, "base_per")


def test_client_build_key_checks_codes(client: OECD) -> None:
    """Codes are checked against the code lists, with a hint for case."""
    assert client.build_key(CLI, {"ref_area": ["USA", "DEU"]}) == "USA+DEU........"
    with pytest.raises(ValueError, match=r"'usa' is not a code.*Did you mean 'USA'"):
        client.build_key(CLI, {"ref_area": "usa"})
    with pytest.raises(
        ValueError, match="'XXX' is not a code of DSD_STES@DF_CLI's REF_AREA"
    ):
        client.build_key(CLI, {"ref_area": "XXX"})
    # A dimension whose code list is not in the message is not checked.
    spec = client._structure(CLI)
    no_list = spec._replace(codelists={})
    core._check_codes(no_list, "XXX........")


def test_structure_errors() -> None:
    """Messages without the dataflow or a data structure are errors."""
    text = _load("structure_cli.xml")
    with pytest.raises(OECDError, match="sent no dataflow OTHER,DSD_STES@DF_CLI"):
        core._parse_structure(text, core._Flow("OTHER", "DSD_STES@DF_CLI", None))
    no_dsd = text.replace("DataStructures>", "Removed>")
    no_dsd = no_dsd.replace("<structure:DataStructure ", "<structure:Removed ")
    no_dsd = no_dsd.replace("</structure:DataStructure>", "</structure:Removed>")
    with pytest.raises(OECDError, match="no data structure"):
        core._parse_structure(no_dsd, core._Flow(None, "DSD_STES@DF_CLI", None))
    twice = text.replace(
        "</structure:Dataflows>",
        '<structure:Dataflow id="DSD_STES@DF_CLI" agencyID="OTHER" version="1.0">'
        "</structure:Dataflow></structure:Dataflows>",
    )
    with pytest.raises(ValueError, match="several agencies"):
        core._parse_structure(twice, core._Flow(None, "DSD_STES@DF_CLI", None))
    with pytest.raises(OECDError, match="not XML"):
        core._xml("NoRecordsFound")


def test_name_and_concept_fallbacks() -> None:
    """Names fall back to the first name, then the id; concepts by id."""
    com = core._NS["com"]
    fr = core._xml(f'<x xmlns:c="{com}" id="X"><c:Name xml:lang="fr">Nom</c:Name></x>')
    assert core._name(fr) == "Nom"
    assert core._name(core._xml('<x id="ID"/>')) == "ID"
    spec = core._parse_structure(
        _load("structure_cli.xml"), core._Flow(None, "DSD_STES@DF_CLI", None)
    )
    other = spec.dimensions[0]._replace(concept=("ELSEWHERE", "REF_AREA"))
    assert core._concept_name(spec, other) == "Reference area"
    unknown = spec.dimensions[0]._replace(id="ZZ", concept=("X", "ZZ"))
    assert core._concept_name(spec, unknown) == "ZZ"
    assert core._timestamp(None) is None
    assert core._timestamp("not a time") is None
    assert core._timestamp("2026-01-02T03:00:00+01:00") == pd.Timestamp(
        "2026-01-02T02:00:00Z"
    )


# --------------------------------------------------------------------------- #
# Availability
# --------------------------------------------------------------------------- #
def test_availability(client: OECD, fake: FakeOecd) -> None:
    """The actual content constraint: update time, count, range and codes."""
    avail = client.availability(CLI)
    assert avail.flow == CLI
    assert avail.updated == pd.Timestamp("2026-11-09T11:29:45Z")
    assert avail.observations == 240988
    assert avail.start == pd.Timestamp("1947-01-01")
    assert avail.end == pd.Timestamp("2026-11-30")
    assert "USA" in avail.codes["REF_AREA"]
    assert "TIME_PERIOD" not in avail.codes
    assert client.last_updated("DSD_STES@DF_CLI") == avail.updated
    assert fake.calls == [
        ("contentconstraint/OECD.SDD.STES/CR_A_DSD_STES@DF_CLI/latest", {}),
        ("contentconstraint/all/CR_A_DSD_STES@DF_CLI/latest", {}),
    ]


def test_availability_missing(client: OECD, monkeypatch: pytest.MonkeyPatch) -> None:
    """No actual constraint is an error; a structure without one has no counts."""
    text = _load("constraint_cli.xml").replace('type="Actual"', 'type="Allowed"')
    monkeypatch.setattr(OECD, "_request", lambda *a, **k: text)
    with pytest.raises(OECDError, match="no availability"):
        OECD().availability(CLI)
    structure = _load("structure_cli.xml").replace('type="Actual"', 'type="Allowed"')
    monkeypatch.setattr(OECD, "_request", lambda *a, **k: structure)
    oecd = OECD()
    assert oecd.dimensions(CLI)["with_data"].isna().all()
    assert len(oecd.codes(CLI, "ref_area")) == 5  # every code without availability


# --------------------------------------------------------------------------- #
# Data
# --------------------------------------------------------------------------- #
def test_data_long_frame(client: OECD, fake: FakeOecd) -> None:
    """The long frame: key, codes and labels, period, date, value, attributes."""
    frame = client.data(CLI, CLI_KEY, start="2026-06")
    assert list(frame.columns[:5]) == [
        "key",
        "ref_area",
        "ref_area_label",
        "freq",
        "freq_label",
    ]
    assert "time_period_label" not in frame.columns
    assert "obs_value_label" not in frame.columns
    assert frame["key"].iloc[0] == "DEU.M.LI.IX._Z.AA.IX._Z.H"
    assert frame["ref_area_label"].iloc[0] == "Germany"
    deu = frame[frame["ref_area"].eq("DEU").to_numpy()]
    assert deu["time_period"].tolist() == [
        "2026-06",
        "2026-07",
        "2026-08",
        "2026-09",
        "2026-10",
    ]
    assert deu["date"].iloc[0] == pd.Timestamp("2026-06-01")
    assert frame["obs_value"].dtype == "float64"
    assert frame["obs_value"].iloc[0] == pytest.approx(100.5961)
    assert frame["obs_status_label"].iloc[0] == "Normal value"
    assert frame["unit_mult"].iloc[0] == "0"
    assert frame["base_per"].isna().all()
    assert fake.data_calls() == [
        (
            f"data/{CLI},/{CLI_KEY}",
            {"format": "csvfilewithlabels", "startPeriod": "2026-06"},
        )
    ]
    assert len(fake.calls) == 1  # AGENCY,ID with a key string: one request


def test_data_codes_only(client: OECD, fake: FakeOecd) -> None:
    """labels=False asks for csvfile (SDMX-CSV 1.0) and has no label columns."""
    frame = client.data(CLI, CLI_KEY, labels=False)
    assert not any(c.endswith("_label") for c in frame.columns)
    assert list(frame.columns[:3]) == ["key", "ref_area", "freq"]
    assert frame["obs_value"].iloc[0] == pytest.approx(100.5961)
    assert fake.data_calls()[0][1] == {"format": "csvfile"}


def test_data_bare_id_and_mapping(client: OECD, fake: FakeOecd) -> None:
    """A bare id or a mapping fetches the structure once, then the data."""
    client.data("DSD_STES@DF_CLI", CLI_KEY)
    frame = client.data(
        "DSD_STES@DF_CLI",
        {"ref_area": ["USA", "DEU"], "freq": "M", "measure": "LI",
         "adjustment": "AA", "methodology": "H"},
    )  # fmt: skip
    assert len(frame) == 10
    assert [p for p, _ in fake.calls] == [
        "dataflow/all/DSD_STES@DF_CLI/latest",
        f"data/{CLI},/{CLI_KEY}",
        f"data/{CLI},/{CLI_KEY}",
    ]


def test_data_pinned_version_and_counts(client: OECD, fake: FakeOecd) -> None:
    """A pinned version goes into the path; counts become parameters."""
    fake.data[f"data/{CLI},4.1/{CLI_KEY}"] = "cli_monthly.csv"
    client.data(
        f"{CLI},4.1", CLI_KEY, end="2026", first_n=cast("int", np.int64(2)), last_n=3
    )
    assert fake.data_calls()[-1] == (
        f"data/{CLI},4.1/{CLI_KEY}",
        {
            "format": "csvfilewithlabels",
            "endPeriod": "2026",
            "firstNObservations": "2",
            "lastNObservations": "3",
        },
    )


def test_data_all_series(client: OECD, fake: FakeOecd) -> None:
    """No key asks for 'all'; nothing matching is an empty frame."""
    assert client.data(CLI).empty
    assert fake.data_calls()[-1][0] == f"data/{CLI},/all"
    assert client.data(CLI, "XXX.M.LI...AA...H", tidy=True).empty
    assert client.data(CLI, "XXX.M.LI...AA...H", wide=True).columns.tolist() == ["date"]


def test_data_argument_errors(client: OECD) -> None:
    """Bad bounds, counts and shapes are refused before any request."""
    with pytest.raises(ValueError, match="is after end"):
        client.data(CLI, CLI_KEY, start="2025-02", end="2025-01")
    with pytest.raises(ValueError, match="first_n must be a positive whole number"):
        client.data(CLI, CLI_KEY, first_n=0)
    with pytest.raises(ValueError, match="last_n must be a positive whole number"):
        client.data(CLI, CLI_KEY, last_n=True)
    with pytest.raises(ValueError, match="Pick one of wide"):
        client.data(CLI, CLI_KEY, wide=True, tidy=True)
    # The end covers its whole period.
    assert not client.data(CLI, CLI_KEY, start="2024-07", end="2024").empty


def test_restricted_counts_are_refused(client: OECD, fake: FakeOecd) -> None:
    """first_n/last_n on a dataflow the OECD restricts never reach the service."""
    flow = "OECD.SDD.TPS,DSD_BATIS@DF_BATIS"
    assert flow in RESTRICTED_N_OBSERVATIONS
    with pytest.raises(ValueError, match=r"blocks first_n/last_n for OECD\.SDD\.TPS"):
        client.data(flow, "all", last_n=1)
    assert fake.calls == []
    assert len(RESTRICTED_N_OBSERVATIONS) == 12


def test_mixed_frequencies_units_and_codes(client: OECD) -> None:
    """Quarters and years; a quoted label with a comma; NA is a code."""
    frame = client.data(CLI, "USA.Q+A.LI...AA...H")
    assert frame["key"].tolist() == [
        "NA.A.LI.PC._Z.AA.IX._Z.H",
        "USA.Q.LI.USD._Z.AA.IX._Z.H",
        "USA.Q.LI.USD._Z.AA.IX._Z.H",
    ]
    assert frame["date"].tolist() == [
        pd.Timestamp("2025-01-01"),
        pd.Timestamp("2026-01-01"),
        pd.Timestamp("2026-04-01"),
    ]
    assert frame["obs_status_label"].iloc[2] == "Estimated value, provisional"
    assert np.isnan(frame["obs_value"].iloc[0])
    tidy = client.data(CLI, "USA.Q+A.LI...AA...H", tidy=True)
    assert tidy.columns.tolist() == [
        "date",
        *[d.lower() for d in _DIMS],
        "value",
        "unit",
    ]
    assert tidy["unit"].tolist() == ["PC x 10^5", "USD millions", "USD millions"]
    assert tidy["ref_area"].tolist()[0] == "NA"


def test_wide_and_tidy(client: OECD) -> None:
    """Wide: one column per key; tidy: the shared long shape."""
    wide = client.data(CLI, CLI_KEY, wide=True)
    assert wide.columns.tolist() == [
        "date",
        "DEU.M.LI.IX._Z.AA.IX._Z.H",
        "USA.M.LI.IX._Z.AA.IX._Z.H",
    ]
    assert len(wide) == 5
    tidy = client.data(CLI, CLI_KEY, tidy=True)
    assert set(tidy["unit"]) == {"IX"}
    assert tidy["ref_area"].tolist()[:5] == ["DEU"] * 5
    assert str(tidy["ref_area"].dtype) == "string"


def test_unit_label() -> None:
    """UNIT_MEASURE with UNIT_MULT folded in."""
    assert core._unit_label("USD", "0") == "USD"
    assert core._unit_label("USD", float("nan")) == "USD"
    assert core._unit_label("USD", "9") == "USD billions"
    assert core._unit_label(None, "6") is pd.NA
    assert core._unit_label(pd.NA, "6") is pd.NA


def test_tidy_without_unit_columns() -> None:
    """A frame without unit columns gets an empty unit."""
    frame = pd.DataFrame(
        {"key": ["A"], "ref_area": ["A"], "time_period": ["2024"],
         "date": [pd.Timestamp("2024-01-01")], "obs_value": [1.0]}
    )  # fmt: skip
    tidy = core._to_tidy(frame)
    assert tidy["unit"].isna().all()
    assert core._dimension_columns(pd.DataFrame()) == []


def test_csv_header_errors() -> None:
    """A body that is not SDMX-CSV is an error; an empty one is empty."""
    with pytest.raises(OECDError, match="not SDMX-CSV"):
        core._typed("a,b\n1,2\n")
    assert core._typed("")[0].empty
    header_only = _load("cli_monthly.csv").splitlines()[0] + "\n"
    frame, dims = core._typed(header_only)
    assert frame.empty
    assert dims == [d.lower() for d in _DIMS]


def test_polars_output(client: OECD) -> None:
    """as_polars returns a polars frame."""
    frame = client.data(CLI, CLI_KEY, tidy=True, as_polars=True)
    assert isinstance(frame, pl.DataFrame)
    assert frame.height == 10


def test_polars_missing_gives_hint(
    client: OECD, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Without polars, the error names the extra."""
    real_import = builtins.__import__

    def fake_import(name: str, *args: Any, **kwargs: Any) -> Any:
        if name == "polars":
            raise ImportError(name)
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", fake_import)
    with pytest.raises(ImportError, match=r"pyoecd-client\[polars\]"):
        client.data(CLI, CLI_KEY, as_polars=True)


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


def _session_client(session: FakeSession, **kwargs: Any) -> OECD:
    """Build a client on a fake session (the throttle's sleeps are recorded)."""
    return OECD(session=cast("requests.Session", session), **kwargs)


def test_request_decodes_utf8_and_never_caches() -> None:
    """Answers are decoded as UTF-8 (BOM dropped); a repeat goes out again."""
    body = "﻿STRUCTURE,X\nDATAFLOW,Türkiye\n"
    session = FakeSession(FakeResponse(200, body), FakeResponse(200, body))
    oecd = _session_client(session)
    params = [("format", "csvfile")]
    assert oecd._request("data/X/all", params) == body[1:]
    call = session.calls[0]
    assert call["url"] == f"{BASE_URL}/data/X/all"
    assert call["params"] == params
    assert call["timeout"] == pytest.approx(120.0)
    assert "Türkiye" in oecd._request("data/X/all", params)
    assert len(session.calls) == 2


def test_no_records_is_empty() -> None:
    """A 404 NoRecordsFound is empty with missing_ok, an error without."""
    nothing = _load("no_records.txt")
    session = FakeSession(FakeResponse(404, nothing), FakeResponse(404, nothing))
    oecd = _session_client(session)
    assert not oecd._request("data/X/Y", missing_ok=True)
    with pytest.raises(OECDError, match=r"HTTP 404\) for data/X/Y: NoRecordsFound$"):
        oecd._request("data/X/Y")


def test_http_errors_are_short() -> None:
    """Error answers become one short line, with advice where it helps."""
    session = FakeSession(
        FakeResponse(404, _load("no_dataflow.txt")),
        FakeResponse(403, _load("not_enough_keys.txt")),
        FakeResponse(429, "Too Many Requests"),
        FakeResponse(413, "Request Entity Too Large"),
        FakeResponse(500, ""),
    )
    oecd = _session_client(session, max_retries=0)
    with pytest.raises(OECDError, match="Could not find Dataflow"):
        oecd._request("data/X,Y,/all", missing_ok=True)
    with pytest.raises(OECDError, match=r"HTTP 403.*expecting 9 got 3$"):
        oecd._request("data/X,Y,/USA.M.LI")
    with pytest.raises(OECDError, match="allows 60 downloads an hour"):
        oecd._request("data/X,Y,/all")
    with pytest.raises(OECDError, match="restricted parameter"):
        oecd._request("data/X,Y,/all")
    with pytest.raises(OECDError, match=r"HTTP 500\).*Reason"):
        oecd._request("data/X,Y,/all")


@pytest.mark.parametrize(
    "response",
    [
        FakeResponse(403, "<html><title>Just a moment...</title></html>"),
        FakeResponse(
            503, '<script src="https://challenges.cloudflare.com/x.js"></script>'
        ),
        FakeResponse(200, "<html></html>", {"cf-mitigated": "challenge"}),
    ],
)
def test_bot_challenge_is_a_clear_error(response: FakeResponse) -> None:
    """A bot challenge is raised at once, never retried or passed."""
    session = FakeSession(response)
    oecd = _session_client(session, max_retries=0)
    with pytest.raises(BotChallengeError, match="does not try to pass it"):
        oecd._request("data/X/Y")
    assert len(session.calls) == 1


def test_a_plain_403_is_not_a_challenge() -> None:
    """The service's own 403 (wrong number of key values) is a normal error."""
    resp = FakeResponse(403, _load("not_enough_keys.txt"))
    assert not core._is_challenge(cast("requests.Response", resp))


def test_server_errors_are_retried_but_429_is_not(sleeps: list[float]) -> None:
    """A 503 is retried (each attempt throttled); a 429 is raised at once."""
    session = FakeSession(FakeResponse(503, "busy"), FakeResponse(200, "ok"))
    assert _session_client(session, max_retries=2)._request("data/X/Y") == "ok"
    assert len(session.calls) == 2
    limited = FakeSession(FakeResponse(429, "slow down"), FakeResponse(200, "ok"))
    with pytest.raises(OECDError, match="HTTP 429"):
        _session_client(limited, max_retries=2)._request("data/X/Y")
    assert len(limited.calls) == 1


def test_rate_limit_default_and_ceiling() -> None:
    """60 an hour by default; slower is kept, faster raises."""
    assert RATE_LIMIT.per_hour == 60
    assert RATE_LIMIT.interval == pytest.approx(60.0)
    assert "Api-best-practices" in RATE_LIMIT.source
    assert OECD()._throttle.interval == pytest.approx(60.0)
    assert OECD(requests_per_second=1 / 120)._throttle.interval == pytest.approx(120.0)
    with pytest.raises(RateLimitError, match="exceeds the provider's limit"):
        OECD(requests_per_second=1.0)


@pytest.mark.parametrize("rate", [None, 0])
def test_rate_limit_cannot_be_disabled(rate: float | None) -> None:
    """``None`` and ``0`` mean the limit's rate, not "no throttle"."""
    assert OECD(requests_per_second=rate)._throttle.interval == pytest.approx(60.0)


def test_every_request_waits_on_shared_throttle(sleeps: list[float]) -> None:
    """Every request, structure or data, waits; clients share one budget."""
    first = FakeSession(FakeResponse(200, "a"))
    second = FakeSession(FakeResponse(200, "b"), FakeResponse(200, "c"))
    assert _session_client(first)._request("dataflow/all") == "a"
    assert not sleeps  # the first request never waits
    other = _session_client(second)
    assert other._request("contentconstraint/all/CR_A_X/latest") == "b"
    assert other._request("data/X/all") == "c"
    assert len(sleeps) == 2
    assert all(s == pytest.approx(60.0, abs=1.0) for s in sleeps)


def test_default_session() -> None:
    """The default client sends the package User-Agent and names itself."""
    oecd = OECD()
    assert "pyoecd-client" in str(oecd.session.headers["User-Agent"])
    assert repr(oecd) == "OECD(timeout=120.0)"


# --------------------------------------------------------------------------- #
# Writers and incremental updates
# --------------------------------------------------------------------------- #
def test_writers(client: OECD, tmp_path: Path) -> None:
    """CSV, Excel, Parquet and JSON."""
    assert client.to_csv(tmp_path / "a.csv", CLI, CLI_KEY).exists()
    assert client.to_excel(tmp_path / "a.xlsx", CLI, CLI_KEY, tidy=True).exists()
    assert client.to_parquet(tmp_path / "a.parquet", CLI, CLI_KEY, wide=True).exists()
    path = client.to_json(tmp_path / "a.json", CLI, CLI_KEY, as_polars=True)
    records = json.loads(path.read_text("utf-8"))
    assert records[0]["ref_area"] == "DEU"


def test_new_observations(client: OECD, fake: FakeOecd, tmp_path: Path) -> None:
    """Only new and revised rows come back."""
    prior = client.data(CLI, CLI_KEY)
    assert client.new_observations(prior, CLI, CLI_KEY).empty
    fake.revised = True
    new = client.new_observations(prior, CLI, CLI_KEY)
    assert sorted(new["time_period"]) == ["2026-10", "2026-11"]
    only_new = client.new_observations(prior, CLI, CLI_KEY, include_revisions=False)
    assert only_new["time_period"].tolist() == ["2026-11"]
    tidy = client.new_observations(tmp_path / "none.csv", CLI, CLI_KEY, tidy=True)
    assert len(tidy) == 11
    assert client.new_observations(prior, CLI, "XXX.M.LI...AA...H").empty
    with pytest.raises(ValueError, match="no 'value' column"):
        client.new_observations(prior, CLI, CLI_KEY, tidy=True)


def test_update_csv_lookback(client: OECD, fake: FakeOecd, tmp_path: Path) -> None:
    """Create, then re-fetch a look-back window and upsert."""
    path = tmp_path / "cli.csv"
    first = client.update_csv(path, CLI, CLI_KEY, start="2026-01")
    assert len(first) == 10
    assert fake.data_calls()[-1][1]["startPeriod"] == "2026-01"
    assert client.update_csv(path, CLI, CLI_KEY).empty  # nothing changed
    # The earliest last stored date is 2026-10-01; 730 days before it.
    assert fake.data_calls()[-1][1]["startPeriod"] == "2024-10-01"
    fake.revised = True
    changed = client.update_csv(path, CLI, CLI_KEY, lookback_days=30)
    assert fake.data_calls()[-1][1]["startPeriod"] == "2026-09-01"
    assert sorted(changed["time_period"]) == ["2026-10", "2026-11"]
    stored = pd.read_csv(path, dtype=str)
    assert len(stored) == 11
    revised = stored[
        stored["key"].str.startswith("DEU") & stored["time_period"].eq("2026-10")
    ]
    assert revised["obs_value"].tolist() == ["101.2"]


def test_update_csv_tidy_and_errors(client: OECD, tmp_path: Path) -> None:
    """Tidy extracts; shape mismatches; empty answers; bad look-backs."""
    path = tmp_path / "tidy.csv"
    assert len(client.update_csv(path, CLI, CLI_KEY, tidy=True)) == 10
    assert client.update_csv(path, CLI, CLI_KEY, tidy=True).empty
    with pytest.raises(ValueError, match="no 'obs_value' column; is it a long extract"):
        client.update_csv(path, CLI, CLI_KEY)
    with pytest.raises(ValueError, match="not wide=True"):
        client.update_csv(path, CLI, CLI_KEY, wide=True)
    with pytest.raises(TypeError, match="whole number of days"):
        client.update_csv(path, CLI, CLI_KEY, tidy=True, lookback_days=cast("int", 1.5))
    with pytest.raises(ValueError, match="zero or more"):
        client.update_csv(path, CLI, CLI_KEY, tidy=True, lookback_days=-1)
    empty = tmp_path / "empty.csv"
    assert client.update_csv(empty, CLI, "XXX.M.LI...AA...H").empty
    assert not empty.exists()
    assert client.update_csv(path, CLI, "XXX.M.LI...AA...H", tidy=True).empty


def test_lookback_start_without_dates(tmp_path: Path) -> None:
    """A stored file without dates gives no start."""
    path = tmp_path / "x.csv"
    path.write_text("date,ref_area,value,unit\n,USA,1,IX\n", "utf-8")
    assert core._lookback_start(path, 10, tidy=True) is None


# --------------------------------------------------------------------------- #
# Command line
# --------------------------------------------------------------------------- #
@pytest.fixture
def cli(client: OECD, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Any:
    """The CLI class, building the fake-backed client, run from ``tmp_path``."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(core, "OECD", lambda: client)
    return core._Cli


def test_cli_browsing(cli: Any) -> None:
    """Dataflows, dimensions, codes, keys and availability."""
    assert "Composite leading indicators" in fire.Fire(cli, command=["dataflows"])
    assert "DF_CLI" in fire.Fire(cli, command=["dataflows", "--search", "leading"])
    assert "CL_AREA" in fire.Fire(cli, command=["dimensions", CLI])
    assert "United States" in fire.Fire(
        cli, command=["codes", CLI, "ref_area", "--search", "united"]
    )
    assert "France" not in fire.Fire(
        cli, command=["codes", CLI, "ref_area", "--search", "euro"]
    )
    assert "Euro area" in fire.Fire(
        cli, command=["codes", CLI, "ref_area", "--search", "euro", "--all-codes"]
    )
    key = fire.Fire(
        cli, command=["build-key", CLI, "--dims", "ref_area=USA+DEU;freq=M"]
    )
    assert key == "USA+DEU.M......."
    text = fire.Fire(cli, command=["availability", CLI])
    assert "last updated  2026-11-09T11:29:45+00:00" in text
    assert "observations  240988" in text
    assert "periods       1947-01-01 to 2026-11-30" in text
    assert "REF_AREA      57 codes" in text
    assert fire.Fire(cli, command=["last-updated", CLI]) == "2026-11-09T11:29:45+00:00"


def test_cli_availability_text_without_values() -> None:
    """Missing fields print as dashes; long code lists are cut."""
    avail = core.Availability(
        flow="A,B", updated=None, observations=None, start=None, end=None,
        codes={"X": tuple(f"C{i}" for i in range(15))},
    )  # fmt: skip
    text = core._availability_text(avail)
    assert "last updated  -" in text
    assert "periods       - to -" in text
    assert text.endswith("C11 ...")


def test_cli_last_updated_unknown(cli: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """A constraint without validFrom prints 'unknown'."""
    text = _load("constraint_cli.xml").replace('validFrom="2026-11-09T11:29:45Z"', "")
    monkeypatch.setattr(OECD, "_request", lambda *a, **k: text)
    monkeypatch.setattr(core, "OECD", OECD)
    assert fire.Fire(core._Cli, command=["last-updated", CLI]) == "unknown"


def test_cli_data(cli: Any, tmp_path: Path, fake: FakeOecd) -> None:
    """Data in each shape, printed or written."""
    text = fire.Fire(cli, command=["data", CLI, CLI_KEY, "--start", "2026-06"])
    assert "obs_value" in text
    assert "ref_area_label" not in text  # only the main columns are printed
    assert fake.data_calls()[-1][1]["startPeriod"] == "2026-06"
    assert "IX" in fire.Fire(cli, command=["data", CLI, CLI_KEY, "--tidy"])
    wide = fire.Fire(cli, command=["data", CLI, CLI_KEY, "--wide"])
    assert "USA.M.LI.IX._Z.AA.IX._Z.H" in wide
    fire.Fire(
        cli,
        command=["data", CLI, "--dims", "ref_area=USA+DEU;freq=M;measure=LI;adjustment=AA;methodology=H",
                 "--last-n", "1", "--no-labels"],
    )  # fmt: skip
    assert fake.data_calls()[-1] == (
        f"data/{CLI},/{CLI_KEY}",
        {"format": "csvfile", "lastNObservations": "1"},
    )
    status = fire.Fire(cli, command=["data", CLI, CLI_KEY, "--out", "cli.csv"])
    assert status.endswith(f"-> {Path('outputs') / 'cli.csv'}")
    assert len(pd.read_csv(tmp_path / "outputs" / "cli.csv")) == 10
    assert fire.Fire(cli, command=["data", CLI, "XXX.M.LI...AA...H"]) == (
        "No observations."
    )


def test_cli_update_csv(cli: Any, fake: FakeOecd) -> None:
    """update-csv creates, then reports nothing new."""
    command = ["update-csv", "cli.csv", CLI, CLI_KEY, "--start", "2026-01", "--tidy"]
    assert fire.Fire(cli, command=command) == (
        f"Wrote 10 new/revised rows -> {Path('outputs') / 'cli.csv'}"
    )
    again = ["update-csv", "cli.csv", CLI, CLI_KEY, "--lookback-days", "31", "--tidy"]
    assert fire.Fire(cli, command=again).startswith("Wrote 0 new/revised rows")
    assert fake.data_calls()[-1][1] == {
        "format": "csvfilewithlabels",
        "startPeriod": "2026-08-31",
    }


def test_dims_parsing() -> None:
    """The --dims argument."""
    assert core._dims(None) is None
    assert core._dims("REF_AREA=USA+DEU; measure = LI;;") == {
        "REF_AREA": "USA+DEU",
        "measure": "LI",
    }
    with pytest.raises(ValueError, match="DIMENSION=CODE pairs"):
        core._dims("REF_AREA")


def test_main_turns_errors_into_exit_code(
    cli: Any, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """An expected error prints one line and exits 1."""
    monkeypatch.setattr(
        sys, "argv", ["pyoecd-client", "data", CLI, CLI_KEY, "--start", "June"]
    )
    with pytest.raises(SystemExit) as excinfo:
        core.main()
    assert excinfo.value.code == 1
    assert "Error: start='June' is not a period" in capsys.readouterr().err


def test_main_runs_and_logs_to_file(
    cli: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The log file collects the fetch summary."""
    monkeypatch.setattr(
        sys,
        "argv",
        ["x", "data", CLI, CLI_KEY, "--log-file", "run.log", "--log-level", "info"],
    )
    core.main()
    log = (tmp_path / "outputs" / "run.log").read_text("utf-8")
    assert f"DSD_STES@DF_CLI/{CLI_KEY}: fetched 10 rows" in log


def test_main_columns() -> None:
    """The printed columns of the long shape."""
    frame = pd.DataFrame(
        columns=["key", "ref_area", "time_period", "date", "obs_value", "unit_mult"]
    )
    assert core._main_columns(frame) == ["key", "time_period", "obs_value", "unit_mult"]


# --------------------------------------------------------------------------- #
# Packaging
# --------------------------------------------------------------------------- #
def test_version_matches_citation() -> None:
    """The version in pyproject.toml, CITATION.cff and the README agree."""
    root = Path(__file__).resolve().parents[1]
    pyproject = (root / "pyproject.toml").read_text("utf-8")
    citation = (root / "CITATION.cff").read_text("utf-8")
    readme = (root / "README.md").read_text("utf-8")
    version = pyproject.split('version = "', 1)[1].split('"', 1)[0]
    assert f'version: "{version}"' in citation
    assert f"(v{version})" in readme


# --------------------------------------------------------------------------- #
# Live smoke test (opt in with -m live)
# --------------------------------------------------------------------------- #
@pytest.mark.live
def test_live_leading_indicator() -> None:
    """Live: availability, then two months of the US and German CLI (2 requests)."""
    oecd = OECD()
    stamp = oecd.last_updated(CLI)
    assert stamp is not None
    assert stamp.tzinfo is not None
    frame = oecd.data(CLI, CLI_KEY, start="2024-01", end="2024-02", tidy=True)
    assert frame["ref_area"].tolist() == ["DEU", "DEU", "USA", "USA"]
    assert (
        frame["date"].tolist()
        == [
            pd.Timestamp("2024-01-01"),
            pd.Timestamp("2024-02-01"),
        ]
        * 2
    )
    assert set(frame["unit"]) == {"IX"}
