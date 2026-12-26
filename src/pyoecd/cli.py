"""
This module provides the command-line interface for :mod:`pyoecd`, built with python-fire.

The ``pyoecd-client`` console script and ``python -m pyoecd`` both run
:func:`cli`, which calls :func:`main`; each method of :class:`_Cli` is a
subcommand.

Command line:
    pyoecd-client dataflows --search "leading indicator"
    pyoecd-client data DSD_STES@DF_CLI USA.M.LI...AA...H --start 2024 --out cli.csv
    pyoecd-client update-csv cli.csv DSD_STES@DF_CLI USA.M.LI...AA...H --tidy
"""

from __future__ import annotations  # For postponed evaluation of annotations

import io  # For spotting text streams to reconfigure
import sys  # For the standard streams
from typing import TYPE_CHECKING  # For imports needed only by the type checker

import requests  # For the HTTP errors the CLI reports

# Shared plumbing of the wrappers (logging, retries, frames, CLI).
from wrapkit.cli import (
    as_text,  # For passing Fire values on as text
    resolve_out,  # For sending bare file names to outputs/
    run,  # For running the Fire CLI with one-line errors
    set_parse_fns,  # For keeping raw arguments as text
)
from wrapkit.io import write_frame  # For writing a result to a file
from wrapkit.log import configure_logging  # For the CLI's console and file logging

from pyoecd.client import (
    _LOOKBACK_DAYS,  # For the default look-back window
    OECD,  # For the client the commands use
    _log,  # For the package's logger
)
from pyoecd.frames import _main_columns  # For the columns printed for a long frame

if TYPE_CHECKING:
    import pandas as pd  # For the frame and timestamp types

    from pyoecd.structure import Availability  # For the availability record type

# Marks the handlers the CLI installs, so reconfiguring replaces them.
_CLI_HANDLER_FLAG = "_pyoecd_cli_handler"


# --------------------------------------------------------------------------- #
# Command line
# --------------------------------------------------------------------------- #
# Bare boolean flags pinned to True by main(), so ``--tidy`` works anywhere.
_BOOL_FLAGS = ("tidy", "wide", "no_labels", "all_codes")

# CLI arguments kept as typed: python-fire would read ``2024-06`` as a
# subtraction, ``001`` as 1 and ``USA,DEU`` as a tuple.
_RAW_TEXT_ARGS = (
    "flow",
    "key",
    "dims",
    "dimension",
    "search",
    "start",
    "end",
    "path",
    "out",
)


def _dims(value: str | None) -> dict[str, str] | None:
    """
    This function parses the CLI's ``--dims`` argument.

    Args:
        value (str | None): ``REF_AREA=USA+DEU;MEASURE=LI``.

    Returns:
        dict[str, str] | None: Dimension id to its key part, or ``None``.

    Raises:
        ValueError: If a pair has no ``=``, or a dimension comes twice.
    """
    if value is None:
        return None
    pairs: dict[str, str] = {}
    for part in str(value).split(";"):
        if not part.strip():
            continue
        name, sep, codes = part.partition("=")
        if not sep:
            msg = f"--dims takes DIMENSION=CODE pairs separated by ';', got {part!r}."
            raise ValueError(msg)
        dim = name.strip()
        if dim.upper() in {known.upper() for known in pairs}:
            msg = (
                f"--dims names '{dim}' twice. Give several codes of one "
                f"dimension as '{dim}=CODE1+CODE2'."
            )
            raise ValueError(msg)
        pairs[dim] = codes.strip()
    return pairs


def _availability_text(avail: Availability) -> str:
    """
    This function renders an :class:`Availability` for the CLI.

    Args:
        avail (Availability): The availability.

    Returns:
        str: One line per field, then one per dimension.
    """

    def day(stamp: pd.Timestamp | None) -> str:
        """
        This function formats a period bound.

        Args:
            stamp (pd.Timestamp | None): The bound.

        Returns:
            str: The ISO day, or ``-``.
        """
        return stamp.date().isoformat() if stamp is not None else "-"

    lines = [
        f"flow          {avail.flow}",
        f"last updated  {avail.updated.isoformat() if avail.updated is not None else '-'}",
        f"observations  {avail.observations if avail.observations is not None else '-'}",
        f"periods       {day(avail.start)} to {day(avail.end)}",
    ]
    lines.extend(
        f"{dim:<13} {len(codes)} codes: {' '.join(codes[:12])}{' ...' if len(codes) > 12 else ''}"  # ruff: ignore[magic-value-comparison] - codes shown per line
        for dim, codes in avail.codes.items()
    )
    return "\n".join(lines)


class _Cli:
    """
    This class is the command-line facade over :class:`OECD`, exposed through python-fire.

    Each method becomes a subcommand. Tables are returned as text; with
    ``--out`` the result is written instead (the suffix picks CSV, Excel,
    Parquet or JSON) and a bare filename goes into ``outputs/``. A series is
    chosen by a key string or by ``--dims "REF_AREA=USA+DEU;MEASURE=LI"``.

    The constructor's parameters become global flags, accepted with any
    command: ``--log-level`` and ``--log-file``.
    """

    def __init__(self, log_level: str = "WARNING", log_file: str | None = None) -> None:
        """
        This method sets up CLI logging and a default :class:`OECD` client.

        Tests replace ``OECD`` with a client fed by a fake service.

        Args:
            log_level (str): Console log threshold: ``DEBUG``, ``INFO``,
                ``WARNING`` (default, quiet) or ``ERROR``. Log lines go to
                stderr, so command output on stdout stays clean.
            log_file (str | None): Append a full DEBUG log with timestamps to
                this file. A bare filename is written into ``outputs/``.
        """
        configure_logging(
            _log,
            log_level,
            resolve_out(log_file) if log_file else None,
            flag=_CLI_HANDLER_FLAG,
        )
        self._oecd = OECD()

    @staticmethod
    def _show(frame: pd.DataFrame, out: str | None, *, long: bool = False) -> str:
        """
        This method renders a frame as text, or writes it to ``out``.

        Args:
            frame (pd.DataFrame): The result.
            out (str | None): Destination; the suffix picks the format.
            long (bool): A long frame: print only its main columns.

        Returns:
            str: The table, or a status line naming the file written.
        """
        if out:
            written = write_frame(frame, resolve_out(out))
            _log.info("Wrote %d rows to %s", len(frame), written)
            return f"Wrote {len(frame):,} rows -> {written}"
        if frame.empty:
            return "No observations."
        if long:
            frame = frame[_main_columns(frame)]
        return frame.to_string(index=False)

    def dataflows(self, search: str | None = None, out: str | None = None) -> str:
        """
        This method lists the OECD's dataflows.

        Args:
            search (str | None): Text to look for in the agency, id or name.
            out (str | None): Write here instead of printing.

        Returns:
            str: The listing, or a status line when ``out`` is used.
        """
        return self._show(self._oecd.dataflows(search), out)

    def dimensions(self, flow: str) -> str:
        """
        This method describes a dataflow's key dimensions.

        Args:
            flow (str): The dataflow.

        Returns:
            str: The table rendered as text.
        """
        return self._oecd.dimensions(flow).to_string(index=False)

    def codes(
        self,
        flow: str,
        dimension: str,
        search: str | None = None,
        out: str | None = None,
        *,
        all_codes: bool = False,
    ) -> str:
        """
        This method lists the codes of a dimension or coded attribute.

        Args:
            flow (str): The dataflow.
            dimension (str): The dimension or attribute id.
            search (str | None): Text to look for in the code or name.
            out (str | None): Write here instead of printing.
            all_codes (bool): List the whole code list, not only the codes
                with data.

        Returns:
            str: The listing, or a status line when ``out`` is used.
        """
        frame = self._oecd.codes(flow, dimension, search, with_data=not all_codes)
        return self._show(frame, out)

    def build_key(self, flow: str, dims: str | None = None) -> str:
        """
        This method builds a series key from dimension values.

        Args:
            flow (str): The dataflow.
            dims (str | None): ``DIMENSION=CODE`` pairs separated by ``;``.

        Returns:
            str: The key.
        """
        return self._oecd.build_key(flow, _dims(dims))

    def availability(self, flow: str) -> str:
        """
        This method shows when a dataflow was last updated and what it holds.

        Args:
            flow (str): The dataflow.

        Returns:
            str: Update time, observation count, periods and codes with data.
        """
        return _availability_text(self._oecd.availability(flow))

    def last_updated(self, flow: str) -> str:
        """
        This method shows when a dataflow's data last changed.

        Args:
            flow (str): The dataflow.

        Returns:
            str: The UTC timestamp, or ``unknown``.
        """
        stamp = self._oecd.last_updated(flow)
        return stamp.isoformat() if stamp is not None else "unknown"

    def data(
        self,
        flow: str,
        key: str | None = None,
        start: str | None = None,
        end: str | None = None,
        dims: str | None = None,
        first_n: int | None = None,
        last_n: int | None = None,
        out: str | None = None,
        *,
        tidy: bool = False,
        wide: bool = False,
        no_labels: bool = False,
    ) -> str:
        """
        This method fetches data and prints them or writes them to ``out``.

        Args:
            flow (str): The dataflow.
            key (str | None): The key string; or use ``--dims``.
            start (str | None): Inclusive first period.
            end (str | None): Inclusive last period.
            dims (str | None): ``DIMENSION=CODE`` pairs separated by ``;``.
            first_n (int | None): Observations per series from the first.
            last_n (int | None): Observations per series from the latest.
            out (str | None): Write here instead of printing.
            tidy (bool): Return the tidy long shape.
            wide (bool): Return one column per series.
            no_labels (bool): Leave the label columns out.

        Returns:
            str: The rendered table (main columns of the long shape), or a
            status line when ``out`` is used.
        """
        frame = self._oecd.data(
            flow, _dims(dims) if dims else key, as_text(start), as_text(end),
            first_n=first_n, last_n=last_n, labels=not no_labels, wide=wide,
            tidy=tidy,
        )  # fmt: skip
        return self._show(frame, out, long=not (tidy or wide))

    def update_csv(
        self,
        path: str,
        flow: str,
        key: str | None = None,
        start: str | None = None,
        end: str | None = None,
        dims: str | None = None,
        lookback_days: int = _LOOKBACK_DAYS,
        *,
        tidy: bool = False,
        no_labels: bool = False,
    ) -> str:
        """
        This method updates a CSV incrementally and reports the row count.

        Args:
            path (str): CSV to create or update; a bare name goes to ``outputs/``.
            flow (str): The dataflow.
            key (str | None): The key string; or use ``--dims``.
            start (str | None): Inclusive first period.
            end (str | None): Inclusive last period.
            dims (str | None): ``DIMENSION=CODE`` pairs separated by ``;``.
            lookback_days (int): Days re-fetched before the earliest of the
                series' last stored dates.
            tidy (bool): Keep the CSV in the tidy long shape.
            no_labels (bool): Leave the label columns out of a long CSV.

        Returns:
            str: A status line with the number of rows added or revised.
        """
        path = resolve_out(path)
        changed = self._oecd.update_csv(
            path, flow, _dims(dims) if dims else key, start=as_text(start),
            end=as_text(end), lookback_days=lookback_days, tidy=tidy,
            labels=not no_labels,
        )  # fmt: skip
        return f"Wrote {len(changed):,} new/revised rows -> {path}"


# Fire stores parse functions on the methods themselves; registering them here
# means fire.Fire(_Cli, ...) behaves the same in tests as through main().
set_parse_fns(_Cli, dict.fromkeys(_RAW_TEXT_ARGS, str))


def main() -> None:
    """
    This function runs the Fire-generated command-line interface.

    An expected error (bad key, period or argument type, unknown dimension,
    missing output folder, HTTP failure, bot challenge) prints a concise
    ``Error: ...`` message on stderr and exits with code 1 (a
    :class:`SystemExit`); the traceback goes to the log.
    """
    run(
        _Cli,
        name="pyoecd-client",
        logger=_log,
        expected=(
            ValueError,
            TypeError,
            RuntimeError,
            OSError,
            requests.RequestException,
        ),
        bool_flags=_BOOL_FLAGS,
    )


def _utf8_pipes() -> None:
    """
    This function writes UTF-8 to stdout and stderr when they are pipes or files.

    On Windows, Python writes to a pipe or a file in the ANSI code page
    (cp1252), so text outside it piped to another program or redirected to a
    file arrives garbled. An interactive console is left alone: Python already
    writes Unicode to it. The original streams are changed, as colorama
    (imported with colorlog) wraps ``sys.stdout`` on Windows and writes through
    to them.
    """
    for stream in (sys.__stdout__, sys.__stderr__):
        if isinstance(stream, io.TextIOWrapper) and not stream.isatty():
            stream.reconfigure(encoding="utf-8")


def cli() -> None:
    """
    This function runs the ``pyoecd-client`` console script (and ``python -m pyoecd``).

    The console-script wrapper passes the entry point's return value to
    ``sys.exit``; this returns ``None``, so a successful command exits 0
    after Fire has printed its output. Piped output is UTF-8.
    """
    _utf8_pipes()
    main()
