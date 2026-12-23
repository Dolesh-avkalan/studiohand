#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Owner-run real internet smoke test without loading a model or Blender."""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "gateway"))
import worker_web

failures = []
for tool, args, expected in [
    ("web_search", {"query": "Blender Python API bpy mesh documentation"}, "https://"),
    ("web_fetch", {"url": "https://example.com", "start_index": 0}, "documentation examples"),
]:
    try:
        result = worker_web.run(tool, args)
        print(json.dumps(result, ensure_ascii=True, indent=2), flush=True)
        if (tool == "web_search" and not result.get("result_count")) or (tool == "web_fetch" and (expected not in result["content"].casefold() and "example domain" not in result["content"].casefold())):
            raise ValueError("response did not contain expected page content or links")
    except (OSError, ValueError) as error:
        failures.append(tool)
        print(f"{tool}: FAILED: {error}", file=sys.stderr, flush=True)
if failures:
    raise SystemExit("Public-web smoke failed: " + ", ".join(failures))
print("Both Tavily MCP tools passed.")
