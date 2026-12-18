"""This module tests the package interface: exports and versions."""

from __future__ import annotations  # For postponed evaluation of annotations

from pathlib import Path  # For the repository root

import pyoecd  # For the package's version and exports
from pyoecd import client as client_module  # For the client module's class


# --------------------------------------------------------------------------- #
# Packaging
# --------------------------------------------------------------------------- #
def test_version_matches_citation() -> None:
    """This function checks that the version in pyproject.toml, CITATION.cff and the README agree."""
    root = Path(__file__).resolve().parents[1]
    pyproject = (root / "pyproject.toml").read_text("utf-8")
    citation = (root / "CITATION.cff").read_text("utf-8")
    readme = (root / "README.md").read_text("utf-8")
    version = pyproject.split('version = "', 1)[1].split('"', 1)[0]
    assert pyoecd.__version__ == version
    assert f'version: "{version}"' in citation
    assert f"(v{version})" in readme


def test_exports() -> None:
    """This function checks that the package exports its public names, the client from pyoecd.client."""
    assert sorted(pyoecd.__all__) == [
        "Availability",
        "BASE_URL",
        "BotChallengeError",
        "KeySpec",
        "OECD",
        "OECDError",
        "RATE_LIMIT",
        "RESTRICTED_N_OBSERVATIONS",
        "RateLimitError",
        "build_key",
        "main",
        "parse_period",
    ]
    assert pyoecd.OECD is client_module.OECD
