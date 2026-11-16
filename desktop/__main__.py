"""``python -m desktop`` and the PyInstaller entry point (absolute imports: it also runs as a
plain script inside the frozen app)."""

import multiprocessing
import sys

from desktop.launcher import main

if __name__ == "__main__":
    # A frozen Windows app re-runs this script for every child process the workbench spawns
    # (e.g. a compute worker); freeze_support() turns those runs into the child.
    multiprocessing.freeze_support()
    sys.exit(main())
