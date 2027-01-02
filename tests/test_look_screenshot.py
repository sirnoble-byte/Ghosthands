"""look(screenshot=True) must return the screenshot as an MCP image block, not crash."""
import asyncio
import base64
import struct
import zlib

from ghosthands.backends.fake import FakeCalculator
from ghosthands.mcp_server import build_server


def _png() -> bytes:
    def chunk(t: bytes, d: bytes) -> bytes:
        return struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d))
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(b"\x00\xff\x00\x00")) + chunk(b"IEND", b""))


class _Desktop:
    async def observe(self):
        obs = FakeCalculator().observe()
        obs["screenshot_png_b64"] = base64.b64encode(_png()).decode()
        return obs


class _Hub:
    def pick(self, name):
        return _Desktop()


def test_look_returns_screenshot_image():
    result = asyncio.run(build_server(_Hub()).call_tool("look", {"screenshot": True}))
    kinds = [c.type for c in result.content]
    assert kinds == ["text", "image"]
    assert result.content[1].mime_type == "image/png"
    assert base64.b64decode(result.content[1].data) == _png()


def test_look_without_screenshot_is_text_only():
    result = asyncio.run(build_server(_Hub()).call_tool("look", {"screenshot": False}))
    assert [c.type for c in result.content] == ["text"]
