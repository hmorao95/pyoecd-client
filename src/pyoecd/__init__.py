"""
Public package interface for :mod:`pyoecd`.

This package wraps the OECD Data Explorer API, the OECD's SDMX REST web
service: national accounts, prices, labour, leading indicators, trade,
education, health, tax and the OECD's other datasets, each dataflow's series
addressed by a dot-separated key. The implementation lives in
:mod:`pyoecd.core`; the names most callers need are re-exported here, so
``from pyoecd import OECD`` is enough.

Exports:
    OECD: The client for dataflows, dimensions, codes, availability and data.
    Availability: When a dataflow was last updated and what it holds.
    KeySpec: What a series key argument accepts (a key string or a mapping
        of dimension values).
    build_key: Build a key from dimension values in key order.
    parse_period: Turn a period label into the first day of the period.
    BASE_URL: Root of the OECD Data Explorer web service.
    RATE_LIMIT: The request limit every client keeps to (60 an hour).
    RESTRICTED_N_OBSERVATIONS: Dataflows where the OECD blocks
        ``first_n``/``last_n``.
    OECDError: Raised when the service answers with an error.
    BotChallengeError: Raised when the service answers with a bot challenge.
    RateLimitError: Raised when a client is asked to go faster than
        ``RATE_LIMIT``.
    main: Entry point for the ``python-fire`` command-line interface.
"""

from __future__ import annotations

from pyoecd.core import (
    BASE_URL,
    OECD,
    RATE_LIMIT,
    RESTRICTED_N_OBSERVATIONS,
    Availability,
    BotChallengeError,
    KeySpec,
    OECDError,
    RateLimitError,
    build_key,
    main,
    parse_period,
)

__all__ = [
    "BASE_URL",
    "OECD",
    "RATE_LIMIT",
    "RESTRICTED_N_OBSERVATIONS",
    "Availability",
    "BotChallengeError",
    "KeySpec",
    "OECDError",
    "RateLimitError",
    "build_key",
    "main",
    "parse_period",
]
