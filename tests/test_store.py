# SPDX-License-Identifier: GPL-3.0-or-later
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "gateway"))

import json
import os
import stat
import tempfile
import unittest
from unittest import mock

from store import Settings

class StoreTestCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.base = Path(self._tmp.name)
        self.home = self.base / "home"

    def make_settings(self):
        self.home.mkdir(parents=True, exist_ok=True)
        return Settings(home=self.home)

    def make_dir(self, *parts):
        p = self.base.joinpath(*parts)
        p.mkdir(parents=True, exist_ok=True)
        return p

    def make_file(self, *parts, content=b"x"):
        p = self.base.joinpath(*parts)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(content)
        return p

    def make_exe(self, stem="tool"):
        name = stem + ".exe" if os.name == "nt" else stem
        return self.make_file("exes", name, content=b"MZ")

class TestDefaults(StoreTestCase):
    def test_creates_home_and_defaults(self):
        s = Settings(home=self.home)

        self.assertTrue(self.home.is_dir())
        self.assertEqual(s.home, self.home)
        self.assertEqual(s.path, self.home / "config.json")
        self.assertTrue(s.path.is_file())
        self.assertFalse(s.recovered)

        d = s.data
        self.assertEqual(d["version"], 2)
        self.assertEqual(d["primary"], True)
        self.assertEqual(d["local_port"], 9870)
        self.assertEqual(d["broker_url"], "")
        self.assertEqual(d["workspace"], str(Path.home() / "Documents" / "Studiohand"))
        self.assertEqual(d["allow_tiers"], ["A", "B", "C"])
        self.assertEqual(d["ask_tiers"], [])
        self.assertEqual(d["folders"], [])
        self.assertEqual(d["programs"], {})
        self.assertIsNone(d["blender_exe"])
        self.assertEqual(d["comfy_url"], "http://127.0.0.1:8188")
        self.assertEqual(d["worker"], False)

        self.assertRegex(d["gateway_name"], r"^[a-z0-9][a-z0-9_-]{0,31}$")
        self.assertTrue(d["relay_auth"])
        self.assertTrue(d["e2e_key"])
        self.assertNotEqual(d["relay_auth"], d["e2e_key"])

    def test_home_env_fallback(self):
        envhome = self.base / "envhome"
        with mock.patch.dict(os.environ, {"STUDIOHAND_HOME": str(envhome)}):
            s = Settings()
        self.assertEqual(s.home, envhome)
        self.assertTrue(s.path.is_file())

    def test_unknown_keys_kept_and_missing_keys_filled(self):
        self.home.mkdir()
        (self.home / "config.json").write_text(
            json.dumps({"gateway_name": "kept", "unknown": {"a": 1}}),
            encoding="utf-8",
        )

        s = Settings(home=self.home)
        self.assertFalse(s.recovered)
        self.assertEqual(s.data["gateway_name"], "kept")
        self.assertEqual(s.data["unknown"], {"a": 1})

        saved = json.loads(s.path.read_text(encoding="utf-8"))
        self.assertEqual(saved["unknown"], {"a": 1})
        for key in (
            "version",
            "gateway_name",
            "relay_auth",
            "e2e_key",
            "local_port",
            "broker_url",
            "workspace",
            "allow_tiers",
            "ask_tiers",
            "folders",
            "programs",
            "blender_exe",
            "comfy_url",
            "worker",
        ):
            self.assertIn(key, saved)

    def test_broken_json_is_renamed_and_new_file_made(self):
        self.home.mkdir()
        bad_text = '{"unknown": 1, broken'
        (self.home / "config.json").write_text(bad_text, encoding="utf-8")

        s = Settings(home=self.home)
        self.assertTrue(s.recovered)
        broken = list(self.home.glob("config.broken-*.json"))
        self.assertEqual(len(broken), 1)
        self.assertEqual(broken[0].read_text(encoding="utf-8"), bad_text)

        self.assertTrue(s.path.is_file())
        saved = json.loads(s.path.read_text(encoding="utf-8"))
        self.assertNotIn("unknown", saved)
        self.assertEqual(saved["version"], 2)

    def test_save_reloads_and_posix_mode(self):
        s = self.make_settings()
        s.data["unknown_saved"] = "yes"
        s.save()

        s2 = Settings(home=self.home)
        self.assertEqual(s2.data["unknown_saved"], "yes")

        if os.name == "posix":
            self.assertEqual(stat.S_IMODE(s.path.stat().st_mode), 0o600)

    def test_new_keys_changes_both_and_saves(self):
        s = self.make_settings()
        old_relay = s.data["relay_auth"]
        old_e2e = s.data["e2e_key"]

        s.new_keys()

        self.assertNotEqual(s.data["relay_auth"], old_relay)
        self.assertNotEqual(s.data["e2e_key"], old_e2e)
        self.assertNotEqual(s.data["relay_auth"], s.data["e2e_key"])

        saved = json.loads(s.path.read_text(encoding="utf-8"))
        self.assertEqual(saved["relay_auth"], s.data["relay_auth"])
        self.assertEqual(saved["e2e_key"], s.data["e2e_key"])

class TestFolders(StoreTestCase):
    def test_set_folder_requires_absolute_existing_folder(self):
        s = self.make_settings()

        with self.assertRaises(ValueError):
            s.set_folder("relative", "read")

        with self.assertRaises(ValueError):
            s.set_folder(str(self.base / "missing"), "read")

        f = self.make_file("file.txt")
        with self.assertRaises(ValueError):
            s.set_folder(str(f), "read")

        with self.assertRaises(ValueError):
            s.set_folder(str(self.base), "bogus")

    def test_home_protected_for_read_and_edit(self):
        s = self.make_settings()
        inside = self.make_dir("home", "inside")

        for access in ("read", "edit"):
            for p in (self.home, self.home.parent, inside, self.home / "inside" / ".."):
                with self.subTest(access=access, path=str(p)):
                    with self.assertRaises(ValueError):
                        s.set_folder(str(p), access)

    def test_off_is_allowed_inside_home_and_roots_excludes(self):
        s = self.make_settings()
        inside = self.make_dir("home", "inside")

        s.set_folder(str(inside), "off")
        self.assertEqual(s.data["folders"][0]["access"], "off")

        read, edit = s.roots()
        self.assertNotIn(inside, [Path(p) for p in read])
        self.assertNotIn(inside, [Path(p) for p in edit])

    def test_set_folder_replaces_existing_entry(self):
        s = self.make_settings()
        d = self.make_dir("folder")

        s.set_folder(str(d), "read")
        s.set_folder(str(d), "edit")

        self.assertEqual(len(s.data["folders"]), 1)
        self.assertEqual(s.data["folders"][0]["access"], "edit")

    def test_roots_and_remove_folder(self):
        s = self.make_settings()
        read = self.make_dir("read")
        edit = self.make_dir("edit")
        off = self.make_dir("off")

        s.set_folder(str(read), "read")
        s.set_folder(str(edit), "edit")
        s.set_folder(str(off), "off")

        read_list, edit_list = s.roots()
        self.assertEqual({Path(p) for p in read_list}, {read})
        self.assertEqual({Path(p) for p in edit_list}, {edit})

        s.remove_folder(str(read))
        self.assertNotIn(str(read), [f["path"] for f in s.data["folders"]])
        s.remove_folder(str(self.base / "absent"))

    @unittest.skipUnless(os.name == "nt", "Windows case-insensitive paths")
    def test_set_folder_case_insensitive_on_windows(self):
        s = self.make_settings()
        d = self.make_dir("casefolder")

        s.set_folder(str(d), "read")
        s.set_folder(str(d).upper(), "edit")

        self.assertEqual(len(s.data["folders"]), 1)
        self.assertEqual(s.data["folders"][0]["access"], "edit")

    @unittest.skipUnless(os.name == "nt", "Windows protected folders")
    def test_windows_protected_edit_folders(self):
        s = self.make_settings()

        protected = []
        for env in ("SystemRoot", "ProgramFiles", "ProgramFiles(x86)"):
            value = os.environ.get(env)
            if value:
                p = Path(value)
                if p.exists():
                    protected.append(p)

        for p in protected:
            with self.subTest(path=str(p)):
                with self.assertRaises(ValueError):
                    s.set_folder(str(p), "edit")

            for child_name in ("System32", "Common Files"):
                child = p / child_name
                if child.exists():
                    with self.subTest(path=str(child)):
                        with self.assertRaises(ValueError):
                            s.set_folder(str(child), "edit")

        system_drive = Path(os.environ.get("SystemDrive", "C:") + "\\")
        if system_drive.exists():
            with self.assertRaises(ValueError):
                s.set_folder(str(system_drive), "edit")

        user_home = Path.home()
        if user_home.exists():
            with self.assertRaises(ValueError):
                s.set_folder(str(user_home), "edit")

class TestSettingsSet(StoreTestCase):
    def test_set_allowed_and_saves(self):
        s = self.make_settings()

        s.set("gateway_name", "new-name")
        self.assertEqual(s.data["gateway_name"], "new-name")

        s.set("ask_tiers", ["B"])
        self.assertEqual(s.data["ask_tiers"], ["B"])

        s.set("broker_url", "")
        self.assertEqual(s.data["broker_url"], "")

        s.set("broker_url", "https://example.com/")
        self.assertEqual(s.data["broker_url"], "https://example.com")

        s.set("comfy_url", "http://localhost:8188")
        self.assertEqual(s.data["comfy_url"], "http://localhost:8188")

        s.set("worker", True)
        self.assertIs(s.data["worker"], True)

        ws = self.base / "ws"
        s.set("workspace", str(ws))
        self.assertTrue(ws.is_dir())
        self.assertEqual(s.data["workspace"], str(ws))

        saved = json.loads(s.path.read_text(encoding="utf-8"))
        self.assertEqual(saved["gateway_name"], "new-name")
        self.assertEqual(saved["workspace"], str(ws))

    def test_set_rejects_invalid_values(self):
        s = self.make_settings()

        for tiers in (["A"], ["B", "C", "D"]):
            with self.subTest(tiers=tiers):
                with self.assertRaises(ValueError):
                    s.set("ask_tiers", tiers)

        for url in ("http://example.com", "https://", "ftp://example.com"):
            with self.subTest(url=url):
                with self.assertRaises(ValueError):
                    s.set("broker_url", url)

        for url in (
            "https://127.0.0.1:8188",
            "http://example.com:8188",
            "http://127.0.0.2:8188",
        ):
            with self.subTest(url=url):
                with self.assertRaises(ValueError):
                    s.set("comfy_url", url)

        with self.assertRaises(ValueError):
            s.set("workspace", "relative")

        inside = self.make_dir("home", "sub")
        for p in (self.home, inside, self.base):
            with self.subTest(path=str(p)):
                with self.assertRaises(ValueError):
                    s.set("workspace", str(p))

        with self.assertRaises(ValueError):
            s.set("local_port", 1)

class TestConnection(StoreTestCase):
    def test_version_1_settings_stop_asking_in_the_window(self):
        for before, after in ((["C"], []), (["B", "C"], ["B", "C"])):     # a choice the person made stays
            s = self.make_settings()
            s.data.update(version=1, ask_tiers=before)
            s.save()
            again = type(s)(s.home)
            self.assertEqual((again.data["version"], again.data["ask_tiers"]), (2, after))

    def test_connection(self):
        s = self.make_settings()

        c = s.connection()
        self.assertEqual(c["live_url"], f"http://127.0.0.1:{s.data['local_port']}")
        self.assertEqual(c["relay_auth"], s.data["relay_auth"])
        self.assertEqual(c["e2e_key"], s.data["e2e_key"])

class TestPrograms(StoreTestCase):
    def test_add_remove_program(self):
        s = self.make_settings()
        exe = self.make_exe("myapp")

        s.add_program("myapp", str(exe))
        self.assertEqual(s.data["programs"]["myapp"], str(exe))

        saved = json.loads(s.path.read_text(encoding="utf-8"))
        self.assertEqual(saved["programs"]["myapp"], str(exe))

        s.remove_program("myapp")
        self.assertNotIn("myapp", s.data["programs"])

    def test_add_program_rejects_bad_names(self):
        s = self.make_settings()
        exe = self.make_exe("tool")

        bad_names = ["Blender", "blender", "worker", "comfy", "1abc", "a" * 25, "ab.cd", ""]
        for name in bad_names:
            with self.subTest(name=name):
                with self.assertRaises(ValueError):
                    s.add_program(name, str(exe))

    def test_add_program_refuses_shells_case_insensitive_by_stem(self):
        s = self.make_settings()

        for stem, name in (("cmd", "shell1"), ("PowerShell", "shell2"), ("python", "shell3")):
            with self.subTest(stem=stem):
                exe = self.make_exe(stem)
                with self.assertRaises(ValueError):
                    s.add_program(name, str(exe))

    def test_add_program_rejects_bad_exe(self):
        s = self.make_settings()

        with self.assertRaises(ValueError):
            s.add_program("app", "relative.exe")

        with self.assertRaises(ValueError):
            s.add_program("app", str(self.base / "missing.exe"))

        d = self.make_dir("dir")
        with self.assertRaises(ValueError):
            s.add_program("app", str(d))

        if os.name == "nt":
            txt = self.make_file("tool.txt")
            with self.assertRaises(ValueError):
                s.add_program("app", str(txt))

if __name__ == "__main__":
    unittest.main()
