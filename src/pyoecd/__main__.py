"""
Module entry point enabling ``python -m pyoecd``.

Running the package as a module delegates to :func:`pyoecd.core.main`, which
launches the Fire-generated command-line interface, the same as the
``pyoecd-client`` console script.
"""

from __future__ import annotations

from pyoecd.core import main

if __name__ == "__main__":
    main()
