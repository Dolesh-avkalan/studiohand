# SPDX-License-Identifier: GPL-3.0-or-later
"""Several PCs on one relay: gateway targeting, live refusal, client xfer/--pc."""
import argparse
import base64
import hashlib
import importlib.util
import io
import json
import shutil
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "client"))
spec = importlib.util.spec_from_file_location("gw_pcs", str(ROOT / "gateway" / "gateway.py"))
gw = importlib.util.module_from_spec(spec)
spec.loader.exec_module(gw)
import client as cl  # noqa: E402
try:
    import relay_crypto as rc
except ImportError:  # pragma: no cover
    rc = None


class Targeting(unittest.TestCase):
    def test_named_command_runs_only_on_that_pc(self):
        studio = {"gateway_name": "studio", "primary": True}
        laptop = {"gateway_name": "laptop", "primary": False}
        self.assertTrue(gw.targets_me(laptop, {"pc": "laptop"}))
        self.assertTrue(gw.targets_me(laptop, {"pc": "LAPTOP"}))
        self.assertFalse(gw.targets_me(studio, {"pc": "laptop"}))

    def test_unnamed_command_runs_on_primary_only(self):
        self.assertTrue(gw.targets_me({"gateway_name": "main"}, {}))      # defaults: primary
        self.assertFalse(gw.targets_me({"gateway_name": "laptop", "primary": False}, {}))

    def test_bad_name_rejected(self):
        with self.assertRaises(SystemExit):
            gw.check_pc_config({"gateway_name": "my pc/1"})
        cfg = {"gateway_name": "Studio"}
        self.assertEqual(gw.check_pc_config(cfg), "studio")


@unittest.skipIf(rc is None, "pip install cryptography")


class Xfer(unittest.TestCase):
    def test_chunks_flow_from_source_to_target(self):
        data = bytes(range(256)) * 50
        digest = hashlib.sha256(data).hexdigest()
        calls, written = [], bytearray()

        def fake_execute(cfg, ctype, payload, project, timeout, args=None, pc=None):
            calls.append((ctype, pc))
            if ctype == "get":
                o, n = payload["offset"], payload["length"]
                part = data[o:o + n]
                return {"status": "ok", "result": {
                    "total": len(data), "data_b64": base64.b64encode(part).decode(),
                    "length": len(part), "complete": o + len(part) >= len(data),
                    **({"sha256": digest} if o == 0 else {})}}
            self.assertEqual(payload["sha256"], digest)
            self.assertEqual(payload["offset"], len(written))
            written.extend(base64.b64decode(payload["data_b64"]))
            return {"status": "ok", "result": {"path": "E:\\x\\f.bin",
                                               "complete": len(written) >= payload["total"]}}

        old = (cl.execute, cl.CHUNK_BYTES)
        cl.execute, cl.CHUNK_BYTES = fake_execute, 4000
        args = argparse.Namespace(remote="@/renders/f.bin", from_pc="studio", to_pc="laptop",
                                  dest="@/ai/", name=None, overwrite=False, timeout=30)
        buf = io.StringIO()
        try:
            with redirect_stdout(buf), self.assertRaises(SystemExit) as ex:
                cl.run_xfer({}, args, "p")
        finally:
            cl.execute, cl.CHUNK_BYTES = old
        self.assertEqual(ex.exception.code, 0, buf.getvalue())
        self.assertEqual(bytes(written), data)
        # (pings: xfer first asks both PCs whether they have a Drive folder)
        self.assertEqual({c for c in calls if c[0] != "ping"}, {("get", "studio"), ("put", "laptop")})
        self.assertEqual(json.loads(buf.getvalue())["bytes"], len(data))

    def test_pc_flag_validated(self):
        self.assertEqual(cl._pc(argparse.Namespace(pc="Laptop")), "laptop")
        with self.assertRaises(SystemExit):
            cl._pc(argparse.Namespace(pc="../x"))


if __name__ == "__main__":
    unittest.main()
