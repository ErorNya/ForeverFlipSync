"""The checks every commit and CI run, the same on Windows and Linux: pyflakes, then the tests.

    python tools/check.py          pyflakes and every test
    python tools/check.py pipeline pyflakes and tests/test_*pipeline*.py only

Run it with the Python that has requirements-dev.txt installed. The tests run the addon's Lua from
the sibling checkout (../addon), as tests/_setup.py finds it."""

import pathlib
import subprocess
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent


def main(argv: list[str]) -> int:
    sources = sorted(p.name for p in ROOT.glob("*.py")) + ["tests", "tools"]
    flakes = subprocess.run([sys.executable, "-B", "-m", "pyflakes", *sources], cwd=ROOT)
    if flakes.returncode != 0:
        print("[sync] pyflakes found problems", file=sys.stderr)
        return flakes.returncode
    pattern = f"test_*{argv[0]}*.py" if argv else "test_*.py"
    tests = subprocess.run([sys.executable, "-B", "-m", "unittest", "discover", "-s", "tests", "-p", pattern, "-q"],
                           cwd=ROOT)
    if tests.returncode != 0:
        print("[sync] tests failed", file=sys.stderr)
    return tests.returncode


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
