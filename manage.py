"""Run a module from this source checkout, without requiring editable install.

Examples: python manage.py blindchess_v5.cli --help
          python manage.py unittest blindchess_v5.test_revision.TransportTests
This entry point itself does not select a model or start inference.
"""
from pathlib import Path
import runpy
import sys

if __name__ == "__main__":
    if len(sys.argv) < 2:
        raise SystemExit("Usage: python manage.py MODULE [arguments...]")
    sys.path.insert(0, str(Path(__file__).resolve().parent / "harness"))
    name, sys.argv = sys.argv[1], sys.argv[1:]
    runpy.run_module(name, run_name="__main__")
