"""This module tests pyoecd.keys: dataflow references and keys."""

from __future__ import annotations  # For postponed evaluation of annotations

import numpy as np  # For a numpy integer value
import pytest  # For raises checks

from fakes import CLI, DIMS  # For the dataflow id and dimensions
from pyoecd import build_key, keys  # For the key helpers under test


# --------------------------------------------------------------------------- #
# Dataflows and keys
# --------------------------------------------------------------------------- #
def test_flow_references() -> None:
    """This function checks that bare ids, AGENCY,ID and AGENCY,ID,VERSION parse and case is kept."""
    assert keys._flow("DSD_STES@DF_CLI") == keys._Flow(None, "DSD_STES@DF_CLI", None)
    bare = keys._flow(" OECD.SDD.STES , DSD_STES@DF_CLI ")
    assert bare == keys._Flow("OECD.SDD.STES", "DSD_STES@DF_CLI", None)
    assert bare.data_ref() == "OECD.SDD.STES,DSD_STES@DF_CLI,"
    assert bare.text() == CLI
    pinned = keys._flow(f"{CLI},4.1")
    assert pinned.version == "4.1"
    assert pinned.data_ref() == f"{CLI},4.1"
    assert pinned.text() == f"{CLI},4.1"
    assert keys._flow(f"{CLI},latest").version is None
    assert keys._flow("DF_CLI").text() == "DF_CLI"
    with pytest.raises(ValueError, match="is not a dataflow reference"):
        keys._flow("OECD/DF_CLI")


def test_build_key() -> None:
    """This function checks that keys follow the dimension order and missing dimensions are wildcards."""
    assert build_key(DIMS, {"ref_area": ["USA", "DEU"], "Measure": "LI"}) == (
        "USA+DEU..LI......"
    )
    assert build_key(DIMS, {"freq": "M", "adjustment": None}) == ".M......."
    assert build_key(DIMS, {"ref_area": 5, "freq": np.int64(7)}) == "5.7......."
    assert build_key(DIMS, {}) == "........"
    with pytest.raises(ValueError, match=r"Unknown dimension\(s\) COUNTRY"):
        build_key(DIMS, {"country": "USA"})


def test_key_text() -> None:
    """This function checks that key strings lose blanks and empty or 'all' means every series."""
    assert keys._key_text(" USA.M.LI ") == "USA.M.LI"
    assert keys._key_text("") == "all"
    assert keys._key_text("ALL") == "all"
    assert keys._key_text("_T.@X.a-b") == "_T.@X.a-b"
    with pytest.raises(ValueError, match="is not a series key"):
        keys._key_text("USA/../M")
