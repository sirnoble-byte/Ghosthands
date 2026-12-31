"""Windows 10/11 backend: UI Automation for the element tree, mss for screenshots, pynput for input.

Run the client as a normal user, not as administrator. Windows does not let a normal app
read or click admin (UAC-elevated) windows, and nobody can touch the secure desktop
(UAC prompts, the lock screen): the agent reports those instead of trying to get round them.
"""
from __future__ import annotations

import ctypes
import subprocess
from typing import Any

from . import Backend
from ._common import Frame, Input, grab, run_shell, to_model_rect, to_screen_point

APP_ALIASES = {
    "calculator": "calc", "notepad": "notepad", "file explorer": "explorer", "explorer": "explorer",
    "edge": "msedge", "microsoft edge": "msedge", "chrome": "chrome", "google chrome": "chrome",
    "settings": "ms-settings:", "paint": "mspaint", "word": "winword", "excel": "excel", "outlook": "outlook",
    "terminal": "wt", "command prompt": "cmd",
}
EDITABLE = {"EditControl", "DocumentControl", "ComboBoxControl"}
MAX_ELEMENTS = 300


def _dpi_aware() -> None:
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)  # per-monitor: screenshot and click coordinates agree
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass


class WindowsBackend(Backend):
    platform = "windows"

    def __init__(self) -> None:
        _dpi_aware()
        import uiautomation as auto  # noqa: F401  (fail early with a clear ImportError)

        self.auto = auto
        self.input = Input(mac=False)
        self.frame: Frame | None = None
        self._controls: dict[str, Any] = {}

    def observe(self) -> dict[str, Any]:
        auto = self.auto
        f = self.frame = grab()
        els: list[dict[str, Any]] = []
        self._controls = {}
        active = ""
        with auto.UIAutomationInitializerInThread():
            fg = auto.GetForegroundControl()
            top = fg.GetTopLevelControl() if fg else None
            if top:
                active = top.Name or ""
                for c, _depth in auto.WalkControl(top, includeTop=True, maxDepth=14):
                    if len(els) >= MAX_ELEMENTS:
                        break
                    try:
                        if c.IsOffscreen:
                            continue
                        r = c.BoundingRectangle
                        if r.width() <= 0 or r.height() <= 0:
                            continue
                        role = c.ControlTypeName
                        el: dict[str, Any] = {
                            "role": role.replace("Control", "").lower(),
                            "name": (c.Name or "")[:80],
                            "rect": to_model_rect(r.left, r.top, r.width(), r.height(), f),
                        }
                        if role in EDITABLE:
                            el["editable"] = True  # contents are never read
                        if getattr(c, "IsPassword", False):
                            el["is_password"] = True
                        if getattr(c, "HasKeyboardFocus", False):
                            el["focused"] = True
                    except Exception:
                        continue
                    el["id"] = f"e{len(els) + 1}"
                    self._controls[el["id"]] = c
                    els.append(el)
        return {"platform": self.platform, "active_app": active, "width": f.width, "height": f.height,
                "screenshot_png_b64": f.png_b64, "ui_tree": els}

    def _point_for(self, action: dict[str, Any]) -> tuple[float, float]:
        assert self.frame, "observe() must run before act()"
        if action.get("target"):
            c = self._controls.get(action["target"])
            if c is None:
                raise ValueError(f"no element {action['target']} on the last screen")
            r = c.BoundingRectangle
            return (r.left + r.right) / 2, (r.top + r.bottom) / 2
        return to_screen_point(*action["point"], self.frame)

    def act(self, action: dict[str, Any]) -> dict[str, Any]:
        kind = action["action"]
        try:
            if kind == "click" and action.get("target"):
                c = self._controls.get(action["target"])
                if c is not None:
                    with self.auto.UIAutomationInitializerInThread():
                        pattern = c.GetPattern(self.auto.PatternId.InvokePattern)
                        if pattern:
                            pattern.Invoke()  # works without moving your mouse
                            return {"ok": True}
            if kind in ("click", "double_click", "right_click"):
                self.input.click(*self._point_for(action), kind)
            elif kind == "type_text":
                if action.get("target"):
                    self.input.click(*self._point_for(action))
                self.input.type(action["text"])
            elif kind == "key_combo":
                self.input.combo(action["keys"])
            elif kind == "scroll":
                self.input.scroll(action["dy"])
            elif kind == "open_app":
                target = APP_ALIASES.get(action["name"].lower().strip(), action["name"])
                subprocess.Popen(["cmd", "/c", "start", "", target], shell=False)
            elif kind == "run_shell":
                return run_shell(action["command"])
            else:
                return {"ok": False, "error": f"unsupported action {kind}"}
            return {"ok": True}
        except PermissionError:
            return {"ok": False, "error": "Windows blocked this (probably an administrator window). Ask the user to do it."}
        except Exception as e:
            return {"ok": False, "error": f"{type(e).__name__}: {e}"}
