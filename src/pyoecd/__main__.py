"""
This module runs the command-line interface as ``python -m pyoecd``.

The ``pyoecd-client`` console script runs the same :func:`pyoecd.cli.cli`.
"""

from pyoecd.cli import cli  # For the CLI entry point

if __name__ == "__main__":
    cli()
