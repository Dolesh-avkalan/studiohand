# SPDX-License-Identifier: GPL-3.0-or-later
"""The one-button setup: find the production programs on this PC and connect them."""

import os
import subprocess
import sys
import threading
from pathlib import Path

import gateway as gw
import probe

ROOT = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent.parent))
MODULE = "studiohand_addon"
ENABLE = ("import bpy; bpy.ops.preferences.addon_enable(module='%s'); "
          "bpy.ops.wm.save_userpref(); print('STUDIOHAND-ON')" % MODULE)


class Setup:
    def __init__(self, service):
        self.s = service
        self.steps, self.running = None, False
        self._lock = threading.Lock()

    def state(self):
        with self._lock:
            return None if self.steps is None else {"running": self.running, "steps": [dict(x) for x in self.steps]}

    def start(self):
        with self._lock:
            if self.running:
                return
            self.running = True
            self.steps = [{"name": n, "state": "todo", "note": ""} for n in (
                "Project folder", "Your programs", "Blender", "ComfyUI")]
        threading.Thread(target=self._run, daemon=True).start()

    def _set(self, i, state, note=""):
        with self._lock:
            self.steps[i].update(state=state, note=note)

    def _run(self):
        blenders = []

        def folder():
            d = self.s.settings.data["workspace"]
            Path(d).mkdir(parents=True, exist_ok=True)
            return "done", d

        def programs():
            blenders.extend(probe.find_blenders())
            known = self.s.settings.data["programs"]
            for name, exe in probe.find_programs().items():
                if name not in known:
                    try:
                        self.s.settings.add_program(name, exe)
                    except ValueError:
                        continue
            names = [probe.label(n) for n in self.s.settings.data["programs"]]
            return "done", ", ".join(names) or "None found. You can add any program later."

        def blender():
            if not blenders:
                return "skipped", "Not installed (4.2 or newer)"
            for b in blenders:
                probe.install_blender_addon(b["version"], str(ROOT / "addon" / f"{MODULE}.py"))
            if gw._image_running("blender.exe" if os.name == "nt" else "blender"):
                state, _ = self.s._ping(self.s.addon_port)
                if state != "offline":
                    return "done", "Connected"
                # never touch the preferences behind an open Blender: it would save over them
                return "failed", "Blender is open. Save your work, close it, then press Try again."
            for b in blenders:
                r = subprocess.run([b["exe"], "-b", "--python-expr", ENABLE], capture_output=True, text=True,
                                   timeout=180, stdin=subprocess.DEVNULL, encoding="utf-8", errors="replace",
                                   creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
                if "STUDIOHAND-ON" not in r.stdout:
                    return "failed", (f"Blender {b['version']} did not switch it on. In Blender: Edit > Preferences > "
                                      "Add-ons, tick Studiohand.")
            return "done", "Connected: " + ", ".join(b["version"] for b in blenders)

        def comfy():
            on = probe.comfy_state(self.s.settings.data["comfy_url"])["online"]
            return ("done", "Connected") if on else ("skipped", "Not open now. It connects by itself when you open it.")

        for i, fn in enumerate((folder, programs, blender, comfy)):
            self._set(i, "doing")
            try:
                self._set(i, *fn())
            except Exception as e:      # noqa: BLE001 - say it, go on with the next step
                self._set(i, "failed", str(e)[:200] or type(e).__name__)
        with self._lock:
            self.running = False
        self.s.reload()
