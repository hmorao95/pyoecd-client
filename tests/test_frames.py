"""Tests for pyoecd.frames."""

from __future__ import annotations

import pandas as pd
import pytest

from fakes import DIMS, load_fixture
from pyoecd import OECDError, frames


def test_unit_label() -> None:
    """UNIT_MEASURE with UNIT_MULT folded in."""
    assert frames._unit_label("USD", "0") == "USD"
    assert frames._unit_label("USD", float("nan")) == "USD"
    assert frames._unit_label("USD", "9") == "USD billions"
    assert frames._unit_label(None, "6") is pd.NA
    assert frames._unit_label(pd.NA, "6") is pd.NA


def test_tidy_without_unit_columns() -> None:
    """A frame without unit columns gets an empty unit."""
    frame = pd.DataFrame(
        {"key": ["A"], "ref_area": ["A"], "time_period": ["2024"],
         "date": [pd.Timestamp("2024-01-01")], "obs_value": [1.0]}
    )  # fmt: skip
    tidy = frames._to_tidy(frame)
    assert tidy["unit"].isna().all()
    assert frames._dimension_columns(pd.DataFrame()) == []


def test_csv_header_errors() -> None:
    """A body that is not SDMX-CSV is an error; an empty one is empty."""
    with pytest.raises(OECDError, match="not SDMX-CSV"):
        frames._typed("a,b\n1,2\n")
    assert frames._typed("")[0].empty
    header_only = load_fixture("cli_monthly.csv").splitlines()[0] + "\n"
    frame, dims = frames._typed(header_only)
    assert frame.empty
    assert dims == [d.lower() for d in DIMS]


def test_main_columns() -> None:
    """The printed columns of the long shape."""
    frame = pd.DataFrame(
        columns=["key", "ref_area", "time_period", "date", "obs_value", "unit_mult"]
    )
    assert frames._main_columns(frame) == [
        "key",
        "time_period",
        "obs_value",
        "unit_mult",
    ]
