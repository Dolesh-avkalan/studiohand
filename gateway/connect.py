# SPDX-License-Identifier: GPL-3.0-or-later
"""The text a person pastes to an AI agent so it can work through this Studiohand."""

import json
import sys
from pathlib import Path


def cli_command():
    if getattr(sys, "frozen", False):
        return f'& "{Path(sys.executable).parent / "studiohand-cli.exe"}"'
    return f'python "{Path(__file__).resolve().parent.parent / "client" / "client.py"}"'


def text(settings, remote=False):
    d = settings.data
    if not remote:
        # an agent on this PC reads the keys from the app's own settings: none in this text
        return f"""You can work in the production programs on this PC: Blender, ComfyUI and others ({d['gateway_name']}), through Studiohand.
Run its command line in PowerShell:

    {cli_command()} doctor

Then start with:

    {cli_command()} session start

It prints the projects, what is open and the list of commands; `app list` shows the programs. Add --help to any command for its options,
and use `capabilities --search WORD` before building a workaround.
Rules: look before you change (shot, inspect), give every change a --why, and tell me before big or lasting
changes. I allow some actions in the Studiohand window; if I say no, ask me.
Project files live in {d['workspace']}."""
    conn = json.dumps(settings.connection(remote=True), indent=1)
    return f"""PRIVATE: this text contains the keys to my PC. Never show, publish or commit it.

You can work in the production programs on my PC: Blender, ComfyUI and others ({d['gateway_name']}), through Studiohand.
1. Unzip the Studiohand agent kit you were given, or get the source. In its folder (Python 3.10 or newer):
   pip install cryptography
2. Save this as studiohand.json in the same folder, and keep it out of git:

{conn}

3. Run: python client/client.py doctor
4. Then: python client/client.py session start

Rules: look before you change (shot, inspect), give every change a --why, and tell me before big or lasting
changes. I allow some actions in the Studiohand window; if I say no, ask me."""
