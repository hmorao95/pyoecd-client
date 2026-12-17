"""Tests for pyoecd.client; the network is faked throughout."""

from __future__ import annotations

import builtins
import json
from pathlib import Path
from typing import Any, cast

import numpy as np
import pandas as pd
import polars as pl
import pytest
import requests
from wrapkit.testing import FakeResponse as WrapkitResponse
from wrapkit.testing import FakeSession as WrapkitSession

from fakes import (
    CLI,
    CLI_KEY,
    DIMS,
    FakeOecd,
    FakeResponse,
    FakeSession,
    load_fixture,
    session_client,
)
from pyoecd import (
    BASE_URL,
    OECD,
    RATE_LIMIT,
    RESTRICTED_N_OBSERVATIONS,
    BotChallengeError,
    OECDError,
    RateLimitError,
    structure,
)
from pyoecd import client as client_module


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
    structure._check_codes(no_list, "XXX........")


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
        *[d.lower() for d in DIMS],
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


def test_request_decodes_utf8_and_never_caches() -> None:
    """Answers are decoded as UTF-8 (BOM dropped); a repeat goes out again."""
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
    """A 404 NoRecordsFound is empty with missing_ok, an error without."""
    nothing = load_fixture("no_records.txt")
    session = FakeSession(FakeResponse(404, nothing), FakeResponse(404, nothing))
    oecd = session_client(session)
    assert not oecd._request("data/X/Y", missing_ok=True)
    with pytest.raises(OECDError, match=r"HTTP 404\) for data/X/Y: NoRecordsFound$"):
        oecd._request("data/X/Y")


def test_http_errors_are_short() -> None:
    """Error answers become one short line, with advice where it helps."""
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
    """A bot challenge is raised at once, never retried or passed."""
    session = FakeSession(response)
    oecd = session_client(session, max_retries=0)
    with pytest.raises(BotChallengeError, match="does not try to pass it"):
        oecd._request("data/X/Y")
    assert len(session.calls) == 1


def test_a_plain_403_is_not_a_challenge() -> None:
    """The service's own 403 (wrong number of key values) is a normal error."""
    resp = FakeResponse(403, load_fixture("not_enough_keys.txt"))
    assert not client_module._is_challenge(cast("requests.Response", resp))


def test_server_errors_are_retried_but_429_is_not(sleeps: list[float]) -> None:
    """A 503 is retried (each attempt throttled); a 429 is raised at once."""
    session = FakeSession(FakeResponse(503, "busy"), FakeResponse(200, "ok"))
    assert session_client(session, max_retries=2)._request("data/X/Y") == "ok"
    assert len(session.calls) == 2
    limited = FakeSession(FakeResponse(429, "slow down"), FakeResponse(200, "ok"))
    with pytest.raises(OECDError, match="HTTP 429"):
        session_client(limited, max_retries=2)._request("data/X/Y")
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
    assert session_client(first)._request("dataflow/all") == "a"
    assert not sleeps  # the first request never waits
    other = session_client(second)
    assert other._request("contentconstraint/all/CR_A_X/latest") == "b"
    assert other._request("data/X/all") == "c"
    assert len(sleeps) == 2
    assert all(s == pytest.approx(60.0, abs=1.0) for s in sleeps)


def test_default_session() -> None:
    """The default client sends the package User-Agent and names itself."""
    oecd = OECD()
    assert "pyoecd-client" in str(oecd.session.headers["User-Agent"])
    assert repr(oecd) == "OECD(timeout=120.0)"
    assert repr(OECD(timeout=5)) == "OECD(timeout=5)"


def test_callers_session_keeps_its_user_agent() -> None:
    """A caller's own User-Agent is kept; requests' stock one is replaced."""
    custom = WrapkitSession(WrapkitResponse(text="a"))
    custom.headers["User-Agent"] = "custom/1.0"
    OECD(session=custom)._request("dataflow/all")
    assert "headers" not in custom.calls[0][2]
    stock = WrapkitSession(WrapkitResponse(text="b"))
    OECD(session=stock)._request("dataflow/all")
    assert "pyoecd-client" in stock.calls[0][2]["headers"]["User-Agent"]


def test_close_and_context_manager(monkeypatch: pytest.MonkeyPatch) -> None:
    """The client closes a session it made, never a caller's."""
    closed: list[bool] = []
    with OECD() as oecd:
        monkeypatch.setattr(oecd.session, "close", lambda: closed.append(True))
    assert closed
    theirs = WrapkitSession()
    with OECD(session=theirs):
        pass
    assert not theirs.closed


def test_transport_error_is_raised_as_its_type() -> None:
    """A dropped connection, once retries are spent, keeps its requests type."""
    session = WrapkitSession(requests.ConnectionError("down"))
    with pytest.raises(requests.ConnectionError, match="down"):
        OECD(session=session, max_retries=0)._request("data/X/Y")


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
