"""MCP server: how Hermes (or Claude Code, Codex, Cursor...) connects to ghosthands.

Two ways for the calling agent to work:
  1. run_task(goal): ghosthands's own model drives the whole task, step by step.
  2. look() + do(action): the calling agent's model drives, one step at a time.
Either way, every action passes the same safety gate, and approvals appear on the
person's own screen, never in the calling agent.
"""
from __future__ import annotations

import base64
import json
from typing import Any

from mcp.server.mcpserver import Image, MCPServer

from .agent import StopRequested
from .hub import Hub
from .protocol import ActionError, describe, parse_action
from .redact import redact_observation
from .safety import Mode, classify, needs_approval, new_code
from .model import format_tree

INSTRUCTIONS = """ghosthands controls the user's real computer (a connected Mac or Windows desktop).
Use run_task for a whole task, or look/do to drive it yourself one step at a time.
Risky steps (sending, paying, deleting, installing, shell commands) are approved by the person
on their own screen or their phone (Telegram, if set up); you cannot approve them. Call status first to see which desktops are connected.
Never ask the user for passwords; ask them to type passwords themselves."""


def build_server(hub: Hub) -> MCPServer:
    mcp = MCPServer(name="ghosthands", instructions=INSTRUCTIONS)

    @mcp.tool()
    def status() -> dict[str, Any]:
        """Connected desktops, the running task (if any), the model and the default safety mode."""
        return hub.status()

    @mcp.tool()
    async def run_task(goal: str, mode: str = "", desktop: str = "") -> dict[str, Any]:
        """Have ghosthands carry out a task on the user's computer, e.g. "open Calculator and work out 12*7".

        mode: "risky" (default: ask the person before risky steps), "every" (ask before every step),
        "dry_run" (plan only, change nothing) or "never" (only shell commands ask).
        desktop: name of a connected desktop; empty means the first one.
        Returns status (done, needs_user, declined, stopped, stuck, max_steps, dry_run, error),
        a message, and the steps taken."""
        if mode and mode not in {m.value for m in Mode}:
            return {"status": "error", "message": f"mode must be one of {[m.value for m in Mode]}"}
        return await hub.run_task(goal, mode or None, desktop or None)

    @mcp.tool()
    def stop() -> str:
        """Stop the running task at once."""
        return "Stopping." if hub.stop() else "Nothing is running."

    # structured_output=False: the list holds an Image, which can't be JSON-serialised as
    # structured content; as plain content blocks it reaches the agent as a real image.
    @mcp.tool(structured_output=False)
    async def look(desktop: str = "", screenshot: bool = True) -> list[Any]:
        """See the user's screen: the UI elements (with ids for do) and, optionally, a screenshot.
        Field contents and passwords are always removed."""
        d = hub.pick(desktop or None)
        if not d:
            return ["No desktop is connected. Start `ghosthands client` on the computer."]
        obs = redact_observation(await d.observe())
        text = (f"Platform: {obs.get('platform')}  Active app: {obs.get('active_app')}  "
                f"Screen: {obs.get('width')}x{obs.get('height')}\n\n{format_tree(obs['ui_tree'])}")
        out: list[Any] = [text]
        if screenshot and obs.get("screenshot_png_b64"):
            out.append(Image(data=base64.b64decode(obs["screenshot_png_b64"]), format="png"))
        return out

    @mcp.tool()
    async def do(action: str, desktop: str = "", mode: str = "") -> dict[str, Any]:
        """Perform ONE action on the user's computer. action is a JSON object, e.g.
        {"action":"click","target":"e12"}, {"action":"type_text","text":"hi"},
        {"action":"key_combo","keys":["ctrl","s"]}, {"action":"open_app","name":"Calculator"},
        {"action":"scroll","dy":-3}. Element ids come from the latest look.
        Risky actions wait for the person to approve on their own screen."""
        d = hub.pick(desktop or None)
        if not d:
            return {"ok": False, "error": "No desktop is connected."}
        try:
            a = parse_action(json.loads(action) if action.strip().startswith("{") else action)
        except (ActionError, json.JSONDecodeError) as e:
            return {"ok": False, "error": str(e)}
        if a["action"] in ("done", "ask_user"):
            return {"ok": False, "error": "done/ask_user are for run_task; just reply to the user instead."}
        m = Mode(mode) if mode else hub.mode
        obs = redact_observation(await d.observe())
        el = next((e for e in obs["ui_tree"] if e.get("id") == a.get("target")), None)
        if el:
            a["target_name"] = el.get("name")
        risk, reason = classify(a, el)
        summary = describe(a)
        if m == Mode.DRY_RUN:
            return {"ok": True, "dry_run": True, "would": summary, "needs_approval": risk == "high"}
        try:
            if needs_approval(m, risk, a) and not await d.approve(summary, reason or "approval for every step", new_code()):
                return {"ok": False, "declined": True, "error": f"The person declined: {summary}"}
            result = await d.act(a)
        except StopRequested:
            return {"ok": False, "error": "Stopped by the person."}
        return {**result, "did": summary}

    return mcp
