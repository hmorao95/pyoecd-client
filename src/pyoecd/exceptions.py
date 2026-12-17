"""
Exception types raised by pyoecd.

:class:`RateLimitError` is wrapkit's, re-exported: a client built faster than
:data:`pyoecd.client.RATE_LIMIT` raises it.
"""

from __future__ import annotations

# Shared plumbing of the wrappers (logging, retries, frames, CLI).
from wrapkit.http import RateLimitError

__all__ = ["BotChallengeError", "OECDError", "RateLimitError"]


class OECDError(RuntimeError):
    """The OECD service answered with an error."""


class BotChallengeError(OECDError):
    """
    The OECD's content-delivery network answered with a bot challenge.

    The client never tries to pass one: the request was refused, and
    repeating it from the same address will likely be refused too.
    """
