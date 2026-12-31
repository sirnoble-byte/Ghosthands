"""Decide which actions need the person's approval before they run."""
from __future__ import annotations

import re
import secrets
from enum import Enum
from typing import Any

from .redact import is_sensitive

RISKY = re.compile(
    r"\b(send|post|publish|tweet|reply|share|pay|purchase|buy|order|checkout|check out|"
    r"delete|remove|erase|trash|wipe|empty|format|reset|uninstall|install|submit|confirm|"
    r"accept|agree|transfer|withdraw|sign in|log ?in|sign up|log ?out|upload|shut ?down|restart)\b",
    re.I,
)
RISKY_COMBOS = [{"ctrl", "enter"}, {"cmd", "enter"}, {"shift", "delete"}, {"cmd", "backspace"}, {"cmd", "delete"}]


class Mode(str, Enum):
    EVERY = "every"      # ask before every action
    RISKY = "risky"      # ask only when it matters (default)
    DRY_RUN = "dry_run"  # plan, never act
    NEVER = "never"      # never ask, except shell commands


def classify(action: dict[str, Any], element: dict[str, Any] | None) -> tuple[str, str]:
    kind = action["action"]
    if kind == "run_shell":
        return "high", "runs a shell command"
    if kind == "type_text" and is_sensitive(element):
        return "high", "types into a password or other sensitive field"
    if kind in ("click", "double_click", "right_click") and element:
        label = f"{element.get('name', '')} {element.get('role', '')}"
        m = RISKY.search(label)
        if m:
            return "high", f"clicks '{element.get('name', '')}' ({m.group(0).lower()})"
    if kind == "key_combo":
        keys = {k.lower() for k in action["keys"]}
        if any(c <= keys for c in RISKY_COMBOS):
            return "high", "key combination that usually sends or deletes"
    if action.get("risk") == "high":
        return "high", action.get("reason") or "the model marked this step as risky"
    return "low", ""


def needs_approval(mode: Mode, risk: str, action: dict[str, Any]) -> bool:
    kind = action["action"]
    if kind in ("wait", "done", "ask_user") or mode == Mode.DRY_RUN:
        return False
    if kind == "run_shell":
        return True
    if mode == Mode.EVERY:
        return True
    if mode == Mode.RISKY:
        return risk == "high"
    return False


def new_code() -> int:
    """Two-digit number the person repeats to approve ("allow 47"), so a stray yes can't approve."""
    return secrets.randbelow(90) + 10
