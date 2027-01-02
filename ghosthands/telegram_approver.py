"""Approve Ghosthands steps from your phone, through a Telegram bot that only Ghosthands uses.

Why a separate bot: the approval goes from your phone straight to this process. The agent that
asked for the step (Hermes, or Ghosthands's own model) never sees the reply and can't fake it.
Only messages from the configured chat id count; everything else is ignored.

Config (server side):
  GHOSTHANDS_TELEGRAM_TOKEN   bot token from @BotFather (a bot used for nothing else)
  GHOSTHANDS_TELEGRAM_CHAT    your numeric Telegram user id (the only person who can approve)
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import urllib.error
import urllib.request
import uuid
from typing import Any, Callable

log = logging.getLogger("ghosthands.telegram")

Call = Callable[[str, dict[str, Any]], Any]  # (method, params) -> Bot API "result"


class TelegramError(RuntimeError):
    pass


def _http_call(token: str) -> Call:
    def call(method: str, params: dict[str, Any]) -> Any:
        req = urllib.request.Request(
            f"https://api.telegram.org/bot{token}/{method}",
            data=json.dumps(params).encode(), headers={"Content-Type": "application/json"})
        timeout = float(params.get("timeout", 0)) + 15
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                body = json.loads(r.read())
        except urllib.error.HTTPError as e:  # never include the URL: it contains the token
            raise TelegramError(f"{method}: HTTP {e.code}") from None
        except urllib.error.URLError as e:
            raise TelegramError(f"{method}: {e.reason}") from None
        if not body.get("ok"):
            raise TelegramError(f"{method}: {body.get('description', 'failed')}")
        return body["result"]
    return call


class TelegramApprover:
    POLL_SECONDS = 25

    def __init__(self, chat_id: int | str, call: Call, on_stop: Callable[[], Any] | None = None):
        self.chat_id = int(chat_id)
        self._call = call
        self.on_stop = on_stop
        self._pending: dict[str, asyncio.Future] = {}
        self._offset: int | None = None
        self._poller: asyncio.Task | None = None

    @classmethod
    def from_env(cls, on_stop: Callable[[], Any] | None = None) -> "TelegramApprover | None":
        token = os.environ.get("GHOSTHANDS_TELEGRAM_TOKEN", "").strip()
        chat = os.environ.get("GHOSTHANDS_TELEGRAM_CHAT", "").strip()
        if not token or not chat:
            return None
        return cls(chat, _http_call(token), on_stop)

    async def api(self, method: str, **params: Any) -> Any:
        return await asyncio.to_thread(self._call, method, params)

    # ---- approvals ---------------------------------------------------
    async def ask(self, summary: str, reason: str, code: int, desktop: str, timeout: float = 600) -> "Ticket":
        """Send the approval message. Returns a Ticket; await ticket.answer() for True/False/None."""
        self._ensure_poller()
        rid = uuid.uuid4().hex[:12]
        fut: asyncio.Future = asyncio.get_running_loop().create_future()
        self._pending[rid] = fut
        text = (f"🖐 Ghosthands on {desktop} wants to:\n\n{summary}\n\nWhy: {reason}\n"
                f"(Also shown on the computer. First answer wins.)")
        keyboard = {"inline_keyboard": [[
            {"text": "✅ Allow", "callback_data": f"gh:{rid}:allow"},
            {"text": "❌ Deny", "callback_data": f"gh:{rid}:deny"},
        ], [{"text": "🛑 Stop everything", "callback_data": f"gh:{rid}:stop"}]]}
        try:
            msg = await self.api("sendMessage", chat_id=self.chat_id, text=text, reply_markup=keyboard)
        except Exception as e:
            self._pending.pop(rid, None)
            log.warning("could not send Telegram approval: %s", e)
            fut.set_result(None)
            return Ticket(self, rid, fut, None, text, timeout)
        return Ticket(self, rid, fut, msg.get("message_id"), text, timeout)

    def _ensure_poller(self) -> None:
        if self._poller is None or self._poller.done():
            self._poller = asyncio.create_task(self._poll_forever())

    async def _poll_forever(self) -> None:
        while True:
            try:
                await self.poll_once(self.POLL_SECONDS)
            except asyncio.CancelledError:
                raise
            except Exception as e:
                log.warning("Telegram poll failed: %s", e)
                await asyncio.sleep(5)

    async def poll_once(self, timeout: int = 0) -> None:
        params: dict[str, Any] = {"timeout": timeout, "allowed_updates": ["callback_query"]}
        if self._offset is not None:
            params["offset"] = self._offset
        for upd in await self.api("getUpdates", **params):
            self._offset = upd["update_id"] + 1
            cq = upd.get("callback_query")
            if cq:
                await self._on_button(cq)

    async def _on_button(self, cq: dict[str, Any]) -> None:
        data = str(cq.get("data", ""))
        sender = (cq.get("from") or {}).get("id")
        if sender != self.chat_id:
            log.warning("ignored an approval button from another Telegram user (%s)", sender)
            await self._answer_cb(cq, "You can't approve this.")
            return
        parts = data.split(":")
        if len(parts) != 3 or parts[0] != "gh":
            return
        _, rid, choice = parts
        fut = self._pending.get(rid)
        if not fut or fut.done():
            await self._answer_cb(cq, "This request has already been answered or expired.")
            return
        if choice == "stop":
            from .agent import StopRequested
            fut.set_exception(StopRequested())
            if self.on_stop:
                try:
                    self.on_stop()
                except Exception:
                    log.exception("stop failed")
        else:
            fut.set_result(choice == "allow")
        await self._answer_cb(cq, {"allow": "Allowed", "deny": "Denied", "stop": "Stopping"}.get(choice, "OK"))

    async def _answer_cb(self, cq: dict[str, Any], text: str) -> None:
        try:
            await self.api("answerCallbackQuery", callback_query_id=cq.get("id"), text=text)
        except Exception:
            pass

    async def close(self) -> None:
        if self._poller:
            self._poller.cancel()


class Ticket:
    """One approval request on Telegram."""

    def __init__(self, tg: TelegramApprover, rid: str, fut: asyncio.Future, message_id: int | None,
                 text: str, timeout: float):
        self.tg, self.rid, self.fut, self.message_id, self.text, self.timeout = tg, rid, fut, message_id, text, timeout

    async def answer(self) -> bool | None:
        """True = allowed, False = denied, None = no answer in time (or Telegram unreachable).
        Raises StopRequested if the person tapped Stop."""
        try:
            return await asyncio.wait_for(asyncio.shield(self.fut), self.timeout)
        except asyncio.TimeoutError:
            return None

    async def close(self, outcome: str) -> None:
        """Remove the buttons and show what happened, e.g. 'Allowed on the computer'."""
        self.tg._pending.pop(self.rid, None)
        if not self.fut.done():
            self.fut.set_result(None)
        if self.message_id is None:
            return
        try:
            await self.tg.api("editMessageText", chat_id=self.tg.chat_id, message_id=self.message_id,
                              text=f"{self.text}\n\n→ {outcome}")
        except Exception:
            pass
