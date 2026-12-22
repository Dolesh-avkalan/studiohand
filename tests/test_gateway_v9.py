# SPDX-License-Identifier: GPL-3.0-or-later
"""Gateway 9-files: put/get transfer, path rules, save --beside, mixdown/audio
path preparation, live-only enforcement, numpy in the code gate — offline."""
import base64
import hashlib
import importlib.util
import json
import os
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("gw9", str(ROOT / "gateway" / "gateway.py"))
gw = importlib.util.module_from_spec(spec)
spec.loader.exec_module(gw)


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.blend_dir = self.tmp / "Demo"
        (self.blend_dir / "Audio").mkdir(parents=True)
        self.cfg = {**gw.DEFAULTS, "project_root": str(self.tmp / "local"), "allow_tiers": ["A", "B", "C"],
                    "readable_roots": [str(self.tmp / "renders")]}
        self.sent = []

        def fake_call(host, port, payload, timeout):
            self.sent.append(payload)
            if payload["cmd"] == "ping":
                return {"status": "ok", "data": {"_session": {
                    "file": str(self.blend_dir / "Edit_v7.blend")}}}
            return {"status": "ok", "data": {"echo": True}}
        self._call, gw.call_addon = gw.call_addon, fake_call

    def tearDown(self):
        gw.call_addon = self._call

    def run_cmd(self, ctype, payload, cid="c1"):
        return gw.handle(self.cfg, {"type": ctype, "project": "demo", "payload": payload}, cid)

    def put(self, path, data, upload="abcdef12", chunk=None, overwrite=False, sha=True):
        chunk = chunk or len(data) or 1
        out = None
        for off in range(0, max(len(data), 1), chunk):
            part = data[off:off + chunk]
            p = {"path": path, "data_b64": base64.b64encode(part).decode(), "offset": off,
                 "total": len(data), "upload": upload, "overwrite": overwrite}
            if sha:
                p["sha256"] = hashlib.sha256(data).hexdigest()
            out, _ = self.run_cmd("put", p)
            if out["status"] != "ok":
                return out
        return out


class Transfer(Base):
    def test_tiers(self):
        self.assertEqual(gw.TIERS["put"], "C")
        self.assertEqual(gw.TIERS["get"], "A")
        self.assertEqual(gw.TIERS["mixdown"], "C")
        self.assertEqual(gw.TIERS["audio"], "A")
        self.assertEqual(gw.TIERS["strips"], "A")

    def test_put_then_get_roundtrip_in_chunks(self):
        data = os.urandom(300_000)
        out = self.put("//Audio/CF soft 01 light glide.mp3", data, chunk=64_000)
        self.assertEqual(out["status"], "ok", out)
        self.assertTrue(out["result"]["complete"])
        target = self.blend_dir / "Audio" / "CF soft 01 light glide.mp3"
        self.assertEqual(target.read_bytes(), data)
        self.assertFalse(list((self.blend_dir / "Audio").glob(".*part")))
        got, off = b"", 0
        while True:
            r, _ = self.run_cmd("get", {"path": str(target), "offset": off, "length": 100_000})
            self.assertEqual(r["status"], "ok", r)
            if off == 0:
                self.assertEqual(r["result"]["sha256"], hashlib.sha256(data).hexdigest())
            got += base64.b64decode(r["result"]["data_b64"])
            off += r["result"]["length"]
            if r["result"]["complete"]:
                break
        self.assertEqual(got, data)
        self.assertEqual(self.sent and self.sent[0]["cmd"], "ping")   # never reaches Blender otherwise
        self.assertTrue(all(s["cmd"] == "ping" for s in self.sent))

    def test_put_refuses_overwrite_unless_asked(self):
        self.assertEqual(self.put("//Audio/a.wav", b"one")["status"], "ok")
        out = self.put("//Audio/a.wav", b"two", upload="abcdef13")
        self.assertEqual(out["status"], "error")
        self.assertIn("exists", out["error"])
        out = self.put("//Audio/a.wav", b"two", upload="abcdef14", overwrite=True)
        self.assertEqual(out["status"], "ok")
        self.assertEqual((self.blend_dir / "Audio" / "a.wav").read_bytes(), b"two")

    def test_checksum_mismatch_discards_upload(self):
        p = {"path": "//Audio/b.wav", "data_b64": base64.b64encode(b"abc").decode(),
             "offset": 0, "total": 3, "upload": "abcdef15", "sha256": "0" * 64}
        out, _ = self.run_cmd("put", p)
        self.assertEqual(out["status"], "error")
        self.assertFalse((self.blend_dir / "Audio" / "b.wav").exists())
        self.assertFalse(list((self.blend_dir / "Audio").glob(".*part")))

    def test_out_of_order_chunk_rejected(self):
        p = {"path": "//Audio/c.wav", "data_b64": base64.b64encode(b"x" * 10).decode(),
             "offset": 10, "total": 20, "upload": "abcdef16"}
        out, _ = self.run_cmd("put", p)
        self.assertEqual(out["status"], "error")
        self.assertIn("out-of-order", out["error"])

    def test_paths_outside_roots_or_unsafe_names_rejected(self):
        for path in ("C:/Windows/evil.wav" if os.name == "nt" else "/etc/evil.wav",
                     "//../../outside.wav", "//Audio/NUL.txt", "//Audio/file:stream",
                     "//Audio/..hidden.wav", "relative/x.wav"):
            out = self.put(path, b"data")
            self.assertEqual(out["status"], "error", path)
        self.assertEqual(self.put(str(self.tmp / "local" / "x.png"), b"png")["status"], "ok")

    def test_any_file_type_roundtrips(self):
        for name in ("scene.blend", "asset.fbx", "cache.abc", "archive.zip",
                     "graph.safetensors", "scene version २.blend", "README", "script.py"):
            with self.subTest(name=name):
                remote = "//Audio/" + name
                self.assertEqual(self.put(remote, b"asset")["status"], "ok")
                got, _ = self.run_cmd("get", {"path": remote})
                self.assertEqual(got["status"], "ok")
                self.assertEqual(base64.b64decode(got["result"]["data_b64"]), b"asset")

    def test_explicit_extension_policy_is_still_respected(self):
        self.cfg["file_exts"] = [".wav"]
        self.assertEqual(self.put("//Audio/scene.blend", b"x")["status"], "error")
        self.assertEqual(self.put("//Audio/clip.wav", b"x")["status"], "ok")

    def test_default_size_cap_removed(self):
        self.assertIsNone(gw._max_file_bytes(self.cfg))
        target = self.blend_dir / "Audio" / "large.blend"
        # Sparse file: exercise the size check without reading 201 MB.
        with target.open("wb") as fh:
            fh.truncate(201 * 1024 * 1024)
        got, _ = self.run_cmd("get", {"path": str(target), "offset": 1, "length": 1})
        self.assertEqual(got["status"], "ok")
        self.assertEqual(got["result"]["length"], 1)
        out, _ = self.run_cmd("put", {"path": "//Audio/large-upload.blend",
                                     "total": 201 * 1024 * 1024, "offset": 0,
                                     "upload": "abcdef99", "data_b64": "eA=="})
        self.assertEqual(out["status"], "ok")
        self.assertFalse(out["result"]["complete"])

    def test_protected_settings_not_transferable_even_in_open_root(self):
        secret_folder = self.blend_dir / "settings"
        secret_folder.mkdir()
        self.cfg["_config_dir"] = str(secret_folder)
        target = secret_folder / "config.json"
        target.write_text("{}")
        got, _ = self.run_cmd("get", {"path": str(target)})
        self.assertEqual(got["status"], "error")
        self.assertEqual(self.put(str(target), b"bad", overwrite=True)["status"], "error")

    def test_get_allows_readable_roots_put_does_not(self):
        rd = self.tmp / "renders"
        rd.mkdir()
        (rd / "0001.png").write_bytes(b"img")
        r, _ = self.run_cmd("get", {"path": str(rd / "0001.png")})
        self.assertEqual(r["status"], "ok")
        self.assertEqual(self.put(str(rd / "new.png"), b"x")["status"], "error")

    def test_size_limit(self):
        self.cfg["max_file_mb"] = 0
        out = self.put("//Audio/big.wav", b"x" * 10)
        self.assertEqual(out["status"], "error")
        self.assertIn("max_file_mb", out["error"])


class Versions(Base):
    def test_ping_carries_gateway_version(self):
        out, _ = self.run_cmd("ping", {})
        self.assertEqual(out["result"]["gateway_version"], gw.GATEWAY_VERSION)


class Probe(Base):
    def test_path_check_uses_a_probe_ping(self):
        self.put("//Audio/p.wav", b"x")
        pings = [c for c in self.sent if c["cmd"] == "ping"]
        self.assertTrue(pings)
        self.assertTrue(all(c["args"].get("_probe") for c in pings))


class SaveMixdownAudio(Base):
    def test_save_beside_goes_next_to_open_file(self):
        out, _ = self.run_cmd("save", {"name": "Edit_v8", "beside": True})
        self.assertEqual(out["status"], "ok")
        args = self.sent[-1]["args"]
        self.assertEqual(Path(args["path"]), (self.blend_dir / "Edit_v8.blend").resolve())
        self.assertFalse(args["copy"])

    def test_save_beside_refuses_overwrite(self):
        (self.blend_dir / "Edit_v7b.blend").write_bytes(b"x")
        out, _ = self.run_cmd("save", {"name": "Edit_v7b", "beside": True})
        self.assertEqual(out["status"], "error")

    def test_legacy_save_stays_a_copy_in_project_root(self):
        self.run_cmd("save", {"name": "snap"})
        args = self.sent[-1]["args"]
        self.assertTrue(args["copy"])
        self.assertIn("blend", args["path"])

    def test_mixdown_path(self):
        out, _ = self.run_cmd("mixdown", {"dest": "//Audio/CF_mix.wav"})
        self.assertEqual(out["status"], "ok")
        self.assertEqual(Path(self.sent[-1]["args"]["path"]),
                         (self.blend_dir / "Audio" / "CF_mix.wav").resolve())
        out, _ = self.run_cmd("mixdown", {"dest": "//Audio/mix.mp4"})
        self.assertEqual(out["status"], "error")

    def test_audio_paths_vetted(self):
        (self.blend_dir / "Audio" / "m.mp3").write_bytes(b"x")
        out, _ = self.run_cmd("audio", {"path": "//Audio/m.mp3", "against": "//Audio/m.mp3"})
        self.assertEqual(out["status"], "ok")
        args = self.sent[-1]["args"]
        self.assertTrue(os.path.isabs(args["path"]) and os.path.isabs(args["against"]))
        out, _ = self.run_cmd("audio", {"path": "//Audio/notes.txt"})
        self.assertEqual(out["status"], "error")
        out, _ = self.run_cmd("audio", {"mix": True})
        self.assertIn("_tmp", self.sent[-1]["args"]["tmp_path"])


class NumpyGate(unittest.TestCase):
    def test_numpy_maths_ok_file_io_blocked(self):
        ok = "import numpy as np\na = np.zeros((4, 4))\nb = a.mean()\nimg.save()\n"
        self.assertIsNone(gw.check_code(ok))
        for bad in ("import numpy as np\nnp.save('x', 1)",
                    "import numpy as np\nnp.fromfile('x')",
                    "import numpy as np\nf = np\nf.save('x', 1)",
                    "import numpy as np\ngetattr(np, 'save')",
                    "from numpy import load",
                    "import numpy.lib.npyio",
                    "a.tofile('x')", "a.dump('x')",
                    "import numpy as np\nnp.rec.fromfile('x')",
                    "import numpy as np\nnp.ma.load('x')",
                    "import numpy as np\na = np.zeros(3)\na.ctypes.data",
                    "x._ctypes"):
            self.assertIsNotNone(gw.check_code(bad), bad)


if __name__ == "__main__":
    unittest.main(verbosity=1)
