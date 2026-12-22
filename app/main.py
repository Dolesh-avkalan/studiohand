# SPDX-License-Identifier: GPL-3.0-or-later
"""The Studiohand window.

  Studiohand.exe             the window
  Studiohand.exe --headless  no window (a render PC): change settings with the window first
"""

import argparse
import os
import sys
import threading
import time
import webbrowser
from pathlib import Path

ROOT = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent.parent))
sys.path[:0] = [str(ROOT), str(ROOT / "gateway")]

import agentapps  # noqa: E402
import connect  # noqa: E402
import freecad_bridge  # noqa: E402
import probe  # noqa: E402
import remote  # noqa: E402
import setup_steps  # noqa: E402
from service import VERSION, Service  # noqa: E402


class Api:
    """What the page may call. Every answer is {"ok": true, ...} or {"ok": false, "error": text}."""

    def __init__(self, service):
        self._s = service
        self._window = None
        self._setup = setup_steps.Setup(service)
        self._remote = remote.Remote(service)

    def _try(self, fn, *args):
        try:
            extra = fn(*args)
            return {"ok": True, **(extra if isinstance(extra, dict) else {})}
        except (ValueError, OSError, RuntimeError) as e:
            return {"ok": False, "error": str(e) or type(e).__name__}
        except Exception as e:      # noqa: BLE001 - the page must always get an answer
            print(f"[studiohand] {getattr(fn, '__name__', fn)}: {type(e).__name__}: {e}", file=sys.stderr)
            return {"ok": False, "error": f"Something went wrong ({type(e).__name__})"}

    def snapshot(self):
        return self._try(lambda: {**self._s.snapshot(), "setup": self._setup.state(),
                                  "remote": self._remote.state()})

    def auto_setup(self):
        return self._try(self._setup.start)

    def finish_setup(self):
        def done():
            self._s.settings.data["setup_done"] = True
            self._s.settings.save()
            self._setup.steps = None
        return self._try(done)

    def pause(self, on):
        return self._try(self._s.pause, on)

    def decide(self, aid, allow, remember=False):
        def do():
            if not self._s.approvals.decide(str(aid), bool(allow), bool(remember)):
                raise ValueError("This request has ended already")
        return self._try(do)

    def set_folder(self, path, access):
        return self._try(self._s.change, self._s.settings.set_folder, path, access)

    def remove_folder(self, path):
        return self._try(self._s.change, self._s.settings.remove_folder, path)

    def _pick(self, kind, **kw):
        import webview
        dialog = getattr(webview, "FileDialog", None)
        mode = getattr(dialog, kind) if dialog else getattr(webview, f"{kind}_DIALOG")
        got = self._window.create_file_dialog(mode, **kw)
        return {"path": (got if isinstance(got, str) else got[0]) if got else None}

    def pick_folder(self):
        return self._try(lambda: self._pick("FOLDER"))

    def pick_program(self):
        return self._try(lambda: self._pick("OPEN", file_types=("Programs (*.exe;*.bat;*.cmd)",)))

    def program_runs_anything(self, path):
        return self._try(lambda: {"anything": probe.runs_anything(str(path))})

    def add_program(self, name, path, scripts=False):
        return self._try(self._s.change, self._s.settings.add_program, str(name).strip().lower().replace(" ", "-"), path,
                         scripts is True)

    def set_program_scripts(self, pid, on):
        return self._try(self._s.change, self._s.settings.set_program_scripts, str(pid), on is True)

    def remove_program(self, pid):
        return self._try(self._s.change, self._s.settings.remove_program, pid)

    def start_program(self, pid):
        return self._try(self._s.start_program, pid)

    def stop_program(self, pid):
        return self._try(self._s.stop_program, pid)

    def install_addon(self, pid):
        def do():
            if pid in ("blender", "worker"):
                self._setup.start()
            elif pid == freecad_bridge.program(self._s.cfg.get("apps") or {}) and pid is not None:
                return freecad_bridge.prepare(self._s.settings.home, ROOT)
            elif pid == "comfy":
                got = self._pick("FOLDER")["path"]
                if got:
                    probe.install_comfy_addon(got, str(ROOT / "comfy_addon" / "studiohand_bridge"))
                    return {"note": "Restart ComfyUI once"}
            else:
                raise ValueError("No add-on for this program")
        return self._try(do)

    def undo(self, project):
        return self._try(self._s.undo, project)

    def connect_text(self, remote=False):
        return self._try(lambda: {"text": connect.text(self._s.settings, bool(remote))})

    def agent_apps(self):
        return self._try(lambda: {"apps": agentapps.state()})

    def agent_app(self, key, on):
        return self._try(agentapps.add if on else agentapps.remove, str(key))

    def open_pairing(self):
        return self._try(self._s.pairing.open)

    def refuse_pairing(self, rid):
        return self._try(self._s.pairing.refuse, str(rid))

    def remove_agent(self, agent_id):
        return self._try(self._s.remove_agent, str(agent_id))

    def new_keys(self):
        def do():
            self._s.new_keys()
            if self._s.settings.data.get("cloudflare_account") and self._s.settings.data["broker_url"]:
                self._remote.start()        # the broker needs the new key too
        return self._try(do)

    def remote_on(self):
        return self._try(self._remote.start)

    def open_page(self, key):
        return self._try(lambda: webbrowser.open(remote.PAGES[key]) and None)

    def remote_stop(self):
        return self._try(self._remote.stop)

    def remote_answer(self, choice):
        return self._try(self._remote.answer, str(choice))

    def remote_off(self):
        return self._try(self._s.set_setting, "broker_url", "")

    def set_setting(self, key, value):
        return self._try(self._s.set_setting, key, value)


def only_one():
    """True when no other Studiohand runs for this person."""
    if os.name != "nt":
        return True
    import ctypes
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    home = os.environ.get("STUDIOHAND_HOME", "")
    only_one.handle = k.CreateMutexW(None, False, f"Local\\Studiohand-{abs(hash_text(home))}")
    return ctypes.get_last_error() != 183


def hash_text(text):
    import zlib
    return zlib.crc32(text.lower().encode())


def main():
    ap = argparse.ArgumentParser(prog="Studiohand")
    ap.add_argument("--headless", action="store_true", help="run without a window")
    ap.add_argument("--version", action="version", version=f"Studiohand {VERSION}")
    args = ap.parse_args()
    if sys.stdout is None or sys.stderr is None:        # a windowed .exe has no console
        log = open(os.devnull, "w", encoding="utf-8")   # noqa: SIM115
        sys.stdout, sys.stderr = sys.stdout or log, sys.stderr or log
    if not only_one():
        if args.headless:
            raise SystemExit("Studiohand is already running")
        import ctypes
        ctypes.windll.user32.MessageBoxW(None, "Studiohand is already open.", "Studiohand", 0x40)
        return
    # PyWebView resolves argv[0] relative to cwd when imported. Preserve the source path.
    if not getattr(sys, "frozen", False):
        sys.argv[0] = os.path.abspath(sys.argv[0])
    service = Service()
    os.chdir(service.settings.home)     # programs started from here would hold on to the install folder
    setup_steps.refresh_addons()
    try:
        freecad_bridge.refresh(service.settings.home, ROOT)
    except OSError as exc:
        print(f"[studiohand] FreeCAD bridge not refreshed: {exc}", file=sys.stderr)
    service.start()
    if args.headless:
        print(f"Studiohand {VERSION}: {service.settings.data['gateway_name']} is ready. Ctrl+C stops it. "
              "Requests that need a person are refused without the window.")
        service.approvals.timeout = 0
        try:
            while True:
                time.sleep(3600)
        except KeyboardInterrupt:
            service.stop()
        return
    import webview
    api = Api(service)
    window = webview.create_window("Studiohand", str(ROOT / "app" / "ui" / "index.html"), js_api=api,
                                   width=1000, height=760, min_size=(720, 520), text_select=True)
    api._window = window
    window.events.closed += api._remote.stop
    window.events.closed += lambda: threading.Thread(target=service.stop, daemon=True).start()
    webview.start(private_mode=True)
    service.stop()
    os._exit(0)     # worker threads may still wait on a socket


if __name__ == "__main__":
    if len(sys.argv) == 4 and sys.argv[1] == "--kicad-script-worker":
        import kicad_adapter
        kicad_adapter.script_worker(sys.argv[2], sys.argv[3])
    else:
        main()
