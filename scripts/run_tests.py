#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Run every test file in its own process (no Blender or ComfyUI needed)."""

import os
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def main():
    failed = []
    with tempfile.TemporaryDirectory() as home:     # never the person's real settings
        env = {**os.environ, "STUDIOHAND_HOME": home, "PYTHONUTF8": "1"}
        for f in sorted((ROOT / "tests").glob("test_*.py")):
            r = subprocess.run([sys.executable, str(f)], cwd=ROOT, env=env, capture_output=True, text=True,
                               encoding="utf-8", errors="replace")
            print(f"{'ok    ' if r.returncode == 0 else 'FAILED'} {f.name}")
            if r.returncode:
                failed.append(f.name)
                print(r.stdout[-3000:] + r.stderr[-6000:])
    print(f"{len(failed)} failed" if failed else "all passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
