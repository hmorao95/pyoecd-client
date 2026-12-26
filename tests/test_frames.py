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


# --------------------------------------------------------------------------- #
# Text values and dataflows without a time dimension
# --------------------------------------------------------------------------- #
_POLICIES = (
    "DATAFLOW,REF_AREA,FIELD,TIME_PERIOD,OBS_VALUE,OBS_STATUS\n"
    "X:Y(1.0),PRT,TEMP,2023,no,A\n"
    "X:Y(1.0),PRT,TEMP,2024,yes,A\n"
    "X:Y(1.0),PRT,CODE,2023,0202300000,A\n"
    "X:Y(1.0),PRT,NOTE,2023,,A\n"
)
_NO_TIME = (
    "DATAFLOW,REF_AREA,SEX,OBS_VALUE,REF_PERIOD,UNIT_MEASURE\n"
    "X:Y(1.0),PRT,M,2.5,2025,USD\n"
    "X:Y(1.0),PRT,F,1.5,2025,USD\n"
)


def test_text_values_are_kept() -> None:
    """This function checks that text values stay in a column of their own, as published."""
    frame, _ = frames._typed(_POLICIES)
    assert frame["obs_value"].dtype == "float64"
    assert list(frame.columns)[4:7] == ["date", "obs_value", "obs_value_text"]
    text = dict(
        zip(
            frame["key"] + "/" + frame["time_period"],
            frame["obs_value_text"],
            strict=True,
        )
    )
    assert text["PRT.TEMP/2023"] == "no"
    assert text["PRT.TEMP/2024"] == "yes"
    assert text["PRT.CODE/2023"] == "0202300000"  # the leading zero survives
    assert pd.isna(text["PRT.NOTE/2023"])
    assert frames._texts(frame).sum() == 2
    assert "obs_value_text" in frames._main_columns(frame)


def test_numeric_answers_have_no_text_column() -> None:
    """This function checks that numbers, NaN and empty values alone add no text column."""
    body = _POLICIES.replace(",no,", ",NaN,").replace(",yes,", ",1.5,")
    frame, _ = frames._typed(body)
    assert "obs_value_text" not in frame.columns
    assert not frames._texts(frame).any()
    kept, _ = frames._typed(body, keep_text=True)
    assert "0202300000" in kept["obs_value_text"].tolist()


def test_text_values_in_the_tidy_and_wide_shapes() -> None:
    """This function checks that the tidy and wide shapes show text values too."""
    frame, _ = frames._typed(_POLICIES)
    tidy = frames._to_tidy(frame)
    assert list(tidy.columns) == [
        "date", "ref_area", "field", "value", "unit", "value_text",
    ]  # fmt: skip
    assert tidy["field"].tolist() == ["CODE", "NOTE", "TEMP", "TEMP"]
    assert tidy["value_text"].fillna("").tolist() == ["0202300000", "", "no", "yes"]
    wide = frames._to_wide(frame)
    assert wide.columns.tolist() == ["date", "PRT.CODE", "PRT.NOTE", "PRT.TEMP"]
    assert wide["PRT.TEMP"].tolist() == ["no", "yes"]
    assert wide["PRT.CODE"].dtype == "float64"


def test_no_time_dimension() -> None:
    """This function checks that a dataflow without TIME_PERIOD gives its rows without a date."""
    frame, dims = frames._typed(_NO_TIME)
    assert dims == ["ref_area", "sex"]
    assert list(frame.columns) == [
        "key", "ref_area", "sex", "time_period", "date", "obs_value", "ref_period", "unit_measure",
    ]  # fmt: skip
    assert frame["key"].tolist() == ["PRT.F", "PRT.M"]
    assert frame["obs_value"].tolist() == [1.5, 2.5]
    assert frame["time_period"].isna().all()
    assert frame["date"].isna().all()
    assert frames._dimension_columns(frame) == ["ref_area", "sex"]
    assert frames._to_tidy(frame)["value"].tolist() == [1.5, 2.5]
    assert frames._to_wide(frame)[["PRT.F", "PRT.M"]].to_numpy().tolist() == [
        [1.5, 2.5]
    ]
