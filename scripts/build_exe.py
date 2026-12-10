#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Build dist/Studiohand-Setup.exe, the portable zip and their checksums (Windows).

    pip install -r requirements.txt -r requirements-build.txt
    python scripts/build_exe.py
"""

import hashlib
import os
import re
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DIST, WORK, PACK = ROOT / "dist", ROOT / "build", ROOT / "packaging"
VERSION = re.search(r'^GATEWAY_VERSION = "([^"]+)"', (ROOT / "gateway/gateway.py").read_text(encoding="utf-8"), re.M)[1]


def pyinstaller(*args):
    subprocess.run([sys.executable, "-m", "PyInstaller", "--noconfirm", "--clean", "--distpath", str(DIST),
                    "--workpath", str(WORK), *map(str, args)], check=True, cwd=ROOT)


def version_file():
    """The details Windows shows in the file's properties."""
    nums = tuple(int(x) for x in (VERSION.split(".") + ["0"] * 4)[:4])
    fields = {"CompanyName": "Studiohand project", "FileDescription": "Studiohand", "FileVersion": VERSION,
              "ProductName": "Studiohand", "ProductVersion": VERSION, "LegalCopyright": "GPL-3.0-or-later"}
    body = ", ".join(f"StringStruct({k!r}, {v!r})" for k, v in fields.items())
    f = WORK / "version.txt"
    f.write_text(f"VSVersionInfo(ffi=FixedFileInfo(filevers={nums}, prodvers={nums}), kids=[StringFileInfo("
                 f"[StringTable('040904B0', [{body}])]), VarFileInfo([VarStruct('Translation', [1033, 1200])])])",
                 encoding="utf-8")
    return f


def agent_kit():
    """The command line alone, for an agent on another computer. Plain Python, no keys."""
    DIST.mkdir(exist_ok=True)
    kit = DIST / "Studiohand-agent-kit.zip"
    with zipfile.ZipFile(kit, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as z:
        for name in ("client", "workflows", "templates", "docs", "relay_crypto.py", "AGENTS.md", "LICENSE"):
            path = ROOT / name
            for f in [path] if path.is_file() else sorted(path.rglob("*")):
                if f.is_file() and "__pycache__" not in f.parts:
                    z.write(f, Path("studiohand") / f.relative_to(ROOT))
        z.writestr("studiohand/requirements.txt", "cryptography>=43\n")
    public = ROOT / "cloudflare" / "public"     # the broker hands it out
    public.mkdir(exist_ok=True)
    shutil.copy2(kit, public / "kit.zip")
    return kit


def main():
    if "--kit" in sys.argv:
        print(agent_kit())
        return
    if os.name != "nt":
        raise SystemExit("the .exe is built on Windows")
    shutil.rmtree(DIST, ignore_errors=True)
    WORK.mkdir(exist_ok=True)
    v = version_file()
    os.environ["STUDIOHAND_VERSION_FILE"] = str(v)
    pyinstaller(PACK / "studiohand.spec")
    for junk in (DIST / "Studiohand").rglob("__pycache__"):
        shutil.rmtree(junk)
    inner = WORK / "studiohand.zip"
    with zipfile.ZipFile(inner, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as z:
        for f in sorted((DIST / "Studiohand").rglob("*")):
            if f.is_file():
                z.write(f, f.relative_to(DIST / "Studiohand"))
    pyinstaller("--onefile", "--windowed", "--noupx", "--name", "Studiohand-Setup", "--specpath", WORK,
                "--icon", PACK / "studiohand.ico", "--version-file", v, "--add-data", f"{inner}{os.pathsep}.",
                PACK / "setup_main.py")
    shutil.copy(inner, DIST / f"Studiohand-{VERSION}-portable.zip")
    for f in (DIST / "Studiohand-Setup.exe", DIST / f"Studiohand-{VERSION}-portable.zip", agent_kit()):
        f.with_name(f.name + ".sha256").write_text(f"{hashlib.sha256(f.read_bytes()).hexdigest()}  {f.name}\n", newline="\n")
        print(f"{f.name}: {f.stat().st_size / 1e6:.1f} MB")


if __name__ == "__main__":
    main()
