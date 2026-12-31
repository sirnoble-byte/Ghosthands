"""End-to-end demo on one machine: real hub + real WebSocket + real client, simulated desktop and model."""
from __future__ import annotations

import asyncio
import secrets
from typing import Any

from .backends.fake import FakeCalculator
from .client import run_client
from .hub import Hub
from .model import ScriptedModel


def calculator_policy(sequence: list[str], answer: str):
    """Press the buttons in `sequence`, then report done once the display shows `answer`."""
    def policy(goal: str, obs: dict[str, Any], history: list[dict[str, Any]]) -> dict[str, Any]:
        by_name = {e["name"]: e["id"] for e in obs["ui_tree"]}
        display = next(e.get("value") for e in obs["ui_tree"] if e["name"] == "Display")
        pressed = sum(1 for h in history if h.get("ok"))
        if display == answer and pressed >= len(sequence):
            return {"action": "done", "summary": f"The calculator shows {answer}."}
        return {"action": "click", "target": by_name[sequence[pressed]], "reason": f"press {sequence[pressed]}"}
    return policy


async def run_demo(verbose: bool = False) -> dict[str, Any]:
    token = secrets.token_urlsafe(24)
    model = ScriptedModel(calculator_policy(["1", "2", "×", "7", "="], "84"))
    hub = Hub(token, model)
    await hub.start("127.0.0.1", 0)
    desktop = FakeCalculator()
    ready = asyncio.Event()

    async def approve(summary: str, reason: str, code: int) -> bool:
        return True

    client = asyncio.create_task(run_client(f"ws://127.0.0.1:{hub.port}", token, desktop, "demo-desktop",
                                            approver=approve, stop_key=False, reconnect=False, ready=ready))
    await asyncio.wait_for(ready.wait(), 10)
    result = await hub.run_task("open Calculator and work out 12*7")
    leaked = any("hunter2" in str(o) for o in model.seen)
    client.cancel()
    await hub.close()
    return {**result, "calculator_display": desktop.display, "password_reached_model": leaked}
