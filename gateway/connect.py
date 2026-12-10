# SPDX-License-Identifier: GPL-3.0-or-later
"""The text a person pastes to an AI agent so it can work through this Studiohand."""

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
If your sandbox blocks this program or the network (Codex does), ask me to let you run this one program outside it.
Rules: look before you change (shot, inspect) and give every change a --why. You decide when to ask me, here in
this chat. If I say what needs my OK and what doesn't, follow that.
Project files live in {d['workspace']}."""
    if not d["broker_url"]:
        raise ValueError("Set a broker address in Settings first")
    return f"""Connect to the production programs on my PC through Studiohand: {d['broker_url']}
Open that address: it tells you how. I will give you the code it asks for."""
