# SPDX-License-Identifier: GPL-3.0-or-later
"""Bounded viewport-only LDR buffer capture. No screen scraping or user file access."""
import asyncio
import ctypes
import struct
import zlib


def encode_png(raw, width, height, fmt):
    """Encode packed RGB/RGBA/BGRA bytes as a bounded, opaque RGB PNG."""
    if not (1 <= width <= 4096 and 1 <= height <= 4096):
        raise ValueError("unsupported viewport dimensions")
    stride = len(raw) // (width * height)
    if stride not in (3, 4) or len(raw) != width * height * stride:
        raise ValueError("unsupported LDR pixel buffer layout")
    tag = str(fmt).lower()
    if any(x in tag for x in ("float", "sfloat", "rgba16", "rgba32", "10g10", "r10g10")):
        raise ValueError("viewport color format is not 8-bit LDR")
    bgra = "bgra" in tag or "b8g8r8" in tag
    # Integer downsampling bounds the encoded payload even for noisy images.
    factor = max(1, (width + 1023)//1024, (height + 767)//768)
    w, h = (width+factor-1)//factor, (height+factor-1)//factor
    scan = bytearray()
    step = stride * factor
    for y in range(0, height, factor):
        row = raw[y*width*stride:(y+1)*width*stride]
        rgb = bytearray(w*3)
        rgb[0::3] = row[2 if bgra else 0::step]
        rgb[1::3] = row[1::step]
        rgb[2::3] = row[0 if bgra else 2::step]
        scan.append(0)
        scan.extend(rgb)
    def chunk(name, payload):
        return struct.pack(">I", len(payload)) + name + payload + struct.pack(">I", zlib.crc32(name+payload)&0xffffffff)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w,h,8,2,0,0,0))
            + chunk(b"IDAT", zlib.compress(scan, 3)) + chunk(b"IEND", b""))


def copy_buffer(buffer, size, width, height):
    if not (1 <= width <= 4096 and 1 <= height <= 4096 and size in (width*height*3, width*height*4)):
        raise ValueError("unsupported viewport buffer shape or size")
    if isinstance(buffer, (bytes, bytearray, memoryview)):
        raw = bytes(buffer)
        if len(raw) != size:
            raise ValueError("viewport buffer length mismatch")
        return raw
    if type(buffer).__name__ != "PyCapsule":
        raise ValueError("unsupported viewport buffer type")
    # The SDK supplies this capsule, never an agent-provided address. Copy it
    # synchronously while the renderer owns the memory, then discard the pointer.
    getname = ctypes.PYFUNCTYPE(ctypes.c_char_p, ctypes.py_object)(("PyCapsule_GetName", ctypes.pythonapi))
    getptr = ctypes.PYFUNCTYPE(ctypes.c_void_p, ctypes.py_object, ctypes.c_char_p)(("PyCapsule_GetPointer", ctypes.pythonapi))
    pointer = getptr(buffer, getname(buffer))
    if not pointer:
        raise ValueError("null viewport buffer")
    return ctypes.string_at(pointer, size)


async def capture_png(vp, capture_viewport_to_buffer):
    result = []
    errors = []
    def callback(buffer, size, width, height, fmt):
        if result:
            return
        try:
            raw = copy_buffer(buffer, int(size), int(width), int(height))
            result.append((raw, int(width), int(height), fmt))
        except Exception as exc:
            errors.append(str(exc)[:180])
    cap = capture_viewport_to_buffer(vp, callback)
    try:
        waiter = cap.wait_for_result(completion_frames=5)
    except TypeError:
        waiter = cap.wait_for_result()
    await asyncio.wait_for(waiter, timeout=15)
    if not result:
        raise ValueError(errors[0] if errors else "viewport returned no color buffer")
    raw, w, h, fmt = result[0]
    return await asyncio.to_thread(encode_png, raw, w, h, fmt)
