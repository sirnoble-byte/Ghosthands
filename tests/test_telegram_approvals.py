"""Telegram approvals: buttons from the right person count, first answer (computer or phone) wins."""
import asyncio
import json

import pytest

from ghosthands import hub as hub_mod
from ghosthands.agent import StopRequested
from ghosthands.telegram_approver import TelegramApprover

ME = 6576754180


class FakeBot:
    """Stands in for the Telegram Bot API."""

    def __init__(self):
        self.sent, self.edits, self.answers, self.updates = [], [], [], []
        self.next_update = 1

    def press(self, data, user=ME):
        self.updates.append({"update_id": self.next_update,
                             "callback_query": {"id": f"cb{self.next_update}", "data": data, "from": {"id": user}}})
        self.next_update += 1

    def call(self, method, params):
        if method == "sendMessage":
            self.sent.append(params)
            return {"message_id": len(self.sent)}
        if method == "getUpdates":
            off = params.get("offset", 0)
            return [u for u in self.updates if u["update_id"] >= off]
        if method == "editMessageText":
            self.edits.append(params["text"])
            return True
        if method == "answerCallbackQuery":
            self.answers.append(params["text"])
            return True
        raise AssertionError(method)

    def rid(self, i=-1):
        return self.sent[i]["reply_markup"]["inline_keyboard"][0][0]["callback_data"].split(":")[1]


def make(bot, on_stop=None):
    tg = TelegramApprover(ME, bot.call, on_stop)
    tg._ensure_poller = lambda: None  # tests drive polling by hand
    return tg


async def _press_and_answer(bot, tg, data_suffix, user=ME):
    ticket = await tg.ask("click Send", "sending a message", 47, "LAPTOP")
    bot.press(f"gh:{bot.rid()}:{data_suffix}", user)
    await tg.poll_once()
    return ticket


def test_message_has_buttons_and_no_code():
    bot = FakeBot()

    async def go():
        tg = make(bot)
        await tg.ask("click Send", "sending a message", 47, "LAPTOP")
    asyncio.run(go())
    msg = bot.sent[0]
    assert msg["chat_id"] == ME and "click Send" in msg["text"] and "LAPTOP" in msg["text"]
    labels = [b["text"] for row in msg["reply_markup"]["inline_keyboard"] for b in row]
    assert labels == ["✅ Allow", "❌ Deny", "🛑 Stop everything"]


@pytest.mark.parametrize("choice,expected", [("allow", True), ("deny", False)])
def test_buttons(choice, expected):
    bot = FakeBot()

    async def go():
        tg = make(bot)
        t = await _press_and_answer(bot, tg, choice)
        return await t.answer()
    assert asyncio.run(go()) is expected


def test_other_users_are_ignored():
    bot = FakeBot()

    async def go():
        tg = make(bot)
        t = await _press_and_answer(bot, tg, "allow", user=12345)
        t.timeout = 0.05
        return await t.answer()
    assert asyncio.run(go()) is None
    assert bot.answers == ["You can't approve this."]


def test_stop_button_raises_and_calls_stop():
    bot, stopped = FakeBot(), []

    async def go():
        tg = make(bot, on_stop=lambda: stopped.append(1))
        t = await _press_and_answer(bot, tg, "stop")
        with pytest.raises(StopRequested):
            await t.answer()
    asyncio.run(go())
    assert stopped == [1]


def test_pressing_twice_only_counts_once():
    bot = FakeBot()

    async def go():
        tg = make(bot)
        t = await _press_and_answer(bot, tg, "allow")
        bot.press(f"gh:{bot.rid()}:deny")
        await tg.poll_once()
        return await t.answer()
    assert asyncio.run(go()) is True
    assert bot.answers[-1].startswith("This request has already been answered")


# ---- racing the computer and the phone --------------------------------

class FakeWS:
    def __init__(self):
        self.sent = []

    async def send(self, raw):
        self.sent.append(json.loads(raw))


def conn_with(bot, here):
    """DesktopConnection whose on-computer prompt behaves like `here` (an async fn)."""
    h = hub_mod.Hub.__new__(hub_mod.Hub)
    tg = make(bot)
    h.remote_approver = tg
    c = hub_mod.DesktopConnection(h, FakeWS(), "LAPTOP", "windows")
    c._approve_here = here
    return c, tg


def test_phone_answers_first_and_laptop_prompt_is_closed():
    bot = FakeBot()

    async def slow_here(summary, reason, code, rid=None):
        await asyncio.sleep(10)

    async def go():
        c, tg = conn_with(bot, slow_here)
        task = asyncio.create_task(c.approve("click Send", "sending", 47))
        await asyncio.sleep(0.05)
        bot.press(f"gh:{bot.rid()}:allow")
        await tg.poll_once()
        return await asyncio.wait_for(task, 2), c
    ok, c = asyncio.run(go())
    assert ok is True
    assert [m["type"] for m in c.ws.sent] == ["cancel"]
    assert bot.edits[-1].endswith("Allowed on Telegram")


def test_laptop_answers_first_and_phone_message_is_updated():
    bot = FakeBot()

    async def quick_here(summary, reason, code, rid=None):
        return False

    async def go():
        c, _ = conn_with(bot, quick_here)
        return await asyncio.wait_for(c.approve("click Send", "sending", 47), 2), c
    ok, c = asyncio.run(go())
    assert ok is False
    assert c.ws.sent == []  # nothing to cancel on the computer
    assert bot.edits[-1].endswith("Denied on the computer")


def test_no_answer_on_laptop_keeps_waiting_for_phone():
    bot = FakeBot()

    async def nobody_here(summary, reason, code, rid=None):
        return None

    async def go():
        c, tg = conn_with(bot, nobody_here)
        task = asyncio.create_task(c.approve("click Send", "sending", 47))
        await asyncio.sleep(0.05)
        assert not task.done()
        bot.press(f"gh:{bot.rid()}:allow")
        await tg.poll_once()
        return await asyncio.wait_for(task, 2)
    assert asyncio.run(go()) is True


def test_no_answer_anywhere_is_denied():
    bot = FakeBot()

    async def nobody_here(summary, reason, code, rid=None):
        return None

    async def go():
        c, tg = conn_with(bot, nobody_here)
        orig = tg.ask

        async def short_ask(*a, **k):
            t = await orig(*a, **k)
            t.timeout = 0.05
            return t
        tg.ask = short_ask
        return await asyncio.wait_for(c.approve("click Send", "sending", 47), 2)
    assert asyncio.run(go()) is False
    assert bot.edits[-1].endswith("No answer in time: denied")


def test_without_telegram_only_the_computer_is_asked():
    h = hub_mod.Hub.__new__(hub_mod.Hub)
    h.remote_approver = None
    c = hub_mod.DesktopConnection(h, FakeWS(), "LAPTOP", "windows")

    async def here(summary, reason, code, rid=None):
        return True
    c._approve_here = here
    assert asyncio.run(c.approve("x", "y", 1)) is True
