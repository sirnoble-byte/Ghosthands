"""macOS backend: the Accessibility (AX) API for the element tree, mss for screenshots, pynput for input.

Needs three permissions in System Settings > Privacy & Security: Accessibility, Screen
Recording and Microphone (for voice, later). During development they belong to the app you
start the client from (Terminal, iTerm, VS Code), not to Python itself.
"""
from __future__ import annotations

import ctypes
import subprocess
from typing import Any

from . import Backend
from ._common import Frame, Input, grab, run_shell, to_model_rect, to_screen_point

EDITABLE = {"AXTextField", "AXTextArea", "AXComboBox", "AXSearchField"}
MAX_ELEMENTS = 300
MAX_DEPTH = 14


def secure_input_on() -> bool:
    """When a password field has focus, macOS blocks synthetic typing (Secure Input)."""
    try:
        carbon = ctypes.cdll.LoadLibrary("/System/Library/Frameworks/Carbon.framework/Carbon")
        return bool(carbon.IsSecureEventInputEnabled())
    except Exception:
        return False


class MacBackend(Backend):
    platform = "mac"

    def __init__(self) -> None:
        import ApplicationServices as AS
        from AppKit import NSWorkspace

        self.AS, self.ws = AS, NSWorkspace.sharedWorkspace()
        if not AS.AXIsProcessTrusted():
            raise PermissionError(
                "Accessibility permission is missing. Open System Settings > Privacy & Security > "
                "Accessibility and turn it on for the app you run ghosthands from (e.g. Terminal), then restart it."
            )
        self.input = Input(mac=True)
        self.frame: Frame | None = None
        self._els: dict[str, Any] = {}

    def _attr(self, el: Any, name: str) -> Any:
        err, val = self.AS.AXUIElementCopyAttributeValue(el, name, None)
        return val if err == 0 else None

    def _rect(self, el: Any) -> tuple[float, float, float, float] | None:
        AS = self.AS
        pos, size = self._attr(el, "AXPosition"), self._attr(el, "AXSize")
        if pos is None or size is None:
            return None
        ok1, p = AS.AXValueGetValue(pos, AS.kAXValueCGPointType, None)
        ok2, s = AS.AXValueGetValue(size, AS.kAXValueCGSizeType, None)
        if not (ok1 and ok2) or s.width <= 0 or s.height <= 0:
            return None
        return p.x, p.y, s.width, s.height

    def observe(self) -> dict[str, Any]:
        f = self.frame = grab()  # mss reports the monitor in points, so scale maps points -> model pixels
        app = self.ws.frontmostApplication()
        root = self.AS.AXUIElementCreateApplication(app.processIdentifier())
        window = self._attr(root, "AXFocusedWindow") or root
        els: list[dict[str, Any]] = []
        self._els = {}
        stack = [(window, 0)]
        while stack and len(els) < MAX_ELEMENTS:
            el, depth = stack.pop()
            role = self._attr(el, "AXRole") or ""
            rect = self._rect(el)
            if rect and role not in ("AXGroup", "AXScrollArea", "AXSplitGroup", "AXLayoutArea"):
                secure = (self._attr(el, "AXSubrole") == "AXSecureTextField")
                name = self._attr(el, "AXTitle") or self._attr(el, "AXDescription") or ""
                item: dict[str, Any] = {"role": role.removeprefix("AX").lower(), "name": str(name)[:80],
                                        "rect": to_model_rect(*rect, f)}
                if role == "AXStaticText":
                    item["value"] = str(self._attr(el, "AXValue") or "")[:80]  # labels, not user input
                if role in EDITABLE or secure:
                    item["editable"] = True  # contents are never read
                if secure:
                    item["is_password"] = True
                if self._attr(el, "AXFocused"):
                    item["focused"] = True
                item["id"] = f"e{len(els) + 1}"
                self._els[item["id"]] = el
                els.append(item)
            if depth < MAX_DEPTH:
                kids = self._attr(el, "AXChildren") or []
                stack.extend((k, depth + 1) for k in reversed(list(kids)))
        return {"platform": self.platform, "active_app": str(app.localizedName()), "width": f.width,
                "height": f.height, "screenshot_png_b64": f.png_b64, "ui_tree": els}

    def _point_for(self, action: dict[str, Any]) -> tuple[float, float]:
        assert self.frame, "observe() must run before act()"
        if action.get("target"):
            el = self._els.get(action["target"])
            rect = self._rect(el) if el is not None else None
            if not rect:
                raise ValueError(f"no element {action['target']} on the last screen")
            x, y, w, h = rect
            return x + w / 2, y + h / 2
        return to_screen_point(*action["point"], self.frame)

    def act(self, action: dict[str, Any]) -> dict[str, Any]:
        kind = action["action"]
        try:
            if kind == "click" and action.get("target") in self._els:
                if self.AS.AXUIElementPerformAction(self._els[action["target"]], "AXPress") == 0:
                    return {"ok": True}  # pressed without moving your mouse
            if kind in ("click", "double_click", "right_click"):
                self.input.click(*self._point_for(action), kind)
            elif kind == "type_text":
                if action.get("target"):
                    self.input.click(*self._point_for(action))
                if secure_input_on():
                    return {"ok": False, "error": "macOS Secure Input is on (a password field has focus). Ask the user to type it."}
                self.input.type(action["text"])
            elif kind == "key_combo":
                self.input.combo(action["keys"])
            elif kind == "scroll":
                self.input.scroll(action["dy"])
            elif kind == "open_app":
                p = subprocess.run(["open", "-a", action["name"]], capture_output=True, text=True)
                if p.returncode:
                    return {"ok": False, "error": p.stderr.strip() or "could not open the app"}
            elif kind == "run_shell":
                return run_shell(action["command"])
            else:
                return {"ok": False, "error": f"unsupported action {kind}"}
            return {"ok": True}
        except Exception as e:
            return {"ok": False, "error": f"{type(e).__name__}: {e}"}
