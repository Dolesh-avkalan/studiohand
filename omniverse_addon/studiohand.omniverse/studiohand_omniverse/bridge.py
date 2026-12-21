# SPDX-License-Identifier: GPL-3.0-or-later
"""Private newline-delimited JSON socket. The network thread never touches USD."""
import asyncio
import inspect
import concurrent.futures
import hmac
import json
import os
import queue
import secrets
import socketserver
import tempfile
import threading
from pathlib import Path

PORT = 9892
PROTOCOL = 1
MAX_REQUEST = 256_000


def studiohand_home():
    if os.environ.get("STUDIOHAND_HOME"):
        return Path(os.environ["STUDIOHAND_HOME"])
    if os.name == "nt":
        return Path(os.environ.get("APPDATA") or Path.home() / "AppData" / "Roaming") / "Studiohand"
    return Path.home() / ".config" / "studiohand"


class Handler(socketserver.StreamRequestHandler):
    def handle(self):
        self.request.settimeout(5)
        try:
            raw = self.rfile.readline(MAX_REQUEST + 1)
            if not raw.endswith(b"\n") or len(raw) > MAX_REQUEST:
                return
            message = json.loads(raw)
            if not isinstance(message, dict):
                return
            token = message.pop("token", None)
            bridge = self.server.bridge
            if not isinstance(token, str) or not hmac.compare_digest(token, bridge.token):
                self.reply({"ok": False, "error": "unauthorized"})
                return
            if message.get("protocol") != PROTOCOL or set(message) != {"protocol", "action", "params"}:
                self.reply({"ok": False, "error": "invalid protocol/request"})
                return
            future = concurrent.futures.Future()
            try:
                bridge.pending.put_nowait((future, message["action"], message["params"]))
            except queue.Full:
                self.reply({"ok": False, "error": "bridge busy"})
                return
            try:
                result = future.result(timeout=27 if message["action"] == "shot" else 15)
            except concurrent.futures.CancelledError:
                self.reply({"ok": False, "error": "bridge disabled"})
                return
            except concurrent.futures.TimeoutError:
                future.cancel()
                self.reply({"ok": False, "error": "Kit did not answer in time; inspect the stage before retrying"})
                return
            self.reply(result)
        except (OSError, ValueError, TypeError):
            return

    def reply(self, message):
        self.wfile.write(json.dumps(message, allow_nan=False, ensure_ascii=True).encode() + b"\n")


class Server(socketserver.TCPServer):
    allow_reuse_address = False


class Bridge:
    def __init__(self, api, home=None, port=PORT):
        self.api = api
        self.home = Path(home) if home else studiohand_home()
        self.descriptor = self.home / "omniverse_bridge.json"
        self.port = port
        self.token = secrets.token_hex(32)
        self.server = self.thread = None
        self.pending = queue.Queue(maxsize=8)
        self.stopping = False
        self.tasks = set()

    def start(self):
        self.server = Server(("127.0.0.1", self.port), Handler)
        self.server.bridge = self
        try:
            self.home.mkdir(parents=True, exist_ok=True)
            fd, name = tempfile.mkstemp(prefix=".omniverse-", dir=self.home)
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as handle:
                    json.dump({"protocol": PROTOCOL, "port": self.server.server_address[1], "token": self.token}, handle)
                os.replace(name, self.descriptor)
            finally:
                if os.path.exists(name):
                    os.unlink(name)
            self.thread = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.1}, daemon=True)
            self.thread.start()
        except BaseException:
            self.server.server_close()
            self.server = None
            raise

    def update(self, event=None):
        if self.stopping:
            return
        if hasattr(self.api, "update"):
            self.api.update()
        try:
            future, action, params = self.pending.get_nowait()
        except queue.Empty:
            return
        if not future.set_running_or_notify_cancel():
            return
        try:
            result = self.api.dispatch(action, params)
            if inspect.isawaitable(result):
                task = asyncio.ensure_future(result)
                self.tasks.add(task)
                task.add_done_callback(lambda done: self._completed(done, future))
            else:
                future.set_result({"ok": True, "result": result})
        except (ValueError, RuntimeError) as exc:
            future.set_result({"ok": False, "error": str(exc)[:500]})
        except Exception as exc:
            future.set_result({"ok": False, "error": f"USD operation failed: {type(exc).__name__}: {str(exc)[:350]}"})

    def _completed(self, task, future):
        self.tasks.discard(task)
        try:
            result = task.result()
            future.set_result({"ok": True, "result": result})
        except asyncio.CancelledError:
            future.set_result({"ok": False, "error": "viewport request cancelled"})
        except (ValueError, RuntimeError) as exc:
            future.set_result({"ok": False, "error": str(exc)[:500]})
        except Exception:
            future.set_result({"ok": False, "error": "viewport request failed; inspect Kit's log"})

    def stop(self):
        self.stopping = True
        if hasattr(self.api, "shutdown"):
            try:
                self.api.shutdown()
            except Exception:
                pass
        for task in tuple(self.tasks):
            task.cancel()
        while True:
            try:
                future, _, _ = self.pending.get_nowait()
                future.cancel()
            except queue.Empty:
                break
        if self.server:
            server, thread = self.server, self.thread
            self.server = None
            # Never wait for a network handler on Kit's UI thread.
            def close():
                if thread and thread.is_alive():
                    server.shutdown()
                server.server_close()
            threading.Thread(target=close, daemon=True).start()
        try:
            data = json.loads(self.descriptor.read_text(encoding="utf-8"))
            if data.get("token") == self.token:
                self.descriptor.unlink()
        except (OSError, ValueError):
            pass
