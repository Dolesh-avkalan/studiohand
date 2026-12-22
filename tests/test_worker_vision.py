# SPDX-License-Identifier: GPL-3.0-or-later
"""Offline vision transport tests; no GPU, provider or live Blender needed."""
import base64
import json
import struct
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
import threading

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "gateway"))
import worker_tools as wt
import llm_worker as lw

def png(w=720, h=540):
    # Construct a PNG header fixture; transport forwards encoded bytes unchanged.
    return base64.b64encode(wt.PNG_MAGIC + b"\x00\x00\x00\x0dIHDR" + struct.pack(">II", w, h) + b"fixture").decode()

def grant(**kwargs):
    return {"name":"preview", "command":"shot", "description":"Scene preview",
            "payload":{"mode":"render","scale":60}, "mode":"auto", "vision":True, **kwargs}

class Vision(unittest.TestCase):
    def test_grant(self):
        self.assertTrue(wt.validate([grant()], {"shot":"A"})["preview"]["vision"])
        for bad in [grant(command="get"), grant(payload={"mode":"window"}), grant(payload={"mode":"render","full":True}), grant(vision="yes")]:
            with self.assertRaises(ValueError):
                wt.validate([bad], {"shot":"A","get":"A"})

    def test_image_validation(self):
        s = png()
        for k in ["screenshot_b64", "_screenshot_b64"]:
            part=wt.vision_part({"status":"ok", k:s})
            self.assertEqual(part["image_url"]["url"], "data:image/png;base64,"+s)
        for data in ["broken", png(2048,540), "", "A" * (3*1024*1024)]:
            self.assertIsNone(wt.vision_part({"status":"ok","screenshot_b64":data}))
        self.assertIsNone(wt.vision_part({"status":"error","screenshot_b64":s}))
        self.assertIsNone(wt.vision_part({"status":"ok","data_b64":s}))
        self.assertNotIn(s, wt.bounded_result({"status":"ok","screenshot_b64":s}))

    def test_budget_and_retention(self):
        part=wt.vision_part({"status":"ok","screenshot_b64":png()})
        messages=[{"role":"user","content":"task"},{"role":"assistant","content":"action"},
                  {"role":"user","content":[{"type":"text","text":"result"},part]}]
        body={"messages":messages}
        self.assertGreater(wt.context_cost(body), 1000)
        wt.discard_old_images(messages)
        self.assertIn("result", messages[-1]["content"])
        self.assertNotIn("base64", json.dumps(body))

    def test_modalities(self):
        self.assertTrue(wt.vision_supported({"architecture":{"input_modalities":["text","image"]}}))
        self.assertFalse(wt.vision_supported({"architecture":{"input_modalities":["text"]}}))
        self.assertFalse(wt.vision_supported({}))

    def test_real_agent_loop_transports_pixels_only_when_granted(self):
        for enabled in [True, False]:
            with self.subTest(enabled=enabled), tempfile.TemporaryDirectory() as d:
                inputs=[]
                def infer(cfg, home, opts, body):
                    inputs.append(json.loads(json.dumps(body)))
                    return ('{"tool":"preview","arguments":{}}' if len(inputs)==1 else '{"final":"done"}'), "stop"
                control=SimpleNamespace(check=lambda cfg:None, infer=infer,
                    decision=None, feedback="", wake=threading.Event(), allowed=lambda cfg:True)
                gw=SimpleNamespace(utcnow=lambda:"now", _job_write=lambda p,j:None)
                cfg={"managed_root":d, "_worker_call":lambda *a:{"status":"ok","screenshot_b64":png()}}
                body={"model":"test", "messages":[{"role":"user","content":"task"}],"max_tokens":1000}
                job={"id":"a","project":"p","log":[],"max_steps":2,"transcript":[],"state":"running"}
                opts={"context_length":32768,"max_tokens":1000,"tool_json_mode":False,"retries":0}
                g=wt.validate([grant(vision=enabled)], {"shot":"A"})
                self.assertEqual(lw.agent_run(gw,cfg,Path(d),Path(d)/"job.json",job,opts,body,control,g),("done","stop"))
                content=inputs[-1]["messages"][-1]["content"]
                if enabled:
                    self.assertEqual(content[1]["image_url"]["url"], "data:image/png;base64,"+png())
                    self.assertTrue(job["transcript"][-1]["vision_attached"])
                else:
                    self.assertIsInstance(content,str)
                self.assertNotIn(png(),json.dumps(job["transcript"]))

if __name__ == "__main__":
    unittest.main()
