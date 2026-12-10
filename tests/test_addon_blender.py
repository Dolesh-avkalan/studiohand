# SPDX-License-Identifier: GPL-3.0-or-later
"""Add-on 0.7 inside a real (headless) Blender: audio, mixdown, strips, change
report, exec helpers, save --beside. Runs only where `import bpy` works
(pip install bpy, or `blender -b --python tests/test_addon_blender.py`);
skipped elsewhere.
"""
import importlib.util
import math
import os
import struct
import sys
import tempfile
import unittest
import wave
from pathlib import Path

try:
    import bpy  # noqa: F401
except ImportError:
    print("bpy not importable: real-Blender add-on tests skipped")
    raise SystemExit(0)

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location(
    "addon_real", str(ROOT / "addon" / "studiohand_addon.py"))
A = importlib.util.module_from_spec(spec)
spec.loader.exec_module(A)          # not registered: no socket server, no timers

RATE = 48000
TMP = Path(tempfile.mkdtemp())


def write_wav(path, samples):
    s = np.clip(samples, -1, 1)
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(RATE)
        w.writeframes(b"".join(struct.pack("<h", int(v * 32767)) for v in s))


def chord(seconds, freqs=(261.63, 329.63, 392.0), amp=0.15):
    t = np.arange(int(RATE * seconds)) / RATE
    return sum(np.sin(2 * math.pi * f * t) for f in freqs) * amp


def run(cmd, **args):
    return A._execute({"id": "t", "cmd": cmd, "args": args})


class RealBlender(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        bpy.ops.wm.read_factory_settings(use_empty=True)
        sc = bpy.context.scene
        sc.name = "Edit"
        sc.render.fps = 30
        sc.frame_start, sc.frame_end = 1, 150            # 5 s
        cls.music = TMP / "music.wav"
        write_wav(cls.music, chord(5.0))
        clicks = np.zeros(RATE * 2)
        for f in (15, 45):                               # 0.5 s, 1.5 s into the file
            a = int(f / 30 * RATE)
            clicks[a:a + 1200] = np.sin(2 * math.pi * 1000 * np.arange(1200) / RATE) * 0.8
        cls.clicks = TMP / "clicks.wav"
        write_wav(cls.clicks, clicks)
        ed = sc.sequence_editor_create()
        m = ed.strips.new_sound(name="MUSIC", filepath=str(cls.music), channel=1, frame_start=1)
        m.volume = 0.5
        m.keyframe_insert("volume", frame=1)
        m.volume = 0.0
        m.keyframe_insert("volume", frame=150)
        ed.strips.new_sound(name="CLICKS", filepath=str(cls.clicks), channel=2, frame_start=61)
        cls.sc = sc

    def test_ping_reports_addon_version(self):
        out = run("ping")
        want = ".".join(str(v) for v in A.bl_info["version"])
        self.assertEqual(out["data"]["addon_version"], want)
        probe = A._execute({"id": "p", "cmd": "ping", "args": {"_probe": True}})
        self.assertEqual(probe["data"]["addon_version"], want)

    def test_strips_reports_sources_and_layered_keys(self):
        out = run("strips")
        self.assertEqual(out["status"], "ok", out)
        by = {s["name"]: s for s in out["data"]["strips"]}
        self.assertEqual(by["MUSIC"]["keys"]["volume"], [[1.0, 0.5], [150.0, 0.0]])
        self.assertTrue(by["CLICKS"]["file"].endswith("clicks.wav"))

    def test_audio_file_analysis(self):
        out = run("audio", path=str(self.music), marks=[30])
        self.assertEqual(out["status"], "ok", out)
        d = out["data"]
        self.assertEqual(d["key"]["estimate"], "C major")
        self.assertTrue(d["pitched"])
        self.assertAlmostEqual(d["duration_s"], 5.0, places=1)
        self.assertTrue(out.get("screenshot_b64"))          # waveform PNG

    def test_audio_strip_hits_on_edit_frames(self):
        out = run("audio", strip="CLICKS")
        self.assertEqual(out["status"], "ok", out)
        frames = [h["frame"] for h in out["data"]["hits"]]
        for want in (61 + 15, 61 + 45):                       # strip starts at 61
            self.assertTrue(any(abs(f - want) <= 1 for f in frames), (want, frames))

    def test_mixdown_full_length_and_clash_check(self):
        dest = TMP / "mix.wav"
        try:
            out = run("mixdown", path=str(dest), analyze=True, marks=[76])
        except RuntimeError as e:
            if "once per start" not in str(e):
                raise
            self.skipTest("Blender 5.2 without a window exports sound once per start")
        self.assertEqual(out["status"], "ok", out)
        self.assertAlmostEqual(out["data"]["duration_s"], 5.0, places=1)
        self.assertEqual(out["data"]["playing"], ["CLICKS", "MUSIC"])
        # a C-major bed against the music (C major): compatible
        bed = TMP / "bed.wav"                                          # G major scale:
        g_major = (196.0, 220.0, 246.94, 261.63, 293.66, 329.63, 369.99)  # a neighbour key
        write_wav(bed, np.concatenate([chord(0.4, (f, f * 2), 0.3) for f in g_major * 2]))
        out2 = run("audio", path=str(bed), against=str(self.music))
        self.assertEqual(out2["data"]["against"]["clash_risk"], "low", out2["data"]["against"])
        far = TMP / "far.wav"
        write_wav(far, chord(3.0, (369.99, 466.16, 554.37)))          # F# major: opposite
        out3 = run("audio", path=str(far), against=str(self.music))
        self.assertEqual(out3["data"]["against"]["clash_risk"], "high", out3["data"]["against"])

    def test_audio_mix_uses_and_removes_temp_file(self):
        tmp = TMP / "tmpmix.wav"
        out = run("audio", mix=True, tmp_path=str(tmp))
        self.assertEqual(out["status"], "ok", out)
        self.assertFalse(tmp.exists())
        self.assertEqual(out["data"]["playing"], ["CLICKS", "MUSIC"])

    def test_change_report_sees_user_edits(self):
        run("ping")                                  # snapshot after an agent command
        ed = self.sc.sequence_editor
        ed.strips_all["CLICKS"].mute = True           # "user" edits between commands
        ed.strips.new_effect(name="RED", type="COLOR", channel=3, frame_start=100, length=10)
        out = run("ping")
        edits = out["data"]["_session"]["notice"]["edits"]
        self.assertEqual(edits["strips_muted"], ["CLICKS"])
        self.assertEqual(edits["strips_added"], ["RED"])
        ed.strips_all["CLICKS"].mute = False
        ed.strips.remove(ed.strips_all["RED"])
        run("ping")

    def test_probe_ping_keeps_user_edit_notice(self):
        run("ping")
        self.sc.sequence_editor.strips_all["CLICKS"].mute = True
        try:
            probe = A._execute({"id": "p", "cmd": "ping", "args": {"_probe": True}})
            self.assertNotIn("notice", probe["data"]["_session"])
            out = run("strips")
            self.assertEqual(out["data"]["_session"]["notice"]["edits"]["strips_muted"], ["CLICKS"])
        finally:
            self.sc.sequence_editor.strips_all["CLICKS"].mute = False
            run("ping")

    def test_helpers_via_exec(self):
        code = (
            "s = agent.color_strip('BG', (0.6, 0.09, 0.19), 4, 1, 150)\n"
            "r = agent.shift_strips(10, names=['MUSIC'])\n"
            "result = dict(size=[getattr(s, 'width', None), getattr(s, 'height', None)],\n"
            "              moved=r, keys=agent.strip_keys('MUSIC'), end=s.frame_final_end,\n"
            "              start=bpy.context.scene.sequence_editor.strips_all['MUSIC'].frame_final_start)\n"
        )
        try:
            out = run("exec", code=code, why="helpers")
            self.assertEqual(out["status"], "ok", out)
            res = out["data"]["result"]
            if res["size"][0] is not None:             # Blender 5.2+: strips have a size
                self.assertEqual(res["size"], [self.sc.render.resolution_x,
                                               self.sc.render.resolution_y])
            self.assertEqual(res["end"], 151)
            self.assertEqual(res["start"], 11)
            self.assertEqual(res["keys"]["volume"][0][0], 11.0)   # keys moved exactly once
        finally:
            ed = self.sc.sequence_editor
            m = ed.strips_all["MUSIC"]
            if m.frame_final_start != 1:
                run("exec", code="agent.shift_strips(-10, names=['MUSIC'])", why="undo")
            if ed.strips_all.get("BG"):
                ed.strips.remove(ed.strips_all["BG"])
        self.assertEqual(A._strip_keys(self.sc)["MUSIC"]["volume"][0][0], 1.0)

    def test_capture_black_detection(self):
        for name, val in (("black", 0.0), ("grey", 0.3)):
            img = bpy.data.images.new(name, 8, 8)
            img.pixels.foreach_set([val, val, val, 1.0] * 64)
            p = str(TMP / f"{name}.png")
            img.filepath_raw, img.file_format = p, "PNG"
            img.save()
            bpy.data.images.remove(img)
            self.assertEqual(A._capture_is_black(p), val == 0.0)

    def test_ls_groups_frames_not_versions(self):
        d = TMP / "lsdir"
        d.mkdir()
        for i in range(1, 5):
            (d / f"{i:04d}.png").write_bytes(b"x")
            (d / f"Edit_v{i}.blend").write_bytes(b"x")
        out = run("ls", path=str(d), roots=[str(d)])
        self.assertEqual(out["status"], "ok", out)
        names = [f["name"] for f in out["data"]["files"]]
        self.assertEqual(sorted(n for n in names if n.endswith(".blend")),
                         [f"Edit_v{i}.blend" for i in range(1, 5)])
        self.assertEqual([q["pattern"] for q in out["data"]["sequences"]], ["####.png"])

    def test_save_copy_flag(self):
        path = str(TMP / "Edit_v1.blend")
        out = run("save", path=path, copy=False)
        self.assertEqual(out["status"], "ok", out)
        self.assertEqual(os.path.normcase(bpy.data.filepath), os.path.normcase(path))
        out = run("save", path=str(TMP / "copy.blend"))           # default: copy
        self.assertEqual(os.path.normcase(bpy.data.filepath), os.path.normcase(path))


if __name__ == "__main__":
    unittest.main(verbosity=1, argv=[sys.argv[0]])
