"""This module provides shared pytest fixtures: the fake service (``fake``) and a client it answers (``client``)."""

from __future__ import annotations  # For postponed evaluation of annotations

import pytest  # For the fixtures
from wrapkit.testing import cli_logger_fixture  # For closing the CLI's log handlers

from fakes import FakeOecd  # For the fake service
from pyoecd import OECD  # For the client the fixture builds
from pyoecd import cli as cli_module  # For the CLI's handler flag

# wrapkit's fixtures: fresh throttles, recorded sleeps, CLI logger reset.
pytest_plugins = ["wrapkit.testing"]


@pytest.fixture(autouse=True)
def sleeps(wrapkit_fresh_throttles: None, wrapkit_sleeps: list[float]) -> list[float]:
    """
    This function records wrapkit's sleeps instead of sleeping, on a fresh request budget.

    Every client shares one throttle state per key, so the state is cleared
    for each test; the throttle then spaces requests by recorded sleeps, and
    the suite runs no slower. Tests marked ``live`` really sleep, so they keep
    to the OECD's limit.

    Args:
        wrapkit_fresh_throttles (None): Clears the shared throttle state.
        wrapkit_sleeps (list[float]): The recorded sleeps (the clock moves
            only by them).

    Returns:
        list[float]: The sleeps requested, in seconds.
    """
    return wrapkit_sleeps


# Remove the handlers a CLI run attached, so no log file stays open.
_close_cli_log_handlers = cli_logger_fixture("pyoecd", cli_module._CLI_HANDLER_FLAG)


@pytest.fixture
def fake() -> FakeOecd:
    """This function returns the fake service behind the ``client`` fixture."""
    return FakeOecd()


@pytest.fixture
def client(monkeypatch: pytest.MonkeyPatch, fake: FakeOecd) -> OECD:
    """This function returns a client answered by the fake service."""
    monkeypatch.setattr(
        OECD,
        "_request",
        lambda self, path, params=(), *, missing_ok=False: fake.request(
            path, params, missing_ok=missing_ok
        ),
    )
    return OECD()
