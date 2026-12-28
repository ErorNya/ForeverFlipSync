"""The checks every commit and CI run, the same on Windows and Linux: pyflakes, then the tests.

    python tools/check.py           pyflakes and every test
    python tools/check.py pipeline  pyflakes and tests/test_*pipeline*.py only
    python tools/check.py --tests   the tests without pyflakes (a word after it narrows them too)

Each test file runs in a process of its own, a few at a time (FF_JOBS sets how many), because the
files that open the window wait more than they work. Run it with the Python that has
requirements-dev.txt installed. The tests run the addon's Lua from the sibling checkout (../addon),
as tests/_setup.py finds it."""

import os
import pathlib
import re
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor

ROOT = pathlib.Path(__file__).resolve().parent.parent
SLOWEST = ("test_sync_tray.py", "test_sync_theme.py")  # started first, so nothing waits for them at the end


def jobs() -> int:
    given = os.environ.get("FF_JOBS", "").strip()
    if given.isdigit() and int(given) > 0:
        return int(given)
    return max(1, min(4, os.cpu_count() or 1))


def one_file(tests: pathlib.Path, name: str) -> "subprocess.CompletedProcess[str]":
    return subprocess.run([sys.executable, "-B", "-m", "unittest", "discover", "-s", str(tests), "-p", name, "-q"],
                          cwd=tests.parent, capture_output=True, text=True, encoding="utf-8", errors="replace")


def run_tests(pattern: str, tests: pathlib.Path = ROOT / "tests") -> int:
    names = sorted((p.name for p in tests.glob(pattern)), key=lambda name: (name not in SLOWEST, name))
    if not names:
        print(f"[sync] no test file matches {pattern}", file=sys.stderr)
        return 2
    with ThreadPoolExecutor(jobs()) as pool:
        results = list(pool.map(lambda name: one_file(tests, name), names))
    failed = [(name, r) for name, r in zip(names, results) if r.returncode != 0]
    for name, r in failed:
        print(f"[sync] {name} failed\n{r.stdout[-4000:]}{r.stderr[-8000:]}", file=sys.stderr)

    def total(what: str) -> int:
        return sum(int(n) for r in results for n in re.findall(what, r.stderr))
    print(f"[sync] {total(r'Ran ([0-9]+) test')} tests in {len(names)} files, "
          f"{total(r'skipped=([0-9]+)')} skipped, {len(failed)} files failed")
    return 1 if failed else 0


def main(argv: list[str]) -> int:
    words = [word for word in argv if word != "--tests"]
    if words == argv:
        sources = sorted(p.name for p in ROOT.glob("*.py")) + ["tests", "tools"]
        flakes = subprocess.run([sys.executable, "-B", "-m", "pyflakes", *sources], cwd=ROOT)
        if flakes.returncode != 0:
            print("[sync] pyflakes found problems", file=sys.stderr)
            return flakes.returncode
    return run_tests(f"test_*{words[0]}*.py" if words else "test_*.py")


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
