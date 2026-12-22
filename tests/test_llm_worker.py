# SPDX-License-Identifier: GPL-3.0-or-later
"""Real gateway and HTTP transport, no GPU or running Studiohand required."""
import json
import os
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "gateway"), str(ROOT / "client")]
import gateway as gw
import client
import llm_worker
import mcpserver


class Provider(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        self.reply({"data": [{"id": "local", "context_length": 8192}]})

    def do_POST(self):
        self.server.body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.server.requests.append(self.server.body)
        self.server.auth = self.headers.get("Authorization")
        self.server.received.set()
        self.server.release.wait(5)
        if self.server.reject_json and "response_format" in self.server.body:
            self.send_response(400); self.end_headers(); self.wfile.write(b'{"error":{"message":"response_format not supported, authorization: Bearer secret-key"}}'); return
        text = self.server.responses.pop(0) if self.server.responses else self.server.text
        self.reply({"choices": [{"message": {"content": text}, "finish_reason": "stop"}]})

    def reply(self, data):
        self.send_response(self.server.code)
        self.end_headers()
        try:
            self.wfile.write(json.dumps(data).encode())
        except OSError:
            pass


class Workers(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.home = self.root / "home"
        self.home.mkdir()
        self.workspace = self.root / "projects"
        self.cfg = dict(gw.DEFAULTS, project_root=str(self.workspace), managed_root=str(self.workspace),
                        _config_dir=str(self.home))
        s = self.server = ThreadingHTTPServer(("127.0.0.1", 0), Provider)
        s.responses = []
        s.requests = []; s.reject_json = False
        s.code, s.text = 200, '{"ok":true}'
        s.received, s.release = threading.Event(), threading.Event()
        s.release.set()
        threading.Thread(target=s.serve_forever, args=(0.02,), daemon=True).start()
        self.addCleanup(s.server_close)
        self.addCleanup(s.shutdown)
        self.addCleanup(s.release.set)
        self.addCleanup(self.wait_worker_idle)
        (self.home / "worker.json").write_text(json.dumps({
            "endpoint": f"http://127.0.0.1:{s.server_port}/inference/v1", "model": "local"}))

    def wait_worker_idle(self):
        for _ in range(300):
            if self.home not in llm_worker.ACTIVE:
                return
            time.sleep(.01)

    def call(self, action, project="demo", error=False, **payload):
        resp, tier = gw.handle(self.cfg, dict(type="worker_" + action, project=project, payload=payload), "test")
        self.assertEqual(resp["status"], "error" if error else "ok", resp)
        return resp.get("error" if error else "result")

    def finish(self, jid):
        for _ in range(300):
            r = self.call("result", id=jid)
            if r["state"] not in llm_worker.ACTIVE_STATES:
                self.wait_worker_idle()
                return r
            time.sleep(.01)
        self.fail("worker did not finish")

    def test_model_fallback_and_redaction(self):
        self.server.reject_json = True
        result = self.finish(self.call("submit", prompt="JSON", format="json")["id"])
        self.assertEqual(result["state"],"done", result)
        self.assertIn("response_format",self.server.requests[0])
        self.assertNotIn("response_format",self.server.requests[-1])
        count=len(self.server.requests)
        self.assertEqual(self.finish(self.call("submit",prompt="JSON",format="json")["id"])["state"],"done")
        self.assertEqual(len(self.server.requests),count+1)
        cfg=self.home/"worker.json"; cfg.write_text(json.dumps({**json.loads(cfg.read_text()),"structured_fallback":"strict"}))
        result=self.finish(self.call("submit",prompt="JSON",format="json")["id"])
        self.assertEqual(result["state"],"failed")
        self.assertIn("response_format not supported",result["error"])
        self.assertNotIn("secret-key",result["error"])

    def test_fifo_queue(self):
        self.server.release.clear()
        a=self.call("submit",prompt="first")
        self.assertTrue(self.server.received.wait(2))
        b=self.call("submit",prompt="second",model="second_model")
        self.assertEqual(b["state"],"queued")
        self.server.release.set()
        self.assertEqual(self.finish(a["id"])["state"],"done")
        self.assertEqual(self.finish(b["id"])["state"],"done")
        self.assertEqual([q["model"] for q in self.server.requests],["local","second_model"])

    def test_queued_recovery(self):
        # Simulate crash after enqueue but before thread starts.
        with patch.object(llm_worker,"start_next"):
            a=self.call("submit",prompt="recover me")
        llm_worker.QUEUE.pop(self.home,None)
        result=self.finish(a["id"])
        self.assertEqual(result["state"],"done",result)
        self.assertTrue(result["recovered"])
        self.assertNotIn("_checkpoint",result)

    def test_owner_policy_and_scope(self):
        import worker_policy
        path=self.home/"worker-policy.json"
        entry={"capability":"bounded_cad","models":["local"],"expires_unix":time.time()+60,"max_timeout":300,"max_steps":4}
        path.write_text(json.dumps({"workspace":str(self.workspace),"projects":{"demo":entry}}))
        path.chmod(0o600)
        args=(self.home,self.workspace,"demo","local",300,4)
        self.assertTrue(worker_policy.allowed(*args))
        self.assertFalse(worker_policy.allowed(self.home,self.workspace,"other","local",300,4))
        self.assertFalse(worker_policy.allowed(self.home,self.workspace,"demo","local",301,4))
        self.assertFalse(worker_policy.allowed(self.home,self.workspace,"demo","different",300,4))
        entry["expires_unix"]=time.time()-1
        path.write_text(json.dumps({"workspace":str(self.workspace),"projects":{"demo":entry}}))
        self.assertFalse(worker_policy.allowed(*args))

    def test_approval_layer(self):
        self.cfg["_approve"]=lambda *args:"nobody answered the approval request in the Studiohand window in time"
        res,_=gw.handle(self.cfg,{"type":"worker_submit","project":"demo","payload":{"prompt":"test"}},"receipt")
        self.assertEqual(res["failure_layer"],"studiohand_approval")
        self.assertFalse((self.home/"worker-history").exists())

    def test_final_publish_recovery(self):
        with patch.object(llm_worker,"start_next"):
            a=self.call("submit",prompt="recover final report")
        path,job=llm_worker.QUEUE.pop(self.home)[0]
        job["state"]="publishing"; job["_final"]={"text":"completed report","finish_reason":"stop"}
        gw._job_write(str(path),job)
        res=self.finish(a["id"])
        self.assertEqual(res["state"],"done"); self.assertEqual(res["text"],"completed report")
        self.assertEqual((self.workspace/"demo"/a["output"][2:]).read_text(),"completed report")

    def test_mcp(self):
        for verb in ("submit", "cancel", "list", "status", "result", "history", "tools", "transcript", "approve", "reject"):
            self.assertEqual(bool(mcpserver.refuse(["worker", verb], True)), verb in ("submit", "cancel", "approve", "reject"))
        argv = ["worker", "submit", "--project", "demo", "--prompt", "draft", "--input", "@/ai/a",
                "--model", "local", "--max-tokens", "128", "--job-timeout", "4", "--why", "review"]
        with patch.object(client, "execute", return_value={"status": "ok"}) as execute, patch.object(client, "_emit"):
            client._run(client.build_parser().parse_args(argv), {})
        _, kind, payload, project, *_ = execute.call_args.args
        self.assertEqual((kind, project, payload["inputs"], payload["timeout"]),
                         ("worker_submit", "demo", ["@/ai/a"], 4))

    def test_discovery_schema_history(self):
        self.assertEqual(self.call("list")["workers"][0]["id"], "local")
        project = self.workspace / "demo"
        project.mkdir(parents=True)
        (project / "a.txt").write_text("hello")
        job = self.call("submit", prompt="review", inputs=["@/a.txt"], format="schema",
                        schema={"type": "object"}, output="draft.json", max_tokens=100)
        result = self.finish(job["id"])
        self.assertEqual(result["state"], "done", result)
        self.assertEqual((project / job["output"][2:]).read_text(), result["text"])
        self.assertEqual(self.server.body["max_tokens"], 100)
        self.assertEqual(self.server.body["response_format"]["type"], "json_schema")
        self.assertIn("hello", self.server.body["messages"][-1]["content"])
        self.assertNotIn("text", self.call("status", id=job["id"]))
        self.assertEqual(self.call("history")["jobs"][0]["id"], job["id"])
        self.call("result", project="other", id=job["id"], error=True)
        self.assertEqual(self.call("cancel", id=job["id"])["state"], "done")

    def test_cancel(self):
        self.server.release.clear()
        job = self.call("submit", prompt="wait")
        self.assertTrue(self.server.received.wait(2))
        second = self.call("submit", prompt="second")
        self.assertEqual(second["state"], "queued")
        self.call("cancel", id=second["id"])
        self.call("cancel", id=job["id"], project="other", error=True)
        self.call("cancel", id=job["id"])
        self.server.release.set()
        self.assertEqual(self.finish(job["id"])["state"], "cancelled")
        self.assertFalse((self.workspace / "demo" / job["output"][2:]).exists())

    def test_limits_paths_and_tiers(self):
        for p in ({"inputs": ["@/../other/f"]}, {"inputs": ["/etc/passwd"]}, {"output": "../a.py"},
                  {"timeout": 0}, {"max_tokens": 100000}, {"context_length": 64}, {"inputs": "file"}):
            self.call("submit", prompt="read", error=True, **p)
        self.cfg["allow_tiers"] = ["A"]
        self.call("submit", prompt="read", error=True)
        self.call("cancel", id="a"*32, error=True)
        self.call("list")

    @unittest.skipIf(os.name == "nt", "POSIX permissions")
    def test_secret_and_symlinks(self):
        key = self.home / "worker.key"
        key.write_text("private-key")
        key.chmod(0o644)
        self.call("list", error=True)
        key.chmod(0o600)
        self.workspace.mkdir()
        (self.workspace / "demo").symlink_to(self.home)
        self.call("submit", prompt="test", inputs=["@/worker.key"], error=True)
        self.server.code = 401
        (self.workspace / "demo").unlink()
        result = self.finish(self.call("submit", prompt="test")["id"])
        self.assertEqual(self.server.auth, "Bearer private-key")
        self.assertEqual(result["error"], "Magnitude HTTP 401")
        self.assertNotIn("private-key", json.dumps(result))

    def test_timeout_and_invalid_json(self):
        self.server.release.clear()
        r = self.finish(self.call("submit", prompt="slow", timeout=1)["id"])
        self.assertIn("timed out", r["error"])
        self.server.release.set()
        self.server.text = "invalid"
        self.assertEqual(self.finish(self.call("submit", prompt="json", format="json")["id"])["state"], "failed")

    def test_drafts_and_paging(self):
        self.server.text = "raise RuntimeError()" + " " * 9000
        job = self.call("submit", prompt="generate", output="draft.py")
        result = self.finish(job["id"])
        more = self.call("result", id=job["id"], offset=result["next_offset"])
        self.assertEqual(result["text"] + more["text"], self.server.text)
        self.assertEqual([e["state"] for e in result["log"]], ["queued", "running", "publishing", "done"])

    def test_local_only_and_restart(self):
        for url in ("https://example.com", "http://key@localhost", "file:///tmp"):
            (self.home / "worker.json").write_text(json.dumps({"endpoint": url}))
            self.call("list", error=True)
        path = self.home / "interrupted.json"
        gw._job_write(str(path), {"log": [], "state": "running"})
        self.assertEqual(llm_worker.read(gw, self.home, path)["state"], "failed")

    def test_json_and_limits(self):
        job = self.call("submit", prompt="JSON", format="json", model="override",
                        context_length=2048, max_tokens=200, timeout=8)
        self.assertEqual(self.finish(job["id"])["state"], "done")
        self.assertEqual(self.server.body["response_format"], {"type": "json_object"})
        self.assertEqual(self.server.body["model"], "override")
        self.assertEqual(job["limits"], {"context_length": 2048, "max_tokens": 200, "timeout": 8})

    def test_off_folder_and_output_link(self):
        project = self.workspace / "demo"
        project.mkdir(parents=True)
        (project / "private").write_text("private")
        self.cfg["denied_roots"] = [str(project)]
        self.call("submit", prompt="read", inputs=["@/private"], error=True)
        self.call("submit", prompt="generate", error=True)
        self.cfg["denied_roots"] = []
        if os.name != "nt":
            self.server.release.clear()
            job = self.call("submit", prompt="generate")
            (project / "ai").symlink_to(self.home)
            self.server.release.set()
            self.assertEqual(self.finish(job["id"])["state"], "failed")
            self.assertFalse((self.home / "workers").exists())


    def tool(self, name, command, mode="auto", payload=None, params=None):
        return dict(name=name, command=command, description="Test " + name, mode=mode,
                    payload=payload or {}, parameters=params or {})

    def state(self, jid, expected):
        for _ in range(300):
            r = self.call("status", id=jid)
            if r["state"] == expected:
                return r
            if r["state"] not in llm_worker.ACTIVE_STATES:
                self.fail(r)
            time.sleep(.01)
        self.fail("worker did not reach " + expected)

    def response_sequence(self, *objects):
        self.server.responses = [json.dumps(o) for o in objects]

    def test_auto_and_reviewed_project_actions(self):
        from workspace import Workspace
        self.cfg["_workspace"] = Workspace(self.workspace)
        self.response_sequence({"tool": "make_folder", "arguments": {}},
                               {"tool": "write_notes", "arguments": {"files": {"sessions/worker-note.md": "Worker note"}}},
                               {"final": "wrote note"})
        grants = [self.tool("make_folder", "folder", payload={"subfolders": ["ai"]}),
                  self.tool("write_notes", "project_write", "review",
                            params={"files": {"description": "mapping of names to text"}})]
        job = self.call("submit", prompt="write project note", tools=grants)
        pending = self.state(job["id"], "waiting_review")["pending"]
        self.assertTrue((self.workspace / "demo" / "ai").is_dir())
        self.assertFalse((self.workspace / "demo" / "sessions/worker-note.md").exists())
        self.call("approve", id=job["id"], action_id="a"*32, error=True)
        self.call("approve", project="other", id=job["id"], action_id=pending["id"], error=True)
        transcript = json.loads(self.call("transcript", id=job["id"])["text"])
        self.assertEqual(transcript[-1]["payload"]["files"], {"sessions/worker-note.md": "Worker note"})
        self.call("approve", id=job["id"], action_id=pending["id"])
        result = self.finish(job["id"])
        self.assertEqual(result["state"], "done", result)
        self.assertEqual(result["text"], "wrote note")
        self.assertEqual(self.server.body["response_format"], {"type": "json_object"})
        self.assertEqual((self.workspace / "demo" / "sessions/worker-note.md").read_text(), "Worker note")
        self.call("approve", id=job["id"], action_id=pending["id"], error=True)
        transcript = json.loads(self.call("transcript", id=job["id"])["text"])
        self.assertEqual([a["decision"] for a in transcript], ["auto", "approve"])

    def test_reject_and_cancel_while_waiting(self):
        grant = self.tool("script", "exec", "review", params={"code": {"description": "Blender Python"}})
        self.response_sequence({"tool": "script", "arguments": {"code": "print(1)"}},
                               {"final": "action rejected"})
        with patch.dict(self.cfg, {"_worker_call": lambda *_: self.fail("must not dispatch") }):
            job = self.call("submit", prompt="write and run", tools=[grant])
            pending = self.state(job["id"], "waiting_review")["pending"]
            self.call("reject", id=job["id"], action_id=pending["id"], why="Fix missing axle bore")

            self.assertEqual(self.finish(job["id"])["text"], "action rejected")
            self.assertIn("Fix missing axle bore",self.server.body["messages"][-1]["content"])
            self.response_sequence({"tool": "script", "arguments": {"code": "print(2)"}})
            job = self.call("submit", prompt="write and run", tools=[grant])
            pending = self.state(job["id"], "waiting_review")["pending"]
            self.call("cancel", id=job["id"])
            self.assertEqual(self.finish(job["id"])["state"], "cancelled")
            self.call("approve", id=job["id"], action_id=pending["id"], error=True)

    def test_reasoning_effort(self):
        path = self.home / "worker.json"
        data = json.loads(path.read_text())
        path.write_text(json.dumps({**data, "reasoning_effort": "none"}))
        self.response_sequence({"final": "report"})
        job = self.call("submit", prompt="report", tools=[self.tool("dir", "folder")])
        self.assertEqual(self.finish(job["id"])["state"], "done")
        self.assertEqual(self.server.body["reasoning_effort"], "none")
        self.response_sequence({"final": "report"})
        job = self.call("submit", prompt="report", tools=[self.tool("dir", "folder")], reasoning_effort="high")
        self.assertEqual(self.finish(job["id"])["state"], "done")
        self.assertEqual(self.server.body["reasoning_effort"], "high")
        self.call("submit", prompt="report", reasoning_effort="wrong", error=True)

    def test_tool_json_mode_can_be_disabled(self):
        path = self.home / "worker.json"
        data = json.loads(path.read_text())
        path.write_text(json.dumps({**data, "tool_json_mode": False}))
        self.response_sequence({"final": "report"})
        job = self.call("submit", prompt="report", tools=[self.tool("dir", "folder")])
        self.assertEqual(self.finish(job["id"])["state"], "done")
        self.assertNotIn("response_format", self.server.body)

    def test_grant_validation(self):
        self.assertIn("exec", self.call("tools")["commands"])
        self.assertNotIn("worker_submit", self.call("tools")["commands"])
        for grants in ([self.tool("bad", "worker_submit")],
                       [self.tool("bad", "self_update")],
                       [self.tool("bad", "exec")],
                       [self.tool("bad", "freecad_edit", payload={"action": "exec"})],
                       [self.tool("bad", "job", payload={"files": {"script.py": "x"}})],
                       [self.tool("bad", "folder", params={"subfolders": {"description": "paths"}})],
                       [self.tool("bad", "folder", payload={"_blender": "worker"})]):
            self.call("submit", prompt="bad", tools=grants, error=True)
        grants = [self.tool("dir", "folder", params={"subfolders": {"description": "allowed", "enum": [["ai"]]}})]
        self.response_sequence({"tool": "dir", "arguments": {"subfolders": ["elsewhere"]}})
        self.assertEqual(self.finish(self.call("submit", prompt="bad enum", tools=grants)["id"])["state"], "failed")
        self.assertFalse((self.workspace / "demo" / "elsewhere").exists())
        self.response_sequence({"tool": "ungranted", "arguments": {}})
        self.assertEqual(self.finish(self.call("submit", prompt="bad tool", tools=grants)["id"])["state"], "failed")

    def test_bounded_steps_and_latest_permission(self):
        grant = self.tool("dir", "folder", payload={"subfolders": ["ai"]})
        self.response_sequence({"tool": "dir", "arguments": {}}, {"tool": "dir", "arguments": {}})
        job = self.call("submit", prompt="do forever", tools=[grant], max_steps=1)
        self.assertIn("action limit", self.finish(job["id"])["error"])
        grant["mode"] = "review"
        self.response_sequence({"tool": "dir", "arguments": {}})
        job = self.call("submit", prompt="create folder", tools=[grant])
        pending = self.state(job["id"], "waiting_review")["pending"]
        self.call("approve", id=job["id"], action_id=pending["id"])
        # A paused gateway must not start further actions, even after review.
        # Test the guard in the gateway itself independently of thread scheduling.
        resp, _ = gw.handle(self.cfg, {"type": "folder", "project": "guard-test",
                                     "payload": {"subfolders": ["ai"]}}, "guard", guard=lambda: False)
        self.assertEqual(resp["status"], "error")
        self.assertFalse((self.workspace / "guard-test").exists())
        self.call("cancel", id=job["id"])


if __name__ == "__main__":
    unittest.main()
