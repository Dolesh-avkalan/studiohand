# SPDX-License-Identifier: GPL-3.0-or-later
"""Fetch a public reference photo, return a bounded PNG observation."""
import base64
import http.client
import io
import ipaddress
import socket
import time
from urllib.parse import urlsplit, urljoin

MAX_DOWNLOAD = 16 * 1024 * 1024
MAX_PIXELS = 25_000_000
MAX_PNG = 2 * 1024 * 1024


def public_target(url):
    if not isinstance(url, str) or len(url) > 8192 or any(c.isspace() or ord(c)<32 for c in url):
        raise ValueError("provide a public HTTP(S) image URL")
    p = urlsplit(url)
    if p.scheme not in ("http","https") or not p.hostname or p.username is not None or p.password is not None:
        raise ValueError("provide a public HTTP(S) image URL without credentials")
    port = p.port or (443 if p.scheme == "https" else 80)
    if port != (443 if p.scheme == "https" else 80):
        raise ValueError("image URLs must use the normal web port")
    addresses = socket.getaddrinfo(p.hostname, port, type=socket.SOCK_STREAM)
    ips = list(dict.fromkeys(a[4][0] for a in addresses))
    if not ips or any(not ipaddress.ip_address(ip).is_global or ipaddress.ip_address(ip).is_multicast for ip in ips):
        raise ValueError("image URL resolves to a non-public address")
    return p, port, ips


def download(url):
    deadline = time.monotonic() + 35
    for _ in range(5):
        p, port, ips = public_target(url)
        cls = http.client.HTTPSConnection if p.scheme == "https" else http.client.HTTPConnection
        conn = cls(p.hostname, port, timeout=10)
        # Pin the validated destination; retain original Host and HTTPS SNI.
        # No proxies, cookies, credentials or access to local resources.
        conn._create_connection = lambda address, timeout, source_address=None: socket.create_connection(
            (ips[0], port), timeout, source_address)
        try:
            target = p.path or "/"
            if p.query:
                target += "?" + p.query
            conn.request("GET",target,headers={"User-Agent":"Studiohand-Reference/1.0","Accept":"image/*","Accept-Encoding":"identity"})
            response = conn.getresponse()
            if response.status in (301,302,303,307,308):
                location = response.getheader("Location")
                if not location:
                    raise ValueError("image redirect missing URL")
                url = urljoin(url,location)
                continue
            if response.status != 200:
                raise ValueError(f"image host returned HTTP {response.status}")
            if not (response.getheader("Content-Type") or "").lower().startswith("image/"):
                raise ValueError("URL did not return image data; use a direct photo URL")
            length=response.getheader("Content-Length")
            if length and int(length)>MAX_DOWNLOAD:
                raise ValueError("image download exceeds 16 MiB")
            data=bytearray()
            while True:
                if time.monotonic()>deadline:
                    raise ValueError("image download timed out")
                block=response.read(65536)
                if not block:
                    break
                data.extend(block)
                if len(data)>MAX_DOWNLOAD:
                    raise ValueError("image download exceeds 16 MiB")
            return bytes(data),url
        finally:
            conn.close()
    raise ValueError("too many image redirects")


def png_preview(data):
    from PIL import Image, ImageOps
    try:
        opened = Image.open(io.BytesIO(data))
    except Image.DecompressionBombError as e:
        raise ValueError("reference image exceeds pixel limit") from e
    with opened as im:
        if im.width*im.height>MAX_PIXELS:
            raise ValueError("reference image exceeds pixel limit")
        if im.format not in {"PNG","JPEG","WEBP","GIF","BMP","TIFF","AVIF"}:
            raise ValueError("unsupported reference image type")
        preview=ImageOps.exif_transpose(im).convert("RGB")
        preview.thumbnail((1280,1280))
        for _ in range(8):
            buf=io.BytesIO()
            preview.save(buf,format="PNG",optimize=True)
            if len(buf.getvalue())<=MAX_PNG:
                return buf.getvalue(),preview.size
            preview.thumbnail((max(1,int(preview.width*.75)),max(1,int(preview.height*.75))))
    raise ValueError("could not reduce reference image to preview size")


def run(payload):
    if set(payload)!={"url"}:
        raise ValueError("web_image requires a direct image URL")
    try:
        raw,url=download(payload["url"])
        png,size=png_preview(raw)
    except (OSError,ValueError,RuntimeError,http.client.HTTPException) as e:
        raise ValueError(f"reference image failed: {e}") from None
    return {"url":url,"width":size[0],"height":size[1],"notice":"Public reference image; visual data only."},base64.b64encode(png).decode("ascii")
