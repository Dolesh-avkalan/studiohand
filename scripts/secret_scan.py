#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Look for keys, private addresses and personal paths in the files and the whole git history.

    python scripts/secret_scan.py        # exit code 1 when something is found

Values are never printed, only where they are.
"""

import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
RULES = {
    "GitHub token": r"\b(?:gh[pousr]_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{40,})",
    "API key": r"\b(?:sk-[A-Za-z0-9_-]{24,}|hf_[A-Za-z0-9]{30,}|AIza[A-Za-z0-9_-]{35}|AKIA[A-Z0-9]{16}|xox[abp]-[A-Za-z0-9-]{20,})",
    "private key": r"-----BEGIN (?:[A-Z]+ )?PRIVATE KEY",
    "key in a setting": r"""(?i)["']?(?:relay_auth|e2e_key|auth_token|api_key|password|secret)["']?\s*[:=]\s*["'][A-Za-z0-9+/_=-]{20,}["']""",
    "login in an address": r"https?://[^/\s:@{}\"'<>]+:[^/\s@{}\"'<>]+@",
    "deployed broker": r"\b(?!studiohand-broker\b)[a-z0-9-]+\.[a-z0-9-]+\.workers\.dev",
    "personal folder": r"(?i)\b[A-Z]:[\\/]+Users[\\/]+(?!(?:you|name|me|public|default|\{|<|%))[a-z0-9._-]+",
    "e-mail address": r"\b[A-Za-z0-9._%+-]+@(?!example\.|users\.noreply\.github\.com|anthropic\.com)[A-Za-z0-9-]+\.(?:com|net|org|io|dev|in)\b",
}
RULES = {k: re.compile(v) for k, v in RULES.items()}
SKIP = (".ico", ".png", ".jpg", ".mp4", ".gif")


def git(*args):
    return subprocess.run(["git", *args], cwd=ROOT, capture_output=True, check=True).stdout


def scan(where, data):
    text = data.decode("utf-8", "replace")
    return [f"{where}:{text.count(chr(10), 0, m.start()) + 1}: {rule}"
            for rule, rx in RULES.items() for m in rx.finditer(text)]


def main():
    found = []
    for name in git("ls-files", "-co", "--exclude-standard", "-z").decode().split("\0"):
        f = ROOT / name
        if name and f.is_file() and not name.endswith(SKIP):
            found += scan(name, f.read_bytes())
    seen = set()
    for line in git("rev-list", "--all", "--objects").decode("utf-8", "replace").splitlines():
        sha, _, name = line.partition(" ")
        if not name or name.endswith(SKIP) or sha in seen:
            continue
        seen.add(sha)
        if git("cat-file", "-t", sha).strip() == b"blob":
            found += scan(f"history {sha[:8]} {name}", git("cat-file", "blob", sha))
    found += scan("commit messages", git("log", "--all", "--format=%B"))
    print("\n".join(found) or f"clean: working files and {len(seen)} objects in the history")
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main())
