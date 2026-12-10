# SPDX-License-Identifier: GPL-3.0-or-later
"""Gateway 9.18 `comfy`: runs, guard rails and the canvas, against a stand-in
ComfyUI (a small HTTP server), so nothing real is generated."""
import importlib.util
import json
import sys
import tempfile
import threading
import unittest
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("gw918", str(ROOT / "gateway" / "gateway.py"))
gw = importlib.util.module_from_spec(spec)
spec.loader.exec_module(gw)
sys.path.insert(0, str(ROOT / "client"))
import comfycli  # noqa: E402

NODES = {
    "EmptyImage": {"name": "EmptyImage", "display_name": "Empty Image", "category": "image",
                   "input": {"required": {"width": ["INT", {"default": 512, "min": 1}],
                                          "mode": [["a", "b"], {}]}},
                   "output": ["IMAGE"], "output_name": ["IMAGE"]},
    "LoadImage": {"name": "LoadImage", "input": {"required": {"image": [["x.png"], {}]}},
                  "output": ["IMAGE", "MASK"]},
    "SaveImage": {"name": "SaveImage", "input": {}, "output": [], "output_node": True},
    "PaidVideo": {"name": "PaidVideo", "input": {}, "output": ["VIDEO"], "api_node": True},
}
GRAPH = {"1": {"class_type": "EmptyImage", "inputs": {"width": 64, "mode": "a"}},
         "2": {"class_type": "SaveImage", "inputs": {"images": ["1", 0], "filename_prefix": "t"}}}


class Fake(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def out(self, obj, code=200, raw=None):
        data = raw if raw is not None else json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        st, url = self.server.state, urllib.parse.urlsplit(self.path)
        p = urllib.parse.unquote(url.path)
        if p.startswith("/object_info/"):
            n = p.split("/")[-1]
            return self.out({n: NODES[n]} if n in NODES else {})
        if p.startswith("/history/"):
            return self.out({k: v for k, v in st["history"].items() if k == p.split("/")[-1]})
        if p == "/view":
            return self.out(None, raw=b"PNG" + url.query.encode())
        fixed = {"/object_info": NODES, "/models": ["vae", "loras"], "/models/vae": ["v.safetensors"],
                 "/models/loras": [], "/queue": {"queue_running": [[0, i] for i in st["running"]],
                                                 "queue_pending": []},
                 "/api/experiment/models": [
                     {"name": "loras", "folders": [st["models"] + "/output/loras",
                                                   st["models"] + "/other", st["models"] + "/loras"]},
                     {"name": "custom_nodes", "folders": [st["models"] + "/custom_nodes"]}],
                 "/system_stats": {"system": {"comfyui_version": "0"}, "devices": []}}
        return self.out(fixed.get(p, {}), 200 if p in fixed else 404)

    def do_POST(self):
        st = self.server.state
        raw = self.rfile.read(int(self.headers["Content-Length"]))
        if self.path == "/upload/image":
            st["uploads"].append(raw)
            name = raw.split(b'filename="')[1].split(b'"')[0].decode()
            return self.out({"name": name, "subfolder": "studiohand/demo", "type": "input"})
        body = json.loads(raw)
        st["posts"].append((self.path, body))
        if self.path == "/prompt":
            if st["refuse"]:
                return self.out(st["refuse"], 400)
            st["running"].append(body["prompt_id"])
            return self.out({"prompt_id": body["prompt_id"], "node_errors": {}})
        if self.path == "/studiohand_bridge/call":
            return self.out(st["bridge"], 200) if st["bridge"] else self.out({}, 404)
        return self.out({"cancelled": True})


class Base(unittest.TestCase):
    def setUp(self):
        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), Fake)
        self.st = self.srv.state = {"history": {}, "running": [], "posts": [], "uploads": [],
                                    "refuse": None, "bridge": None, "models": None}
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.tmp = Path(tempfile.mkdtemp())
        self.st["models"] = (self.tmp / "models").as_posix()
        self.cfg = {**gw.DEFAULTS, "project_root": str(self.tmp / "local"), "addon_port": 1, "allow_tiers": ["A", "B", "C"],
                    "managed_root": str(self.tmp / "managed"),
                    "comfy_url": f"http://127.0.0.1:{self.srv.server_port}"}
        self.ad = gw._comfy()
        self._watch = self.ad._watch
        self.ad._watch = lambda *a: None          # tests poll by themselves
        self._addon = gw.call_addon
        self.busy = False
        gw.call_addon = lambda *a, **k: {"data": {"busy_rendering": self.busy}}

    def tearDown(self):
        self.ad._watch, gw.call_addon = self._watch, self._addon
        self.srv.shutdown()
        self.srv.server_close()

    def cmd(self, ctype, project="demo", **payload):
        return gw.handle(self.cfg, {"type": ctype, "project": project, "payload": payload}, "c1")[0]

    def ok(self, *a, **k):
        r = self.cmd(*a, **k)
        self.assertEqual(r["status"], "ok", r.get("error"))
        return r["result"]

    def fails(self, pattern, *a, **k):
        r = self.cmd(*a, **k)
        self.assertEqual(r["status"], "error", r)
        self.assertRegex(r["error"], pattern)

    def finish(self, rid, status="success", messages=(), outputs=None):
        self.st["running"].remove(rid)
        self.st["history"][rid] = {"status": {"status_str": status, "messages": list(messages)},
                                   "outputs": outputs or {}}


class Comfy(Base):
    # --- runs
    def test_run_collects_the_files(self):
        r = self.ok("comfy_run", graph=GRAPH, name="tea")
        self.assertEqual(self.ok("comfy", action="job", id=r["id"])["state"], "running")
        img = {"filename": "t_1.png", "subfolder": "", "type": "output"}
        self.finish(r["id"], outputs={"2": {"images": [img, img], "text": ["hello"]}})
        done = self.ok("comfy", action="job", id=r["id"])
        self.assertEqual(done["state"], "done")
        self.assertEqual([f["name"] for f in done["files"]], ["2_t_1.png"])
        path = Path(done["files"][0]["path"])
        self.assertTrue(path.read_bytes().startswith(b"PNG"))
        self.assertIn(str(Path("demo") / "ai" / "comfy" / "tea_"), str(path))
        self.assertEqual(json.loads((path.parent / "workflow_api.json").read_text()), GRAPH)
        self.assertEqual(done["text"], [{"node": "2", "text": "hello"}])

    def test_a_failed_run_says_why(self):
        r = self.ok("comfy_run", graph=GRAPH)
        self.finish(r["id"], "error", [["execution_error", {
            "node_id": "1", "node_type": "EmptyImage", "exception_type": "OOM",
            "exception_message": "out of memory"}]])
        done = self.ok("comfy", action="job", id=r["id"])
        self.assertEqual(done["state"], "failed")
        self.assertIn("out of memory", done["error"])

    def test_a_run_comfy_forgot_is_lost(self):
        r = self.ok("comfy_run", graph=GRAPH)
        self.st["running"].clear()
        self.assertEqual(self.ok("comfy", action="job", id=r["id"])["state"], "lost")

    def test_validation_errors_are_readable(self):
        self.st["refuse"] = {"error": {"message": "Prompt outputs failed validation", "details": ""},
                             "node_errors": {"1": {"class_type": "EmptyImage", "errors": [
                                 {"message": "Value not in list", "details": "mode: 'z'"}]}}}
        self.fails(r"node 1 \(EmptyImage\): Value not in list: mode", "comfy_run", graph=GRAPH)

    def test_an_input_file_is_uploaded(self):
        f = self.tmp / "managed" / "demo" / "renders" / "f 1.png"
        f.parent.mkdir(parents=True)
        f.write_bytes(b"abc")
        g = {**GRAPH, "3": {"class_type": "LoadImage", "inputs": {}}}
        self.ok("comfy_run", graph=g, inputs=[{"node": "3", "field": "image", "path": "@/renders/f 1.png"}])
        sent = [b for p, b in self.st["posts"] if p == "/prompt"][0]["prompt"]
        self.assertRegex(sent["3"]["inputs"]["image"], r"^studiohand/demo/f_1_[0-9a-f]{8}\.png$")
        self.assertIn(b"abc", self.st["uploads"][0])
        self.fails("outside allowed roots", "comfy_run", graph=g, inputs=[
            {"node": "3", "field": "image", "path": str(self.tmp / "secret.png")}])

    # --- guard rails
    def test_paid_and_unknown_nodes_are_refused(self):
        self.fails("paid cloud nodes", "comfy_run", graph={"1": {"class_type": "PaidVideo", "inputs": {}}})
        self.fails("not installed: Nope", "comfy_run", graph={"1": {"class_type": "Nope", "inputs": {}}})
        self.assertEqual(self.st["posts"], [])

    def test_paid_nodes_on_the_canvas_are_refused_too(self):
        self.st["bridge"] = {"ok": True, "result": {"sid": "s", "graph": {
            "1": {"class_type": "PaidVideo", "inputs": {}}}}}
        self.fails("paid cloud nodes", "comfy_run", canvas=True)

    def test_paths_outside_the_project_are_refused(self):
        for bad in ("C:\\Windows\\x", "\\\\srv\\x", "//srv/x", "..\\..\\x", "a/../../x",
                    "file:///etc/passwd", "@/../../x"):
            g = {**GRAPH, "2": {"class_type": "SaveImage", "inputs": {"filename_prefix": bad}}}
            self.fails(r"path outside|not allowed", "comfy_run", graph=g)
        g = {**GRAPH, "2": {"class_type": "SaveImage", "inputs": {"filename_prefix": ["1", 0],
                                                                  "deep": {"p": ["C:\\x"]}}}}
        self.fails("path outside", "comfy_run", graph=g)

    def test_prompts_are_not_mistaken_for_paths(self):
        for text in ("a cat... on / off", "/ a slash", "ratio 16:9, f/1.8", "wait.. what"):
            g = {**GRAPH, "2": {"class_type": "SaveImage", "inputs": {"filename_prefix": text}}}
            self.ok("comfy_run", graph=g)

    def test_waits_for_blender(self):
        self.busy = True
        self.fails("Blender is rendering", "comfy_run", graph=GRAPH)
        self.ok("comfy_run", graph=GRAPH, force=True)

    def test_only_its_own_runs_can_be_cancelled(self):
        self.fails("no run", "comfy_edit", action="cancel", id="0" * 8 + "-0000-0000-0000-" + "0" * 12)
        self.fails("bad run id", "comfy_edit", action="cancel", id="../x")
        r = self.ok("comfy_run", graph=GRAPH)
        self.fails("no run", "comfy_edit", action="cancel", id=r["id"], project="other")
        self.assertTrue(self.ok("comfy_edit", action="cancel", id=r["id"])["cancelled"])


    def test_raw_api_is_read_only_and_listed(self):
        self.assertIn("queue_running", self.ok("comfy", action="api", path="/queue"))
        for bad in ("/settings", "/userdata?dir=x", "/v2/manager/get_openart_auth", "/models/../settings",
                    "/models/%2e%2e/settings", "/view?filename=x"):
            self.fails("read-only list", "comfy", action="api", path=bad)

    def test_only_a_local_comfyui(self):
        self.cfg["comfy_url"] = "http://example.com:8188"
        self.fails("on this PC", "comfy", action="status")

    def test_closed_comfyui(self):
        self.cfg["comfy_url"] = "http://127.0.0.1:1"
        self.fails("does not answer", "comfy", action="status")

    # --- reading and the canvas
    def test_nodes(self):
        self.ad._INFO["data"] = None
        self.assertEqual(self.ok("comfy", action="nodes", search="empty image")["nodes"][0]["class_type"],
                         "EmptyImage")
        d = self.ok("comfy", action="nodes", name="EmptyImage")
        self.assertEqual(d["required"]["mode"], {"type": "COMBO", "options": ["a", "b"]})
        self.assertEqual(self.ok("comfy", action="models"), {"vae": ["v.safetensors"]})

    def test_canvas(self):
        self.fails("studiohand_bridge add-on", "comfy", action="canvas_get")
        self.st["bridge"] = {"ok": False, "error": "op 0 (set): no node 9"}
        self.fails("no node 9", "comfy_edit", action="canvas_edit", ops=[{"op": "set"}])
        self.st["bridge"] = {"ok": True, "result": {"graph": GRAPH, "sid": "page1"}}
        self.ok("comfy_run", canvas=True)
        self.assertEqual(self.st["posts"][-1][1]["client_id"], "page1")
        self.st["bridge"] = {"ok": True, "result": {"png_b64": "aGk=", "nodes": 2}}
        shot = self.ok("comfy", action="canvas_shot")
        self.assertEqual(Path(shot["path"]).read_bytes(), b"hi")


def weights(size=3_000_000):
    head = b'{"__metadata__":{}}'
    return len(head).to_bytes(8, "little") + head + bytes(size)


class Reply:
    """What _open_model gives back: an answer that can drop the connection."""
    def __init__(self, data, status=200, name=None, drop=None, length=True):
        import email.message
        self.headers = email.message.Message()
        if length:
            self.headers["Content-Length"] = str(len(data))
        if name:
            self.headers["Content-Disposition"] = f'attachment; filename="{name}"'
        self.status, self.data, self.drop = status, data, drop

    def read(self, n):
        if self.drop is not None and self.drop <= 0:
            raise ConnectionResetError("dropped")
        out, self.data = self.data[:n], self.data[n:]
        if self.drop is not None:
            self.drop -= len(out)
        return out

    def close(self):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *a):
        pass


class Download(Base):
    URL = "https://huggingface.co/o/r/resolve/main/style.safetensors"

    def setUp(self):
        super().setUp()
        self.data, self.sha, self.starts = weights(), None, []
        self.kw, self.drop_once = {}, None
        self._open, self._retry = self.ad._open_model, self.ad.RETRY_SECONDS
        self.ad.RETRY_SECONDS = 0
        self.ad._DOWNLOADS.clear()
        self.cfg["comfy_keep_free_gb"] = 0.001

        def fake(cfg, url, start=0):
            self.starts.append(start)
            drop, reading = None, len(self.starts) > 1
            if reading and self.drop_once:
                drop, self.drop_once = self.drop_once, None
            return Reply(self.data[start:], 206 if start else 200, drop=drop, **self.kw), self.sha
        self.ad._open_model = fake

    def tearDown(self):
        self.ad._open_model, self.ad.RETRY_SECONDS = self._open, self._retry
        super().tearDown()

    def get(self, **kw):
        r = self.ok("comfy_download", **{"url": self.URL, "folder": "loras", **kw})
        for _ in range(200):
            r = self.ok("comfy", action="job", id=r["id"])
            if r["state"] != "running":
                return r
            threading.Event().wait(0.02)
        self.fail("still running")

    def test_download(self):
        import hashlib
        self.sha = hashlib.sha256(self.data).hexdigest()
        r = self.get()
        self.assertEqual((r["state"], r["checked"]), ("done", "sha256"), r)
        f = self.tmp / "models" / "loras" / "style.safetensors"      # not output/, not the first one
        self.assertEqual(f.read_bytes(), self.data)
        self.fails("already there", "comfy_download", url=self.URL, folder="loras")

    def test_it_goes_on_after_a_dropped_connection(self):
        self.drop_once = 2_000_000
        self.assertEqual(self.get()["state"], "done")
        self.assertEqual(len(self.starts), 3)
        self.assertGreater(self.starts[2], 0)
        self.assertEqual((self.tmp / "models/loras/style.safetensors").read_bytes(), self.data)

    def test_bad_files_are_thrown_away(self):
        self.sha = "0" * 64
        self.assertIn("checksum", self.get()["error"])
        self.sha, self.data = None, b"<html>please log in</html>" * 10
        self.assertIn("not a real", self.get()["error"])
        self.assertEqual(list((self.tmp / "models" / "loras").iterdir()), [])

    def test_refusals(self):
        for url in ("http://huggingface.co/a/b/x.safetensors", "https://evil.com/x.safetensors",
                    "https://huggingface.co.evil.com/x.safetensors", "file:///C:/x.safetensors",
                    "https://127.0.0.1/x.safetensors"):
            self.fails("models come from", "comfy_download", url=url, folder="loras")
        for folder in ("custom_nodes", "../x", None):
            self.fails("--folder", "comfy_download", url=self.URL, folder=folder)
        for name in ("x.pt", "x.ckpt", "x.py", "x.exe", ".safetensors"):
            self.fails("can carry", "comfy_download", url=self.URL, folder="loras", name=name)
        self.cfg["comfy_max_model_gb"] = 0.0001
        self.fails("over comfy_max_model_gb", "comfy_download", url=self.URL, folder="loras")
        self.cfg["comfy_max_model_gb"], self.cfg["comfy_keep_free_gb"] = 40, 10**9
        self.fails("not enough room", "comfy_download", url=self.URL, folder="loras")
        self.kw = {"length": False}
        self.fails("how big", "comfy_download", url=self.URL, folder="loras")

    def test_a_name_cannot_leave_the_folder(self):
        self.kw = {"name": "..\\..\\evil.safetensors"}
        r = self.get()
        self.assertEqual(Path(r["path"]).parent, self.tmp / "models" / "loras")

    def test_a_restarted_gateway_says_so(self):
        r = self.get()
        self.ad._DOWNLOADS.clear()
        self.assertEqual(self.ok("comfy", action="job", id=r["id"])["state"], "done")
        p = self.tmp / "managed" / "demo" / "ai" / "comfy" / "_runs" / (r["id"] + ".json")
        p.write_text(json.dumps({**r, "state": "running"}))
        self.assertIn("again", self.ok("comfy", action="job", id=r["id"])["error"])


class Redirects(unittest.TestCase):
    def test_token_and_hosts(self):
        """The token reaches the site, not its CDN; unknown hosts are refused."""
        import email.message
        import urllib.error
        ad, seen = gw._comfy(), []
        hops = {"https://huggingface.co/a": "https://cdn.hf.co/b", "https://huggingface.co/bad": "https://evil.com/x",
                "https://huggingface.co/down": "http://cdn.hf.co/b"}

        class Opener:
            def open(self, req, timeout):
                seen.append((req.full_url, req.get_header("Authorization")))
                if req.full_url in hops:
                    h = email.message.Message()
                    h["Location"], h["X-Linked-Etag"] = hops[req.full_url], '"' + "a" * 64 + '"'
                    raise urllib.error.HTTPError(req.full_url, 302, "Found", h, None)
                return "reply"
        saved = ad.urllib.request.build_opener
        ad.urllib.request.build_opener = lambda *a: Opener()
        try:
            self.assertEqual(ad._open_model({"hf_token": "t"}, "https://huggingface.co/a"), ("reply", "a" * 64))
            self.assertEqual(seen, [("https://huggingface.co/a", "Bearer t"), ("https://cdn.hf.co/b", None)])
            for u in ("https://huggingface.co/bad", "https://huggingface.co/down"):
                with self.assertRaisesRegex(ValueError, "refused"):
                    ad._open_model({}, u)
        finally:
            ad.urllib.request.build_opener = saved


class Client(unittest.TestCase):
    def args(self, **kw):
        base = dict(action="run", target=None, file=None, search=None, set=[], input=[], name=None,
                    wait=None, no_get=False, nodes=None, full=False, force=False, out=None, why=None)
        return SimpleNamespace(**{**base, **kw})

    def test_settings(self):
        p = comfycli.build_run(self.args(target="krea2-t2i", set=[
            "prompt=a=b, 3 cats", "width=640", "KSampler.steps=4", "8.cfg=1.5"]))
        g = p["graph"]
        self.assertEqual(g["6"]["inputs"]["text"], "a=b, 3 cats")
        self.assertEqual((g["12"]["inputs"]["width"], g["8"]["inputs"]["steps"],
                          g["8"]["inputs"]["cfg"]), (640, 4, 1.5))
        with self.assertRaises(SystemExit):
            comfycli.build_run(self.args(target="krea2-t2i", set=["CLIPTextEncode.text=x"]))
        with self.assertRaises(SystemExit):
            comfycli.build_run(self.args(target="../config/agent"))

    def test_seed_is_random_unless_given(self):
        seeds = {comfycli.build_run(self.args(target="krea2-t2i"))["graph"]["8"]["inputs"]["seed"]
                 for _ in range(4)}
        self.assertGreater(len(seeds), 1)
        p = comfycli.build_run(self.args(target="krea2-t2i", set=["seed=7"]))
        self.assertEqual(p["graph"]["8"]["inputs"]["seed"], 7)

    def test_library_settings_point_at_real_inputs(self):
        for f in comfycli.LIBRARY.glob("*.json"):
            data = json.loads(f.read_text(encoding="utf-8"))
            for key in data["params"]:
                for node, field in comfycli._targets(data["graph"], data["params"], key):
                    self.assertIn(field, data["graph"][node]["inputs"], f"{f.name}: {key}")

    def test_canvas_payloads(self):
        c, p = comfycli.build(self.args(action="canvas", target="edit", file='{"op": "arrange"}'))
        self.assertEqual((c, p["ops"]), ("comfy_edit", [{"op": "arrange"}]))
        self.assertEqual(comfycli.build(self.args(action="canvas"))[1]["action"], "canvas_get")


if __name__ == "__main__":
    unittest.main(verbosity=1)
