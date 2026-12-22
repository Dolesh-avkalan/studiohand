# SPDX-License-Identifier: GPL-3.0-or-later
"""Gateway, parser, and real kicad-python wrapper contracts; optional CLI smoke tests."""
import contextlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import types
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT / "gateway"), str(ROOT / "client")]
import gateway as gw
import kicad_adapter as adapter
import client
import kicadcli
import mcpserver

try:
    import kipy
    from kipy.board_types import BoardRectangle, FootprintInstance, Net, Track, Via
    from kipy.geometry import Vector2
    from kipy.proto.common.types import DocumentSpecifier
except ImportError:
    kipy = None


def outline():
    return adapter.EMPTY_BOARD.rsplit(")", 1)[0] + (
        '  (gr_rect (start 100 100) (end 140 130) (stroke (width 0.05) (type solid)) '
        '(fill none) (layer "Edge.Cuts") (uuid "1202e0f0-5805-4a1b-bcc0-27424545c977"))\n)\n'
    )


class Gateway(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.exe = self.root / "pcbnew"
        self.exe.touch()
        self.cfg = {**gw.DEFAULTS, "project_root": str(self.root), "managed_root": str(self.root),
                    "apps": {"cad": str(self.exe)}, "app_scripts": ["cad"], "allow_tiers": ["A", "B", "C"]}

    def run_cmd(self, ctype, **payload):
        return gw.handle(self.cfg, {"type": ctype, "project": "test",
                        "payload": {"why": "test", **payload}}, "test")[0]

    def test_tiers_and_script_opt_in(self):
        with patch.object(adapter, "_execute_script") as execute:
            self.assertEqual(self.run_cmd("kicad", action="exec", code="result=1")["status"], "error")
            self.cfg["app_scripts"] = []
            self.assertIn("Enable Allow scripts", self.run_cmd("kicad_edit", action="exec",
                          code="result=1", board_id="a"*64)["error"])
            self.cfg["app_scripts"] = ["cad"]
            self.cfg["_paused"] = lambda: True
            self.assertIn("paused", self.run_cmd("kicad_edit", action="exec", code="result=1", board_id="a"*64)["error"])
            execute.assert_not_called()

    def test_new_no_overwrite_no_outside_root(self):
        path = str(self.root / "demo.kicad_pcb")
        self.assertEqual(self.run_cmd("kicad_file", action="new", path=path)["status"], "ok")
        contents = Path(path).read_text()
        self.assertEqual(self.run_cmd("kicad_file", action="new", path=path)["status"], "error")
        self.assertEqual(Path(path).read_text(), contents)
        self.assertEqual(self.run_cmd("kicad_file", action="new", path=str(self.root.parent / "bad.kicad_pcb"))["status"], "error")

    def test_missing_board_guard(self):
        with patch.object(adapter, "connection") as connect:
            self.assertIn("board-id", self.run_cmd("kicad_edit", action="outline")["error"])
            connect.assert_not_called()

    def test_cli_parser_and_mcp(self):
        parser = client.build_parser()
        ctype, p = kicadcli.build(parser.parse_args(["kicad", "route", "--points", "1,2;3,4",
            "--net", "GND", "--board-id", "a"*64, "--why", "test"]))
        self.assertEqual(ctype, "kicad_edit")
        self.assertEqual(p["points"], [[1, 2], [3, 4]])
        self.assertIsNone(mcpserver.refuse(["kicad", "inspect"], True))
        self.assertIsNone(mcpserver.refuse(["kicad", "shot"], True))
        self.assertIsNotNone(mcpserver.refuse(["kicad", "route"], True))
        self.assertIsNotNone(mcpserver.refuse(["kicad", "export", "step"], True))
        with self.assertRaises(SystemExit):
            kicadcli.build(parser.parse_args(["kicad", "outline", "--why", "test"]))

    def test_screenshot_envelope(self):
        with patch.object(adapter, "run", return_value={"_screenshot_b64": "eA==", "mode": "render"}):
            result = self.run_cmd("kicad", action="shot")
        self.assertEqual(result["_screenshot_b64"], "eA==")
        self.assertNotIn("_screenshot_b64", result["result"])

    def test_owner_approval_refusal(self):
        self.cfg["_approve"] = lambda *args: "The person said no"
        with patch.object(adapter, "run") as run:
            self.assertIn("said no", self.run_cmd("kicad_edit", action="outline")["error"])
            run.assert_not_called()


class WindowRouting(unittest.TestCase):
    @staticmethod
    def window(title, pid=1, minimized=False, foreground=False):
        return dict(title=title, pid=pid, minimized=minimized, foreground=foreground)

    class FakeIPC(Exception):
        pass

    def probe(self, windows, names):
        calls = []
        closed = []
        def create(socket_path, **kwargs):
            kind = "default" if socket_path is None else "per-process"
            calls.append(kind)
            name = names.get(kind)
            if isinstance(name, Exception):
                raise name
            return types.SimpleNamespace(name=name, close=lambda: closed.append(kind))
        def get_board(cad):
            if cad.name is None:
                raise self.FakeIPC("connection refused")
            return types.SimpleNamespace(name=cad.name)
        with patch.object(adapter, "_board", side_effect=get_board):
            try:
                cad, target, kind = adapter._windows_connection(create, 500, windows, (self.FakeIPC,))
                return kind, target, calls, closed
            except ValueError as exc:
                return str(exc), None, calls, closed

    def test_reproduces_user_untitled_window_minimized_sadf(self):
        windows = [self.window("PCB Editor", 12408), self.window("*SADF — PCB Editor", 40692, minimized=True)]
        result, target, calls, closed = self.probe(windows, {"default": "SADF.kicad_pcb"})
        self.assertIn("untitled", result)
        self.assertEqual(calls, [])

    def test_selects_restored_named_editor_not_minimized(self):
        windows = [self.window("*Demo — PCB Editor", 20), self.window("SADF — PCB Editor", 10, minimized=True)]
        kind, target, calls, closed = self.probe(windows, {"per-process": "Demo.kicad_pcb", "default": "SADF.kicad_pcb"})
        self.assertEqual(kind, "per-process")
        self.assertEqual(target["pid"], 20)
        self.assertEqual(calls, ["per-process"])

    def test_wrong_default_board_refused(self):
        windows = [self.window("Demo — PCB Editor", 20), self.window("SADF — PCB Editor", 10, minimized=True)]
        result, target, calls, closed = self.probe(windows, {"default": "SADF.kicad_pcb"})
        self.assertIn("not the selected editor", result)
        self.assertIsNone(target)
        self.assertEqual(closed, ["per-process", "default"])

    def test_matching_default_board_allowed(self):
        windows = [self.window("*SADF — PCB Editor", 40692), self.window("PCB Editor", 12408, minimized=True)]
        kind, target, calls, closed = self.probe(windows, {"default": "SADF.kicad_pcb"})
        self.assertEqual(kind, "default")
        self.assertEqual(target["pid"], 40692)

    def test_same_name_default_is_ambiguous(self):
        windows = [self.window("SADF — PCB Editor", 1), self.window("SADF — PCB Editor", 2, minimized=True)]
        result, target, calls, closed = self.probe(windows, {"default": "SADF.kicad_pcb"})
        self.assertIn("ambiguous", result)
        self.assertEqual(calls, ["per-process"])

    def test_multiple_restored_require_focus(self):
        windows = [self.window("A — PCB Editor", 1), self.window("B — PCB Editor", 2)]
        with self.assertRaisesRegex(ValueError, "Several"):
            adapter._target_window(windows)
        windows[1]["foreground"] = True
        self.assertEqual(adapter._target_window(windows)["pid"], 2)
        with self.assertRaisesRegex(ValueError, "No visible"):
            adapter._target_window([self.window("A — PCB Editor", minimized=True)])


@unittest.skipUnless(kipy is not None, "kicad-python not installed")
class LiveContract(unittest.TestCase):
    class Board:
        def __init__(self):
            self.document = DocumentSpecifier(board_filename="demo.kicad_pcb")
            self.document.project.name = "demo"
            self.name = "demo.kicad_pcb"
            self.client = types.SimpleNamespace(_kicad_token="fake-session")
            self.items = []
            self.pending = []
            self.events = []
            self.reject = False
            self.fp = FootprintInstance()
            self.fp.proto.id.value = "fp"
            self.fp.reference_field.text.value = "R1"
            self.fp.value_field.text.value = "10k"
            self.fp.position = Vector2.from_xy_mm(1, 2)
            self.items.append(self.fp)

        def save_as(self, path, overwrite=False, include_project=False):
            Path(path).write_text(outline(), encoding="utf-8")
            if include_project:
                Path(path).with_suffix(".kicad_pro").write_text("{}", encoding="utf-8")

        def get_shapes(self): return [i for i in self.items if isinstance(i, BoardRectangle)]
        def get_footprints(self): return [self.fp]
        def get_tracks(self): return [i for i in self.items if isinstance(i, Track)]
        def get_vias(self): return [i for i in self.items if isinstance(i, Via)]
        def get_zones(self): return []
        def get_selection(self): return []
        def get_nets(self): return [Net(name="GND")]
        def get_enabled_layers(self): return [adapter._layer("F.Cu"), adapter._layer("B.Cu"), adapter._layer("Edge.Cuts")]
        def begin_commit(self):
            self.events.append("begin")
            self.pending = []
            return "test"
        def create_items(self, items):
            if not isinstance(items, list): items = [items]
            for i in items:
                if not self.reject: i.proto.id.value = str(uuid.uuid4())
            self.pending += items
            return items
        def update_items(self, item):
            return [item]
        def push_commit(self, c, msg):
            self.events.append("push")
            self.items.extend(self.pending)
        def drop_commit(self, c):
            self.events.append("drop")
            self.pending = []
        def get_items_by_id(self, ids):
            return [i for i in self.items if i.id.value in {x.value for x in ids}]

    def setUp(self):
        self.board = self.Board()
        self.guard = adapter.identity(self.board)["board_id"]

    def edit(self, a, **p):
        return adapter.live_edit(self.board, {"action": a, "why": "test", "board_id": self.guard, **p})

    def test_outline_commit_and_duplicate_refusal(self):
        out = self.edit("outline", start=[10, 20], end=[50, 60])
        self.assertEqual(len(out["created_ids"]), 1)
        rect = self.board.get_shapes()[0]
        self.assertEqual(rect.top_left.x, 10_000_000)
        self.assertEqual(rect.attributes.stroke.width, 50_000)
        self.assertEqual(self.board.events, ["begin", "push"])
        with self.assertRaisesRegex(ValueError, "already has"):
            self.edit("outline", start=[10, 20], end=[50, 60])
        self.assertEqual(self.board.events, ["begin", "push"])

    def test_rejected_creation_drops_commit(self):
        self.board.reject = True
        with self.assertRaisesRegex(ValueError, "commit cancelled"):
            self.edit("outline", start=[1, 1], end=[2, 2])
        self.assertEqual(self.board.events, ["begin", "drop"])

    def test_guard_changes_with_session(self):
        self.board.client._kicad_token = "new-session"
        with self.assertRaisesRegex(ValueError, "PCB changed"):
            self.edit("outline", start=[1, 1], end=[2, 2])
        self.assertEqual(self.board.events, [])

    def test_live_save_with_project_and_no_overwrite(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            exe = root / "pcbnew"
            exe.touch()
            cfg = {**gw.DEFAULTS, "project_root": td, "managed_root": td,
                   "apps": {"cad": str(exe)}, "allow_tiers": ["A", "B", "C"]}
            dest = root / "version.kicad_pcb"
            req = {"type": "kicad_file", "project": "test", "payload": {
                "action": "save", "board_id": self.guard, "path": str(dest),
                "include_project": True, "why": "save version"}}
            with patch.object(adapter, "connection", return_value=contextlib.nullcontext(None)), \
                 patch.object(adapter, "_board", return_value=self.board):
                reply = gw.handle(cfg, req, "test")[0]
                self.assertEqual(reply["status"], "ok", reply)
                self.assertTrue(reply["result"]["project_saved"])
                self.assertEqual(dest.read_text(), outline())
                self.assertTrue(dest.with_suffix(".kicad_pro").exists())
                self.assertEqual(gw.handle(cfg, req, "test")[0]["status"], "error")

    def test_script_commit_and_failure(self):
        with tempfile.TemporaryDirectory() as td:
            req, reply = Path(td)/"req.json", Path(td)/"reply.json"
            with patch.object(adapter, "connection", return_value=contextlib.nullcontext(None)), \
                 patch.object(adapter, "_board", return_value=self.board):
                for code, expected in [("result = board.name", True), ("raise RuntimeError('test')", False)]:
                    req.write_text(json.dumps({"code": code, "board_id": self.guard, "why": "test"}))
                    adapter.script_worker(req, reply)
                    data = json.loads(reply.read_text())
                    self.assertEqual(data["ok"], expected, data)
                self.assertEqual(self.board.events, ["begin", "push", "begin", "drop"])

    def test_route_via_move_and_read(self):
        self.edit("route", layer="F.Cu", net="GND", width=0.25, points=[[1,2],[4,2],[4,7]])
        self.assertEqual(len(self.board.get_tracks()), 2)
        self.assertEqual(self.board.get_tracks()[0].width, 250_000)
        self.edit("via", net="GND", position=[4,7], diameter=.6, drill=.3)
        self.assertEqual(self.board.get_vias()[0].diameter, 600_000)
        self.edit("move", reference="R1", position=[30,40], rotation=90)
        self.assertEqual(self.board.fp.position.y, 40_000_000)
        info = adapter.inspect(self.board, {"kind": "all"})
        self.assertEqual(info["counts"]["tracks"], 2)
        self.assertEqual(info["items"]["nets"][0]["name"], "GND")
        self.assertEqual(info["items"]["vias"][0]["drill_mm"], .3)
        with self.assertRaisesRegex(ValueError, "existing named net"):
            self.edit("route", net="missing", layer="F.Cu", width=.25, points=[[0,0],[1,1]])
        with self.assertRaisesRegex(ValueError, "drill must be smaller"):
            self.edit("via", net="GND", diameter=.3, drill=.6, position=[0,0])


CLI = shutil.which("kicad-cli")
@unittest.skipUnless(CLI, "KiCad CLI unavailable")
class NativeCLI(unittest.TestCase):
    def test_native_pcb_and_schematic_outputs(self):
        version = subprocess.run([CLI, "version"], capture_output=True, text=True).stdout
        if not version.strip().startswith("10."):
            self.skipTest("KiCad 10 runtime required")
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            board = root / "board.kicad_pcb"
            board.write_text(outline(), encoding="utf-8")
            sch = root / "board.kicad_sch"
            sch.write_text('(kicad_sch (version 20231120) (generator "studiohand") '
                '(uuid "cb978297-982f-44ef-baac-2ef181821e0d") (paper "A4") '
                '(lib_symbols) (sheet_instances (path "/" (page "1"))))', encoding="utf-8")
            cfg = {**gw.DEFAULTS, "project_root": td, "managed_root": td,
                   "apps": {"cli": CLI}, "allow_tiers": ["A","B","C"]}
            def run(action, **p):
                response, tier = gw.handle(cfg, {"type": "kicad_file", "project": "native",
                    "payload": {"action": action, "why": "test", **p}}, "native")
                self.assertEqual(response["status"], "ok", response)
                return response["result"]
            drc = run("drc", path=str(board), output=str(root/"drc.json"))
            self.assertTrue(drc["check_passed"])
            erc = run("erc", path=str(sch), output=str(root/"erc.json"))
            self.assertTrue(erc["check_passed"])
            for fmt, (cmds, ext, in_ext) in adapter.OUTPUTS.items():
                if fmt in ("drc", "erc"): continue
                with self.subTest(format=fmt):
                    path = root / (fmt + (ext or ""))
                    result = run("render" if fmt=="render" else "export", format=fmt,
                        path=str(board if in_ext==".kicad_pcb" else sch),
                        output=str(path), layers="F.Cu,B.Cu,Edge.Cuts", board_only=True)
                    self.assertTrue(result["files"])
                    self.assertTrue(all(Path(f["path"]).stat().st_size > 0 for f in result["files"]))
            # Real DRC violation: empty PCB without an Edge.Cuts boundary.
            bad = root / "empty.kicad_pcb"
            bad.write_text(adapter.EMPTY_BOARD, encoding="utf-8")
            result = run("drc", path=str(bad), output=str(root/"bad.json"))
            self.assertFalse(result["check_passed"])
            self.assertEqual(result["exit_code"], 5)


if __name__ == "__main__":
    unittest.main()
