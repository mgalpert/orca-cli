"""Module entrypoint for `python -m orca_cli`."""

import sys
from orca_cli.cli import main

if __name__ == "__main__":
    sys.exit(main())
