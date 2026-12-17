"""Tests for pyoecd.exceptions."""

from __future__ import annotations

from wrapkit import http

import pyoecd
from pyoecd import exceptions


def test_hierarchy() -> None:
    """The error classes and their re-exports."""
    assert issubclass(exceptions.OECDError, RuntimeError)
    assert issubclass(exceptions.BotChallengeError, exceptions.OECDError)
    assert exceptions.RateLimitError is http.RateLimitError
    assert pyoecd.OECDError is exceptions.OECDError
    assert pyoecd.BotChallengeError is exceptions.BotChallengeError
    assert pyoecd.RateLimitError is exceptions.RateLimitError
