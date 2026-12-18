"""This module tests pyoecd.structure: structure messages."""

from __future__ import annotations  # For postponed evaluation of annotations

import pandas as pd  # For the expected timestamp
import pytest  # For raises checks

from fakes import load_fixture  # For the structure fixture
from pyoecd import OECDError, keys, structure  # For the structure readers under test


def test_structure_errors() -> None:
    """This function checks that messages without the dataflow or a data structure are errors."""
    text = load_fixture("structure_cli.xml")
    with pytest.raises(OECDError, match="sent no dataflow OTHER,DSD_STES@DF_CLI"):
        structure._parse_structure(text, keys._Flow("OTHER", "DSD_STES@DF_CLI", None))
    no_dsd = text.replace("DataStructures>", "Removed>")
    no_dsd = no_dsd.replace("<structure:DataStructure ", "<structure:Removed ")
    no_dsd = no_dsd.replace("</structure:DataStructure>", "</structure:Removed>")
    with pytest.raises(OECDError, match="no data structure"):
        structure._parse_structure(no_dsd, keys._Flow(None, "DSD_STES@DF_CLI", None))
    twice = text.replace(
        "</structure:Dataflows>",
        '<structure:Dataflow id="DSD_STES@DF_CLI" agencyID="OTHER" version="1.0">'
        "</structure:Dataflow></structure:Dataflows>",
    )
    with pytest.raises(ValueError, match="several agencies"):
        structure._parse_structure(twice, keys._Flow(None, "DSD_STES@DF_CLI", None))
    with pytest.raises(OECDError, match="not XML"):
        structure._xml("NoRecordsFound")


def test_name_and_concept_fallbacks() -> None:
    """This function checks that names fall back to the first name, then the id, and concepts are found by id."""
    com = structure._NS["com"]
    fr = structure._xml(
        f'<x xmlns:c="{com}" id="X"><c:Name xml:lang="fr">Nom</c:Name></x>'
    )
    assert structure._name(fr) == "Nom"
    assert structure._name(structure._xml('<x id="ID"/>')) == "ID"
    spec = structure._parse_structure(
        load_fixture("structure_cli.xml"), keys._Flow(None, "DSD_STES@DF_CLI", None)
    )
    other = spec.dimensions[0]._replace(concept=("ELSEWHERE", "REF_AREA"))
    assert structure._concept_name(spec, other) == "Reference area"
    unknown = spec.dimensions[0]._replace(id="ZZ", concept=("X", "ZZ"))
    assert structure._concept_name(spec, unknown) == "ZZ"
    assert structure._timestamp(None) is None
    assert structure._timestamp("not a time") is None
    assert structure._timestamp("2026-01-02T03:00:00+01:00") == pd.Timestamp(
        "2026-01-02T02:00:00Z"
    )
