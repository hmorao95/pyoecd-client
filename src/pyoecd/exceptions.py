"""
This module defines the exception types raised by pyoecd.

:class:`RateLimitError` is wrapkit's, re-exported: a client built faster than
:data:`pyoecd.client.RATE_LIMIT` raises it.
"""

from __future__ import annotations  # For postponed evaluation of annotations

# Shared plumbing of the wrappers (logging, retries, frames, CLI).
from wrapkit.http import RateLimitError  # For re-exporting the too-fast throttle error

__all__ = ["BotChallengeError", "OECDError", "RateLimitError"]


class OECDError(RuntimeError):
    """This class signals that the OECD service answered with an error."""


class BotChallengeError(OECDError):
    """
    This class signals that the OECD's content-delivery network answered with a bot challenge.

    The client never tries to pass one: the request was refused, and
    repeating it from the same address will likely be refused too.
    """
