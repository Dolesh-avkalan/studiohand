# SPDX-License-Identifier: GPL-3.0-or-later
"""Studiohand-Setup.exe: copies the program to the person's own programs folder, adds it
to the Start menu and opens it. No administrator rights. Run it again to update."""

import ctypes
import os
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

HERE = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))
HIDE = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def say(text, icon=0x40):
    if "--quiet" not in sys.argv:
        ctypes.windll.user32.MessageBoxW(None, text, "Studiohand", icon)


def powershell(script, **env):
    return subprocess.run(["powershell", "-NoProfile", "-Command", script], creationflags=HIDE, capture_output=True,
                          text=True, env={**os.environ, **env}).returncode


def main():
    target = Path(os.environ.get("STUDIOHAND_INSTALL_DIR")
                  or Path(os.environ["LOCALAPPDATA"]) / "Programs" / "Studiohand")
    if target.exists() and not (target / "Studiohand.exe").exists() and any(target.iterdir()):
        return say(f"{target} holds other files. Nothing was changed.", 0x10)
    new, old = target.with_name(target.name + ".new"), target.with_name(target.name + ".old")
    for d in (new, old):
        shutil.rmtree(d, ignore_errors=True)
    new.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(HERE / "studiohand.zip") as z:     # made by the build, shipped inside this file
        z.extractall(new)
    try:
        if target.exists():
            target.rename(old)
        new.rename(target)
    except OSError:
        if old.exists() and not target.exists():
            old.rename(target)
        shutil.rmtree(new, ignore_errors=True)
        return say("Studiohand is open. Close it, then run this setup again.", 0x30)
    shutil.rmtree(old, ignore_errors=True)
    exe = target / "Studiohand.exe"
    if "--no-shortcut" not in sys.argv:
        powershell("$s=(New-Object -ComObject WScript.Shell).CreateShortcut([Environment]::GetFolderPath('Programs')"
                   "+'\\Studiohand.lnk');$s.TargetPath=$env:SH_EXE;$s.WorkingDirectory=$env:SH_DIR;$s.Save()",
                   SH_EXE=str(exe), SH_DIR=str(target))
    if "--no-start" not in sys.argv:
        env = {k: v for k, v in os.environ.items() if not k.startswith(("_MEI", "_PYI"))}
        subprocess.Popen([str(exe)], cwd=str(target), env={**env, "PYINSTALLER_RESET_ENVIRONMENT": "1"}, close_fds=True)


if __name__ == "__main__":
    try:
        main()
    except Exception as e:      # noqa: BLE001 - a person is looking at this
        say(f"Setup could not finish: {e}", 0x10)
        sys.exit(1)
