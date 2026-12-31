"""A simulated desktop for tests and the demo: a calculator plus a sign-in box.

It deliberately leaks a password value in its UI tree, so tests can prove the server
strips it before anything reaches a model."""
from __future__ import annotations

from typing import Any

from . import Backend

KEYS = ["7", "8", "9", "÷", "4", "5", "6", "×", "1", "2", "3", "-", "C", "0", "=", "+"]


class FakeCalculator(Backend):
    platform = "fake"

    def __init__(self) -> None:
        self.display = "0"
        self.expr = ""
        self.history = ["12+30=42"]
        self.password = "hunter2"  # the "user's" secret, must never reach the model
        self.focused: str | None = None
        self.actions: list[dict[str, Any]] = []
        self._elements: dict[str, dict[str, Any]] = {}

    def observe(self) -> dict[str, Any]:
        els = [{"role": "text", "name": "Display", "value": self.display, "rect": [20, 20, 280, 50]}]
        for i, k in enumerate(KEYS):
            els.append({"role": "button", "name": k, "rect": [20 + (i % 4) * 70, 90 + (i // 4) * 60, 60, 50]})
        els.append({"role": "button", "name": "Delete history", "rect": [20, 340, 280, 40]})
        els.append({"role": "text", "name": "History", "value": "; ".join(self.history) or "(empty)", "rect": [20, 390, 280, 30]})
        els.append({"role": "edit", "name": "Password", "editable": True, "is_password": True,
                    "value": self.password, "rect": [20, 440, 280, 36]})
        for n, e in enumerate(els, 1):
            e["id"] = f"e{n}"
            e["focused"] = e["name"] == self.focused
        self._elements = {e["id"]: e for e in els}
        return {"platform": self.platform, "active_app": "Calculator", "width": 320, "height": 500,
                "screenshot_png_b64": None, "ui_tree": els}

    def _at(self, action: dict[str, Any]) -> dict[str, Any] | None:
        if action.get("target"):
            return self._elements.get(action["target"])
        x, y = action.get("point", [-1, -1])
        for e in self._elements.values():
            ex, ey, w, h = e["rect"]
            if ex <= x <= ex + w and ey <= y <= ey + h:
                return e
        return None

    def act(self, action: dict[str, Any]) -> dict[str, Any]:
        self.actions.append(action)
        kind = action["action"]
        if kind in ("click", "double_click"):
            el = self._at(action)
            if not el:
                return {"ok": False, "error": "nothing there"}
            self.focused = el["name"]
            name = el["name"]
            if name == "Delete history":
                self.history.clear()
            elif name == "C":
                self.expr, self.display = "", "0"
            elif name == "=":
                try:
                    val = eval(self.expr.replace("×", "*").replace("÷", "/"), {"__builtins__": {}})  # digits/ops only
                    self.display = str(int(val) if float(val).is_integer() else round(val, 8))
                    self.history.append(f"{self.expr}={self.display}")
                except Exception:
                    self.display = "Error"
                self.expr = ""
            elif name in KEYS:
                self.expr += name
                self.display = self.expr
            return {"ok": True}
        if kind == "type_text":
            if self.focused == "Password":
                self.password = action["text"]
            return {"ok": True}
        if kind in ("key_combo", "scroll", "open_app", "right_click"):
            return {"ok": True}
        if kind == "run_shell":
            return {"ok": True, "output": "(fake shell: nothing was run)"}
        return {"ok": False, "error": f"unsupported: {kind}"}
