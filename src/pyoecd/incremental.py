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

# The columns that say what a series' values are measured in, where they are
# attributes: a change in one of them under the same key means that the whole
# series was converted. The tidy shape has only ``unit``.
_UNITS = (
    "unit",
    "unit_measure",
    "unit_mult",
    "currency",
    "base_per",
    "ref_year_price",
)

# A series counts as converted, too, when at least this many values changed by
# one factor: their ratios differ by less than a tenth of the change itself,
# and the change is more than 0.1 %.
_MIN_RATIOS = 3
_MAX_SPREAD = 0.1
_MIN_CHANGE = 0.001

# In a key for several series, a dimension with more codes than this becomes a
# wildcard, which keeps the address short.
_MAX_CODES = 30

# The most series a log message names.
_MAX_NAMES = 5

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
    stored = _checked(_stored_rows(path), path, tidy=tidy)
    dates = _dates(stored)
    last = dates.groupby(_series(stored, tidy=tidy)).max().dropna()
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
    compared for revisions. A stored file with other columns (labels switched
    on or off, other dimensions) raises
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


def _stored_rows(path: Path) -> pd.DataFrame:
    """
    This function reads a stored extract as text.

    Args:
        path (Path): The stored CSV (it exists and is not empty).

    Returns:
        pd.DataFrame: The rows; only empty cells are missing (``NA`` is a
        code, Namibia).
    """
    return pd.read_csv(path, dtype=str, keep_default_na=False, na_values=[""])


def _dates(frame: pd.DataFrame) -> pd.Series:
    """
    This function returns the dates of an extract as timestamps.

    Args:
        frame (pd.DataFrame): Stored or fetched rows.

    Returns:
        pd.Series: The dates without a time zone, missing where a row has
        none.
    """
    return pd.to_datetime(frame[_DATE], format="ISO8601").dt.tz_localize(None)


def _series(frame: pd.DataFrame, *, tidy: bool) -> pd.Series:
    """
    This function names the series of each row by its key.

    Args:
        frame (pd.DataFrame): Stored or fetched rows of an extract.
        tidy (bool): Whether they are in the tidy shape, where the dimensions
            joined by dots give the key.

    Returns:
        pd.Series: The keys, same index.
    """
    if frame.empty:
        return pd.Series(index=frame.index, dtype=str)
    if not tidy:
        return frame[_KEY]
    dims = [c for c in frame.columns if c not in {_DATE, *_TIDY_VALUES}]
    codes = frame[dims].fillna("").astype(str)
    return codes[dims[0]].str.cat(codes[dims[1:]], sep=".")


def _withdrawn(
    prior: pd.DataFrame,
    fresh: pd.DataFrame,
    bounds: tuple[pd.Timestamp | None, pd.Timestamp | None],
    *,
    tidy: bool,
) -> list[str]:
    """
    This function lists the stored series that an answer should hold and does not.

    Args:
        prior (pd.DataFrame): The stored rows.
        fresh (pd.DataFrame): The fetched rows.
        bounds (tuple[pd.Timestamp | None, pd.Timestamp | None]): The first
            day asked for and the day after the last one.
        tidy (bool): Whether both are in the tidy shape.

    Returns:
        list[str]: The keys of the series with a stored row inside the
        bounds, wherever its period ends (none is longer than a year), and
        without any row in the answer.
    """
    start, after = bounds
    dates = _dates(prior)
    inside = pd.Series(data=True, index=prior.index)
    if start is not None:
        inside &= dates >= start
    if after is not None:
        inside &= dates <= after - pd.DateOffset(years=1)
    served = set(_series(fresh, tidy=tidy))
    return sorted(set(_series(prior[inside], tidy=tidy)) - served)


def _cut_short(
    prior: pd.DataFrame, fresh: pd.DataFrame, start: pd.Timestamp | None, *, tidy: bool
) -> tuple[list[str], list[str]]:
    """
    This function lists the series whose rows before ``start`` the stored extract lacks or has in another unit.

    Args:
        prior (pd.DataFrame): The stored rows.
        fresh (pd.DataFrame): The rows fetched from ``start`` on.
        start (pd.Timestamp | None): The first day asked for.
        tidy (bool): Whether both are in the tidy shape.

    Returns:
        tuple[list[str], list[str]]: The series new to the extract, and those
        whose unit or base has changed. Both are empty when the answer covers
        every stored date, or has other columns (``update_frame`` refuses it).
    """
    first = _dates(prior).min()
    if start is None or pd.isna(first) or start <= first:
        return [], []
    if fresh.empty or set(prior.columns) != set(fresh.columns):
        return [], []
    then, now = _measured(prior, tidy=tidy), _measured(fresh, tidy=tidy)
    new = sorted(set(now["series"]) - set(then["series"]))
    return new, _converted(then, now)


def _measured(frame: pd.DataFrame, *, tidy: bool) -> pd.DataFrame:
    """
    This function reduces an extract to series, date, value and unit.

    Args:
        frame (pd.DataFrame): Stored or fetched rows.
        tidy (bool): Whether they are in the tidy shape.

    Returns:
        pd.DataFrame: Columns ``[series, date, value, unit]``; ``unit`` joins
        every column that says what the value is measured in.
    """
    units = pd.Series("", index=frame.index)
    for column in _UNITS:
        if column in frame.columns:
            units = units + "|" + frame[column].fillna("").astype(str)
    return pd.DataFrame(
        {
            "series": _series(frame, tidy=tidy).astype(str),
            "date": _dates(frame),
            "value": pd.to_numeric(
                frame["value" if tidy else _VALUE], errors="coerce"
            ).astype("float64"),
            "unit": units.astype(str),
        }
    )


def _converted(then: pd.DataFrame, now: pd.DataFrame) -> list[str]:
    """
    This function lists the series that were moved to another unit, currency or base.

    The OECD keeps the key when a country adopts the euro or when the
    reference year moves, and converts the whole series. A unit column tells;
    the tidy shape has no currency and no base year, so values that all
    changed by one factor tell as well.

    Args:
        then (pd.DataFrame): The stored rows (see :func:`_measured`).
        now (pd.DataFrame): The fetched rows.

    Returns:
        list[str]: The keys.
    """
    both = then.merge(now, on=["series", "date"], suffixes=("_then", "_now"))
    relabelled = both.loc[both["unit_then"] != both["unit_now"], "series"]
    ratio = both["value_now"] / both["value_then"].where(both["value_then"] != 0)
    seen = ratio.groupby(both["series"]).agg(["count", "min", "max", "median"])
    change = (seen["median"] - 1).abs()
    one_factor = (
        (seen["count"] >= _MIN_RATIOS)
        & (change > _MIN_CHANGE)
        & (seen["max"] - seen["min"] < _MAX_SPREAD * change)
    )
    return sorted({*relabelled, *seen.index[one_factor]})


def _left_behind(
    prior: pd.DataFrame, fresh: pd.DataFrame, series: Sequence[str], *, tidy: bool
) -> list[str]:
    """
    This function lists the stored rows of converted series that the OECD no longer serves.

    Args:
        prior (pd.DataFrame): The stored rows.
        fresh (pd.DataFrame): Every row fetched.
        series (Sequence[str]): The converted series.
        tidy (bool): Whether both are in the tidy shape.

    Returns:
        list[str]: One key per row that stays in the old unit.
    """
    then, now = _measured(prior, tidy=tidy), _measured(fresh, tidy=tidy)
    mine = then[then["series"].isin(series)]
    found = mine.merge(now, on=["series", "date"], how="left", indicator=True)
    return found.loc[found["_merge"] == "left_only", "series"].tolist()


def _series_key(series: Sequence[str]) -> str:
    """
    This function builds one key that asks for several series.

    Args:
        series (Sequence[str]): Their keys.

    Returns:
        str: The codes of each dimension joined by ``+``, or a wildcard for
        an empty code or more than ``_MAX_CODES`` codes. It may match other
        series too.
    """
    parts = [
        sorted(set(codes))
        for codes in zip(*(s.split(".") for s in series), strict=True)
    ]
    return ".".join(
        "" if "" in codes or len(codes) > _MAX_CODES else "+".join(codes)
        for codes in parts
    )


def _names(series: Sequence[str]) -> str:
    """
    This function lists series for a log message.

    Args:
        series (Sequence[str]): Their keys.

    Returns:
        str: The first few, and the number of the others.
    """
    named = ", ".join(series[:_MAX_NAMES])
    others = len(series) - _MAX_NAMES
    return f"{named} and {others} more" if others > 0 else named


def _warn_cut_short(
    source: str | Path, prior: pd.DataFrame, series: Sequence[str]
) -> None:
    """
    This function warns that a chosen ``start`` leaves out earlier rows of some series.

    Args:
        source (str | Path): The stored file (or a description of it).
        prior (pd.DataFrame): The stored rows.
        series (Sequence[str]): The series that are new to it or were
            converted; nothing is logged for none.
    """
    if series:
        _log.warning(
            "Series new to %s, or with another unit or base than there: %s. The "
            "start you gave leaves out their earlier rows; update once with "
            "start='%s' to read them.",
            source, _names(series), _dates(prior).min().date(),
        )  # fmt: skip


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
                "OECD sends for this query are not numbers. Versions up to 0.2.0 "
                "left such values empty, so the extract may lack some: delete it "
                "and fetch it again."
            )
            raise ValueError(msg)
    return prior
