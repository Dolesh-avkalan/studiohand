#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Owner-run real internet smoke test without loading a model or Blender."""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "gateway"))
import worker_web

for tool, args in [
    ("web_search", {"query": "Blender Python API bpy mesh documentation"}),
    ("web_fetch", {"url": "https://example.com", "start_index": 0}),
]:
    result = worker_web.run(tool, args)
    print(json.dumps(result, ensure_ascii=True, indent=2), flush=True)
    if tool == "web_fetch" and "Example Domain" not in result["content"]:
        raise SystemExit("Fetch did not return the expected page")
    if tool == "web_search" and "http" not in result["content"]:
        raise SystemExit("Search did not return links")
print("Both public-web MCP servers passed.")
