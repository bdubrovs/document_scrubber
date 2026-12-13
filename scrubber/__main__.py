"""
Entry point for `python -m scrubber`.

WHERE IT SITS
    Python runs this file when the package is started with `-m`. It only
    hands control to cli.main() and exits with the code it returns.
"""

import sys

from scrubber.cli import main

if __name__ == "__main__":
    sys.exit(main())
