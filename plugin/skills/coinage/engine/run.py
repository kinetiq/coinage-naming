"""Entry point: python run.py <command> [options]. Adds the engine folder to sys.path so no install is needed."""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from coinage.cli import main  # noqa: E402

if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
