"""This module tests pyoecd.cli; the network is faked throughout."""

from __future__ import annotations  # For postponed evaluation of annotations

import sys  # For faking the command-line arguments
from pathlib import Path  # For the temporary output paths
from typing import Any  # For the CLI fixture's loose type

import fire  # For running the CLI class through Fire
import pandas as pd  # For reading back the written CSV
import pytest  # For fixtures, monkeypatching and raises checks

from fakes import CLI, CLI_KEY, FakeOecd, load_fixture  # For the fake service's data
from pyoecd import OECD, structure  # For the client type and availability record
from pyoecd import cli as cli_module  # For the CLI module under test


# --------------------------------------------------------------------------- #
# Command line
# --------------------------------------------------------------------------- #
@pytest.fixture
def cli(client: OECD, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Any:
    """This function returns the CLI class, building the fake-backed client, run from ``tmp_path``."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(cli_module, "OECD", lambda: client)
    return cli_module._Cli


def test_cli_browsing(cli: Any) -> None:
    """This function checks that the dataflows, dimensions, codes, keys and availability commands work."""
    assert "Composite leading indicators" in fire.Fire(cli, command=["dataflows"])
    assert "DF_CLI" in fire.Fire(cli, command=["dataflows", "--search", "leading"])
    assert "CL_AREA" in fire.Fire(cli, command=["dimensions", CLI])
    assert "United States" in fire.Fire(
        cli, command=["codes", CLI, "ref_area", "--search", "united"]
    )
    assert "France" not in fire.Fire(
        cli, command=["codes", CLI, "ref_area", "--search", "euro"]
    )
    assert "Euro area" in fire.Fire(
        cli, command=["codes", CLI, "ref_area", "--search", "euro", "--all-codes"]
    )
    key = fire.Fire(
        cli, command=["build-key", CLI, "--dims", "ref_area=USA+DEU;freq=M"]
    )
    assert key == "USA+DEU.M......."
    text = fire.Fire(cli, command=["availability", CLI])
    assert "last updated  2026-11-09T11:29:45+00:00" in text
    assert "observations  240988" in text
    assert "periods       1947-01-01 to 2026-11-30" in text
    assert "REF_AREA      57 codes" in text
    assert fire.Fire(cli, command=["last-updated", CLI]) == "2026-11-09T11:29:45+00:00"


def test_cli_availability_text_without_values() -> None:
    """This function checks that missing fields print as dashes; long code lists are cut."""
    avail = structure.Availability(
        flow="A,B", updated=None, observations=None, start=None, end=None,
        codes={"X": tuple(f"C{i}" for i in range(15))},
    )  # fmt: skip
    text = cli_module._availability_text(avail)
    assert "last updated  -" in text
    assert "periods       - to -" in text
    assert text.endswith("C11 ...")


def test_cli_last_updated_unknown(cli: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """This function checks that a constraint without validFrom prints 'unknown'."""
    text = load_fixture("constraint_cli.xml").replace(
        'validFrom="2026-11-09T11:29:45Z"', ""
    )
    monkeypatch.setattr(OECD, "_request", lambda *a, **k: text)
    monkeypatch.setattr(cli_module, "OECD", OECD)
    assert fire.Fire(cli_module._Cli, command=["last-updated", CLI]) == "unknown"


def test_cli_data(cli: Any, tmp_path: Path, fake: FakeOecd) -> None:
    """This function checks that data in each shape is printed or written."""
    text = fire.Fire(cli, command=["data", CLI, CLI_KEY, "--start", "2026-06"])
    assert "obs_value" in text
    assert "ref_area_label" not in text  # only the main columns are printed
    assert fake.data_calls()[-1][1]["startPeriod"] == "2026-06"
    assert "IX" in fire.Fire(cli, command=["data", CLI, CLI_KEY, "--tidy"])
    wide = fire.Fire(cli, command=["data", CLI, CLI_KEY, "--wide"])
    assert "USA.M.LI.IX._Z.AA.IX._Z.H" in wide
    fire.Fire(
        cli,
        command=["data", CLI, "--dims", "ref_area=USA+DEU;freq=M;measure=LI;adjustment=AA;methodology=H",
                 "--last-n", "1", "--no-labels"],
    )  # fmt: skip
    assert fake.data_calls()[-1] == (
        f"data/{CLI},/{CLI_KEY}",
        {"format": "csvfile", "lastNObservations": "1"},
    )
    status = fire.Fire(cli, command=["data", CLI, CLI_KEY, "--out", "cli.csv"])
    assert status.endswith(f"-> {Path('outputs') / 'cli.csv'}")
    assert len(pd.read_csv(tmp_path / "outputs" / "cli.csv")) == 10
    assert fire.Fire(cli, command=["data", CLI, "XXX.M.LI...AA...H"]) == (
        "No observations."
    )


def test_cli_update_csv(cli: Any, fake: FakeOecd) -> None:
    """This function checks that update-csv creates the file, then reports nothing new."""
    command = ["update-csv", "cli.csv", CLI, CLI_KEY, "--start", "2026-01", "--tidy"]
    assert fire.Fire(cli, command=command) == (
        f"Wrote 10 new/revised rows -> {Path('outputs') / 'cli.csv'}"
    )
    again = ["update-csv", "cli.csv", CLI, CLI_KEY, "--lookback-days", "31", "--tidy"]
    assert fire.Fire(cli, command=again).startswith("Wrote 0 new/revised rows")
    assert fake.data_calls()[-1][1] == {
        "format": "csvfilewithlabels",
        "startPeriod": "2026-08-31",
    }


def test_dims_parsing() -> None:
    """This function checks that the --dims argument is parsed."""
    assert cli_module._dims(None) is None
    assert cli_module._dims("REF_AREA=USA+DEU; measure = LI;;") == {
        "REF_AREA": "USA+DEU",
        "measure": "LI",
    }
    with pytest.raises(ValueError, match="DIMENSION=CODE pairs"):
        cli_module._dims("REF_AREA")


@pytest.mark.parametrize("name", ["REF_AREA", " ref_area "])
def test_dims_refuse_a_name_given_twice(name: str) -> None:
    """This function checks that a repeated dimension is an error that shows the form for several codes."""
    text = name.strip()
    with pytest.raises(
        ValueError, match=rf"--dims names '{text}' twice.*'{text}=CODE1\+CODE2'"
    ):
        cli_module._dims(f"REF_AREA=USA;FREQ=M;{name}=DEU")


def test_main_turns_errors_into_exit_code(
    cli: Any, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """This function checks that an expected error prints one line and exits 1."""
    monkeypatch.setattr(
        sys, "argv", ["pyoecd-client", "data", CLI, CLI_KEY, "--start", "June"]
    )
    with pytest.raises(SystemExit) as excinfo:
        cli_module.main()
    assert excinfo.value.code == 1
    assert "Error: start='June' is not a period" in capsys.readouterr().err


def test_main_runs_and_logs_to_file(
    cli: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """This function checks that the log file collects the fetch summary."""
    monkeypatch.setattr(
        sys,
        "argv",
        ["x", "data", CLI, CLI_KEY, "--log-file", "run.log", "--log-level", "info"],
    )
    cli_module.main()
    log = (tmp_path / "outputs" / "run.log").read_text("utf-8")
    assert f"DSD_STES@DF_CLI/{CLI_KEY}: fetched 10 rows" in log


def test_cli_entry_point_runs_main(monkeypatch: pytest.MonkeyPatch) -> None:
    """This function checks that cli() runs main(), the console script's entry point."""
    calls: list[str] = []
    monkeypatch.setattr(cli_module, "main", lambda: calls.append("main"))
    cli_module.cli()
    assert calls == ["main"]
