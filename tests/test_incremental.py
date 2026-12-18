"""This module tests pyoecd.incremental."""

from __future__ import annotations  # For postponed evaluation of annotations

from pathlib import Path  # For the temporary CSV path

from pyoecd import incremental  # For the helpers under test


def test_lookback_start_without_dates(tmp_path: Path) -> None:
    """This function checks that a stored file without dates gives no start."""
    path = tmp_path / "x.csv"
    path.write_text("date,ref_area,value,unit\n,USA,1,IX\n", "utf-8")
    assert incremental._lookback_start(path, 10, tidy=True) is None
