"""
This module reads SDMX structure messages: dataflows, dimensions, codes and availability.

No HTTP requests.
"""

from __future__ import annotations  # For postponed evaluation of annotations

# Structure messages are XML only; see _xml for why the standard library is safe here.
import xml.etree.ElementTree as ET  # For parsing the XML  # ruff: ignore[suspicious-xml-etree-import] - safe for this input; see _xml
from typing import NamedTuple  # For the component and availability records

import pandas as pd  # For the update and period timestamps

# Shared plumbing of the wrappers (logging, retries, frames, CLI).
from pyoecd.exceptions import OECDError  # For malformed or incomplete messages
from pyoecd.keys import _Flow  # For the dataflow reference type

# SDMX-ML 2.1 namespaces of the structure messages.
_NS = {
    "mes": "http://www.sdmx.org/resources/sdmxml/schemas/v2_1/message",
    "str": "http://www.sdmx.org/resources/sdmxml/schemas/v2_1/structure",
    "com": "http://www.sdmx.org/resources/sdmxml/schemas/v2_1/common",
}
_XML_LANG = "{http://www.w3.org/XML/1998/namespace}lang"


# --------------------------------------------------------------------------- #
# Structure messages
# --------------------------------------------------------------------------- #
class _Component(NamedTuple):
    """This class is a dimension or attribute of a data structure."""

    id: str
    position: int | None
    codelist: tuple[str, str, str] | None  # (agency, id, version)
    concept: tuple[str, str]  # (scheme id, concept id)


class Availability(NamedTuple):
    """
    This class describes what a dataflow holds, from its "actual" content constraint.

    Attributes:
        flow (str): The dataflow, ``AGENCY,ID``.
        updated (pd.Timestamp | None): When the data last changed (the
            constraint's ``validFrom``, UTC).
        observations (int | None): The number of observations.
        start (pd.Timestamp | None): The first period with data.
        end (pd.Timestamp | None): The last period with data.
        codes (dict[str, tuple[str, ...]]): Each dimension's codes that have
            data.
    """

    flow: str
    updated: pd.Timestamp | None
    observations: int | None
    start: pd.Timestamp | None
    end: pd.Timestamp | None
    codes: dict[str, tuple[str, ...]]


class _Structure(NamedTuple):
    """This class holds the parts of a dataflow's structure message this package uses."""

    flow: _Flow
    name: str
    dimensions: tuple[_Component, ...]
    attributes: tuple[_Component, ...]
    concepts: dict[tuple[str, str], str]
    codelists: dict[tuple[str, str, str], dict[str, str]]
    availability: Availability | None


def _xml(text: str) -> ET.Element:
    """
    This function parses a structure message.

    The message comes from the OECD over HTTPS. The standard-library parser
    (expat >= 2.4.1, bundled with every supported Python) never resolves
    external entities and caps entity expansion, which covers the attacks
    ``defusedxml`` guards against.

    Args:
        text (str): The XML document.

    Returns:
        ET.Element: The root element.

    Raises:
        OECDError: If the text is not XML.
    """
    try:
        return ET.fromstring(text)  # ruff: ignore[suspicious-xml-element-tree-usage] - see docstring
    except ET.ParseError as exc:
        msg = f"Unexpected answer from the OECD (not XML): {text[:200]!r}"
        raise OECDError(msg) from exc


def _name(element: ET.Element) -> str:
    """
    This function returns an element's English name (or its first name, or its id).

    Args:
        element (ET.Element): A dataflow, concept, codelist or code.

    Returns:
        str: The name.
    """
    names = element.findall("com:Name", _NS)
    for name in names:
        if name.get(_XML_LANG) == "en" and name.text:
            return name.text.strip()
    if names and names[0].text:
        return names[0].text.strip()
    return element.get("id", "")


def _parse_dataflows(text: str) -> pd.DataFrame:
    """
    This function reads the dataflow list.

    Args:
        text (str): A ``dataflow/all`` structure message (stubs suffice).

    Returns:
        pd.DataFrame: Columns ``[agency, flow, version, name]``, sorted by
        agency and flow.
    """
    rows = [
        {
            "agency": flow.get("agencyID", ""),
            "flow": flow.get("id", ""),
            "version": flow.get("version", ""),
            "name": _name(flow),
        }
        for flow in _xml(text).iter(f"{{{_NS['str']}}}Dataflow")
    ]
    frame = pd.DataFrame(rows, columns=["agency", "flow", "version", "name"])
    return frame.sort_values(["agency", "flow"]).reset_index(drop=True)


def _component(element: ET.Element) -> _Component:
    """
    This function reads a dimension or attribute definition.

    Args:
        element (ET.Element): A ``str:Dimension`` or ``str:Attribute``.

    Returns:
        _Component: Its id, key position, code list and concept.
    """
    ref = element.find("str:LocalRepresentation/str:Enumeration/Ref", _NS)
    concept = element.find("str:ConceptIdentity/Ref", _NS)
    position = element.get("position")
    cid = element.get("id", "")
    return _Component(
        cid,
        int(position) if position else None,
        (ref.get("agencyID", ""), ref.get("id", ""), ref.get("version", ""))
        if ref is not None
        else None,
        (concept.get("maintainableParentID", ""), concept.get("id", cid))
        if concept is not None
        else ("", cid),
    )


def _timestamp(text: str | None) -> pd.Timestamp | None:
    """
    This function parses a timestamp from a structure message.

    Args:
        text (str | None): Such as ``2026-11-09T11:29:45Z``.

    Returns:
        pd.Timestamp | None: The time (UTC when no zone is given), or ``None``.
    """
    if not text:
        return None
    try:
        stamp = pd.Timestamp(text.strip())
    except ValueError:
        return None
    return stamp.tz_localize("UTC") if stamp.tzinfo is None else stamp.tz_convert("UTC")


def _availability(constraint: ET.Element) -> Availability:
    """
    This function reads an "actual" content constraint.

    Args:
        constraint (ET.Element): A ``str:ContentConstraint`` of type Actual.

    Returns:
        Availability: The update time, observation count, period range and
        codes with data.
    """
    ref = constraint.find("str:ConstraintAttachment/str:Dataflow/Ref", _NS)
    flow = f"{ref.get('agencyID', '')},{ref.get('id', '')}" if ref is not None else ""
    count = None
    for note in constraint.findall("com:Annotations/com:Annotation", _NS):
        if note.get("id") == "obs_count":
            title = note.findtext("com:AnnotationTitle", "", _NS).strip()
            count = int(title) if title.isdigit() else None
    codes: dict[str, tuple[str, ...]] = {}
    start = end = None
    for kv in constraint.findall("str:CubeRegion/com:KeyValue", _NS):
        values = tuple((v.text or "").strip() for v in kv.findall("com:Value", _NS))
        if values:
            codes[kv.get("id", "")] = values
        if (span := kv.find("com:TimeRange", _NS)) is not None:
            start = _timestamp(span.findtext("com:StartPeriod", None, _NS))
            end = _timestamp(span.findtext("com:EndPeriod", None, _NS))
    return Availability(
        flow=flow,
        updated=_timestamp(constraint.get("validFrom")),
        observations=count,
        start=start.tz_localize(None) if start is not None else None,
        end=end.tz_localize(None) if end is not None else None,
        codes=codes,
    )


def _actual_constraints(root: ET.Element) -> list[ET.Element]:
    """
    This function returns the "actual" content constraints of a structure message.

    Args:
        root (ET.Element): The message.

    Returns:
        list[ET.Element]: The ``str:ContentConstraint`` elements of type
        Actual.
    """
    return [
        c
        for c in root.iter(f"{{{_NS['str']}}}ContentConstraint")
        if c.get("type") == "Actual"
    ]


def _parse_structure(text: str, flow: _Flow) -> _Structure:
    """
    This function reads a dataflow's structure message (with ``references=all``).

    Only the dimensions of the dimension list count: ``str:Dimension`` also
    appears inside attribute relationships. Code lists are keyed by agency,
    id and version, because one message can hold two versions of a list.

    Args:
        text (str): The structure message.
        flow (_Flow): The dataflow asked for (its agency may be unknown).

    Returns:
        _Structure: The dataflow (with its agency), dimensions in key order,
        attributes, concept names, code lists and availability.

    Raises:
        OECDError: If the message has no such dataflow or no data structure.
        ValueError: If a bare id matches dataflows of several agencies.
    """
    root = _xml(text)
    flows = [
        d
        for d in root.iter(f"{{{_NS['str']}}}Dataflow")
        if d.get("id") == flow.id and (flow.agency is None or d.get("agencyID") == flow.agency)
    ]  # fmt: skip
    if not flows:
        msg = f"The OECD sent no dataflow {flow.text()}."
        raise OECDError(msg)
    if len(agencies := sorted({d.get("agencyID", "") for d in flows})) > 1:
        msg = (
            f"{flow.id} exists for several agencies ({', '.join(agencies)}); "
            f"use AGENCY,{flow.id}."
        )
        raise ValueError(msg)
    dataflow = flows[0]
    dsd_ref = dataflow.find("str:Structure/Ref", _NS)
    dsds = root.findall(".//str:DataStructures/str:DataStructure", _NS)
    wanted = [
        d
        for d in dsds
        if dsd_ref is None or (d.get("id"), d.get("version")) == (dsd_ref.get("id"), dsd_ref.get("version"))
    ]  # fmt: skip
    candidates = wanted or dsds
    if not candidates:
        msg = f"The OECD sent no data structure for {flow.text()}."
        raise OECDError(msg)
    dsd = candidates[0]
    dims = dsd.findall(".//str:DimensionList/str:Dimension", _NS)
    attrs = dsd.findall(".//str:AttributeList/str:Attribute", _NS)
    concepts = {
        (scheme.get("id", ""), c.get("id", "")): _name(c)
        for scheme in root.iter(f"{{{_NS['str']}}}ConceptScheme")
        for c in scheme.findall("str:Concept", _NS)
    }
    codelists = {
        (cl.get("agencyID", ""), cl.get("id", ""), cl.get("version", "")): {
            c.get("id", ""): _name(c) for c in cl.findall("str:Code", _NS)
        }
        for cl in root.iter(f"{{{_NS['str']}}}Codelist")
    }
    actual = _actual_constraints(root)
    return _Structure(
        flow=_Flow(dataflow.get("agencyID", ""), flow.id, flow.version),
        name=_name(dataflow),
        dimensions=tuple(sorted(map(_component, dims), key=lambda d: d.position or 0)),
        attributes=tuple(map(_component, attrs)),
        concepts=concepts,
        codelists=codelists,
        availability=_availability(actual[0]) if actual else None,
    )


def _concept_name(spec: _Structure, component: _Component) -> str:
    """
    This function returns a component's concept name.

    Args:
        spec (_Structure): The structure.
        component (_Component): A dimension or attribute.

    Returns:
        str: The name, or the id when the concept is not in the message.
    """
    if name := spec.concepts.get(component.concept):
        return name
    by_id = [n for (_, cid), n in spec.concepts.items() if cid == component.concept[1]]
    return by_id[0] if by_id else component.id


def _find_component(spec: _Structure, name: str) -> _Component:
    """
    This function finds a dimension or attribute by id, ignoring case.

    Args:
        spec (_Structure): The structure.
        name (str): The id.

    Returns:
        _Component: The component.

    Raises:
        ValueError: If there is none.
    """
    wanted = name.strip().upper()
    found = {c.id.upper(): c for c in (*spec.attributes, *spec.dimensions)}.get(wanted)
    if found is None:
        dims = ", ".join(d.id for d in spec.dimensions)
        msg = f"{spec.flow.id} has no dimension {name!r}; its dimensions are {dims}."
        raise ValueError(msg)
    return found


def _check_codes(spec: _Structure, key: str) -> None:
    """
    This function checks every code of a key against its dimension's code list.

    Args:
        spec (_Structure): The structure.
        key (str): The key, one part per dimension.

    Raises:
        ValueError: If a code is not in its dimension's code list (with a
            hint when only its case differs).
    """
    for dim, part in zip(spec.dimensions, key.split("."), strict=True):
        listing = spec.codelists.get(dim.codelist) if dim.codelist else None
        if not listing:
            continue
        for code in filter(None, part.split("+")):
            if code in listing:
                continue
            close = [c for c in listing if c.lower() == code.lower()]
            hint = f" Did you mean {close[0]!r}?" if close else ""
            msg = (
                f"{code!r} is not a code of {spec.flow.id}'s {dim.id}.{hint} "
                f"See codes({spec.flow.id!r}, {dim.id!r})."
            )
            raise ValueError(msg)
