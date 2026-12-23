# SPDX-License-Identifier: GPL-3.0-or-later
"""Offline tests using an actual local MCP stdio server, no internet/GPU."""
import asyncio
import json
import os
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
                         {"query":"test","max_results":8,"search_depth":"basic"})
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

    def test_tavily_http_transport(self):
        import httpx
        methods = []
        real_client = httpx.AsyncClient

        for key, tool in [("", "tavily-search"), ("tvly-test-secret", "tavily_search")]:
            methods.clear()
            def handler(request):
                self.assertEqual(str(request.url), worker_web.TAVILY_URL)
                if key:
                    self.assertEqual(request.headers["Authorization"], "Bearer " + key)
                else:
                    self.assertEqual(request.headers["X-Tavily-Access-Mode"], "keyless")
                    self.assertNotIn("Authorization", request.headers)
                payload = json.loads(request.content)
                method = payload["method"]
                methods.append(method)
                if method == "initialize":
                    result = {"protocolVersion": payload["params"]["protocolVersion"],
                              "capabilities": {"tools": {}}, "serverInfo": {"name":"Tavily fixture","version":"1"}}
                elif method == "notifications/initialized":
                    return httpx.Response(202)
                elif method == "tools/list":
                    result = {"tools": [{"name":tool,"inputSchema":{"type":"object"}}]}
                elif method == "tools/call":
                    self.assertEqual(payload["params"], {"name":tool,"arguments":{
                        "query":"Blender","max_results":8,"search_depth":"basic"}})
                    result = {"content":[{"type":"text","text":"https://example.com " + key}]}
                else:
                    self.fail(method)
                return httpx.Response(200,json={"jsonrpc":"2.0","id":payload["id"],"result":result})

            with patch("httpx.AsyncClient", side_effect=lambda **kw: real_client(
                    transport=httpx.MockTransport(handler),**kw)), patch.dict(os.environ,{"TAVILY_API_KEY":key}):
                result = worker_web.run("web_search",{"query":"Blender"})
            self.assertEqual(result["source"], "Tavily MCP")
            self.assertEqual(result["tool"], tool)
            self.assertIn("https://example.com",result["content"])
            self.assertEqual(methods,["initialize","notifications/initialized","tools/list","tools/call"])
            if key:
                self.assertNotIn(key,json.dumps(result))

    def test_tavily_error_redaction(self):
        with patch.dict(os.environ,{"TAVILY_API_KEY":"tvly-secret"}), patch.object(
                worker_web,"_search",side_effect=ValueError("failure tvly-secret")):
            with self.assertRaisesRegex(ValueError,r"failure \[redacted\]"):
                worker_web.run("web_search",{"query":"test"})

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
            with patch.dict(worker_web.SERVERS, {"web_fetch":(str(f),"search")}), patch.object(worker_web,"uvx_path",return_value=sys.executable), patch.object(worker_web,"arguments",return_value={"query":"fixture","max_results":8}):
                result = worker_web.run("web_fetch",{})
                self.assertEqual(result["content"],"https://example.com fixture 8")
                self.assertFalse(result["truncated"])
            with patch.dict(worker_web.SERVERS, {"web_fetch":(str(f),"large")}), patch.object(worker_web,"uvx_path",return_value=sys.executable), patch.object(worker_web,"arguments",return_value={}):
                result = worker_web.run("web_fetch",{})
                self.assertTrue(result["truncated"])
                self.assertEqual(len(result["content"]),worker_web.MAX_TEXT)
            with patch.dict(worker_web.SERVERS, {"web_fetch":(str(f),"fail")}), patch.object(worker_web,"uvx_path",return_value=sys.executable), patch.object(worker_web,"arguments",return_value={}):
                with self.assertRaisesRegex(ValueError,"fixture error"):
                    worker_web.run("web_fetch",{})

if __name__ == "__main__":
    unittest.main()
