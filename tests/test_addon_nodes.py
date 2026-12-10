# SPDX-License-Identifier: GPL-3.0-or-later
"""Add-on 0.10: node-graph layout and close-up tiling maths — offline.

Loads the add-on with a stand-in `bpy` (see test_addon_v8) and checks the pure
parts: _layout_layered (frame order by data flow, columns, wire lanes, no
overlaps), _wire_metrics,
_rect_overlaps and _plan_tiles (every node in exactly one readable tile).
"""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_addon_v8 import A  # noqa: E402  (loads the add-on once)


def node(block, x=0.0, y=0.0, w=140.0, h=100.0):
    return {"w": w, "h": h, "x": x, "y": y, "block": block}


def rects_of(nodes, pos):
    return {i: (pos[i][0], pos[i][1], nodes[i]["w"], nodes[i]["h"]) for i in pos}


def layered(n, e):
    out = A._layout_layered(n, e)
    return out["pos"], out["order"], out


def chain_rects(n, out):
    """Rects after layout; a lane spans its column (entry to exit reroute)."""
    sizes = {i: (out["widths"][i], n[i]["h"]) for i in n}
    for d, info in out["dummies"].items():
        sizes[d] = (info["x2"] - out["pos"][d][0] + 16.0, 16.0)
    return {i: (x, y, *sizes[i]) for i, (x, y) in out["pos"].items()}


def chain_links(out):
    seen = []
    for ch in out["chains"]:
        for a, b in zip(ch, ch[1:]):
            if (a, b) not in seen:
                seen.append((a, b))
    return seen


class Layout(unittest.TestCase):
    def ink_trail(self):
        # the shape of IR_InkTrail: group input, 3 frames, a zone pair, output;
        # current positions deliberately scrambled
        n = {
            "GI": dict(node("node:GI", x=900), first=True),
            "self": node("frame:Tip", x=500), "info": node("frame:Tip", x=100, h=180),
            "count": node("frame:Record", x=-300), "last": node("frame:Record", x=-200),
            "dist": node("frame:Record", x=50), "pts": node("frame:Record", x=-500, h=160),
            "SimIn": node("node:SimIn", x=2000), "SimOut": node("node:SimOut", x=-900),
            "p2c": node("frame:Curve", x=40), "rs": node("frame:Curve", x=10, w=200),
            "GO": dict(node("node:GO", x=-1500), last=True),
        }
        e = [("self", "info"), ("info", "dist"), ("info", "pts"), ("SimIn", "count"),
             ("SimIn", "last"), ("count", "last"), ("last", "dist"), ("dist", "pts"),
             ("pts", "SimOut"), ("SimOut", "p2c"), ("p2c", "rs"), ("GI", "dist"),
             ("GI", "rs"), ("rs", "GO")]
        return n, e

    def test_blocks_follow_the_data(self):
        n, e = self.ink_trail()
        _, order, _ = layered(n, e)
        self.assertEqual(order[0], "node:GI")
        self.assertLess(order.index("frame:Tip"), order.index("frame:Record"))
        self.assertLess(order.index("node:SimIn"), order.index("frame:Record"))
        self.assertLess(order.index("frame:Record"), order.index("node:SimOut"))
        self.assertLess(order.index("node:SimOut"), order.index("frame:Curve"))
        self.assertEqual(order[-1], "node:GO")

    def test_every_wire_runs_left_to_right_and_nothing_overlaps(self):
        n, e = self.ink_trail()
        pos, _, out = layered(n, e)
        rects = chain_rects(n, out)
        for s, d in chain_links(out):
            self.assertLess(rects[s][0] + rects[s][2], rects[d][0] + 1e-6, f"{s} -> {d}")
        real = {k: v for k, v in rects.items() if k in n}
        self.assertEqual(A._rect_overlaps(real), [])

    def test_no_wire_behind_a_node(self):
        n, e = self.ink_trail()
        _, _, out = layered(n, e)
        _, behind = A._wire_metrics(chain_rects(n, out), chain_links(out))
        self.assertEqual(behind, [])

    def test_columns_inside_a_frame(self):
        n, e = self.ink_trail()
        pos, _, _ = layered(n, e)
        self.assertLess(pos["count"][0], pos["last"][0])

    def test_ties_keep_the_users_order(self):
        n = {"a": node("frame:A", x=500), "b": node("frame:B", x=100)}
        _, order, _ = layered(n, [])
        self.assertEqual(order, ["frame:B", "frame:A"])
        n["a"]["x"] = -100
        _, order, _ = layered(n, [])
        self.assertEqual(order, ["frame:A", "frame:B"])

    def test_stacked_column_has_no_overlaps(self):
        n = {f"src{i}": node("frame:F", h=80 + 10 * i) for i in range(6)}
        n["sink"] = node("frame:F")
        e = [(f"src{i}", "sink") for i in range(6)]
        pos, _, out = layered(n, e)
        self.assertEqual(A._rect_overlaps({k: v for k, v in chain_rects(n, out).items() if k in n}), [])
        self.assertEqual(len({pos[f"src{i}"][0] for i in range(6)}), 1)


class Routing(unittest.TestCase):
    def test_skipping_wire_gets_a_reroute_per_column_inside_its_frame(self):
        # a -> b -> c -> d and a -> d: the long wire needs lanes in b's and c's columns
        n = {k: node("frame:F", x=i * 10) for i, k in enumerate("abcd")}
        e = [("a", "b", "a1"), ("b", "c", "b1"), ("c", "d", "c1"), ("a", "d", "a2")]
        _, _, out = layered(n, e)
        self.assertEqual(len(out["dummies"]), 2)
        self.assertTrue(all(d["parent"] == "frame:F" for d in out["dummies"].values()))
        self.assertEqual(len(out["chains"][3]), 4)          # a, lane, lane, d

    def test_one_trunk_per_output(self):
        n = {k: node("frame:F", x=i * 10) for i, k in enumerate("abcde")}
        e = [("a", "b", "x"), ("b", "c", "y"), ("c", "d", "z"), ("d", "e", "w"),
             ("a", "d", "a:out"), ("a", "e", "a:out")]
        _, _, out = layered(n, e)
        # both long wires leave a's same socket: they share the lanes up to d
        self.assertEqual(len(out["dummies"]), 3)

    def test_multi_input_wires_are_never_routed(self):
        n = {k: node("frame:F", x=i * 10) for i, k in enumerate("abc")}
        e = [("a", "b", "a1"), ("b", "c", "b1"), ("a", "c", "a2", True)]
        _, _, out = layered(n, e)
        self.assertEqual(out["dummies"], {})

    def test_lane_in_the_target_frame_is_not_a_bus(self):
        n = {"a": node("frame:A"), "b": node("frame:B", x=300), "c": node("frame:B", x=600)}
        e = [("a", "b", "a1"), ("b", "c", "b1"), ("a", "c", "a2")]
        _, _, out = layered(n, e)
        (info,) = out["dummies"].values()
        self.assertFalse(info["bus"])
        self.assertEqual(info["parent"], "frame:B")

    def test_columns_share_a_width(self):
        n = {"a": node("frame:F", w=100), "b": node("frame:F", w=300, y=-200),
             "c": node("frame:F", x=500)}
        _, _, out = layered(n, [("a", "c", "a"), ("b", "c", "b")])
        self.assertEqual(out["widths"]["a"], out["widths"]["b"])

    def test_wire_through_another_frame_runs_on_a_bus_below(self):
        n = {"a": node("frame:A"), "b": node("frame:B", x=300), "c": node("frame:C", x=600)}
        e = [("a", "b", "a1"), ("b", "c", "b1"), ("a", "c", "a2")]
        pos, _, out = layered(n, e)
        (did, info), = out["dummies"].items()
        self.assertTrue(info["bus"])
        self.assertIsNone(info["parent"])
        lowest = min(pos[i][1] - n[i]["h"] for i in n)
        self.assertLess(pos[did][1], lowest)

    def test_sweeps_untangle_a_crossing(self):
        # sources stacked a over b, but a feeds the lower sink and b the upper
        n = {"a": node("frame:F", y=0), "b": node("frame:F", y=-200),
             "p": node("frame:F", x=300, y=0), "q": node("frame:F", x=300, y=-200)}
        e = [("a", "q", "a1"), ("b", "p", "b1"), ("p", "z", "p1")]
        n["z"] = node("frame:F", x=600)
        e.append(("q", "z", "q1"))
        _, _, out = layered(n, e)
        self.assertEqual(out["crossings"], 0)


class Metrics(unittest.TestCase):
    def test_crossing_and_behind(self):
        rects = {"a": (0, 0, 100, 50), "b": (0, -200, 100, 50),
                 "c": (400, 0, 100, 50), "d": (400, -200, 100, 50),
                 "m": (200, -80, 100, 60)}
        crossings, behind = A._wire_metrics(rects, [("a", "d"), ("b", "c")])
        self.assertEqual(crossings, 1)
        self.assertTrue(behind)          # both diagonals pass through m
        crossings, behind = A._wire_metrics(rects, [("a", "c")])
        self.assertEqual((crossings, behind), (0, []))


class Tiles(unittest.TestCase):
    def grid(self, cols, rows, w=140, h=100, step_x=200, step_y=150):
        return {f"n{c}_{r}": (c * step_x, -r * step_y, w, h)
                for c in range(cols) for r in range(rows)}

    def test_small_frame_is_one_tile(self):
        parts = A._plan_tiles(self.grid(3, 2), 2000, 1000)
        self.assertEqual(len(parts), 1)
        self.assertEqual(len(parts[0]), 6)

    def test_wide_frame_is_split_and_every_node_shown_once(self):
        r = self.grid(20, 2)                      # ~3940 units wide
        parts = A._plan_tiles(r, 1000, 1000)
        self.assertGreaterEqual(len(parts), 4)
        flat = [i for p in parts for i in p]
        self.assertEqual(sorted(flat), sorted(r))
        for p in parts:                           # each tile fits the view (plus one node)
            xs = [r[i][0] for i in p]
            self.assertLessEqual(max(xs) - min(xs), 1000 + 200)

    def test_tall_frame_splits_into_rows_top_first(self):
        r = self.grid(1, 12)
        parts = A._plan_tiles(r, 1000, 600)
        self.assertGreater(len(parts), 1)
        self.assertIn("n0_0", parts[0])           # top row first

    def test_empty(self):
        self.assertEqual(A._plan_tiles({}, 100, 100), [])


class Overlaps(unittest.TestCase):
    def test_touching_is_not_overlapping(self):
        self.assertEqual(A._rect_overlaps({"a": (0, 0, 100, 50), "b": (100, 0, 100, 50)}), [])
        self.assertEqual(A._rect_overlaps({"a": (0, 0, 100, 50), "b": (0, -50, 100, 50)}), [])

    def test_overlap_found(self):
        self.assertEqual(A._rect_overlaps({"a": (0, 0, 100, 50), "b": (50, -20, 100, 50)}),
                         [["a", "b"]])


class _Sock:
    def __init__(self, node, ident, out, multi=False):
        self.node, self.identifier, self.is_output, self.is_multi_input = node, ident, out, multi
        self.links = []

    @property
    def is_linked(self):
        return bool(self.links)


class _Node:
    def __init__(self, name, kind="NODE", label="", multi=False):
        self.name, self.type, self.label = name, kind, label
        self.inputs = [_Sock(self, "Input", False, multi)]
        self.outputs = [_Sock(self, "Output", True)]


class _Link:
    def __init__(self, a, b, sort_id):
        self.from_socket, self.to_socket, self.multi_input_sort_id = a, b, sort_id
        self.from_node, self.to_node = a.node, b.node


class _Tree:
    """Just enough of a node tree: a link into a multi-input gets the next
    multi_input_sort_id (Blender joins highest first); one-link inputs replace."""
    def __init__(self, *nodes):
        self.nodes = _Nodes(nodes)
        self.links = _Links()


class _Nodes(list):
    def get(self, name):
        return next((n for n in self if n.name == name), None)

    def remove(self, n):
        for s in n.inputs + n.outputs:
            for lk in list(s.links):
                _Links.drop(lk)
        list.remove(self, n)


class _Links(list):
    def new(self, a, b):
        if not b.is_multi_input:
            for lk in list(b.links):
                self.remove(lk)
        lk = _Link(a, b, max((x.multi_input_sort_id for x in b.links), default=-1) + 1)
        a.links.append(lk); b.links.append(lk); self.append(lk)
        return lk

    @staticmethod
    def drop(lk):
        lk.from_socket.links.remove(lk); lk.to_socket.links.remove(lk)

    def remove(self, lk):
        _Links.drop(lk)
        list.remove(self, lk)


class Collapse(unittest.TestCase):
    def join_order(self, tree, join):
        return [lk.from_node.name for lk in sorted(join.inputs[0].links,
                                                   key=lambda lk: -lk.multi_input_sort_id)]

    def test_lane_into_a_join_is_removed_and_the_join_order_kept(self):
        # a -> r0 -> r1 -> join, b -> join, c -> join: the old lane must go
        # (left behind it reads as a node and its wire cuts across a neighbour)
        a, b, c = _Node("a"), _Node("b"), _Node("c")
        r0, r1 = _Node("r0", "REROUTE"), _Node("r1", "REROUTE")
        keep = _Node("keep", "REROUTE", label="labelled")
        join = _Node("join", multi=True)
        t = _Tree(a, b, c, r0, r1, keep, join)
        t.links.new(a.outputs[0], r0.inputs[0])
        t.links.new(r0.outputs[0], r1.inputs[0])
        t.links.new(c.outputs[0], keep.inputs[0])
        for src in (keep, r1, b):           # join order: b, r1 (= a), keep (= c)
            t.links.new(src.outputs[0], join.inputs[0])
        before = self.join_order(t, join)
        self.assertEqual(A._collapse_reroutes(t), 2)
        self.assertEqual([n.name for n in t.nodes if n.type == "REROUTE"], ["keep"])
        self.assertEqual(self.join_order(t, join),
                         [{"r1": "a"}.get(x, x) for x in before])


if __name__ == "__main__":
    unittest.main()
