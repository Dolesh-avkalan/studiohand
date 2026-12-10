# SPDX-License-Identifier: GPL-3.0-or-later
"""Studiohand-Setup.exe: copies the program to the person's own programs folder, adds it
to the Start menu and opens it. No administrator rights. Run it again to update."""

import ctypes
import os
import shutil
import subprocess
import sys
import time
import zipfile
from pathlib import Path

HERE = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))
HIDE = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def say(text, icon=0x40):
    """Show a message; the answer is 1 for OK."""
    return 1 if "--quiet" in sys.argv else ctypes.windll.user32.MessageBoxW(None, text, "Studiohand", icon | 0x10000)


def powershell(script, **env):
    return subprocess.run(["powershell", "-NoProfile", "-Command", script], creationflags=HIDE, capture_output=True,
                          text=True, env={**os.environ, **env}).returncode


# programs running from the install folder only: another copy somewhere else is not touched
RUNNING = "$p=Get-Process | Where-Object { $_.Path -and $_.Path.StartsWith($env:SH_DIR+'\\', 'OrdinalIgnoreCase') };"


def close_running(target):
    """Close the installed Studiohand. False when the person said no."""
    if not powershell(RUNNING + "if ($p) { exit 5 }", SH_DIR=str(target)):
        return True
    if say("Studiohand is open. Setup will close it, update it and open it again.", 0x41) != 1:
        return False
    powershell(RUNNING + "$p | ForEach-Object { [void]$_.CloseMainWindow() }; $p | Wait-Process -Timeout 6 -EA 0;"
               + RUNNING + "$p | Stop-Process -Force -EA 0; $p | Wait-Process -Timeout 5 -EA 0", SH_DIR=str(target))
    return True


def swap(new, target, old):
    """Change what is in the folder, not the folder itself: a program that was started from
    Studiohand (Blender) may hold the folder for as long as it is open. All or nothing."""
    target.mkdir(exist_ok=True)
    for n in range(30):         # Windows may hold a file for a moment after the program closed
        old.mkdir(exist_ok=True)
        done = []
        try:
            for source, dest in ((target, old), (new, target)):
                for item in list(source.iterdir()):
                    item.rename(dest / item.name)
                    done.append((item, dest / item.name))
            return True
        except OSError:
            for before, after in reversed(done):
                after.rename(before)
            time.sleep(0.5)
    return False


def main():
    target = Path(os.environ.get("STUDIOHAND_INSTALL_DIR")
                  or Path(os.environ["LOCALAPPDATA"]) / "Programs" / "Studiohand")
    if target.exists() and not (target / "Studiohand.exe").exists() and any(target.iterdir()):
        say(f"{target} holds other files. Nothing was changed.", 0x10)
        sys.exit(1)
    new, old = target.with_name(target.name + ".new"), target.with_name(target.name + ".old")
    for d in (new, old):
        shutil.rmtree(d, ignore_errors=True)
    new.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(HERE / "studiohand.zip") as z:     # made by the build, shipped inside this file
        z.extractall(new)
    if not close_running(target):
        shutil.rmtree(new, ignore_errors=True)
        return None
    if not swap(new, target, old):
        shutil.rmtree(new, ignore_errors=True)
        say(f"Another program is using files in {target}. Restart the PC, "
            "then run this setup again. Nothing was changed.", 0x30)
        sys.exit(1)
    shutil.rmtree(old, ignore_errors=True)
    shutil.rmtree(new, ignore_errors=True)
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
