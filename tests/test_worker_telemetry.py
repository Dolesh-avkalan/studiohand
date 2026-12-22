# SPDX-License-Identifier: GPL-3.0-or-later
"""Offline SSE and worker telemetry tests (no GPU or real provider)."""
import json
import sys
import threading
import tempfile
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "gateway"))
import worker_telemetry as wt
import llm_worker as lw


def event(obj):
    return b"data: " + json.dumps(obj).encode() + b"\n\n"


class TelemetryTests(unittest.TestCase):
    def setUp(self):
        self.t = wt.Telemetry()
        self.addCleanup(self.t.close)

    def test_sse(self):
        self.t.begin(True)
        reply = wt.read_sse([
            event({"choices":[{"delta":{"reasoning_content":"private fixture"}}]}),
            event({"choices":[{"delta":{"content":"public "}}]}),
            event({"choices":[{"delta":{"content":"result"},"finish_reason":"stop"}]}),
            event({"choices":[],"usage":{"completion_tokens":17,"prompt_tokens":5}}),
            b"data: [DONE]\n"], self.t)
        self.t.end()
        self.assertEqual(reply["choices"][0]["message"]["content"], "public result")
        snap = self.t.snapshot()
        self.assertEqual(snap["generated_tokens"],17)
        self.assertEqual(snap["token_count_source"],"provider")
        self.assertEqual(snap["reasoning_chars"],15)
        self.assertNotIn("private fixture", json.dumps(snap))
        self.assertNotIn("private fixture", json.dumps(reply))
        self.assertFalse(snap["request_active"])
        self.assertIsNotNone(snap["ttft_s"])

    def test_public_summary_stream(self):
        self.t.begin(True)
        self.t.delta(reasoning="private fixture")
        self.assertEqual(self.t.snapshot()["public_summary"], "")
        self.t.delta('{"summary":"Inspecting the cabin')
        self.assertEqual(self.t.snapshot()["public_summary"], "Inspecting the cabin")
        self.t.delta(r' and \"glazing\"","tool":"edit_scene","arguments":{"code":"secret fixture"}}')
        self.assertEqual(self.t.snapshot()["public_summary"], 'Inspecting the cabin and "glazing"')
        self.assertNotIn("private fixture", json.dumps(self.t.snapshot()))
        self.assertNotIn("secret fixture", json.dumps(self.t.snapshot()))
        self.t.begin(True)
        self.t.delta('{"tool":"exec","arguments":{"summary":"not public"}}')
        self.assertEqual(self.t.snapshot()["public_summary"], "")

    def test_local_trace(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "worker.trace.txt"
            trace = wt.Telemetry(trace_path=path)
            try:
                trace.begin(True)
                trace.delta(reasoning="local reasoning fixture")
                self.assertIn("local reasoning fixture", path.read_text("utf-8"))
                trace.delta(content="public response fixture")
                self.assertIn("public response fixture", path.read_text("utf-8"))
                self.assertNotIn("local reasoning fixture", json.dumps(trace.snapshot()))
                trace.end()
                self.assertIn("REQUEST COMPLETE", path.read_text("utf-8"))
            finally:
                trace.close()

    def test_non_stream(self):
        self.t.begin(True)
        self.t.non_stream()
        self.t.delta("abcd", "efgh")
        self.t.end()
        snap = self.t.snapshot()
        self.assertEqual(snap["generated_tokens"], 2)
        self.assertIsNone(snap["generation_tokens_per_s"])
        self.assertIsNone(snap["ttft_s"])

    def test_incomplete(self):
        self.t.begin(True)
        with self.assertRaises(ValueError):
            wt.read_sse([event({"choices":[{"delta":{"content":"partial"}}]})],self.t)

    def test_http(self):
        seen = []
        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass
            def do_POST(self):
                seen.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()
                self.wfile.write(event({"choices":[{"delta":{"content":"ok"},"finish_reason":"stop"}]}))
                self.wfile.write(event({"choices":[],"usage":{"completion_tokens":1}}))
                self.wfile.write(b"data: [DONE]\n\n")
        server = ThreadingHTTPServer(("127.0.0.1",0),Handler)
        thread = threading.Thread(target=server.serve_forever,daemon=True)
        thread.start()
        try:
            with tempfile.TemporaryDirectory() as d:
                req = lw.Request()
                req.telemetry = self.t
                req.streaming = True
                out = req.call(Path(d),{"url":urlsplit("http://127.0.0.1:"+str(server.server_port)),"timeout":5},{"model":"fixture"})
                self.assertEqual(out["choices"][0]["message"]["content"],"ok")
                self.assertTrue(seen[0]["stream"])
                self.assertTrue(seen[0]["stream_options"]["include_usage"])
                self.assertEqual(self.t.snapshot()["generated_tokens"],1)
        finally:
            server.shutdown()
            server.server_close()
