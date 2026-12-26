"""This module tests pyoecd.incremental."""

from __future__ import annotations  # For postponed evaluation of annotations

import datetime as dt  # For the expected starts
import os  # For dating the stored file
from pathlib import Path  # For the temporary CSV path

import pandas as pd  # For made-up rows
import pytest  # For parametrisation

from pyoecd import incremental  # For the helpers under test


def test_lookback_start_without_dates(tmp_path: Path) -> None:
    """This function checks that a stored file without dates gives no start."""
    path = tmp_path / "x.csv"
    path.write_text("date,ref_area,value,unit\n,USA,1,IX\n", "utf-8")
    assert incremental._lookback_start(path, 10, tidy=True) is None


@pytest.mark.parametrize(
    ("last", "days", "start"),
    [
        ("2025-01-01", 730, "2023-01-01"),  # 2024 was a leap year
        ("2026-01-01", 730, "2024-01-01"),
        ("2024-01-01", 730, "2022-01-01"),
        ("2025-07-01", 730, "2023-07-01"),
        ("2025-01-01", 365, "2024-01-01"),
        ("2025-01-01", 3650, "2015-01-01"),
        ("2026-10-01", 30, "2026-09-01"),
        ("2025-03-01", 395, "2024-01-31"),
        ("2025-01-01", 0, "2025-01-01"),
    ],
)
def test_lookback_counts_calendar_years(
    tmp_path: Path, last: str, days: int, start: str
) -> None:
    """This function checks that every 365 days of the look-back go back one calendar year."""
    path = tmp_path / "x.csv"
    path.write_text(
        f"date,ref_area,value,unit\n2010-01-01,PRT,1,EUR\n{last},PRT,1,EUR\n",
        "utf-8",
    )
    assert incremental._lookback_start(path, days, tidy=True) == dt.date.fromisoformat(
        start
    )


def test_lookback_of_projections_is_the_whole_file(tmp_path: Path) -> None:
    """This function checks that a file with periods after its own date is re-read from its first one."""
    path = tmp_path / "x.csv"
    rows = "date,ref_area,value,unit\n2015-01-01,ESP,1,PS\n2025-01-01,ESP,1,PS\n"
    path.write_text(rows, "utf-8")
    assert incremental._lookback_start(path, 730, tidy=True) == dt.date(2023, 1, 1)
    # One series with projections is enough: a new edition revises them all.
    path.write_text(rows + "2024-01-01,PRT,1,PS\n2070-01-01,PRT,1,PS\n", "utf-8")
    assert incremental._lookback_start(path, 730, tidy=True) == dt.date(2015, 1, 1)
    # A file left alone since 2023 held projections for 2025 when it was written.
    path.write_text(rows, "utf-8")
    written = dt.datetime(2023, 6, 1, tzinfo=dt.UTC).timestamp()
    os.utime(path, (written, written))
    assert incremental._lookback_start(path, 730, tidy=True) == dt.date(2015, 1, 1)


def test_series_key() -> None:
    """This function checks that the key of several series joins their codes, long lists as a wildcard."""
    assert incremental._series_key(["EA.Q.GDP", "EU.Q.GDP"]) == "EA+EU.Q.GDP"
    many = [f"A{i}.Q" for i in range(100)]
    assert incremental._series_key(many) == ".Q"
    assert incremental._series_key(["EA..GDP", "EU.Q.GDP"]) == "EA+EU..GDP"


def test_names_are_cut() -> None:
    """This function checks that a warning names a few series and counts the rest."""
    assert incremental._names(["A", "B"]) == "A, B"
    assert incremental._names(list("ABCDEFGH")) == "A, B, C, D, E and 3 more"


def test_series_names() -> None:
    """This function checks that a tidy row's dimensions give its key, one dimension or several."""
    one = pd.DataFrame({"date": ["2024-01-01"], "ref_area": ["NA"], "value": ["1"]})
    assert incremental._series(one, tidy=True).tolist() == ["NA"]
    two = one.assign(freq=["A"], unit=["EUR"])
    assert incremental._series(two, tidy=True).tolist() == ["NA.A"]
