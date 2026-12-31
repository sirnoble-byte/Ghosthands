"""Platform backends: everything OS-specific lives here, behind one small interface."""
from __future__ import annotations

import sys
from typing import Any


class Backend:
    """observe() returns a dict:
        platform, active_app, width, height (screenshot pixels), screenshot_png_b64 (or None),
        ui_tree: [{id, role, name, rect:[x,y,w,h] in screenshot pixels, editable?, is_password?, focused?, value?}]
    act(action) performs one action and returns {"ok": bool, "error"?: str, "output"?: str}.
    Backends must never read the contents of editable or password fields."""

    platform = "unknown"

    def observe(self) -> dict[str, Any]:
        raise NotImplementedError

    def act(self, action: dict[str, Any]) -> dict[str, Any]:
        raise NotImplementedError


def load_backend(name: str = "auto") -> Backend:
    if name == "auto":
        name = {"win32": "windows", "darwin": "mac"}.get(sys.platform, "fake")
    if name == "windows":
        from .windows import WindowsBackend
        return WindowsBackend()
    if name == "mac":
        from .mac import MacBackend
        return MacBackend()
    if name == "fake":
        from .fake import FakeCalculator
        return FakeCalculator()
    raise ValueError(f"unknown backend {name!r} (use auto, windows, mac or fake)")
