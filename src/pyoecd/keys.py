"""
This module handles dataflow references and series keys.

:func:`build_key` turns a mapping of dimension codes into an SDMX key;
:data:`KeySpec` is what a ``key`` argument accepts. No HTTP requests.
"""

from __future__ import annotations  # For postponed evaluation of annotations

import re  # For validating keys and flow references
from collections.abc import (
    Iterable,  # For telling code lists from scalars
    Mapping,  # For key values given as a mapping
    Sequence,  # For dimension and code lists
)
from typing import Any, NamedTuple  # For loose value types and the flow record

#: Dataflows (``AGENCY,ID``) for which the OECD blocks ``firstNObservations``
#: and ``lastNObservations`` (HTTP 413), as listed on its "restricted API
#: parameters" page (updated 12 March 2026, read 2026-12-05). The client
#: refuses ``first_n``/``last_n`` for them before sending anything.
RESTRICTED_N_OBSERVATIONS = frozenset(
    {
        "OECD.SDD.TPS,DSD_BATIS@DF_BATIS",
        "OECD.ENV.EPI,DSD_ECH@EXT_TEMP_P",
        "OECD.STI.PIE,DSD_TIM_2023@DF_TIM_2023",
        "OECD.SDD.STES,DSD_STES_REVISIONS@DF_STES_REVISIONS",
        "OECD.STI.PIE,DSD_TIM_2021@DF_TIM_2021",
        "OECD.SDD.TPS,DSD_BIMTS@DF_BIMTS_HS2017_2D",
        "OECD.SDD.TPS,DSD_BIMTS@DF_BIMTS_CPA_2_1",
        "OECD.CFE.EDS,DSD_LA_EXTREME_TEMP_DDOWN@DF_EXTREME_TEMP_DDOWN",
        "OECD.STI.PIE,DSD_TIMBC_2023@DF_TIMBC_2023",
        "OECD.EDU.IMEP,DSD_EAG_UOE_FIN@DF_UOE_FIN_INDIC_SOURCE_NATURE",
        "OECD.CFE.EDS,DSD_LA_DEMO_POP_AGE_DDOWN@DF_POP_AGE_DDOWN",
        "OECD.SDD.TPS,DSD_SDBSBSC_ISIC4@DF_SDBS_ISIC4",
    }
)

#: What a series key argument accepts: a key string (``USA+DEU.M.LI...AA...H``;
#: empty parts are wildcards, ``+`` joins alternatives), a mapping of
#: dimension ids to a code, a list of codes or ``None`` (wildcard), or
#: ``None`` for every series of the dataflow.
KeySpec = str | Mapping[str, str | Sequence[str] | None] | None

# A dataflow reference: ``ID``, ``AGENCY,ID`` or ``AGENCY,ID,VERSION``.
_ID = r"[A-Za-z0-9_@$\-]+(?:\.[A-Za-z0-9_@$\-]+)*"
_FLOW = re.compile(rf"^(?:({_ID}),)?({_ID})(?:,([0-9][0-9.]*|latest)?)?$")

# A series key: codes, ``+`` alternatives and dots between dimensions.
_KEY_TEXT = re.compile(r"^[A-Za-z0-9_@$\-+.]*$")


# --------------------------------------------------------------------------- #
# Dataflows and keys
# --------------------------------------------------------------------------- #
class _Flow(NamedTuple):
    """This class is a dataflow reference: agency (if known), id and version (if pinned)."""

    agency: str | None
    id: str
    version: str | None

    def data_ref(self) -> str:
        """
        This method returns the reference a data query takes.

        Returns:
            str: ``AGENCY,ID,VERSION`` (an empty version means the latest).
        """
        return f"{self.agency},{self.id},{self.version or ''}"

    def text(self) -> str:
        """
        This method returns the reference as a user writes it.

        Returns:
            str: ``AGENCY,ID`` or ``ID``, with ``,VERSION`` when pinned.
        """
        head = f"{self.agency},{self.id}" if self.agency else self.id
        return f"{head},{self.version}" if self.version else head


def _flow(flow: str) -> _Flow:
    """
    This function parses and checks a dataflow reference.

    Args:
        flow (str): ``DSD_STES@DF_CLI``, ``OECD.SDD.STES,DSD_STES@DF_CLI`` or
            ``OECD.SDD.STES,DSD_STES@DF_CLI,4.1``. Case is kept: the service
            matches identifiers exactly.

    Returns:
        _Flow: The parts.

    Raises:
        ValueError: If it is not a dataflow reference.
    """
    text = re.sub(r"\s+", "", str(flow))
    m = _FLOW.match(text)
    if not m:
        msg = (
            f"{flow!r} is not a dataflow reference; use the id "
            "(DSD_STES@DF_CLI) or AGENCY,ID (OECD.SDD.STES,DSD_STES@DF_CLI)."
        )
        raise ValueError(msg)
    version = m[3] if m[3] and m[3] != "latest" else None
    return _Flow(m[1], m[2], version)


def _codes_text(value: object) -> str:
    """
    This function renders one dimension's value in a key: a code, ``+`` alternatives or a wildcard.

    Args:
        value (object): A code (``"USA"`` or ``"USA+DEU"``), several codes,
            or ``None`` for any. Any other scalar (such as the int ``5``) is
            one code.

    Returns:
        str: The key part (empty for a wildcard).
    """
    if value is None:
        return ""
    if isinstance(value, str) or not isinstance(value, Iterable):
        return str(value).strip()
    return "+".join(str(v).strip() for v in value if str(v).strip())


def build_key(dimensions: Sequence[str], values: Mapping[str, Any]) -> str:
    """
    This function builds a series key from dimension values, in the data structure's order.

    Dimension ids match ignoring case (``ref_area`` or ``REF_AREA``). A
    dimension left out, or given ``None`` or an empty list, is a wildcard.
    Codes are kept as given: the service matches them exactly.

    Args:
        dimensions (Sequence[str]): The dimension ids in key order (see
            :meth:`OECD.dimensions`).
        values (Mapping[str, Any]): Dimension id to a code, a ``+``-joined
            string of codes, a list of codes or ``None``.

    Returns:
        str: The key, such as ``USA+DEU.M.LI......``.

    Raises:
        ValueError: If a name is not one of the dimensions.
    """
    order = [d.upper() for d in dimensions]
    given = {str(k).strip().upper(): v for k, v in values.items()}
    if unknown := sorted(set(given) - set(order)):
        msg = (
            f"Unknown dimension(s) {', '.join(unknown)}; the key's dimensions "
            f"are {', '.join(order)}."
        )
        raise ValueError(msg)
    return ".".join(_codes_text(given.get(d)) for d in order)


def _key_text(key: str) -> str:
    """
    This function normalises and checks a key string.

    Args:
        key (str): Such as ``USA.M.LI...AA...H``; ``all`` for every series.

    Returns:
        str: The key without blanks (``all`` for an empty one).

    Raises:
        ValueError: If it holds characters a key cannot have.
    """
    text = re.sub(r"\s+", "", str(key))
    if not text or text.lower() == "all":
        return "all"
    if not _KEY_TEXT.match(text):
        msg = f"{key!r} is not a series key (codes joined by dots, such as USA.M.LI...AA...H)."
        raise ValueError(msg)
    return text


def _restricted(flow: _Flow) -> bool:
    """
    This function tells whether ``first_n``/``last_n`` are blocked for a dataflow.

    Args:
        flow (_Flow): The dataflow, with its agency.

    Returns:
        bool: True for the large dataflows on the OECD's restricted list.
    """
    return f"{flow.agency},{flow.id}" in RESTRICTED_N_OBSERVATIONS
