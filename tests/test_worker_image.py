# SPDX-License-Identifier: GPL-3.0-or-later
import io
import json
import socket
import sys
import unittest
from pathlib import Path
from unittest.mock import patch
from PIL import Image
from mcp.types import CallToolResult, TextContent

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"gateway"))
import gateway
import worker_image
import worker_web
import worker_tools


class WorkerImageTests(unittest.TestCase):
    def test_photo_search(self):
        args=worker_web.arguments("web_image_search",{"query":"helicopter"})
        self.assertTrue(args["include_images"])
        for reply in [
            json.dumps({"results":[],"images":[{"url":"https://example.com/photo.jpg"}]}),
            "Detailed Results:\nURL: https://example.com\nImages:\n1. https://example.com/photo.jpg",
        ]:
            result=worker_web._result("web_image_search","tavily_search",args,
                    CallToolResult(content=[TextContent(type="text",text=reply)]))
            self.assertEqual(result["image_urls"],["https://example.com/photo.jpg"])

    def test_public_dns_guard(self):
        for ip in ["127.0.0.1","169.254.169.254","192.168.1.1","::1"]:
            with patch.object(socket,"getaddrinfo",return_value=[(None,None,None,None,(ip,443))]):
                with self.assertRaises(ValueError):
                    worker_image.public_target("https://example.com/photo.jpg")

    def test_real_pixels_to_worker_observation(self):
        buf=io.BytesIO()
        Image.new("RGB",(1800,900),"blue").save(buf,format="JPEG")
        cfg={"addon_port":9890,"allow_tiers":["A"]}
        with patch.object(worker_image,"download",return_value=(buf.getvalue(),"https://example.com/photo.jpg")):
            reply,tier=gateway.handle(cfg,{"type":"web_image","project":"test","payload":{
                "url":"https://example.com/photo.jpg","why":"reference review"}},"test")
        self.assertEqual((reply["status"],tier),("ok","A"))
        self.assertEqual((reply["result"]["width"],reply["result"]["height"]),(1280,640))
        part=worker_tools.vision_part(reply)
        self.assertTrue(part["image_url"]["url"].startswith("data:image/png;base64,"))
        self.assertNotIn(part["image_url"]["url"][22:80],worker_tools.bounded_result(reply))
        grants=worker_tools.validate(worker_tools.IMAGE_GRANTS,gateway.TIERS)
        self.assertTrue(grants["view_reference_image"]["vision"])

if __name__=="__main__":
    unittest.main()
