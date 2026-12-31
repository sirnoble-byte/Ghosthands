"""Shared pieces for the real backends: screenshots and mouse/keyboard via mss, Pillow, pynput."""
from __future__ import annotations

import base64
import io
import subprocess
from dataclasses import dataclass
from typing import Any

MAX_WIDTH = 1280  # screenshots are scaled down to this width before going to the model


@dataclass
class Frame:
    png_b64: str
    width: int    # screenshot (model) pixels
    height: int
    scale: float  # screenshot pixels per screen unit (pixels on Windows, points on macOS)
    left: int     # screen origin of the captured monitor
    top: int


def grab(monitor: int = 1) -> Frame:
    import mss
    from PIL import Image

    with mss.mss() as s:
        mon = s.monitors[monitor]
        shot = s.grab(mon)
    img = Image.frombytes("RGB", shot.size, shot.rgb)
    scale = min(1.0, MAX_WIDTH / mon["width"]) if mon["width"] else 1.0
    w, h = max(1, round(mon["width"] * scale)), max(1, round(mon["height"] * scale))
    if img.size != (w, h):
        img = img.resize((w, h), Image.LANCZOS)
    buf = io.BytesIO()
    img.save(buf, "PNG", optimize=True)
    return Frame(base64.b64encode(buf.getvalue()).decode(), w, h, scale, mon["left"], mon["top"])


class Input:
    """Mouse and keyboard through pynput, in screen units."""

    def __init__(self, mac: bool):
        from pynput import keyboard, mouse

        self.k, self.m, self.keyboard, self.mac = keyboard.Controller(), mouse.Controller(), keyboard, mac
        self.mouse_mod = mouse
        K = keyboard.Key
        self.names = {
            "ctrl": K.ctrl, "control": K.ctrl, "alt": K.alt, "option": K.alt, "shift": K.shift,
            "cmd": K.cmd, "command": K.cmd, "win": K.cmd, "windows": K.cmd, "super": K.cmd,
            "enter": K.enter, "return": K.enter, "tab": K.tab, "esc": K.esc, "escape": K.esc,
            "space": K.space, "backspace": K.backspace, "delete": K.delete, "del": K.delete,
            "up": K.up, "down": K.down, "left": K.left, "right": K.right, "home": K.home, "end": K.end,
            "pageup": K.page_up, "pagedown": K.page_down,
            **{f"f{i}": getattr(K, f"f{i}") for i in range(1, 13)},
        }

    def click(self, x: float, y: float, kind: str = "click") -> None:
        B = self.mouse_mod.Button
        self.m.position = (x, y)
        if kind == "right_click":
            self.m.click(B.right, 1)
        else:
            self.m.click(B.left, 2 if kind == "double_click" else 1)

    def type(self, text: str) -> None:
        self.k.type(text)

    def combo(self, keys: list[str]) -> None:
        resolved = []
        for k in keys:
            key = self.names.get(k.lower())
            if key is None:
                if len(k) != 1:
                    raise ValueError(f"unknown key {k!r}")
                key = k.lower()
            resolved.append(key)
        for key in resolved:
            self.k.press(key)
        for key in reversed(resolved):
            self.k.release(key)

    def scroll(self, dy: int) -> None:
        self.m.scroll(0, dy)


def run_shell(command: str) -> dict[str, Any]:
    p = subprocess.run(command, shell=True, capture_output=True, text=True, timeout=60)
    out = (p.stdout + p.stderr)[-4000:]
    return {"ok": p.returncode == 0, "output": out, **({} if p.returncode == 0 else {"error": f"exit code {p.returncode}"})}


def to_model_rect(left: float, top: float, width: float, height: float, f: Frame) -> list[int]:
    return [round((left - f.left) * f.scale), round((top - f.top) * f.scale), round(width * f.scale), round(height * f.scale)]


def to_screen_point(x: float, y: float, f: Frame) -> tuple[float, float]:
    return x / f.scale + f.left, y / f.scale + f.top
