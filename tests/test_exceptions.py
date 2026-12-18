"""This module tests pyoecd.exceptions."""

from __future__ import annotations  # For postponed evaluation of annotations

from wrapkit import http  # For wrapkit's RateLimitError

import pyoecd  # For the package's re-exports
from pyoecd import exceptions  # For the exception classes under test


def test_hierarchy() -> None:
    """This function checks that the error classes keep their hierarchy and re-exports."""
    assert issubclass(exceptions.OECDError, RuntimeError)
    assert issubclass(exceptions.BotChallengeError, exceptions.OECDError)
    assert exceptions.RateLimitError is http.RateLimitError
    assert pyoecd.OECDError is exceptions.OECDError
    assert pyoecd.BotChallengeError is exceptions.BotChallengeError
    assert pyoecd.RateLimitError is exceptions.RateLimitError
