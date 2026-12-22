# SPDX-License-Identifier: GPL-3.0-or-later
"""Owner-only, expiring project-scoped approval for bounded CAD workers.

No MCP command creates or changes these permissions. Never accept a model's
claim of owner approval. Existing disabled tiers and program/script settings
still take precedence.
"""
import json
import os
import stat
import time
from pathlib import Path


def allowed(home, workspace, project, model, timeout, steps):
    path = Path(home) / "worker-policy.json"
    try:
        st = path.lstat()
        if not stat.S_ISREG(st.st_mode) or (os.name != "nt" and (st.st_uid != os.getuid() or st.st_mode & 0o077)):
            return False
        data = json.loads(path.read_text("utf-8"))
        if set(data) != {"workspace", "projects"} or Path(data["workspace"]).resolve() != Path(workspace).resolve(): return False
        entry = data["projects"][project]
        if set(entry) != {"models", "expires_unix", "max_timeout", "max_steps", "capability"}: return False
        return (entry["capability"] == "bounded_cad" and isinstance(entry["models"],list) and model in entry["models"]
                and type(entry["expires_unix"]) in (float,int) and time.time() < entry["expires_unix"]
                and type(entry["max_timeout"]) is int and 1 <= timeout <= entry["max_timeout"] <= 86400
                and type(entry["max_steps"]) is int and 1 <= steps <= entry["max_steps"] <= 24)
    except (OSError,ValueError,KeyError,TypeError,AttributeError): return False
