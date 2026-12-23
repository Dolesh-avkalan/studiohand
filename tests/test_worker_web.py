# SPDX-License-Identifier: GPL-3.0-or-later
"""Offline tests using the actual HTTP MCP client with a fixture transport."""
import json
import os
import sys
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
                         {"urls":["https://example.com"],"extract_depth":"basic","format":"markdown"})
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

    def test_worker_audit_metadata_reaches_gateway_not_provider(self):
        cfg = {"addon_port":9890,"allow_tiers":["A"]}
        cases = [
            ("web_search", {"query":"Blender"}, {"query":"Blender","max_results":8,"search_depth":"basic"}, 0),
            ("web_fetch", {"url":"https://example.com","start_index":17},
             {"urls":["https://example.com"],"extract_depth":"basic","format":"markdown"}, 17),
        ]
        for command, payload, expected, offset in cases:
            cmd = {"type":command,"project":"test","payload":{**payload,"why":"Local worker research"}}
            with patch.dict(os.environ, {"TAVILY_API_KEY":""}), patch.object(
                    worker_web,"_request",return_value={"content":"fixture"}) as request:
                result, tier = gateway.handle(cfg,cmd,"test")
                self.assertEqual((result["status"],tier),("ok","A"))
                request.assert_awaited_once_with(command,expected,"",offset)
            cmd["payload"]["unexpected"] = "not an allowed argument"
            result, _ = gateway.handle(cfg,cmd,"test")
            self.assertEqual(result["status"],"error")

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
                    result = {"content":[{"type":"text","text":"URL: https://example.com\nContent: fixture " + key}]}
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
                worker_web,"_request",side_effect=ValueError("failure tvly-secret")):
            with self.assertRaisesRegex(ValueError,r"failure \[redacted\]"):
                worker_web.run("web_search",{"query":"test"})

    def test_quota_envelope_not_success(self):
        from mcp.types import CallToolResult, TextContent
        payload = {"code":"monthly_cap_reached_bonus_eligible",
                   "message":"Monthly limit",
                   "next_actions":[{"resource":"https://tavily.com"}]}
        result = CallToolResult(content=[TextContent(type="text",text=json.dumps(payload))])
        with self.assertRaisesRegex(ValueError,"quota exhausted"):
            worker_web._result("web_search","tavily_search",{},result)
        with self.assertRaisesRegex(ValueError,"quota exhausted"):
            worker_web._result("web_fetch","tavily_extract",{},result)

    def test_extract_and_pagination(self):
        from mcp.types import CallToolResult, TextContent
        for content in [
            "Detailed Results:\nURL: https://example.com\nRaw Content: " + "x"*6200,
            json.dumps({"results":[{"url":"https://example.com","raw_content":"x"*6200}]}),
        ]:
            result = CallToolResult(content=[TextContent(type="text",text=content)])
            first = worker_web._result("web_fetch","tavily_extract",{},result)
            self.assertEqual(first["content"],"x"*6000)
            self.assertEqual(first["next_offset"],6000)
            second = worker_web._result("web_fetch","tavily_extract",{},result,offset=6000)
            self.assertEqual(second["content"],"x"*200)
            self.assertIsNone(second["next_offset"])

    def test_extract_http_transport(self):
        import httpx
        real_client = httpx.AsyncClient
        def handler(request):
            self.assertEqual(request.headers["Authorization"],"Bearer test-key")
            payload = json.loads(request.content)
            method = payload["method"]
            if method == "initialize":
                result = {"protocolVersion":payload["params"]["protocolVersion"],"capabilities":{"tools":{}},
                          "serverInfo":{"name":"fixture","version":"1"}}
            elif method == "notifications/initialized":
                return httpx.Response(202)
            elif method == "tools/list":
                result = {"tools":[{"name":"tavily_extract","inputSchema":{"type":"object"}}]}
            elif method == "tools/call":
                self.assertEqual(payload["params"],{"name":"tavily_extract","arguments":{
                    "urls":["https://example.com"],"extract_depth":"basic","format":"markdown"}})
                result = {"content":[{"type":"text","text":json.dumps({"results":[
                    {"url":"https://example.com","raw_content":"Example Domain"}]})}]}
            else:
                self.fail(method)
            return httpx.Response(200,json={"jsonrpc":"2.0","id":payload["id"],"result":result})
        with patch("httpx.AsyncClient",side_effect=lambda **kw: real_client(transport=httpx.MockTransport(handler),**kw)), patch.dict(os.environ,{"TAVILY_API_KEY":"test-key"}):
            result = worker_web.run("web_fetch",{"url":"https://example.com","start_index":0})
        self.assertEqual(result["content"],"Example Domain")
        self.assertEqual(result["urls"],["https://example.com"])

    def test_empty_success_is_not_valid(self):
        from mcp.types import CallToolResult, TextContent
        result = CallToolResult(content=[TextContent(type="text",text='{"results":[],"failed_results":[{"url":"https://example.com"}]}')])
        for command in ("web_search","web_fetch"):
            with self.assertRaises(ValueError):
                worker_web._result(command,"tavily_search",{},result)

    def test_smoke_accepts_live_example_body_without_heading(self):
        import contextlib
        import io
        import runpy
        results = [
            {"result_count": 1, "content": "Blender API docs", "urls": ["https://docs.blender.org/api/current/"]},
            {"content": "This domain is for use in documentation examples without needing permission.",
             "urls": ["https://example.com"]},
        ]
        with patch.object(worker_web, "run", side_effect=results), contextlib.redirect_stdout(io.StringIO()) as output:
            runpy.run_path(str(Path(__file__).resolve().parents[1] / "scripts" / "check_worker_web.py"))
        self.assertIn("Both Tavily MCP tools passed.", output.getvalue())

if __name__ == "__main__":
    unittest.main()
