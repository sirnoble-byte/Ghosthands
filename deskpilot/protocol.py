"""The action schema the model must answer with, and a strict parser for it."""
from __future__ import annotations

import json
from typing import Any

ACTIONS = {
    "click", "double_click", "right_click", "type_text", "key_combo", "scroll",
    "open_app", "wait", "ask_user", "done", "run_shell",
}
POINTER = {"click", "double_click", "right_click"}


class ActionError(ValueError):
    """The model's answer was not one valid action."""


def _first_json_object(text: str) -> dict[str, Any]:
    dec = json.JSONDecoder()
    for i, ch in enumerate(text):
        if ch == "{":
            try:
                obj, _ = dec.raw_decode(text[i:])
            except json.JSONDecodeError:
                continue
            if isinstance(obj, dict):
                return obj
    raise ActionError("no JSON object found in the model's answer")


def parse_action(raw: str | dict[str, Any]) -> dict[str, Any]:
    a = dict(raw) if isinstance(raw, dict) else _first_json_object(raw)
    kind = a.get("action")
    if kind not in ACTIONS:
        raise ActionError(f"unknown action {kind!r}; allowed: {sorted(ACTIONS)}")

    def need(key: str, typ: type | tuple[type, ...]) -> Any:
        v = a.get(key)
        if not isinstance(v, typ) or (isinstance(v, str) and not v.strip()):
            raise ActionError(f"{kind} needs {key!r}")
        return v

    if kind in POINTER:
        has_target = isinstance(a.get("target"), str) and a["target"]
        p = a.get("point")
        has_point = isinstance(p, list) and len(p) == 2 and all(isinstance(n, (int, float)) for n in p)
        if not (has_target or has_point):
            raise ActionError(f"{kind} needs 'target' (an element id like 'e3') or 'point' [x, y]")
    elif kind == "type_text":
        need("text", str)
    elif kind == "key_combo":
        keys = need("keys", list)
        if not keys or not all(isinstance(k, str) and k for k in keys):
            raise ActionError("key_combo needs 'keys', a list like ['ctrl', 's']")
    elif kind == "scroll":
        a["dy"] = int(a.get("dy", -3))
    elif kind == "open_app":
        need("name", str)
    elif kind == "wait":
        a["seconds"] = max(0.0, min(float(a.get("seconds", 1)), 10.0))
    elif kind == "ask_user":
        need("question", str)
    elif kind == "done":
        a.setdefault("summary", "Done.")
    elif kind == "run_shell":
        need("command", str)
    if a.get("risk") not in (None, "low", "high"):
        a["risk"] = "high"
    return a


def describe(a: dict[str, Any]) -> str:
    """A short human description. Typed text is never included, only its length."""
    k = a["action"]
    if k in POINTER:
        where = a.get("target_name") or a.get("target") or a.get("point")
        return f"{k.replace('_', ' ')} {where!s}"
    if k == "type_text":
        return f"type {len(a['text'])} characters"
    if k == "key_combo":
        return "press " + "+".join(a["keys"])
    if k == "scroll":
        return f"scroll {a['dy']}"
    if k == "open_app":
        return f"open {a['name']}"
    if k == "wait":
        return f"wait {a['seconds']}s"
    if k == "run_shell":
        return f"run command: {a['command'][:120]}"
    if k == "ask_user":
        return f"ask: {a['question']}"
    return a.get("summary", k)
