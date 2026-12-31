"""Model clients. Anything that speaks the OpenAI chat-completions API works:
Ollama (http://localhost:11434/v1), LM Studio, vLLM, OpenRouter, OpenAI, Venice, etc."""
from __future__ import annotations

import asyncio
import json
import os
import urllib.request
from typing import Any, Callable, Protocol

SYSTEM_PROMPT = """You control a computer for the user, one step at a time.
Each turn you get the goal, the steps so far, and the current screen: a list of UI elements
(id, role, name, rect as [x, y, w, h] in screenshot pixels, sometimes a value) and, when
available, a screenshot.

Answer with exactly ONE JSON object and nothing else. Choose one of:
{"action":"click","target":"e12","reason":"..."}            (or "point":[x,y] if no element fits)
{"action":"double_click","target":"e12"}   {"action":"right_click","target":"e12"}
{"action":"type_text","text":"hello","target":"e7"}           (types into the focused field)
{"action":"key_combo","keys":["ctrl","s"]}                    (use "cmd" on macOS)
{"action":"scroll","dy":-3}
{"action":"open_app","name":"Calculator"}
{"action":"wait","seconds":1}
{"action":"ask_user","question":"..."}                        (when you need information)
{"action":"done","summary":"what you did"}                     (when the goal is reached)
{"action":"run_shell","command":"..."}                         (last resort; always needs approval)

Add "risk":"high" to anything that sends, posts, pays, deletes, installs or cannot be undone.
Prefer element targets over points. Never type passwords: ask the user to type them.
If the screen did not change after a step, try something different instead of repeating it."""


def format_tree(elements: list[dict[str, Any]]) -> str:
    lines = []
    for e in elements:
        line = f"{e.get('id')} {e.get('role', '?')} \"{e.get('name', '')}\" rect={e.get('rect')}"
        if "value" in e:
            line += f" value=\"{e['value']}\""
        if e.get("is_password"):
            line += " [password field]"
        if e.get("focused"):
            line += " [focused]"
        lines.append(line)
    return "\n".join(lines) or "(no UI elements available; use the screenshot)"


def build_messages(goal: str, obs: dict[str, Any], history: list[dict[str, Any]], vision: bool) -> list[dict[str, Any]]:
    steps = "\n".join(json.dumps(h) for h in history[-15:]) or "(none yet)"
    text = (
        f"Goal: {goal}\n\nPlatform: {obs.get('platform')}  Active app: {obs.get('active_app')}\n"
        f"Screen size (screenshot pixels): {obs.get('width')}x{obs.get('height')}\n\n"
        f"Steps so far:\n{steps}\n\nUI elements:\n{format_tree(obs.get('ui_tree', []))}"
    )
    content: Any = text
    if vision and obs.get("screenshot_png_b64"):
        content = [
            {"type": "text", "text": text},
            {"type": "image_url", "image_url": {"url": "data:image/png;base64," + obs["screenshot_png_b64"]}},
        ]
    return [{"role": "system", "content": SYSTEM_PROMPT}, {"role": "user", "content": content}]


class ModelClient(Protocol):
    async def next_action(self, goal: str, obs: dict[str, Any], history: list[dict[str, Any]]) -> str: ...


class OpenAICompatible:
    def __init__(self, base_url: str, model: str, api_key: str | None = None, vision: bool = True, timeout: float = 180):
        self.base_url, self.model, self.api_key, self.vision, self.timeout = base_url.rstrip("/"), model, api_key, vision, timeout

    @classmethod
    def from_env(cls) -> "OpenAICompatible":
        return cls(
            base_url=os.environ.get("GHOSTHANDS_MODEL_URL", "http://localhost:11434/v1"),
            model=os.environ.get("GHOSTHANDS_MODEL", "qwen2.5vl:7b"),
            api_key=os.environ.get("GHOSTHANDS_MODEL_KEY") or None,
            vision=os.environ.get("GHOSTHANDS_VISION", "1") != "0",
        )

    def describe(self) -> str:
        return f"{self.model} at {self.base_url}"

    def _post(self, body: dict[str, Any]) -> dict[str, Any]:
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        req = urllib.request.Request(self.base_url + "/chat/completions", data=json.dumps(body).encode(), headers=headers)
        with urllib.request.urlopen(req, timeout=self.timeout) as r:
            return json.load(r)

    async def next_action(self, goal: str, obs: dict[str, Any], history: list[dict[str, Any]]) -> str:
        body = {"model": self.model, "temperature": 0, "messages": build_messages(goal, obs, history, self.vision)}
        data = await asyncio.to_thread(self._post, body)
        return data["choices"][0]["message"]["content"] or ""


class ScriptedModel:
    """For tests and the demo: a function decides the next action from the (redacted) screen."""

    def __init__(self, policy: Callable[[str, dict[str, Any], list[dict[str, Any]]], dict[str, Any]]):
        self.policy = policy
        self.seen: list[dict[str, Any]] = []  # every observation the "model" received

    def describe(self) -> str:
        return "scripted test model"

    async def next_action(self, goal: str, obs: dict[str, Any], history: list[dict[str, Any]]) -> str:
        self.seen.append(obs)
        return json.dumps(self.policy(goal, obs, history))
