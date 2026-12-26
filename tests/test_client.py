"""This module tests pyoecd.client; the network is faked throughout."""

from __future__ import annotations  # For postponed evaluation of annotations

import builtins  # For hiding polars from imports
import datetime as dt  # For a day as the end
import json  # For reading back JSON records
from pathlib import Path  # For the temporary output paths
from typing import Any, cast  # For loose types and casts to API types

import numpy as np  # For numpy counts and NaN checks
import pandas as pd  # For the expected timestamps
import polars as pl  # For checking the polars result
import pytest  # For fixtures, raises checks and parametrisation
import requests  # For the response type and transport errors
from wrapkit.incremental import SchemaChangeError  # For the column-change error
from wrapkit.testing import FakeResponse as WrapkitResponse  # For a wrapkit fake answer
from wrapkit.testing import FakeSession as WrapkitSession  # For a caller's own session

from fakes import (
    CLI,  # For the leading indicators dataflow id
    CLI_KEY,  # For its series key
    DIMS,  # For its dimension ids
    FakeFlow,  # For a dataflow that applies the query
    FakeOecd,  # For the fake service
    FakeResponse,  # For queued fake answers
    FakeSession,  # For a session answering from a queue
    flow_client,  # For a client on such a dataflow
    load_fixture,  # For editing the fixture messages
    session_client,  # For a client on a fake session
)
from pyoecd import (
    BASE_URL,  # For the expected request URL
    OECD,  # For the client under test
    RATE_LIMIT,  # For checking the published limit
    RESTRICTED_N_OBSERVATIONS,  # For the restricted dataflows
    BotChallengeError,  # For the bot challenge error
    OECDError,  # For the service errors expected
    RateLimitError,  # For the too-fast throttle error
    structure,  # For the code check helper
)
from pyoecd import client as client_module  # For the bot challenge test


def test_dataflows(client: OECD, fake: FakeOecd) -> None:
    """This function checks that the stubbed dataflow list is searchable and fetched once."""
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
    """This function checks that dimensions come in key order, with concept names and code counts."""
    dims = client.dimensions("DSD_STES@DF_CLI")
    assert dims["dimension"].tolist() == DIMS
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
    """This function checks that the DSD's code list version is the one used (CL_MEASURE 1.1, not 1.0)."""
    spec = client._structure(CLI)
    measure = spec.dimensions[2]
    assert measure.codelist == ("OECD.SDD.STES", "CL_MEASURE", "1.1")
    assert ("OECD.SDD.STES", "CL_MEASURE", "1.0") in spec.codelists
    assert spec.name == "Composite leading indicators"


def test_codes(client: OECD) -> None:
    """This function checks that codes with data come by default, every code on request, and attributes too."""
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
    """This function checks that codes are checked against the code lists, with a hint for case."""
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
    structure._check_codes(no_list, "XXX........")


# --------------------------------------------------------------------------- #
# Availability
# --------------------------------------------------------------------------- #
def test_availability(client: OECD, fake: FakeOecd) -> None:
    """This function checks that the actual content constraint gives the update time, count, range and codes."""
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
    """This function checks that no actual constraint is an error and a structure without one has no counts."""
    text = load_fixture("constraint_cli.xml").replace('type="Actual"', 'type="Allowed"')
    monkeypatch.setattr(OECD, "_request", lambda *a, **k: text)
    with pytest.raises(OECDError, match="no availability"):
        OECD().availability(CLI)
    structure = load_fixture("structure_cli.xml").replace(
        'type="Actual"', 'type="Allowed"'
    )
    monkeypatch.setattr(OECD, "_request", lambda *a, **k: structure)
    oecd = OECD()
    assert oecd.dimensions(CLI)["with_data"].isna().all()
    assert len(oecd.codes(CLI, "ref_area")) == 5  # every code without availability


# --------------------------------------------------------------------------- #
# Data
# --------------------------------------------------------------------------- #
def test_data_long_frame(client: OECD, fake: FakeOecd) -> None:
    """This function checks that the long frame has the key, codes and labels, period, date, value and attributes."""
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
    """This function checks that labels=False asks for csvfile (SDMX-CSV 1.0) and has no label columns."""
    frame = client.data(CLI, CLI_KEY, labels=False)
    assert not any(c.endswith("_label") for c in frame.columns)
    assert list(frame.columns[:3]) == ["key", "ref_area", "freq"]
    assert frame["obs_value"].iloc[0] == pytest.approx(100.5961)
    assert fake.data_calls()[0][1] == {"format": "csvfile"}


def test_data_bare_id_and_mapping(client: OECD, fake: FakeOecd) -> None:
    """This function checks that a bare id or a mapping fetches the structure once, then the data."""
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
    """This function checks that a pinned version goes into the path and counts become parameters."""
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
    """This function checks that no key asks for 'all' and nothing matching is an empty frame."""
    assert client.data(CLI).empty
    assert fake.data_calls()[-1][0] == f"data/{CLI},/all"
    assert client.data(CLI, "XXX.M.LI...AA...H", tidy=True).empty
    assert client.data(CLI, "XXX.M.LI...AA...H", wide=True).columns.tolist() == ["date"]


def test_data_argument_errors(client: OECD) -> None:
    """This function checks that bad bounds, counts and shapes are refused before any request."""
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
    """This function checks that first_n/last_n on a dataflow the OECD restricts never reach the service."""
    flow = "OECD.SDD.TPS,DSD_BATIS@DF_BATIS"
    assert flow in RESTRICTED_N_OBSERVATIONS
    with pytest.raises(ValueError, match=r"blocks first_n/last_n for OECD\.SDD\.TPS"):
        client.data(flow, "all", last_n=1)
    assert fake.calls == []
    assert len(RESTRICTED_N_OBSERVATIONS) == 12


def test_mixed_frequencies_units_and_codes(client: OECD) -> None:
    """This function checks that quarters and years, a quoted label with a comma and NA as a code are read."""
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
        *[d.lower() for d in DIMS],
        "value",
        "unit",
    ]
    assert tidy["unit"].tolist() == ["PC x 10^5", "USD millions", "USD millions"]
    assert tidy["ref_area"].tolist()[0] == "NA"


def test_wide_and_tidy(client: OECD) -> None:
    """This function checks that wide gives one column per key and tidy the shared long shape."""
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


def test_polars_output(client: OECD) -> None:
    """This function checks that as_polars returns a polars frame."""
    frame = client.data(CLI, CLI_KEY, tidy=True, as_polars=True)
    assert isinstance(frame, pl.DataFrame)
    assert frame.height == 10


def test_polars_missing_gives_hint(
    client: OECD, monkeypatch: pytest.MonkeyPatch
) -> None:
    """This function checks that without polars the error names the extra."""
    real_import = builtins.__import__

    def fake_import(name: str, *args: Any, **kwargs: Any) -> Any:
        if name == "polars":
            raise ImportError(name)
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", fake_import)
    with pytest.raises(ImportError, match=r"pyoecd-client\[polars\]"):
        client.data(CLI, CLI_KEY, as_polars=True)


def test_request_decodes_utf8_and_never_caches() -> None:
    """This function checks that answers are decoded as UTF-8 (BOM dropped) and a repeat goes out again."""
    body = "﻿STRUCTURE,X\nDATAFLOW,Türkiye\n"
    session = FakeSession(FakeResponse(200, body), FakeResponse(200, body))
    oecd = session_client(session)
    params = [("format", "csvfile")]
    assert oecd._request("data/X/all", params) == body[1:]
    call = session.calls[0]
    assert call["url"] == f"{BASE_URL}/data/X/all"
    assert call["params"] == params
    assert call["timeout"] == pytest.approx(120.0)
    assert "Türkiye" in oecd._request("data/X/all", params)
    assert len(session.calls) == 2


def test_no_records_is_empty() -> None:
    """This function checks that a 404 NoRecordsFound is empty with missing_ok, an error without."""
    nothing = load_fixture("no_records.txt")
    session = FakeSession(FakeResponse(404, nothing), FakeResponse(404, nothing))
    oecd = session_client(session)
    assert not oecd._request("data/X/Y", missing_ok=True)
    with pytest.raises(OECDError, match=r"HTTP 404\) for data/X/Y: NoRecordsFound$"):
        oecd._request("data/X/Y")


def test_http_errors_are_short() -> None:
    """This function checks that error answers become one short line, with advice where it helps."""
    session = FakeSession(
        FakeResponse(404, load_fixture("no_dataflow.txt")),
        FakeResponse(403, load_fixture("not_enough_keys.txt")),
        FakeResponse(429, "Too Many Requests"),
        FakeResponse(413, "Request Entity Too Large"),
        FakeResponse(500, ""),
    )
    oecd = session_client(session, max_retries=0)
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
    """This function checks that a bot challenge is raised at once, never retried or passed."""
    session = FakeSession(response)
    oecd = session_client(session, max_retries=0)
    with pytest.raises(BotChallengeError, match="does not try to pass it"):
        oecd._request("data/X/Y")
    assert len(session.calls) == 1


def test_a_plain_403_is_not_a_challenge() -> None:
    """This function checks that the service's own 403 (wrong number of key values) is a normal error."""
    resp = FakeResponse(403, load_fixture("not_enough_keys.txt"))
    assert not client_module._is_challenge(cast("requests.Response", resp))


def test_server_errors_are_retried_but_429_is_not(sleeps: list[float]) -> None:
    """This function checks that a 503 is retried (each attempt throttled) and a 429 is raised at once."""
    session = FakeSession(FakeResponse(503, "busy"), FakeResponse(200, "ok"))
    assert session_client(session, max_retries=2)._request("data/X/Y") == "ok"
    assert len(session.calls) == 2
    limited = FakeSession(FakeResponse(429, "slow down"), FakeResponse(200, "ok"))
    with pytest.raises(OECDError, match="HTTP 429"):
        session_client(limited, max_retries=2)._request("data/X/Y")
    assert len(limited.calls) == 1


def test_rate_limit_default_and_ceiling() -> None:
    """This function checks that the default is 60 an hour, a slower rate is kept and a faster one raises."""
    assert RATE_LIMIT.per_hour == 60
    assert RATE_LIMIT.interval == pytest.approx(60.0)
    assert "Api-best-practices" in RATE_LIMIT.source
    assert OECD()._throttle.interval == pytest.approx(60.0)
    assert OECD(requests_per_second=1 / 120)._throttle.interval == pytest.approx(120.0)
    with pytest.raises(RateLimitError, match="exceeds the provider's limit"):
        OECD(requests_per_second=1.0)


@pytest.mark.parametrize("rate", [None, 0])
def test_rate_limit_cannot_be_disabled(rate: float | None) -> None:
    """This function checks that ``None`` and ``0`` mean the limit's rate, not "no throttle"."""
    assert OECD(requests_per_second=rate)._throttle.interval == pytest.approx(60.0)


def test_every_request_waits_on_shared_throttle(sleeps: list[float]) -> None:
    """This function checks that every request, structure or data, waits and clients share one budget."""
    first = FakeSession(FakeResponse(200, "a"))
    second = FakeSession(FakeResponse(200, "b"), FakeResponse(200, "c"))
    assert session_client(first)._request("dataflow/all") == "a"
    assert not sleeps  # the first request never waits
    other = session_client(second)
    assert other._request("contentconstraint/all/CR_A_X/latest") == "b"
    assert other._request("data/X/all") == "c"
    assert len(sleeps) == 2
    assert all(s == pytest.approx(60.0, abs=1.0) for s in sleeps)


def test_default_session() -> None:
    """This function checks that the default client sends the package User-Agent and names itself."""
    oecd = OECD()
    assert "pyoecd-client" in str(oecd.session.headers["User-Agent"])
    assert repr(oecd) == "OECD(timeout=120.0)"
    assert repr(OECD(timeout=5)) == "OECD(timeout=5)"


def test_callers_session_keeps_its_user_agent() -> None:
    """This function checks that a caller's own User-Agent is kept and requests' stock one is replaced."""
    custom = WrapkitSession(WrapkitResponse(text="a"))
    custom.headers["User-Agent"] = "custom/1.0"
    OECD(session=custom)._request("dataflow/all")
    assert "headers" not in custom.calls[0][2]
    stock = WrapkitSession(WrapkitResponse(text="b"))
    OECD(session=stock)._request("dataflow/all")
    assert "pyoecd-client" in stock.calls[0][2]["headers"]["User-Agent"]


def test_close_and_context_manager(monkeypatch: pytest.MonkeyPatch) -> None:
    """This function checks that the client closes a session it made, never a caller's."""
    closed: list[bool] = []
    with OECD() as oecd:
        monkeypatch.setattr(oecd.session, "close", lambda: closed.append(True))
    assert closed
    theirs = WrapkitSession()
    with OECD(session=theirs):
        pass
    assert not theirs.closed


def test_transport_error_is_raised_as_its_type() -> None:
    """This function checks that a dropped connection, once retries are spent, keeps its requests type."""
    session = WrapkitSession(requests.ConnectionError("down"))
    with pytest.raises(requests.ConnectionError, match="down"):
        OECD(session=session, max_retries=0)._request("data/X/Y")


# --------------------------------------------------------------------------- #
# Writers and incremental updates
# --------------------------------------------------------------------------- #
def test_writers(client: OECD, tmp_path: Path) -> None:
    """This function checks that the CSV, Excel, Parquet and JSON writers work."""
    assert client.to_csv(tmp_path / "a.csv", CLI, CLI_KEY).exists()
    assert client.to_excel(tmp_path / "a.xlsx", CLI, CLI_KEY, tidy=True).exists()
    assert client.to_parquet(tmp_path / "a.parquet", CLI, CLI_KEY, wide=True).exists()
    path = client.to_json(tmp_path / "a.json", CLI, CLI_KEY, as_polars=True)
    records = json.loads(path.read_text("utf-8"))
    assert records[0]["ref_area"] == "DEU"


def test_new_observations(client: OECD, fake: FakeOecd, tmp_path: Path) -> None:
    """This function checks that only new and revised rows come back."""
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
    """This function checks that update_csv creates the file, then re-fetches a look-back window and upserts."""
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


def test_update_csv_refuses_other_columns(client: OECD, tmp_path: Path) -> None:
    """This function checks that switching the labels off on a labelled extract raises instead of mixing rows."""
    path = tmp_path / "cli.csv"
    client.update_csv(path, CLI, CLI_KEY)
    written = path.read_bytes()
    with pytest.raises(SchemaChangeError):
        client.update_csv(path, CLI, CLI_KEY, labels=False)
    assert path.read_bytes() == written


def test_update_csv_tidy_and_errors(client: OECD, tmp_path: Path) -> None:
    """This function checks that update_csv handles tidy extracts, shape mismatches, empty answers and bad look-backs."""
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


# --------------------------------------------------------------------------- #
# Text values and dataflows without a time dimension
# --------------------------------------------------------------------------- #
_POLICY = "OECD.X,DSD_POLICY@DF_POLICY"
_POLICY_COLUMNS = "REF_AREA,FIELD,TIME_PERIOD,OBS_VALUE,OBS_STATUS"
_POLICY_ROWS = [
    "PRT,TEMP,2023,no,A",
    "PRT,TEMP,2024,no,A",
    "PRT,CODE,2023,0202,A",
    "PRT,CODE,2024,0203,A",
]


def test_text_values_are_reported(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """This function checks that values which are not numbers are kept and announced by a warning."""
    client = flow_client(monkeypatch, FakeFlow(_POLICY_COLUMNS, _POLICY_ROWS))
    frame = client.data(_POLICY)
    assert frame["obs_value_text"].tolist() == ["0202", "0203", "no", "no"]
    assert "2 of 4 values are not numbers" in caplog.text
    assert "obs_value_text" in caplog.text
    polars = client.data(_POLICY, tidy=True, as_polars=True)
    assert polars["value_text"].to_list() == ["0202", "0203", "no", "no"]
    caplog.clear()
    assert "obs_value_text" not in client.data(_POLICY, ".CODE").columns
    assert not caplog.records


@pytest.mark.parametrize("tidy", [False, True])
def test_update_csv_keeps_text_values(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, *, tidy: bool
) -> None:
    """This function checks that a changed text is a revision and that the text column outlives an answer of numbers."""
    flow = FakeFlow(_POLICY_COLUMNS, _POLICY_ROWS)
    client = flow_client(monkeypatch, flow)
    path = tmp_path / "policy.csv"
    column = "value_text" if tidy else "obs_value_text"
    assert len(client.update_csv(path, _POLICY, tidy=tidy)) == 4
    assert client.update_csv(path, _POLICY, tidy=tidy).empty
    prior = client.data(_POLICY, tidy=tidy)
    flow.rows = [*_POLICY_ROWS[:1], "PRT,TEMP,2024,yes,A", *_POLICY_ROWS[2:]]
    assert client.new_observations(prior, _POLICY, tidy=tidy)[column].tolist() == [
        "yes"
    ]
    changed = client.update_csv(path, _POLICY, tidy=tidy)
    assert changed[column].tolist() == ["yes"]
    # Only numbers in the answer: the column is still there, codes as published.
    flow.rows = ["PRT,CODE,2024,0204,A"]
    assert client.new_observations(path, _POLICY, tidy=tidy)[column].tolist() == [
        "0204"
    ]
    client.update_csv(path, _POLICY, tidy=tidy)
    assert pd.read_csv(path, dtype=str)[column].tolist() == [
        "0202",
        "0204",
        "no",
        "yes",
    ]


@pytest.mark.parametrize("tidy", [False, True])
def test_a_file_without_its_text_values_is_refused(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, *, tidy: bool
) -> None:
    """This function checks that a file stored without the text of its values is not updated half-way."""
    flow = FakeFlow(_POLICY_COLUMNS, _POLICY_ROWS)
    client = flow_client(monkeypatch, flow)
    path = tmp_path / "policy.csv"
    column = "value_text" if tidy else "obs_value_text"
    client.data(_POLICY, tidy=tidy).drop(columns=column).to_csv(path, index=False)
    written = path.read_bytes()
    with pytest.raises(ValueError, match=f"no '{column}' column.*fetch it again"):
        client.update_csv(path, _POLICY, tidy=tidy)
    assert path.read_bytes() == written
    with pytest.raises(ValueError, match=f"no '{column}' column"):
        client.new_observations(path, _POLICY, tidy=tidy)


@pytest.mark.parametrize("tidy", [False, True])
def test_update_csv_without_a_time_dimension(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, *, tidy: bool
) -> None:
    """This function checks that a dataflow without periods is written, revised and extended by series."""
    flow = FakeFlow("REF_AREA,SEX,OBS_VALUE,REF_PERIOD", ["PRT,F,1.5,2024", "PRT,M,2.5,2024"])  # fmt: skip
    client = flow_client(monkeypatch, flow)
    path = tmp_path / "use.csv"
    assert len(client.update_csv(path, _POLICY, tidy=tidy)) == 2
    assert client.update_csv(path, _POLICY, tidy=tidy).empty
    flow.rows = ["PRT,F,1.6,2025", "PRT,M,2.5,2024", "ESP,F,3.5,2025"]
    assert len(client.update_csv(path, _POLICY, tidy=tidy)) == 2
    assert "startPeriod" not in flow.calls[-1][1]
    stored = pd.read_csv(path)
    assert stored["value" if tidy else "obs_value"].tolist() == [3.5, 1.6, 2.5]


# --------------------------------------------------------------------------- #
# What an update reads again
# --------------------------------------------------------------------------- #
_COLUMNS = "REF_AREA,MEASURE,TIME_PERIOD,OBS_VALUE,UNIT_MEASURE,CURRENCY"


def _years(
    area: str, first: int, last: int, factor: float = 1.0, currency: str = "EUR"
) -> list[str]:
    """This function returns made-up annual rows of one area."""
    return [
        f"{area},GDP,{y},{round((1000 + (y - 1990) ** 2) * factor, 4)},XDC,{currency}"
        for y in range(first, last + 1)
    ]


def _values(path: Path, area: str = "PRT", *, tidy: bool = True) -> dict[int, float]:
    """This function returns the stored values of one area by year."""
    stored = pd.read_csv(path, parse_dates=["date"])
    mine = stored[stored["ref_area"].eq(area).to_numpy()]
    column = "value" if tidy else "obs_value"
    return dict(zip(mine["date"].dt.year, mine[column], strict=True))


def test_update_csv_renews_projections(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """This function checks that a new edition of projections replaces the whole old one."""
    flow = FakeFlow(_COLUMNS, _years("PRT", 2015, 2070))
    client = flow_client(monkeypatch, flow)
    path = tmp_path / "projections.csv"
    client.update_csv(path, _POLICY, tidy=True)
    flow.rows = _years("PRT", 2015, 2070, factor=1.01)
    client.update_csv(path, _POLICY, tidy=True)
    edition = client.data(_POLICY, tidy=True)
    assert list(_values(path).values()) == pytest.approx(edition["value"].tolist())
    assert flow.calls[1][1]["startPeriod"] == "2015-01-01"


@pytest.mark.parametrize("tidy", [False, True])
def test_update_csv_completes_a_new_series(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, *, tidy: bool
) -> None:
    """This function checks that a series new to the file is fetched from the file's first date."""
    flow = FakeFlow(_COLUMNS, [*_years("PRT", 1995, 2024), *_years("EA20", 1995, 2024)])
    client = flow_client(monkeypatch, flow)
    path = tmp_path / "accounts.csv"
    client.update_csv(path, _POLICY, tidy=tidy)
    flow.rows = [*_years("PRT", 1995, 2025), *_years("EA", 1990, 2025)]
    changed = client.update_csv(path, _POLICY, tidy=tidy)
    assert list(_values(path, "EA", tidy=tidy)) == list(range(1995, 2026))
    assert len(changed) == 32  # the new area, and one more year of the old one
    assert flow.calls[-1][0] == "EA.GDP"
    assert flow.calls[-1][1]["startPeriod"] == "1995-01-01"
    assert len(flow.calls) == 3
    assert client.update_csv(path, _POLICY, tidy=tidy).empty
    assert len(flow.calls) == 4  # nothing new: one download


def test_an_explicit_start_that_cuts_a_new_series_is_reported(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """This function checks that a chosen start is kept, with a warning that names the series it cuts."""
    flow = FakeFlow(_COLUMNS, _years("PRT", 1995, 2024))
    client = flow_client(monkeypatch, flow)
    path = tmp_path / "accounts.csv"
    client.update_csv(path, _POLICY, tidy=True)
    flow.rows += _years("EA", 1995, 2024)
    new = client.new_observations(path, _POLICY, start="2023", tidy=True)
    assert len(new) == 2
    assert "EA.GDP" in caplog.text
    caplog.clear()
    client.update_csv(path, _POLICY, start="2023", tidy=True)
    assert list(_values(path, "EA")) == [2023, 2024]
    assert len(flow.calls) == 3
    assert "EA.GDP" in caplog.text
    assert "start='1995-01-01'" in caplog.text
    caplog.clear()
    client.update_csv(path, _POLICY, start="1995", tidy=True)
    assert list(_values(path, "EA")) == list(range(1995, 2025))
    assert not caplog.records


@pytest.mark.parametrize("tidy", [False, True])
def test_update_csv_reads_a_converted_series_again(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
    *,
    tidy: bool,
) -> None:
    """This function checks that a series moved to another currency is not stored half in each."""
    old = [*_years("BGR", 2000, 2024, 1.95583, "BGN"), *_years("PRT", 2000, 2024)]
    flow = FakeFlow(_COLUMNS, old)
    client = flow_client(monkeypatch, flow)
    path = tmp_path / "accounts.csv"
    client.update_csv(path, _POLICY, tidy=tidy)
    flow.rows = [*_years("BGR", 2000, 2025), *_years("PRT", 2000, 2025)]
    client.update_csv(path, _POLICY, tidy=tidy)
    euros = client.data(_POLICY, "BGR.")["obs_value"].tolist()
    assert list(_values(path, "BGR", tidy=tidy).values()) == pytest.approx(euros)
    assert flow.calls[2][0] == "BGR.GDP"
    assert "unit or base" in caplog.text
    if not tidy:
        assert set(pd.read_csv(path)["currency"]) == {"EUR"}


def test_a_converted_series_that_lost_its_first_years_is_reported(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """This function checks that rows which only the old unit had are named in a warning."""
    flow = FakeFlow(_COLUMNS, _years("BGR", 2000, 2024, 1.95583, "BGN"))
    client = flow_client(monkeypatch, flow)
    path = tmp_path / "accounts.csv"
    client.update_csv(path, _POLICY)
    flow.rows = _years("BGR", 2005, 2025)
    client.update_csv(path, _POLICY)
    assert "5 stored rows of BGR.GDP" in caplog.text


def test_ordinary_revisions_stay_one_download(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """This function checks that revised values alone do not make update_csv read a series again."""
    rows = _years("PRT", 2000, 2024)
    flow = FakeFlow(_COLUMNS, rows)
    client = flow_client(monkeypatch, flow)
    path = tmp_path / "accounts.csv"
    client.update_csv(path, _POLICY, tidy=True)
    revised = zip((2022, 2023, 2024), (1.002, 0.999, 1.01), strict=True)
    flow.rows = [*rows[:-3], *(r for y, f in revised for r in _years("PRT", y, y, f))]
    assert len(client.update_csv(path, _POLICY, tidy=True)) == 3
    assert len(flow.calls) == 2


def test_a_revision_by_one_factor_costs_one_download(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """This function checks that a revision mistaken for a conversion is stored like any other, after a second download."""
    rows = _years("PRT", 2000, 2024)
    flow = FakeFlow(_COLUMNS, rows)
    client = flow_client(monkeypatch, flow)
    path = tmp_path / "accounts.csv"
    client.update_csv(path, _POLICY, tidy=True)
    flow.rows = [*rows[:-3], *_years("PRT", 2022, 2024, 1.01)]
    changed = client.update_csv(path, _POLICY, tidy=True)
    assert changed["date"].dt.year.tolist() == [2022, 2023, 2024]
    assert len(flow.calls) == 3
    published = client.data(_POLICY)["obs_value"].tolist()
    assert list(_values(path).values()) == pytest.approx(published)
    assert client.update_csv(path, _POLICY, tidy=True).empty
    assert len(flow.calls) == 5  # the check above, then one download


def test_new_observations_takes_dates_with_a_time_zone(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """This function checks that a frame whose dates have a time zone can be compared from a chosen start."""
    client = flow_client(monkeypatch, FakeFlow(_COLUMNS, _years("PRT", 2015, 2024)))
    prior = client.data(_POLICY, end="2023", tidy=True)
    prior["date"] = prior["date"].dt.tz_localize("UTC")
    new = client.new_observations(prior, _POLICY, start="2022", tidy=True)
    assert new["date"].dt.year.tolist() == [2024]


def test_update_csv_reports_withdrawn_series(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """This function checks that a file whose series the query no longer finds is not called up to date."""
    caplog.set_level("INFO", logger="pyoecd")
    flow = FakeFlow(_COLUMNS, [*_years("PRT", 1995, 2024), *_years("EA20", 1995, 2024)])
    client = flow_client(monkeypatch, flow)
    one, both = tmp_path / "one.csv", tmp_path / "both.csv"
    client.update_csv(one, _POLICY, "EA20.GDP", tidy=True)
    client.update_csv(both, _POLICY, tidy=True)
    flow.rows = _years("PRT", 1995, 2025)
    caplog.clear()
    assert client.update_csv(one, _POLICY, "EA20.GDP", tidy=True).empty
    assert "up to date" not in caplog.text
    warned = [r.getMessage() for r in caplog.records if r.levelname == "WARNING"]
    assert len(warned) == 1
    assert "no longer finds" in warned[0]
    assert "EA20.GDP" in warned[0]
    assert "Delete the rows of these series" in warned[0]
    caplog.clear()
    assert len(client.update_csv(both, _POLICY, tidy=True)) == 1
    assert "EA20.GDP" in caplog.text
    assert "PRT.GDP" not in caplog.text
    assert len(_values(both, "EA20")) == 30
    caplog.clear()
    client.update_csv(one, _POLICY, "EA20.GDP", tidy=True, end="2023")
    assert "EA20.GDP" in caplog.text
    # The file holds nothing in the window either: nothing was withdrawn.
    caplog.clear()
    client.update_csv(one, _POLICY, "EA20.GDP", tidy=True, start="2025")
    assert not [r for r in caplog.records if r.levelname == "WARNING"]
    assert "left as it is" in caplog.text


def test_an_ended_series_gives_no_warning(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """This function checks that a series which ended years ago, but is still served, is not reported."""
    rows = [*_years("PRT", 1995, 2024), *_years("YUG", 1995, 2002)]
    flow = FakeFlow(_COLUMNS, rows)
    client = flow_client(monkeypatch, flow)
    path = tmp_path / "accounts.csv"
    client.update_csv(path, _POLICY, tidy=True)
    assert client.update_csv(path, _POLICY, tidy=True).empty
    client.update_csv(path, _POLICY, tidy=True, start="2020")
    assert flow.calls[1][1]["startPeriod"] == "2000-01-01"
    assert not caplog.records


# --------------------------------------------------------------------------- #
# A day as the end
# --------------------------------------------------------------------------- #
_PERIODS = [
    "PRT,A,2023,1", "PRT,A,2024,2", "PRT,A,2025,3",
    "PRT,D,2024-05-31,1", "PRT,D,2024-06-01,2", "PRT,D,2024-06-02,3", "PRT,D,2024-12-31,4",
    "PRT,D,2025-01-01,5", "PRT,D,2025-01-02,6",
    "PRT,M,2024-04,1", "PRT,M,2024-05,2", "PRT,M,2024-06,3", "PRT,M,2024-07,4", "PRT,M,2025-01,5",
    "PRT,Q,2024-Q1,1", "PRT,Q,2024-Q2,2", "PRT,Q,2024-Q3,3",
    "PRT,W,2024-W22,1", "PRT,W,2024-W23,2", "PRT,W,2025-W01,3", "PRT,W,2025-W02,4",
]  # fmt: skip


def _ends(frame: pd.DataFrame) -> dict[str, str]:
    """This function returns the last period of each frequency."""
    return dict(zip(frame["freq"], frame["time_period"], strict=True))


@pytest.mark.parametrize(
    "end", [dt.date(2024, 6, 1), "2024-06-01", pd.Timestamp("2024-06-01")]
)
def test_a_day_as_end_keeps_the_periods_dated_up_to_it(
    monkeypatch: pytest.MonkeyPatch, end: Any
) -> None:
    """This function checks that end keeps every row whose date is not later, whatever the frequency."""
    flow = FakeFlow("REF_AREA,FREQ,TIME_PERIOD,OBS_VALUE", _PERIODS)
    client = flow_client(monkeypatch, flow)
    frame = client.data(_POLICY, end=end)
    assert _ends(frame) == {
        "A": "2024",
        "D": "2024-06-01",
        "M": "2024-06",
        "Q": "2024-Q2",
        "W": "2024-W22",
    }
    everything = client.data(_POLICY)
    dated = everything[(everything["date"] <= pd.Timestamp("2024-06-01")).to_numpy()]
    assert frame["key"].tolist() == dated["key"].tolist()
    assert client.data(_POLICY, ".M", start=end, end=end)["time_period"].tolist() == [
        "2024-06"
    ]
    last = everything["date"].max()
    assert len(client.data(_POLICY, end=last)) == len(everything)


def test_a_day_as_end_at_the_turn_of_the_year(monkeypatch: pytest.MonkeyPatch) -> None:
    """This function checks that a week that runs into the next year is kept, and later rows are not."""
    client = flow_client(
        monkeypatch, FakeFlow("REF_AREA,FREQ,TIME_PERIOD,OBS_VALUE", _PERIODS)
    )
    frame = client.data(_POLICY, end="2024-12-31")
    assert _ends(frame) == {
        "A": "2024",
        "D": "2024-12-31",
        "M": "2024-07",
        "Q": "2024-Q3",
        "W": "2025-W01",  # starts on 30 December 2024
    }
    assert client.data(_POLICY, end="1990-01-01").empty


def test_a_day_as_end_with_counts(monkeypatch: pytest.MonkeyPatch) -> None:
    """This function checks that first_n and last_n count the rows up to the end day."""
    flow = FakeFlow("REF_AREA,FREQ,TIME_PERIOD,OBS_VALUE", _PERIODS)
    client = flow_client(monkeypatch, flow)
    end = dt.date(2024, 6, 1)
    last = client.data(_POLICY, end=end, last_n=1)
    assert _ends(last) == _ends(client.data(_POLICY, end=end))
    assert len(last) == 5
    assert client.data(_POLICY, ".M", end=end, last_n=2)["time_period"].tolist() == [
        "2024-05",
        "2024-06",
    ]
    assert client.data(_POLICY, ".M", end=end, first_n=1)["time_period"].tolist() == [
        "2024-04"
    ]
    both = client.data(_POLICY, ".M", end=end, first_n=1, last_n=1)
    assert both["time_period"].tolist() == ["2024-04", "2024-06"]
    # A period label as the end goes to the service as it is.
    client.data(_POLICY, ".M", end="2024-06", last_n=1)
    assert flow.calls[-1][1]["endPeriod"] == "2024-06"
    assert flow.calls[-1][1]["lastNObservations"] == "1"
