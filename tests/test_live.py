"""This module holds a live smoke test against the real OECD service (run with -m live)."""

from __future__ import annotations  # For postponed evaluation of annotations

import pandas as pd  # For the expected dates
import pytest  # For the live marker

from fakes import CLI, CLI_KEY  # For the dataflow and series key
from pyoecd import OECD  # For the client under test


# --------------------------------------------------------------------------- #
# Live smoke test (opt in with -m live)
# --------------------------------------------------------------------------- #
@pytest.mark.live
def test_live_leading_indicator() -> None:
    """This function checks that the live service gives the availability, then two months of the US and German CLI (2 requests)."""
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
