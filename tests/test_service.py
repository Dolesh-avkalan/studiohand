# SPDX-License-Identifier: GPL-3.0-or-later
"""The whole chain without Blender: real client -> encrypted -> local server -> gateway -> fake add-on."""

import argparse
import contextlib
import io
import json
import os
import secrets
import socket
import sys
import tempfile
import threading
import time
import unittest
import unittest.mock
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT), str(ROOT / "gateway"), str(ROOT / "client")]
import client as cl  # noqa: E402
import relay_crypto as rc  # noqa: E402
import service  # noqa: E402


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class FakeBlender:
    def __init__(self, port):
        self.got, self.srv = [], socket.create_server(("127.0.0.1", port))
        threading.Thread(target=self._loop, daemon=True).start()

    def _loop(self):
        while True:
            try:
                c, _ = self.srv.accept()
            except OSError:
                return
            with c:
                req = json.loads(c.makefile().readline())
                if not req["args"].get("_probe"):
                    self.got.append(req)
                c.sendall((json.dumps({"id": req["id"], "status": "ok", "data": {"ok": 1}}) + "\n").encode())


class Chain(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        d = Path(self.dir.name)
        port = free_port()
        self.blender = FakeBlender(port)
        self.addCleanup(self.blender.srv.close)
        (d / "home").mkdir()
        (d / "home" / "config.json").write_text(json.dumps({"local_port": free_port(), "workspace": str(d / "ws")}))
        self.s = service.Service(d / "home", addon_port=port)
        self.s.start_local()
        self.addCleanup(self.s.stop)
        self.cfg = {"routes": None, **self.s.settings.connection()}
        self.url = self.cfg["live_url"]
        self.ws = d / "ws"

    def send(self, ctype, payload=None, cid=None, key=None, ts=True, project="demo", auth=None):
        key = key or rc.derive_key(self.s.settings.data["e2e_key"])
        cid = cid or secrets.token_hex(8)
        cmd = {"id": cid, "type": ctype, "project": project, "payload": payload or {}}
        if ts:
            cmd["ts"] = time.time()
        req = urllib.request.Request(self.url + "/cmd?timeout=10", data=json.dumps(rc.seal(key, cmd, cid)).encode(),
                                     headers={"x-relay-auth": auth or self.cfg["relay_auth"]})
        with urllib.request.urlopen(req, timeout=15) as r:
            return rc.open_env(key, json.loads(r.read()))["response"]

    def answer(self, allow, remember=False):
        def go():
            for _ in range(200):
                p = self.s.approvals.pending()
                if p:
                    self.asked = p[0]
                    self.s.approvals.decide(p[0]["id"], allow, remember)
                    return
                time.sleep(0.02)
        self.asked = None
        t = threading.Thread(target=go)
        t.start()
        self.addCleanup(t.join)

    def test_a_script_reaches_blender_and_is_logged(self):
        r = self.send("exec", {"code": "result = 1", "why": "try"})
        self.assertEqual(r["status"], "ok", r)
        self.assertEqual(self.blender.got[-1]["cmd"], "exec")
        self.assertEqual(self.s.workspace.recent(5)[0]["why"], "try")

    def test_local_worker_dispatches_reviewed_blender_script(self):
        import llm_worker
        replies = [
            ('{"tool":"edit","arguments":{"code":"result = 42"}}', "stop"),
            ('{"final":"reviewed script sent"}', "stop"),
        ]
        grant = {"name": "edit", "command": "exec", "description": "Edit scene",
                 "mode": "review", "parameters": {"code": {"description": "Blender Python"}}}
        with unittest.mock.patch.object(llm_worker, "complete", side_effect=replies):
            r = self.send("worker_submit", {"prompt": "make a change", "model": "local", "tools": [grant]})
            self.assertEqual(r["status"], "ok", r)
            jid = r["result"]["id"]
            for _ in range(100):
                r = self.send("worker_status", {"id": jid})["result"]
                if r["state"] == "waiting_review":
                    break
                time.sleep(.02)
            self.assertEqual(r["state"], "waiting_review", r)
            self.assertFalse(any(a["cmd"] == "exec" for a in self.blender.got))
            r = self.send("worker_approve", {"id": jid, "action_id": r["pending"]["id"]})
            self.assertEqual(r["status"], "ok", r)
            for _ in range(100):
                r = self.send("worker_result", {"id": jid})["result"]
                if r["state"] not in llm_worker.ACTIVE_STATES:
                    break
                time.sleep(.02)
            self.assertEqual(r["state"], "done", r)
            self.assertEqual(r["text"], "reviewed script sent")
            self.assertEqual(self.blender.got[-1]["cmd"], "exec")
            self.assertEqual(self.blender.got[-1]["args"]["code"], "result = 42")
            actions = [event for event in self.s.workspace.recent(20) if event["type"] == "exec"]
            self.assertEqual(actions[0]["channel"], "local-worker")
            self.assertEqual(actions[0]["agent"], "worker:" + jid)

    def test_the_same_id_never_runs_twice(self):
        self.send("exec", {"code": "result = 1"}, cid="same")
        self.send("exec", {"code": "result = 1"}, cid="same")
        self.assertEqual(len(self.blender.got), 1)

    def test_bad_code_never_reaches_blender(self):
        r = self.send("exec", {"code": "import os"})
        self.assertIn("rejected", r["error"])
        self.assertEqual(self.blender.got, [])

    def test_wrong_keys_and_old_messages_are_refused(self):
        with self.assertRaises(urllib.error.HTTPError):
            self.send("status", auth="x" * 43)
        with self.assertRaises(Exception):
            self.send("status", key=rc.derive_key("other"))
        with self.assertRaises(Exception):
            self.send("status", ts=False)
        self.assertEqual(self.blender.got, [])

    def test_a_replay_from_before_the_start_is_refused(self):
        key = rc.derive_key(self.s.settings.data["e2e_key"])
        env = rc.seal(key, {"id": "r1", "type": "status", "ts": self.s._since - 5, "payload": {}}, "r1")
        with self.assertRaises(ValueError):
            self.s.on_envelope(json.dumps(env), channel="cloud")

    def test_file_change_waits_for_the_person(self):
        self.s.set_setting("ask_tiers", ["C"])
        payload = {"path": "@/ai/a.txt", "offset": 0, "total": 2, "upload": "abcdef12", "data_b64": "aGk=",
                   "sha256": "8f434346648f6b96df89dda901c5176b10a6d83961dd3c1ac88b59b2dc327aa4"}
        self.answer(False)
        r = self.send("put", payload)
        self.assertIn("said no", r["error"])
        self.assertFalse((self.ws / "demo" / "ai" / "a.txt").exists())
        self.answer(True)
        self.assertEqual(self.send("put", payload)["status"], "ok")
        self.assertEqual((self.ws / "demo" / "ai" / "a.txt").read_text(), "hi")

    def test_pause_stops_everything(self):
        self.s.pause(True)
        self.assertTrue(self.send("status")["paused"])
        self.assertEqual(self.blender.got, [])

    def test_folders_off_read_edit(self):
        d = Path(self.dir.name) / "media"
        (d / "private").mkdir(parents=True)
        (d / "a.txt").write_text("x")
        self.assertIn("outside", self.send("ls", {"path": str(d)})["error"])
        self.s.change(self.s.settings.set_folder, str(d), "read")
        r = self.send("ls", {"path": str(d)})
        self.assertIn("result", r, r)
        self.assertEqual(r["result"]["files"][0]["name"], "a.txt")
        self.s.change(self.s.settings.set_folder, str(d / "private"), "off")
        self.assertIn("switched off", self.send("ls", {"path": str(d / "private")})["error"])

    def test_the_settings_are_out_of_reach(self):
        home = Path(self.dir.name) / "home"
        self.assertEqual(self.send("ls", {"path": str(home)})["status"], "error")
        self.assertEqual(self.send("get", {"path": str(home / "config.json")})["status"], "error")
        with self.assertRaises(ValueError):
            self.s.settings.set_folder(str(home), "read")

    def test_project_notes(self):
        r = self.send("project_write", {"files": {"project.json": '{"title": "Demo"}'}})
        self.assertEqual(r["status"], "ok", r)
        r = self.send("project_list")
        self.assertEqual(r["result"]["projects"][0]["title"], "Demo")
        self.assertEqual(self.send("project_write", {"files": {"../x.txt": "no"}})["status"], "error")

    def test_notes_of_agents_at_the_same_moment_all_stay(self):
        cfg = cl.load_config(str(self.s.settings.path))
        go = threading.Barrier(12)

        def agent(n):
            go.wait()
            if n % 4:
                cl.run_project_command(argparse.Namespace(action="note", name="demo", text=f"note {n}.", kind="note"), cfg)
            else:
                cl.run_session_command(argparse.Namespace(action="end", project="demo", summary=f"note {n}.", next="",
                                                          notes="", author="agent"), cfg)
        with contextlib.redirect_stdout(io.StringIO()):
            agents = [threading.Thread(target=agent, args=(n,)) for n in range(12)]
            [a.start() for a in agents]
            [a.join() for a in agents]
        r = self.send("project_read", {"paths": ["PROJECT.md"], "folders": ["sessions"]})["result"]
        self.assertEqual([n for n in range(12) if f"note {n}." not in r["files"]["PROJECT.md"]], [])
        self.assertEqual(len(r["names"]["sessions"]), 3)

    def test_nothing_waits_for_the_window_by_default(self):
        t = time.time()
        r = self.send("put", {"path": "@/ai/x.txt", "data_b64": "aGk=", "offset": 0, "total": 2})
        self.assertNotIn("window", r.get("error") or "")
        self.assertNotIn("window", self.send("job", {"script": "nope"}).get("error") or "")
        self.assertLess(time.time() - t, 5)
        self.assertEqual(self.s.approvals.pending(), [])

    def test_through_the_connected_tool(self):
        import io
        import mcpserver
        out = io.StringIO()
        with unittest.mock.patch.dict(os.environ, {"STUDIOHAND_HOME": str(self.s.settings.home)}):
            server = mcpserver.Server(out)
            for args, files in ((["project", "list"], {}), (["put", "note.txt", "--dest", "@/ai/", "--project", "demo"], {"note.txt": "hi"})):
                server.handle({"id": 1, "method": "tools/call", "params": {
                    "name": "studiohand", "arguments": {"args": args, "files": files}}})
                r = json.loads(out.getvalue().splitlines()[-1])["result"]
                self.assertFalse(r["isError"], r)
        self.assertEqual((self.ws / "demo/ai/note.txt").read_text(), "hi")

    def test_a_job_asks_once_per_version(self):
        jobs = Path(self.s.cfg["jobs_dir"])
        (jobs / "hello.py").write_text("print('hi')\n")
        m = json.loads((jobs / "manifest.json").read_text())

        def publish():
            import hashlib
            data = (jobs / "hello.py").read_bytes().replace(b"\r\n", b"\n")
            m["hello"] = {"sha256": hashlib.sha256(data).hexdigest(), "desc": "say hi"}
            (jobs / "manifest.json").write_text(json.dumps(m))
        publish()
        self.s.settings.set("ask_tiers", ["C"])
        self.s.reload()
        self.s.cfg["job_python"] = sys.executable
        self.answer(True, remember=True)
        r = self.send("job", {"script": "hello"})
        self.assertEqual((r.get("result") or {}).get("state"), "done", r)
        self.assertIn("print('hi')", self.asked["detail"])
        self.assertEqual(self.send("job", {"script": "hello"})["status"], "ok")     # not asked again
        (jobs / "hello.py").write_text("print('changed')\n")
        publish()
        self.answer(False)
        self.assertIn("said no", self.send("job", {"script": "hello"})["error"])

    def test_the_real_client(self):
        old = {k: os.environ.get(k) for k in ("STUDIOHAND_HOME",)}
        os.environ["STUDIOHAND_HOME"] = str(Path(self.dir.name) / "home")
        try:
            cfg = cl.load_config(None)
            r = cl.live_request(cfg, "status", {}, 10, project="demo")
            self.assertEqual(r["status"], "ok", r)
        finally:
            for k, v in old.items():
                os.environ.pop(k) if v is None else os.environ.__setitem__(k, v)


if __name__ == "__main__":
    unittest.main()
