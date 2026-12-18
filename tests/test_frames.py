"""This module tests pyoecd.frames."""

from __future__ import annotations  # For postponed evaluation of annotations

import pandas as pd  # For the NA checks and frames
import pytest  # For raises checks

from fakes import DIMS, load_fixture  # For the dimension ids and fixtures
from pyoecd import OECDError, frames  # For the frame helpers under test


def test_unit_label() -> None:
    """This function checks that UNIT_MEASURE gets UNIT_MULT folded in."""
    assert frames._unit_label("USD", "0") == "USD"
    assert frames._unit_label("USD", float("nan")) == "USD"
    assert frames._unit_label("USD", "9") == "USD billions"
    assert frames._unit_label(None, "6") is pd.NA
    assert frames._unit_label(pd.NA, "6") is pd.NA


def test_tidy_without_unit_columns() -> None:
    """This function checks that a frame without unit columns gets an empty unit."""
    frame = pd.DataFrame(
        {"key": ["A"], "ref_area": ["A"], "time_period": ["2024"],
         "date": [pd.Timestamp("2024-01-01")], "obs_value": [1.0]}
    )  # fmt: skip
    tidy = frames._to_tidy(frame)
    assert tidy["unit"].isna().all()
    assert frames._dimension_columns(pd.DataFrame()) == []


def test_csv_header_errors() -> None:
    """This function checks that a body that is not SDMX-CSV is an error and an empty one is empty."""
    with pytest.raises(OECDError, match="not SDMX-CSV"):
        frames._typed("a,b\n1,2\n")
    assert frames._typed("")[0].empty
    header_only = load_fixture("cli_monthly.csv").splitlines()[0] + "\n"
    frame, dims = frames._typed(header_only)
    assert frame.empty
    assert dims == [d.lower() for d in DIMS]


def test_main_columns() -> None:
    """This function checks that the long shape prints the expected columns."""
    frame = pd.DataFrame(
        columns=["key", "ref_area", "time_period", "date", "obs_value", "unit_mult"]
    )
    assert frames._main_columns(frame) == [
        "key",
        "time_period",
        "obs_value",
        "unit_mult",
    ]
