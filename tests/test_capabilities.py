# SPDX-License-Identifier: GPL-3.0-or-later
"""The capability registry (client/capabilities.py) stays complete and current — offline.

- every client command and every `agent.*` exec helper has a registry entry
- docs/capabilities.md is what the registry generates
- hints fire on the workarounds agents actually wrote, and not on plain code
- each hint shows once per session and is counted for the handoff note
"""
import ast
import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "client"))
import capabilities as caps  # noqa: E402
import client  # noqa: E402

COVERED = {name for c in caps.CAPABILITIES for name in c["covers"]}


COMMON = {"--config", "--project", "--timeout", "--pc", "--blender", "--help"}


def _parsers():
    ap = client.build_parser()
    for action in ap._actions:
        if getattr(action, "choices", None) and isinstance(action.choices, dict):
            return {n: p for n, p in action.choices.items() if not n.startswith("_")}
    raise AssertionError("no subcommands found")


def _subcommands():
    return set(_parsers())


def _text_for(command):
    return " ".join(caps._text(c) for c in caps.CAPABILITIES if command in c["covers"])


def _mentioned(word, text):
    return re.search(r"(?<![\w-])" + re.escape(word.lower()) + r"(?![\w-])", text) is not None


def _addon_handlers():
    tree = ast.parse((ROOT / "addon" / "studiohand_addon.py").read_text(encoding="utf-8"))
    for node in tree.body:
        if isinstance(node, ast.Assign) and getattr(node.targets[0], "id", "") == "HANDLERS":
            return {k.value for k in node.value.keys}
    raise AssertionError("HANDLERS not found")


def _agent_helpers():
    tree = ast.parse((ROOT / "addon" / "studiohand_addon.py").read_text(encoding="utf-8"))
    for node in tree.body:
        if isinstance(node, ast.ClassDef) and node.name == "_AgentHelpers":
            return {f"agent.{f.name}" for f in node.body
                    if isinstance(f, ast.FunctionDef) and not f.name.startswith("_")}
    raise AssertionError("_AgentHelpers not found")


class Coverage(unittest.TestCase):
    def test_every_command_has_an_entry(self):
        missing = sorted(_subcommands() - COVERED)
        self.assertEqual(missing, [], "add these commands to client/capabilities.py")

    def test_every_agent_helper_has_an_entry(self):
        missing = sorted(_agent_helpers() - COVERED)
        self.assertEqual(missing, [], "add these agent.* helpers to client/capabilities.py")

    def test_every_flag_is_described(self):
        missing = []
        for name, parser in _parsers().items():
            text = _text_for(name)
            for a in parser._actions:
                longs = [o for o in a.option_strings if o.startswith("--")]
                if not longs or longs[0] in COMMON or longs[0] in caps.PLUMBING:
                    continue
                if not _mentioned(longs[0], text):
                    missing.append(f"{name} {longs[0]}")
        self.assertEqual(missing, [], "describe these in the entry's options")

    def test_every_action_is_described(self):
        missing = []
        for name, parser in _parsers().items():
            text = _text_for(name)
            for a in parser._actions:
                if not a.option_strings and a.choices:
                    missing += [f"{name} {c}" for c in a.choices if not _mentioned(c, text)]
        self.assertEqual(missing, [], "describe these actions in the entry's options")

    def test_every_addon_command_is_reachable(self):
        subs = _subcommands()
        for target in caps.HANDLER_ROUTES.values():
            self.assertIn(target, subs)
        missing = sorted(h for h in _addon_handlers()
                         if h not in subs and h not in caps.HANDLER_ROUTES)
        self.assertEqual(missing, [], "route these in HANDLER_ROUTES or add a client command")

    def test_plumbing_is_only_output_shape(self):
        self.assertLessEqual(len(caps.PLUMBING), 6, "PLUMBING is not a place to hide features")

    def test_entries_are_complete(self):
        ids = [c["id"] for c in caps.CAPABILITIES]
        self.assertEqual(len(ids), len(set(ids)), "duplicate ids")
        for c in caps.CAPABILITIES:
            for k in ("use_when", "example", "since"):
                self.assertTrue(c[k], f"{c['id']}: {k} is empty")
            for r in c["replaces"]:
                self.assertIn(r["on"], ("code", "error"))
                for pat in r["all"]:
                    re.compile(pat)

    def test_card_stays_short(self):
        self.assertLessEqual(len(caps.card_lines()), 18, "the session card is for scanning")

    def test_docs_are_generated(self):
        self.assertEqual(caps.DOCS_PATH.read_text(encoding="utf-8"), caps.render_markdown(),
                         "run: python client/client.py capabilities --write")


def ids(text, on="code"):
    return {h["capability"] for h in caps.match(text, on)}


class Hints(unittest.TestCase):
    # workarounds written by agents in real sessions (typing animation, 2026-09-28)
    def test_hand_walked_layered_action(self):
        code = ("act = arm.animation_data.action\nfor lay in act.layers:\n"
                "    for st in lay.strips:\n        for cb in st.channelbags:\n"
                "            fcs = cb.fcurves")
        self.assertIn("agent-keys", ids(code))

    def test_legacy_fcurves_and_its_error(self):
        self.assertIn("agent-keys", ids("to_remove = [fc for fc in act.fcurves]"))
        self.assertIn("agent-keys",
                      ids("AttributeError: 'Action' object has no attribute 'fcurves'", "error"))

    def test_reading_back_from_a_snapshot(self):
        code = ('p = r"E:\\\\scenes\\\\_auto\\\\before-agent-20260928T112539.blend"\n'
                "with bpy.data.libraries.load(p, link=True) as (src, dst): pass")
        self.assertIn("undo", ids(code))

    def test_measuring_positions_frame_by_frame(self):
        code = ("for f in range(1, 91):\n    sc.frame_set(f)\n"
                "    print(f, arm.matrix_world @ pb.head)")
        self.assertIn("motion", ids(code))

    def test_blocking_render_but_not_invoke_default(self):
        self.assertIn("shot-render", ids("bpy.ops.render.render(write_still=True)"))
        self.assertNotIn("shot-render",
                         ids("bpy.ops.render.render('INVOKE_DEFAULT', animation=True)"))

    def test_look_camera_but_not_a_real_camera(self):
        look = ("d = bpy.data.cameras.new('tmp'); o = bpy.data.objects.new('tmp', d)\n"
                "bpy.ops.render.render(write_still=True)\nbpy.data.objects.remove(o)")
        keep = "d = bpy.data.cameras.new('Cam_POV'); o = bpy.data.objects.new('Cam_POV', d)"
        self.assertIn("shot-focus", ids(look))
        self.assertNotIn("shot-focus", ids(keep))

    def test_plain_code_gets_no_hint(self):
        code = ("import bpy\nob = bpy.data.objects['Armature']\n"
                "pb = ob.pose.bones['CTRL_Hand.L']\npb['Index Press'] = 1.0\n"
                "pb.keyframe_insert('[\"Index Press\"]', frame=5)\nprint('ok')")
        self.assertEqual(ids(code), set())

    def test_timeout_error(self):
        self.assertIn("status", ids("no response within 180s — is the gateway running", "error"))


class Session(unittest.TestCase):
    def test_once_per_session_and_counted(self):
        st = {"started": None, "seen": {}}
        h = caps.match("x = act.fcurves", "code")
        self.assertEqual(len(caps.fresh_hints(h, st)), 1)
        self.assertEqual(caps.fresh_hints(h, st), [])          # shown once
        self.assertEqual(st["seen"][h[0]["id"]], 2)            # but counted each time
        summary = caps.session_summary(st)
        self.assertIn("agent-keys", summary)
        self.assertIn("x2", summary)
        self.assertEqual(caps.session_summary({"seen": {}}), "")

    def test_search(self):
        self.assertEqual(caps.search("undo")[0]["id"], "undo")
        self.assertEqual(caps.search("small detail")[0]["id"], "shot-focus")
        self.assertEqual(len(caps.search("")), len(caps.CAPABILITIES))


class CheatSheet(unittest.TestCase):
    """The cheat sheet in AGENTS.md: every capability on it, current, and every
    command / flag it names really exists."""

    def test_every_entry_has_a_group_and_a_line(self):
        groups = {g for g, _ in caps.SHEET_GROUPS}
        for c in caps.CAPABILITIES:
            self.assertIn(c.get("group"), groups, c["id"])
            self.assertIn("->", c.get("sheet", ""), c["id"])
            self.assertIn("`", c["sheet"], c["id"])

    def test_agents_md_block_is_current(self):
        text = (ROOT / "AGENTS.md").read_text(encoding="utf-8")
        self.assertIn(caps.sheet_block(), text,
                      "AGENTS.md cheat sheet is stale: run `client.py capabilities --write`")
        self.assertIn("@AGENTS.md", (ROOT / "CLAUDE.md").read_text(encoding="utf-8"))

    def test_named_commands_and_flags_exist(self):
        parsers = _parsers()
        helpers = {n for n in dir(client_addon_helpers()) if not n.startswith("_")}
        for c in caps.CAPABILITIES:
            for seg in re.findall(r"`([^`]+)`", c["sheet"]):
                word = seg.split()[0]
                if word.startswith("agent."):
                    self.assertIn(word.split("(")[0][6:], helpers, f"{c['id']}: {seg}")
                    continue
                if word not in parsers:
                    continue          # a value such as `_session.notice` or `@/x`
                opts = {o for a in parsers[word]._actions for o in a.option_strings}
                for flag in re.findall(r"(?<![\w-])(--[a-z][a-z0-9-]*)", seg):
                    self.assertIn(flag, opts, f"{c['id']}: {word} has no {flag}")


def client_addon_helpers():
    src = (ROOT / "addon" / "studiohand_addon.py").read_text(encoding="utf-8")
    tree = ast.parse(src)
    cls = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == "_AgentHelpers")
    return type("H", (), {f.name: None for f in cls.body if isinstance(f, ast.FunctionDef)})


if __name__ == "__main__":
    unittest.main()
