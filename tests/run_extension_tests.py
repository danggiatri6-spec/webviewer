#!/usr/bin/env python3
"""Run every extension unit-test suite (extensions/_sdk + each extension module).

Each test file runs in its own Python process so sys.path / sys.modules from
one module can never leak into another. Used standalone and as a ctest entry:

    python3 tests/run_extension_tests.py
"""
from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def main() -> int:
    files = sorted(ROOT.glob("extensions/*/tests/test_*.py"))
    if not files:
        print("no extension tests found", file=sys.stderr)
        return 2
    total_run = 0
    failed = []
    for path in files:
        rel = path.relative_to(ROOT)
        proc = subprocess.run([sys.executable, str(path)], cwd=str(ROOT), capture_output=True, text=True)
        out = (proc.stdout or "") + (proc.stderr or "")
        m = re.search(r"Ran (\d+) tests?", out)
        ran = int(m.group(1)) if m else 0
        total_run += ran
        status = "ok" if proc.returncode == 0 else f"FAILED rc={proc.returncode}"
        print(f"{str(rel):<52} {ran:>3} tests  {status}")
        if proc.returncode != 0:
            failed.append(str(rel))
            print(out)
    print(f"\n{len(files)} suites, {total_run} tests, {len(failed)} failed")
    return 0 if not failed else 1


if __name__ == "__main__":
    sys.exit(main())