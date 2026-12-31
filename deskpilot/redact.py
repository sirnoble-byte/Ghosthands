"""Second line of defence: strip field contents before anything reaches a model.

Backends already avoid reading editable values and password fields. This runs on the
server as well, so a buggy or modified client still cannot leak them to the model.
"""
from __future__ import annotations

import re
from typing import Any

SENSITIVE = re.compile(
    r"pass(word|code|phrase)?|\bpin\b|otp|one.?time|secret|token|api.?key|"
    r"card.?(number|no)|\bcvv\b|\bcvc\b|security code|\bssn\b|\biban\b|routing|account number",
    re.I,
)
MAX_ELEMENTS = 250
MAX_NAME = 80


def is_sensitive(el: dict[str, Any] | None) -> bool:
    if not el:
        return False
    return bool(el.get("is_password")) or bool(SENSITIVE.search(str(el.get("name", ""))))


def redact_element(el: dict[str, Any]) -> dict[str, Any]:
    out = {k: el[k] for k in ("id", "role", "name", "rect", "is_password", "editable", "focused") if k in el}
    out["name"] = str(out.get("name", ""))[:MAX_NAME]
    if "value" in el and not (el.get("editable") or is_sensitive(el)):
        out["value"] = str(el["value"])[:MAX_NAME]
    return out


def redact_observation(obs: dict[str, Any]) -> dict[str, Any]:
    out = {k: v for k, v in obs.items() if k != "ui_tree"}
    out["ui_tree"] = [redact_element(e) for e in obs.get("ui_tree", [])[:MAX_ELEMENTS]]
    return out
