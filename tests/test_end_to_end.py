"""Real hub + real WebSocket + real client + simulated desktop."""
import asyncio
import json

import pytest
from websockets.asyncio.client import connect

from ghosthands.backends.fake import FakeCalculator
from ghosthands.client import run_client
from ghosthands.demo import calculator_policy
from ghosthands.hub import Hub
from ghosthands.mcp_server import build_server
from ghosthands.model import ScriptedModel

TOKEN = "test-token-0123456789abcdef"


class Rig:
    def __init__(self, policy, approve=True, mode="risky"):
        self.model = ScriptedModel(policy)
        self.hub = Hub(TOKEN, self.model)
        self.desktop = FakeCalculator()
        self.approvals = []
        self.answer = approve
        self.mode = mode

    async def approve(self, summary, reason, code):
        self.approvals.append((summary, reason, code))
        return self.answer(summary) if callable(self.answer) else self.answer

    async def __aenter__(self):
        await self.hub.start("127.0.0.1", 0)
        ready = asyncio.Event()
        self.client = asyncio.create_task(run_client(
            f"ws://127.0.0.1:{self.hub.port}", TOKEN, self.desktop, "test", approver=self.approve,
            stop_key=False, reconnect=False, ready=ready))
        await asyncio.wait_for(ready.wait(), 5)
        return self

    async def __aexit__(self, *exc):
        self.client.cancel()
        await self.hub.close()


async def test_calculator_task_done_and_no_password_leak():
    async with Rig(calculator_policy(["1", "2", "×", "7", "="], "84")) as r:
        res = await r.hub.run_task("work out 12*7")
    assert res["status"] == "done" and r.desktop.display == "84"
    assert len(res["steps"]) == 5 and not r.approvals
    assert not any("hunter2" in json.dumps(o) for o in r.model.seen)


def click_named(name):
    def policy(goal, obs, history):
        if history:
            return {"action": "done", "summary": "clicked"}
        return {"action": "click", "target": next(e["id"] for e in obs["ui_tree"] if e["name"] == name)}
    return policy


async def test_risky_click_asks_and_decline_stops_it():
    async with Rig(click_named("Delete history"), approve=False) as r:
        res = await r.hub.run_task("clear the history")
    assert res["status"] == "declined"
    assert r.desktop.history == ["12+30=42"]          # nothing was deleted
    summary, reason, code = r.approvals[0]
    assert "Delete history" in summary and 10 <= code <= 99


async def test_risky_click_runs_when_approved():
    async with Rig(click_named("Delete history"), approve=True) as r:
        res = await r.hub.run_task("clear the history")
    assert res["status"] == "done" and r.desktop.history == []


async def test_every_mode_asks_for_each_click():
    async with Rig(calculator_policy(["1", "+", "1", "="], "2"), approve=True) as r:
        res = await r.hub.run_task("1+1", mode="every")
    assert res["status"] == "done" and len(r.approvals) == 4


async def test_dry_run_changes_nothing():
    async with Rig(click_named("Delete history")) as r:
        res = await r.hub.run_task("clear the history", mode="dry_run")
    assert res["status"] == "dry_run" and r.desktop.history == ["12+30=42"] and not r.desktop.actions
    assert any("needs approval" in s for s in res["steps"])


async def test_stop_mid_task():
    async def slow_approve_then_stop(rig):
        while not rig.approvals:
            await asyncio.sleep(0.01)
        rig.hub.stop()

    def keep_clicking(goal, obs, history):
        return {"action": "click", "target": next(e["id"] for e in obs["ui_tree"] if e["name"] == "Delete history")}

    rig = Rig(keep_clicking)
    gate = asyncio.Event()

    async def never_answers(summary, reason, code):
        rig.approvals.append(summary)
        await gate.wait()
        return True
    rig.approve = never_answers
    async with rig:
        stopper = asyncio.create_task(slow_approve_then_stop(rig))
        res = await asyncio.wait_for(rig.hub.run_task("loop"), 5)
        await stopper
        gate.set()
    assert res["status"] == "stopped" and rig.desktop.history == ["12+30=42"]


async def test_stuck_when_screen_stops_changing():
    def press_shift(goal, obs, history):
        return {"action": "key_combo", "keys": ["shift"]}
    async with Rig(press_shift) as r:
        res = await r.hub.run_task("do nothing useful")
    assert res["status"] == "stuck" and len(res["steps"]) == 3


async def test_bad_model_output_gives_up():
    async with Rig(lambda g, o, h: {"action": "teleport"}) as r:
        res = await r.hub.run_task("x")
    assert res["status"] == "error"


async def test_wrong_token_rejected():
    hub = Hub(TOKEN, ScriptedModel(lambda *a: {"action": "done"}))
    await hub.start("127.0.0.1", 0)
    async with connect(f"ws://127.0.0.1:{hub.port}") as ws:
        await ws.send(json.dumps({"type": "hello", "token": "wrong", "protocol": 1}))
        with pytest.raises(Exception):
            await ws.recv()
    assert not hub.desktops
    await hub.close()


async def test_no_desktop_connected():
    hub = Hub(TOKEN, ScriptedModel(lambda *a: {"action": "done"}))
    res = await hub.run_task("anything")
    assert res["status"] == "error" and "No desktop" in res["message"]


async def test_mcp_tools_drive_the_desktop():
    async with Rig(calculator_policy(["6", "×", "7", "="], "42")) as r:
        server = build_server(r.hub)
        names = {t.name for t in await server.list_tools()}
        assert {"status", "run_task", "stop", "look", "do"} <= names
        status = await server.call_tool("status", {})
        assert "test" in json.dumps(status, default=str)
        looked = json.dumps(await server.call_tool("look", {}), default=str)
        assert "Display" in looked and "hunter2" not in looked
        res = json.dumps(await server.call_tool("run_task", {"goal": "6*7"}), default=str)
        assert "done" in res and r.desktop.display == "42"
        # Hermes driving step by step: a risky click is still gated on the person's screen
        r.answer = False
        target = next(e["id"] for e in r.desktop.observe()["ui_tree"] if e["name"] == "Delete history")
        out = json.dumps(await server.call_tool("do", {"action": json.dumps({"action": "click", "target": target})}), default=str)
        assert "declined" in out and r.desktop.history

async def test_phone_approval_closes_the_prompt_on_the_computer():
    """Real hub + client: answering on Telegram cancels the on-screen prompt, then the click runs."""
    from ghosthands.telegram_approver import TelegramApprover
    from test_telegram_approvals import ME, FakeBot

    bot = FakeBot()
    tg = TelegramApprover(ME, bot.call)
    tg._ensure_poller = lambda: None
    hub = Hub(TOKEN, ScriptedModel(lambda *a: {"action": "done", "summary": ""}))
    hub.remote_approver = tg
    desktop = FakeCalculator()
    prompt_closed = asyncio.Event()
    loop = asyncio.get_running_loop()

    async def waiting_approver(summary, reason, code, cancel=None):
        while not cancel.is_set():  # a person who never answers on the computer
            await asyncio.sleep(0.02)
        loop.call_soon_threadsafe(prompt_closed.set)
        return None

    await hub.start("127.0.0.1", 0)
    ready = asyncio.Event()
    client = asyncio.create_task(run_client(f"ws://127.0.0.1:{hub.port}", TOKEN, desktop, "test",
                                            approver=waiting_approver, stop_key=False, reconnect=False, ready=ready))
    try:
        await asyncio.wait_for(ready.wait(), 5)
        do = build_server(hub)
        seven = next(e["id"] for e in desktop.observe()["ui_tree"] if e["name"] == "7")
        call = asyncio.create_task(do.call_tool("do", {"action": json.dumps({"action": "click", "target": seven}),
                                                       "mode": "every"}))
        for _ in range(100):
            if bot.sent:
                break
            await asyncio.sleep(0.02)
        bot.press(f"gh:{bot.rid()}:allow")
        await tg.poll_once()
        result = await asyncio.wait_for(call, 5)
        await asyncio.wait_for(prompt_closed.wait(), 5)
    finally:
        client.cancel()
        await hub.close()
    assert '"ok":true' in result.content[0].text.replace(" ", "")
    assert desktop.display == "7"
