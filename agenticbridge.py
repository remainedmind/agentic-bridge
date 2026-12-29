"""Start the installed package without trusting imports from the caller's project."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from bridge.cli import main

main()
