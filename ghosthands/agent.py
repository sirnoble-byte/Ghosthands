"""The agent loop: look -> ask the model for one action -> safety gate -> act -> look again."""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
from typing import Any, Protocol

from .model import ModelClient
from .protocol import ActionError, describe, parse_action
from .redact import redact_observation
from .safety import Mode, classify, needs_approval, new_code

log = logging.getLogger("ghosthands.agent")


class StopRequested(Exception):
    pass


class Desktop(Protocol):
    async def observe(self) -> dict[str, Any]: ...
    async def act(self, action: dict[str, Any]) -> dict[str, Any]: ...
    async def approve(self, summary: str, reason: str, code: int) -> bool: ...
    async def notify(self, text: str) -> None: ...


def fingerprint(obs: dict[str, Any]) -> str:
    tree = [(e.get("role"), e.get("name"), e.get("value"), e.get("rect"), e.get("focused")) for e in obs.get("ui_tree", [])]
    h = hashlib.sha256(json.dumps(tree, default=str).encode())
    h.update((obs.get("screenshot_png_b64") or "").encode())
    return h.hexdigest()


class Agent:
    def __init__(self, desktop: Desktop, model: ModelClient, mode: Mode = Mode.RISKY, max_steps: int = 20):
        self.desktop, self.model, self.mode, self.max_steps = desktop, model, mode, max_steps
        self.stop_event = asyncio.Event()
        self.steps: list[str] = []

    def stop(self) -> None:
        self.stop_event.set()

    def _result(self, status: str, message: str, **extra: Any) -> dict[str, Any]:
        log.info("task finished: %s (%d steps)", status, len(self.steps))
        return {"status": status, "message": message, "steps": self.steps, **extra}

    async def run(self, goal: str) -> dict[str, Any]:
        try:
            return await self._run(goal)
        except StopRequested:
            return self._result("stopped", "Stopped by the user.")

    def _check_stop(self) -> None:
        if self.stop_event.is_set():
            raise StopRequested()

    async def _run(self, goal: str) -> dict[str, Any]:
        history: list[dict[str, Any]] = []
        obs = await self.desktop.observe()
        unchanged = bad = 0
        last_plan = None
        for n in range(1, self.max_steps + 1):
            self._check_stop()
            view = redact_observation(obs)
            raw = await self.model.next_action(goal, view, history)
            self._check_stop()
            try:
                action = parse_action(raw)
            except ActionError as e:
                bad += 1
                history.append({"step": n, "error": f"invalid answer: {e}. Answer with one JSON action."})
                if bad >= 3:
                    return self._result("error", "The model gave 3 invalid answers in a row.")
                continue
            bad = 0
            element = next((e for e in view["ui_tree"] if e.get("id") == action.get("target")), None)
            if element:
                action["target_name"] = element.get("name")
            summary = describe(action)

            if self.mode == Mode.DRY_RUN and action["action"] in ("done", "ask_user"):
                end = action.get("summary") or action.get("question") or ""
                return self._result("dry_run", f"Dry run: the plan ends here ({end}). Nothing was done.")
            if action["action"] == "done":
                return self._result("done", action.get("summary", "Done."))
            if action["action"] == "ask_user":
                return self._result("needs_user", action["question"])

            risk, reason = classify(action, element)
            if self.mode == Mode.DRY_RUN:
                plan = f"would {summary}" + (f" (needs approval: {reason})" if risk == "high" else "")
                if plan == last_plan:
                    return self._result("dry_run", "Dry run: planning stopped (the plan repeated). Nothing was done.")
                last_plan = plan
                self.steps.append(plan)
                history.append({"step": n, "action": summary, "result": "not executed (dry run)"})
                continue

            if needs_approval(self.mode, risk, action):
                ok = await self.desktop.approve(summary, reason or "you asked to approve every step", new_code())
                self._check_stop()
                if not ok:
                    self.steps.append(f"declined: {summary}")
                    return self._result("declined", f"You declined: {summary}. Nothing more was done.")

            result = await self.desktop.act(action)
            self.steps.append(summary + ("" if result.get("ok") else f" (failed: {result.get('error')})"))
            new_obs = await self.desktop.observe()
            changed = fingerprint(new_obs) != fingerprint(obs)
            entry = {"step": n, "action": summary, "ok": bool(result.get("ok")), "screen_changed": changed}
            if action["action"] == "type_text":
                entry["typed"] = action["text"]  # in memory only, so the model knows what it typed
            if result.get("error"):
                entry["error"] = result["error"]
            if result.get("output"):
                entry["output"] = str(result["output"])[:2000]
            history.append(entry)
            if action["action"] != "wait":
                unchanged = 0 if changed else unchanged + 1
            if unchanged >= 3:
                return self._result("stuck", "The screen stopped changing after 3 steps; pausing so you can look.")
            obs = new_obs
        if self.mode == Mode.DRY_RUN:
            return self._result("dry_run", "Dry run finished. Nothing was done.")
        return self._result("max_steps", f"Paused after {self.max_steps} steps. Say continue to keep going.")
