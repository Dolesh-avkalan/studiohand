# SPDX-License-Identifier: GPL-3.0-or-later
"""Opt-in live inference through the gateway, using a disposable project."""
import argparse
import json
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "gateway"))
import gateway as gw


def smoke(model, endpoint=None, home=None, ffmpeg=None):
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        settings = Path(home) if home else root / "config"
        if not home:
            settings.mkdir()
            if endpoint:
                (settings / "worker.json").write_text(json.dumps({"endpoint": endpoint}), "utf-8")
        workspace = root / "projects"
        cfg = dict(gw.DEFAULTS, project_root=str(workspace), managed_root=str(workspace),
                   _config_dir=str(settings))

        if ffmpeg:
            cfg["apps"] = {"ffmpeg": str(Path(ffmpeg).resolve())}
        def call(action, **payload):
            resp, _ = gw.handle(cfg, {"type": "worker_" + action, "project": "smoke",
                                     "payload": payload}, "smoke")
            if resp["status"] != "ok":
                raise RuntimeError(resp["error"])
            return resp["result"]

        available = call("list")
        model = model or available["default_model"]
        if model not in [m["id"] for m in available["workers"]]:
            raise RuntimeError("choose a listed model with --model")
        job = call("submit", model=model, prompt="Reply with exactly STUDIOHAND_OK and nothing else.",
                   max_tokens=min(128, available["limits"]["max_tokens"]))
        deadline = time.monotonic() + job["limits"]["timeout"] + 5
        while call("status", id=job["id"])["state"] in ("queued", "running", "publishing"):
            if time.monotonic() > deadline:
                call("cancel", id=job["id"])
                raise RuntimeError("smoke deadline exceeded")
            time.sleep(.2)
        result = call("result", id=job["id"])
        if result["state"] != "done" or result["text"].strip() != "STUDIOHAND_OK":
            raise RuntimeError(result.get("error", "unexpected smoke reply"))
        path = workspace / "smoke" / job["output"][2:]
        if path.read_text("utf-8") != result["text"]:
            raise RuntimeError("draft and result differ")
        print("PASS", model, job["id"], result["text"].strip(), flush=True)
        if ffmpeg:
            grants = [{"name": "make_test_image", "command": "job",
                       "description": "Use FFmpeg to create a tiny blue PNG in the temporary project",
                       "payload": {"program": "ffmpeg", "args": ["-hide_banner", "-loglevel", "error", "-n",
                                   "-f", "lavfi", "-i", "color=c=blue:s=64x64:d=0.1",
                                   "-frames:v", "1", "-threads", "1", "@/final/worker-test.png"], "timeout": 10},
                       "mode": "auto"},
                      {"name": "inspect_folder", "command": "folder", "description": "Inspect temporary project folders",
                       "payload": {"create": False}, "mode": "review"}]
            # This test auto-approves only the known exact non-mutating folder
            # request in the disposable workspace.
            job = call("submit", model=model, tools=grants, max_steps=3,
                       prompt="Call make_test_image first. Then call inspect_folder. When both tools succeed, "
                              "finish with exactly STUDIOHAND_TOOLS_OK as the final report.")
            deadline = time.monotonic() + job["limits"]["timeout"] + 5
            reviewed = set()
            while True:
                status = call("status", id=job["id"])
                if status["state"] not in ("queued", "running", "executing", "waiting_review", "publishing"):
                    break
                if status["state"] == "waiting_review":
                    pending = status["pending"]
                    if pending["id"] not in reviewed:
                        if pending["command"] != "folder":
                            call("cancel", id=job["id"])
                            raise RuntimeError("unexpected pending action")
                        call("approve", id=job["id"], action_id=pending["id"])
                        reviewed.add(pending["id"])
                if time.monotonic() > deadline:
                    call("cancel", id=job["id"])
                    raise RuntimeError("tool smoke deadline exceeded")
                time.sleep(.2)
            result = call("result", id=job["id"])
            if result["state"] != "done" or result["text"].strip() != "STUDIOHAND_TOOLS_OK":
                raise RuntimeError(str(result))
            transcript = ""
            offset = 0
            while True:
                page = call("transcript", id=job["id"], offset=offset)
                transcript += page["text"]
                if "next_offset" not in page:
                    break
                offset = page["next_offset"]
            actions = json.loads(transcript)
            if ([a["command"] for a in actions] != ["job", "folder"]
                    or [a["decision"] for a in actions] != ["auto", "approve"]
                    or json.loads(actions[0]["result"])["result"].get("exit_code") != 0
                    or not all(json.loads(a["result"])["status"] == "ok" for a in actions)):
                raise RuntimeError("unexpected tool transcript")
            image = workspace / "smoke" / "final" / "worker-test.png"
            if not image.read_bytes().startswith(b"\x89PNG\r\n\x1a\n"):
                raise RuntimeError("FFmpeg did not create the test PNG")
            print("PASS delegated tools", job["id"], result["text"].strip(), "PNG verified", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model")
    parser.add_argument("--ffmpeg", help="optional path to FFmpeg for live tool and review smoke test")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--endpoint")
    group.add_argument("--home", help="use existing Studiohand settings, key and history")
    smoke(**vars(parser.parse_args()))
