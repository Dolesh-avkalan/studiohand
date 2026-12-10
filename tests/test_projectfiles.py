# SPDX-License-Identifier: GPL-3.0-or-later
"""Project format helpers (client/projectfiles.py) — offline."""
import json
import sys
import unittest
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "client"))
import projectfiles as pf  # noqa: E402

NOW = datetime(2026, 9, 22, 10, 0, 0, tzinfo=timezone.utc)


class ProjectFiles(unittest.TestCase):
    def test_slugs(self):
        for ok in ("a", "desk-lamp", "b2", "a" * 49):
            self.assertTrue(pf.valid_slug(ok), ok)
        for bad in ("", "-x", "A", "a_b", "a/b", "../x", "a" * 50):
            self.assertFalse(pf.valid_slug(bad), bad)

    def test_manifest_roundtrip(self):
        m = pf.new_manifest("desk-lamp", "Adjustable lamp", now=NOW)
        self.assertEqual(m["title"], "Desk Lamp")
        self.assertEqual(m["status"], "active")
        self.assertEqual(m["created"], "2026-09-22T10:00:00Z")
        again = json.loads(pf.dump_manifest(m))
        self.assertEqual(again, m)
        m2 = pf.touch(dict(m, custom="kept"), status="paused")
        self.assertEqual(m2["status"], "paused")
        self.assertEqual(m2["custom"], "kept")

    def test_project_md_template(self):
        md = pf.render_project_md(pf.new_manifest("desk-lamp", "Adjustable lamp", now=NOW))
        self.assertIn("# Desk Lamp", md)
        self.assertIn("> Adjustable lamp", md)
        self.assertIn("`desk-lamp`", md)
        self.assertIn("## Log", md)
        self.assertNotIn("{slug}", md)

    def test_append_note_goes_into_log_section(self):
        md = pf.render_project_md(pf.new_manifest("x", now=NOW))
        md = pf.append_note(md, "Chose  brass\nfinish", "decision", now=NOW)
        log = md.split("## Log", 1)[1].split("\n## ", 1)[0]
        self.assertIn("- 2026-09-22 [decision] Chose brass finish", log)
        self.assertIn("## How to resume", md)
        md = pf.append_note(md, "second", "note", now=NOW)
        log = md.split("## Log", 1)[1].split("\n## ", 1)[0]
        self.assertLess(log.index("Chose brass"), log.index("second"))

    def test_append_note_without_log_section(self):
        md = pf.append_note("# Hand written\n\nstuff\n", "hello", now=NOW)
        self.assertTrue(md.endswith("## Log\n\n- 2026-09-22 [note] hello\n"))

    def test_append_note_rejects(self):
        with self.assertRaises(ValueError):
            pf.append_note("# x\n", "t", kind="bogus")
        with self.assertRaises(ValueError):
            pf.append_note("# x\n", "   ")

    def test_script_roundtrip_and_selection(self):
        body = pf.script_body("import bpy\nresult = 1\n", "20260922T051124-Le47a9e",
                              "base  plate", "live", ts="2026-09-22T05:11:25Z")
        meta, code = pf.parse_script(body)
        self.assertEqual(meta["id"], "20260922T051124-Le47a9e")
        self.assertEqual(meta["why"], "base plate")
        self.assertEqual(code.strip(), "import bpy\nresult = 1")
        names = ["20260922T100000-b.py", "20260922T090000-a.py", ".gitkeep", "20260922T110000-c.py"]
        self.assertEqual(pf.select_scripts(names),
                         ["20260922T090000-a.py", "20260922T100000-b.py", "20260922T110000-c.py"])
        self.assertEqual(pf.select_scripts(names, "20260922T100000-b", "20260922T100000-b"),
                         ["20260922T100000-b.py"])

    def test_session_note(self):
        self.assertEqual(pf.session_filename(NOW), "20260922T100000Z.md")
        md = pf.render_session_md("x", "Did things", "Next things", "", "agent", NOW)
        self.assertIn("Did things", md)
        self.assertIn("Next things", md)
        self.assertNotIn("{", md)

    def test_format_context(self):
        text = pf.format_context({
            "connection": {"ok": True, "blender": "5.2.0", "channel": "live"},
            "projects": [{"slug": "x", "status": "active", "title": "X", "updated": NOW.isoformat()}],
            "project": {"slug": "x", "project_md": "# X\n", "recent_events": [
                {"ts": "t", "cmd": "exec", "status": "ok", "why": "w"}], "scripts": ["a.py"]},
        })
        self.assertIn("ONLINE", text)
        self.assertIn("`x` — active — X", text)
        self.assertIn("exec ok — w", text)


if __name__ == "__main__":
    unittest.main(verbosity=1)
