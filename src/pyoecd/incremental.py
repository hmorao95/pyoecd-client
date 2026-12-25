"""
This module provides the look-back window and the update behind ``update_csv``.

No HTTP requests.
"""

from __future__ import annotations  # For postponed evaluation of annotations

import numbers  # For checking the look-back days is an integer
from pathlib import Path  # For the stored CSV
from typing import TYPE_CHECKING, Any  # For type-only imports and loose data arguments

import pandas as pd  # For reading the stored CSV and its dates

# Shared plumbing of the wrappers (logging, retries, frames, CLI).
from wrapkit.incremental import update_frame  # For updating the stored CSV
from wrapkit.log import package_logger  # For the package's logger

from pyoecd.frames import (
    _DATE,  # For the date column name
    _KEY,  # For the series key column name
    _LABEL,  # For the label column suffix
    _PERIOD,  # For the period column name
    _TEXT,  # For the text column of a long extract
    _TIDY_TEXT,  # For the text column of a tidy extract
    _VALUE,  # For the value column name
    _dimension_columns,  # For an extract's dimension columns
)

if TYPE_CHECKING:
    import datetime as dt  # For the look-back start's type
    from collections.abc import Mapping, Sequence  # For argument types in annotations

# The package logger, the same logger as ``client._log``.
_log = package_logger("pyoecd")

# The tidy shape's compared columns; the text is there only when some values
# are not numbers.
_TIDY_VALUES = ("value", "unit", _TIDY_TEXT)


def _lookback_start(path: Path, days: int, *, tidy: bool) -> dt.date | None:
    """
    This function returns where a look-back re-fetch of a stored extract starts.

    Each series' last stored date is found (by ``key`` in the long shape, by
    the dimensions in the tidy one); the earliest of them, less ``days``, is
    the start, so a series that lags the others is re-read too. Every 365
    days go back one calendar year: the OECD serves only periods that lie
    wholly within the bounds, so 730 days before 2025-01-01 (2 January 2023,
    as 2024 was a leap year) would leave out the year 2023.

    A file with a period that had not begun when it was last written holds
    projections. A new edition revises them together with the years before,
    so the start is the first stored date, whatever ``days`` is.

    Args:
        path (Path): The stored CSV (it exists and is not empty).
        days (int): The look-back in days.
        tidy (bool): Whether the extract is in the tidy shape.

    Returns:
        dt.date | None: The start, or ``None`` when no dates are stored.

    Raises:
        TypeError: If ``days`` is not a whole number.
        ValueError: If ``days`` is negative.
    """
    if isinstance(days, bool) or not isinstance(days, numbers.Integral):
        msg = f"lookback_days must be a whole number of days, got {days!r}."
        raise TypeError(msg)
    if days < 0:
        msg = f"lookback_days must be zero or more, got {days!r}."
        raise ValueError(msg)
    stored = _checked(pd.read_csv(path, dtype=str), path, tidy=tidy)
    series = (
        [c for c in stored.columns if c not in {_DATE, *_TIDY_VALUES}]
        if tidy
        else [_KEY]
    )
    dates = pd.to_datetime(stored[_DATE], format="ISO8601")
    last = dates.groupby([stored[c].fillna("") for c in series]).max().dropna()
    if last.empty:
        return None
    if last.max() > pd.Timestamp.fromtimestamp(path.stat().st_mtime):
        return dates.min().date()
    years, rest = divmod(int(days), 365)
    return (last.min() - pd.DateOffset(years=years, days=rest)).date()


def _apply_update(
    path: Path, fresh: pd.DataFrame, *, tidy: bool, stored: bool
) -> pd.DataFrame:
    """
    This function creates a CSV extract, or merges fetched rows into it, with wrapkit's ``update_frame``.

    Rows are keyed and sorted by the series key and date (in the tidy shape
    the dimensions and date); every column but those (and the labels) is
    compared for revisions. A stored file in the other shape raises the
    ``ValueError`` of :func:`_checked`; any other change of columns (labels
    switched on or off, other dimensions) raises
    ``wrapkit.incremental.SchemaChangeError``.

    Args:
        path (Path): The CSV to create or update.
        fresh (pd.DataFrame): The fetched observations, not empty.
        tidy (bool): Whether the extract is in the tidy shape.
        stored (bool): Whether the file exists and is not empty.

    Returns:
        pd.DataFrame: The rows added or revised (all of ``fresh`` when the
        file is created).
    """
    keys, values = _key_value(fresh, tidy=tidy)
    if stored:
        prior = pd.read_csv(path, nrows=0, dtype=str)
        _checked_text(_checked(prior, path, tidy=tidy), fresh, path)
    result = update_frame(
        path, fresh, keys, value_cols=values, number_cols=_numeric(values)
    )
    if not stored:
        _log.info("Created %s with %d rows", path, result.rows)
    elif not result.written:
        _log.info("%s is already up to date", path)
    else:
        _log.info(
            "Upserted %d new/revised rows into %s (%d rows total)",
            len(result.changes), path, result.rows,
        )  # fmt: skip
    return result.changes


def _no_wide(kwargs: Mapping[str, Any]) -> None:
    """
    This function refuses the wide shape for incremental updates.

    Args:
        kwargs (Mapping[str, Any]): The :meth:`OECD.data` arguments.

    Raises:
        ValueError: If ``wide`` is set.
    """
    if kwargs.get("wide"):
        msg = "Incremental updates keep the long or tidy shape, not wide=True."
        raise ValueError(msg)


def _key_value(fresh: pd.DataFrame, *, tidy: bool) -> tuple[list[str], list[str]]:
    """
    This function returns the key and compared columns of an extract.

    Args:
        fresh (pd.DataFrame): A freshly fetched frame.
        tidy (bool): Whether it is in the tidy shape.

    Returns:
        tuple[list[str], list[str]]: Key columns and value columns.
    """
    if tidy:
        dims = [c for c in fresh.columns if c not in {_DATE, *_TIDY_VALUES}]
        return [*dims, _DATE], [c for c in _TIDY_VALUES if c in fresh.columns]
    dims = _dimension_columns(fresh)
    fixed = {_KEY, _PERIOD, _DATE, *dims, *(f"{d}{_LABEL}" for d in dims)}
    return [_KEY, _DATE], [c for c in fresh.columns if c not in fixed]


def _keeps_text(existing: pd.DataFrame | str | Path) -> bool:
    """
    This function tells whether an extract has the column of values as published.

    Args:
        existing (pd.DataFrame | str | Path): The extract, or a path to its
            CSV (a missing or empty file has no columns).

    Returns:
        bool: True for ``obs_value_text`` (long) or ``value_text`` (tidy).
    """
    if not isinstance(existing, pd.DataFrame):
        path = Path(existing)
        if not path.exists() or path.stat().st_size == 0:
            return False
        existing = pd.read_csv(path, nrows=0, dtype=str)
    return not {_TEXT, _TIDY_TEXT}.isdisjoint(existing.columns)


def _numeric(values: Sequence[str]) -> list[str]:
    """
    This function returns the value columns to parse as numbers when reading a stored CSV.

    Args:
        values (Sequence[str]): The compared value columns.

    Returns:
        list[str]: ``obs_value`` or ``value``; attributes stay text.
    """
    return [c for c in values if c in {_VALUE, "value"}]


def _checked(prior: pd.DataFrame, path: str | Path, *, tidy: bool) -> pd.DataFrame:
    """
    This function checks that a stored extract has the shape being updated.

    Args:
        prior (pd.DataFrame): The stored rows.
        path (str | Path): Their file (or a description of them).
        tidy (bool): Whether the update is in the tidy shape.

    Returns:
        pd.DataFrame: ``prior`` unchanged.

    Raises:
        ValueError: If the file is in the other shape.
    """
    column = "value" if tidy else _VALUE
    if column not in prior.columns:
        shape = "tidy" if tidy else "long"
        msg = f"{path} has no {column!r} column; is it a {shape} extract?"
        raise ValueError(msg)
    return prior


def _checked_text(
    prior: pd.DataFrame, fresh: pd.DataFrame, source: str | Path
) -> pd.DataFrame:
    """
    This function refuses to add text values to an extract that has no column for them.

    Args:
        prior (pd.DataFrame): The stored rows (or only their columns).
        fresh (pd.DataFrame): The rows just fetched.
        source (str | Path): The stored file (or a description of it).

    Returns:
        pd.DataFrame: ``prior`` unchanged.

    Raises:
        ValueError: If ``fresh`` holds values that are not numbers and
            ``prior`` has no column for their text.
    """
    for column in (_TEXT, _TIDY_TEXT):
        if column in fresh.columns and column not in prior.columns:
            msg = (
                f"{source} has no {column!r} column, but some of the values the "
                "OECD sends for this query are not numbers. An extract without "
                "that column has lost such values (versions up to 0.2.0 left "
                "them empty): delete it and fetch it again."
            )
            raise ValueError(msg)
    return prior
