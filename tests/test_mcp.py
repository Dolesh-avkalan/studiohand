# SPDX-License-Identifier: GPL-3.0-or-later
"""Studiohand as a connected tool: the protocol, the fence around it, and adding it to apps."""

import io
import json
import os
import subprocess
import sys
import tempfile
import tomllib
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT), str(ROOT / "gateway"), str(ROOT / "client")]
import agentapps  # noqa: E402
import mcpserver  # noqa: E402


class Protocol(unittest.TestCase):
    def setUp(self):
        self.out = io.StringIO()
        self.s = mcpserver.Server(self.out)
        self.addCleanup(lambda: mcpserver.shutil.rmtree(self.s.folder, ignore_errors=True))

    def ask(self, method, **params):
        self.s.handle({"id": 1, "method": method, "params": params})
        return json.loads(self.out.getvalue().splitlines()[-1])

    def test_handshake_and_tools(self):
        r = self.ask("initialize", protocolVersion="2025-06-18")["result"]
        self.assertEqual(r["protocolVersion"], "2025-06-18")
        self.assertIn("session", r["instructions"][:512])
        look, work = self.ask("tools/list")["result"]["tools"]
        self.assertTrue(look["annotations"]["readOnlyHint"] and work["annotations"]["destructiveHint"])
        self.assertIn("error", self.ask("nope"))
        self.s.handle({"method": "notifications/initialized"})

    def test_refused_lines(self):
        for args in ([], "status", [1], ["--config", "x", "status"], ["status", "--config", "x"], ["pair", "https://x"], ["mcp"],
                     ["exec", "--code", "@\\\\evil\\s\\x.py"], ["capabilities", "--write"]):
            self.assertTrue(mcpserver.refuse(args, False), args)
        for args in (["exec", "--code", "1"], ["comfy", "run", "x"], ["app", "run", "ffmpeg"], ["rm", "x"], ["project", "start"]):
            self.assertTrue(mcpserver.refuse(args, True), args)
            self.assertIsNone(mcpserver.refuse(args, False), args)
        self.assertIsNone(mcpserver.refuse(["ls", "--path", "//Renders"], True))

    def test_pictures_come_back(self):
        def run(argv, cwd, **kw):
            (Path(cwd) / "shots").mkdir()
            (Path(cwd) / "shots/a.png").write_bytes(b"PNG")
            return subprocess.CompletedProcess(argv, 0, b'{"status": "ok"}', b"")
        with mock.patch.object(mcpserver.subprocess, "run", run):
            r = self.ask("tools/call", name="studiohand_look", arguments={"args": ["shot"]})["result"]
        self.assertEqual([c["type"] for c in r["content"]], ["text", "image"])


class Fence(unittest.TestCase):
    """What an agent could try from the inside, in a real child process."""

    def test_only_the_work_folder(self):
        with tempfile.TemporaryDirectory() as d:
            work, secret = Path(d) / "work", Path(d) / "secret.txt"
            work.mkdir()
            secret.write_text("x")
            code = f"""
import sys, os, subprocess, pathlib
sys.path.insert(0, {str(ROOT / 'client')!r})
import mcpserver
mcpserver.fence({str(work)!r})
s, w = pathlib.Path({str(secret)!r}), pathlib.Path({str(work)!r})
(w / 'ok.txt').write_text('fine'); (w / 'sub').mkdir(); assert (w / 'ok.txt').read_text() == 'fine'
tries = dict(read=lambda: s.read_text(), write=lambda: s.write_text('y'), dots=lambda: open(str(w) + '/../secret.txt').read(),
    remove=lambda: os.remove(s), move=lambda: os.rename(w / 'ok.txt', s), steal=lambda: os.rename(s, w / 'x'),
    program=lambda: subprocess.Popen(['whoami']), share=lambda: open('//127.0.0.1/none/x'), mkdir=lambda: (s.parent / 'n').mkdir(),
    own=lambda: open(mcpserver.__file__, 'a'), low=lambda: os.open(str(s), os.O_RDONLY))
for name, f in tries.items():
    try: f(); print('OPEN', name)
    except PermissionError: pass
print('done')
"""
            r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=60)
            self.assertEqual(r.stdout.strip(), "done", r.stdout + r.stderr)
            self.assertEqual(secret.read_text(), "x")

    def test_the_command_line_inside(self):
        with tempfile.TemporaryDirectory() as d:
            work = Path(d) / "work"
            work.mkdir()
            (Path(d) / "home").mkdir()
            (Path(d) / "home/config.json").write_text(json.dumps({"local_port": 9, "relay_auth": "REAL", "e2e_key": "REAL"}))
            (Path(d) / "code.py").write_text("SECRET")
            (work / "studiohand.json").write_text(json.dumps({"live_url": "http://127.0.0.1:1", "relay_auth": "a", "e2e_key": "b"}))
            env = {**os.environ, "STUDIOHAND_FENCE": str(work), "STUDIOHAND_HOME": str(Path(d) / "home")}

            def cli(*a):
                r = subprocess.run([sys.executable, str(ROOT / "client/client.py"), *a], cwd=work, env=env,
                                   capture_output=True, text=True, timeout=60)
                return r.returncode, r.stdout + r.stderr
            for a in (["exec", "--code", f"@{d}/code.py"], ["exec", "--code", "@../code.py"], ["put", f"{d}/code.py", "--dest", "@/ai/"],
                      ["put", "../code.py", "--dest", "@/ai/"], ["status", "--conf", "x"], ["capabilities", "--wri"], ["pair", "https://x.example"]):
                code, text = cli(*a)
                self.assertNotEqual(code, 0, a)
                self.assertNotIn("SECRET", text)
                self.assertNotIn("can't reach", text, a)      # stopped before anything is sent
            self.assertIn("local:", cli("status")[1])         # the real settings, not the agent's own file


class Apps(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.d = Path(d.name)
        p = mock.patch.object(agentapps, "apps", lambda: {
            "codex": ("Codex", self.d / "config.toml"), "cursor": ("Cursor", self.d / "mcp.json"), "no": ("No", self.d / "x/y.json")})
        p.start()
        self.addCleanup(p.stop)

    def test_codex_and_back(self):
        f, before = self.d / "config.toml", '# mine\nmodel = "x"\n\n[mcp_servers.other]\ncommand = "a"\n'
        f.write_text(before)
        agentapps.add("codex")
        agentapps.add("codex")      # twice: still one entry
        t = tomllib.loads(f.read_text(encoding="utf-8"))["mcp_servers"]
        self.assertEqual((t["studiohand"]["args"][-1], t["other"]["command"]), ("mcp", "a"))
        self.assertEqual(agentapps.state(), [{"id": "codex", "name": "Codex", "added": True, "old": False},
                                             {"id": "cursor", "name": "Cursor", "added": False, "old": False}])
        with mock.patch.object(agentapps, "command", lambda: ["new.exe", "mcp"]):
            self.assertTrue(agentapps.state()[0]["old"])
        agentapps.remove("codex")
        self.assertEqual(f.read_text(), before)

    def test_json_apps_and_broken_files(self):
        f = self.d / "mcp.json"
        f.write_text('{"mcpServers": {"a": {"command": "b"}}, "other": 1}')
        agentapps.add("cursor")
        self.assertEqual(set(json.loads(f.read_text())["mcpServers"]), {"a", "studiohand"})
        agentapps.remove("cursor")
        self.assertEqual(json.loads(f.read_text()), {"mcpServers": {"a": {"command": "b"}}, "other": 1})
        for name, key, bad in (("mcp.json", "cursor", "{oops"), ("config.toml", "codex", "a = = 1")):
            (self.d / name).write_text(bad)
            with self.assertRaises(ValueError):
                agentapps.add(key)
            self.assertEqual((self.d / name).read_text(), bad)
        mine = '[mcp_servers.studiohand]\ncommand = "own"\n'
        (self.d / "config.toml").write_text(mine)
        for act in (agentapps.add, agentapps.remove):
            with self.assertRaises(ValueError):
                act("codex")
        self.assertEqual((self.d / "config.toml").read_text(), mine)


if __name__ == "__main__":
    unittest.main()
