# SPDX-License-Identifier: GPL-3.0-or-later
"""Offline tests using an actual local MCP stdio server, no internet/GPU."""
import asyncio
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "gateway"))
import gateway
import worker_tools
import worker_web


class WorkerWebTests(unittest.TestCase):
    def test_atomic_web_grants(self):
        grants = worker_tools.validate(worker_tools.with_web([], True), gateway.TIERS)
        self.assertEqual(set(grants), {"web_search", "web_fetch"})
        for name in grants:
            self.assertEqual(grants[name]["mode"], "auto")
        grant, args = worker_tools.parse(
            '{"tool":"web_search","arguments":{"query":"Blender mesh"}}', grants)
        self.assertEqual(grant["command"], "web_search")
        self.assertEqual(args, {"query": "Blender mesh"})
        with self.assertRaises(ValueError):
            worker_tools.parse('{"tool":"web_search","arguments":{"query":"x","command":"cmd"}}', grants)

    def test_grants_combine(self):
        grants = worker_tools.validate(worker_tools.with_web(
            [worker_tools.EXAMPLES["blender"][0]], True), gateway.TIERS)
        self.assertEqual(set(grants), {"inspect_scene", "web_search", "web_fetch"})
        with self.assertRaises(ValueError):
            worker_tools.with_web([], "true")

    def test_no_web_by_default(self):
        self.assertEqual(worker_tools.with_web([], False), [])

    def test_search_arguments(self):
        self.assertEqual(worker_web.arguments("web_search", {"query":"test"}),
                         {"query":"test","max_results":8})
        for args in [{}, {"query":""}, {"query":12}, {"query":"test","command":"cmd"}]:
            with self.assertRaises(ValueError):
                worker_web.arguments("web_search", args)

    def test_fetch_arguments(self):
        self.assertEqual(worker_web.arguments("web_fetch", {"url":"https://example.com","start_index":12}),
                         {"url":"https://example.com","start_index":12,"max_length":6000,"raw":False})
        for url in ["file:///secret", "http://localhost", "http://127.0.0.1", "http://[::1]",
                    "http://192.168.1.1", "http://169.254.169.254", "https://user:pw@example.com",
                    "https://example.com/\n"]:
            with self.subTest(url=url), self.assertRaises(ValueError):
                worker_web.arguments("web_fetch", {"url":url,"start_index":0})
        with self.assertRaises(ValueError):
            worker_web.arguments("web_fetch", {"url":"https://example.com","start_index":True})

    def test_gateway_routes_without_blender(self):
        cfg = {"addon_port":9890,"allow_tiers":["A"]}
        cmd = {"type":"web_search","project":"test","payload":{"query":"Blender"}}
        with patch.object(worker_web,"run",return_value={"content":"example result"}) as call:
            result, tier = gateway.handle(cfg,cmd,"test")
            self.assertEqual((result["status"],tier),("ok","A"))
            call.assert_called_once_with("web_search",{"query":"Blender"})
        with patch.object(worker_web,"run",side_effect=ValueError("server offline")):
            result, _ = gateway.handle(cfg,cmd,"test")
            self.assertEqual(result["error"],"server offline")
        with patch.object(worker_web,"run") as call:
            result, _ = gateway.handle({**cfg,"allow_tiers":[]},cmd,"test")
            self.assertEqual(result["status"],"error")
            call.assert_not_called()
        self.assertIn("web_search", gateway.NO_LOCK)

    def test_real_sdk_stdio_roundtrip(self):
        source = """from mcp.server.fastmcp import FastMCP
mcp = FastMCP('test')
@mcp.tool()
def search(query: str, max_results: int = 8) -> str:
    return 'https://example.com ' + query + ' ' + str(max_results)
@mcp.tool()
def large() -> str:
    return 'x' * 12000
@mcp.tool()
def fail() -> str:
    raise ValueError('fixture error')
mcp.run()
"""
        with tempfile.TemporaryDirectory() as directory:
            f = Path(directory)/"server.py"
            f.write_text(source,encoding="utf-8")
            with patch.dict(worker_web.SERVERS, {"web_search":(str(f),"search")}), patch.object(worker_web,"uvx_path",return_value=sys.executable):
                result = worker_web.run("web_search",{"query":"fixture"})
                self.assertEqual(result["content"],"https://example.com fixture 8")
                self.assertFalse(result["truncated"])
            with patch.dict(worker_web.SERVERS, {"web_search":(str(f),"large")}), patch.object(worker_web,"uvx_path",return_value=sys.executable), patch.object(worker_web,"arguments",return_value={}):
                result = worker_web.run("web_search",{})
                self.assertTrue(result["truncated"])
                self.assertEqual(len(result["content"]),worker_web.MAX_TEXT)
            with patch.dict(worker_web.SERVERS, {"web_search":(str(f),"fail")}), patch.object(worker_web,"uvx_path",return_value=sys.executable), patch.object(worker_web,"arguments",return_value={}):
                with self.assertRaisesRegex(ValueError,"fixture error"):
                    worker_web.run("web_search",{})

if __name__ == "__main__":
    unittest.main()
