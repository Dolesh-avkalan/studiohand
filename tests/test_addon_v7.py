# SPDX-License-Identifier: GPL-3.0-or-later
"""Add-on 0.7: audio analysis, change report, strip-key paths — offline.

Loads the add-on with a stand-in `bpy` (no Blender needed) and checks the pure
logic with synthetic signals whose answers are known.
"""
import importlib.util
import sys
import types
import unittest
from pathlib import Path

try:
    import numpy as np
except ImportError:          # numpy ships with Blender; skip where it is missing
    print("numpy not installed: add-on analysis tests skipped")
    raise SystemExit(0)

ROOT = Path(__file__).resolve().parent.parent


def _load_addon():
    bpy = types.ModuleType("bpy")
    app = types.ModuleType("bpy.app")
    handlers = types.ModuleType("bpy.app.handlers")
    handlers.persistent = lambda f: f
    app.handlers = handlers
    props = types.ModuleType("bpy.props")
    props.IntProperty = lambda **k: None
    btypes = types.ModuleType("bpy.types")
    btypes.AddonPreferences = object
    bpy.app, bpy.props, bpy.types = app, props, btypes
    for name, mod in (("bpy", bpy), ("bpy.app", app), ("bpy.app.handlers", handlers),
                      ("bpy.props", props), ("bpy.types", btypes)):
        sys.modules[name] = mod
    spec = importlib.util.spec_from_file_location(
        "addon_v7", str(ROOT / "addon" / "studiohand_addon.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    mod._waveform_png = lambda *a, **k: None      # picture needs real Blender
    return mod


A = _load_addon()
RATE = 48000
FPS = 30.0


def tone(freqs, seconds, amp=0.2):
    t = np.arange(int(RATE * seconds)) / RATE
    return (sum(np.sin(2 * np.pi * f * t) for f in freqs) * amp).astype(np.float32)


class Analysis(unittest.TestCase):
    def test_c_major_chord_is_pitched_and_in_c(self):
        sig = tone([261.63, 329.63, 392.0, 523.25], 3.0, 0.1)
        res, _ = A._analyze(sig, RATE, FPS)
        self.assertTrue(res["pitched"])
        self.assertEqual(res["key"]["estimate"], "C major")
        self.assertEqual(res["frames"], 90)

    def test_noise_is_pitchless(self):
        rng = np.random.default_rng(1)
        sig = (rng.standard_normal(RATE * 2) * 0.1).astype(np.float32)
        res, _ = A._analyze(sig, RATE, FPS)
        self.assertFalse(res["pitched"])
        self.assertFalse(res["key"]["reliable"])

    def test_hits_land_on_their_frames(self):
        sig = np.zeros(RATE * 5, dtype=np.float32)
        for f in (30, 90, 120):                       # 1.0 s, 3.0 s, 4.0 s
            a = int(f / FPS * RATE)
            sig[a:a + 2400] = tone([880], 0.05, 0.5)
        res, _ = A._analyze(sig, RATE, FPS, start_frame=1)
        got = [h["frame"] for h in res["hits"]]
        for f in (31, 91, 121):                       # start_frame 1 -> +1
            self.assertTrue(any(abs(g - f) <= 1 for g in got), (f, got))
        self.assertTrue(res["silences"])              # gaps between clicks are silent

    def test_soft_whoosh_is_pitchless(self):
        """Low-passed noise (a soft whoosh) has an uneven spectrum but no notes."""
        rng = np.random.default_rng(3)
        n = RATE * 2
        spec = np.fft.rfft(rng.standard_normal(n))
        f = np.fft.rfftfreq(n, 1.0 / RATE)
        whoosh = np.fft.irfft(spec / (1 + (f / 800.0) ** 2), n)   # smooth low-pass
        whoosh = (whoosh / np.abs(whoosh).max() * 0.3).astype(np.float32)
        res, _ = A._analyze(whoosh, RATE, FPS)
        self.assertFalse(res["pitched"], res.get("tonality"))
        chord = tone([261.63, 329.63, 392.0], 2.0, 0.1)
        mix = (whoosh + chord * 0.3).astype(np.float32)   # whoosh with a quiet chord
        self.assertTrue(A._analyze(chord, RATE, FPS)[0]["pitched"])
        self.assertIsInstance(A._analyze(mix, RATE, FPS)[0]["tonality"], float)

    def test_harsh_tone_flagged(self):
        res, _ = A._analyze(tone([4000], 1.0, 0.3), RATE, FPS)
        self.assertEqual(res["harshness"], "high")
        soft, _ = A._analyze(tone([220], 1.0, 0.3), RATE, FPS)
        self.assertEqual(soft["harshness"], "low")

    def test_clash_check(self):
        c = tone([261.63, 329.63, 392.0], 2.0, 0.1)
        fsharp = tone([369.99, 466.16, 554.37], 2.0, 0.1)
        res, _ = A._analyze(c, RATE, FPS, against=(fsharp, RATE))
        self.assertIn(res["against"]["clash_risk"], ("medium", "high"))
        same, _ = A._analyze(c, RATE, FPS, against=(c, RATE))
        self.assertEqual(same["against"]["clash_risk"], "low")
        rng = np.random.default_rng(2)
        air = (rng.standard_normal(RATE * 2) * 0.1).astype(np.float32)
        res2, _ = A._analyze(air, RATE, FPS, against=(c, RATE))
        self.assertEqual(res2["against"]["clash_risk"], "none (pitchless)")

    def test_marks_report_loudness(self):
        sig = tone([440], 2.0, 0.2)
        res, _ = A._analyze(sig, RATE, FPS, start_frame=100, marks=[110, 999])
        self.assertEqual([m["frame"] for m in res["marks"]], [110])


class ChangeReport(unittest.TestCase):
    def snap(self, strips, keys=None, objs=("Cube",), scenes=("Edit",)):
        return {"file": "D:/x.blend", "scene": "Edit", "strips": strips,
                "keys": keys or {}, "objects": set(objs), "scenes": set(scenes)}

    def test_diff_reports_user_edits(self):
        a = self.snap({"A": ("IMAGE", 1, 1, 76, False), "B": ("SOUND", 6, 1, 451, False),
                       "C": ("TEXT", 3, 300, 396, False)}, {"A": 1})
        b = self.snap({"A": ("IMAGE", 1, 16, 91, False), "B": ("SOUND", 6, 1, 451, True),
                       "D": ("MOVIE", 1, 1, 451, False)}, {"A": 2}, objs=("Cube", "Light"))
        d = A._content_diff(a, b)
        self.assertEqual(d["strips_added"], ["D"])
        self.assertEqual(d["strips_removed"], ["C"])
        self.assertEqual(d["strips_moved"][0]["strip"], "A")
        self.assertEqual(d["strips_muted"], ["B"])
        self.assertEqual(d["keys_changed"], ["A"])
        self.assertEqual(d["objects_added"], ["Light"])

    def test_no_diff_across_files(self):
        a = self.snap({"A": ("IMAGE", 1, 1, 76, False)})
        b = dict(a, file="D:/other.blend", strips={})
        self.assertIsNone(A._content_diff(a, b))
        self.assertIsNone(A._content_diff(a, a))


class StripPaths(unittest.TestCase):
    def test_strip_name_from_data_path(self):
        f = A._strip_of_path
        self.assertEqual(f('sequence_editor.strips_all["CF loop accel A soft laps.mp3"].volume'),
                         "CF loop accel A soft laps.mp3")
        self.assertEqual(f('sequence_editor.sequences_all["S5_Hold"].transform.offset_y'),
                         "S5_Hold")
        self.assertIsNone(f("frame_current"))


if __name__ == "__main__":
    unittest.main(verbosity=1)
