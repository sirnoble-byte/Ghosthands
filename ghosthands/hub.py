"""The hub runs on the server (your VPS, or this machine for testing).

Desktop clients (your Mac, your Windows laptop) connect to it over a WebSocket and
authenticate with a shared token. Run it inside your Headscale/Tailscale network so the
link is encrypted by WireGuard, and bind it to the tailnet address, not the public one.
"""
from __future__ import annotations

import asyncio
import hmac
import json
import logging
import uuid
from typing import Any

from websockets.asyncio.server import ServerConnection, serve
from websockets.exceptions import ConnectionClosed

from . import PROTOCOL_VERSION
from .agent import Agent, StopRequested
from .model import ModelClient
from .safety import Mode

log = logging.getLogger("ghosthands.hub")
MAX_MESSAGE = 64 * 1024 * 1024


class DesktopConnection:
    """Server-side handle for one connected desktop. Implements agent.Desktop."""

    def __init__(self, hub: "Hub", ws: ServerConnection, name: str, platform: str):
        self.hub, self.ws, self.name, self.platform = hub, ws, name, platform
        self.pending: dict[str, asyncio.Future] = {}

    async def request(self, kind: str, timeout: float = 60, rid: str | None = None, **payload: Any) -> dict[str, Any]:
        rid = rid or uuid.uuid4().hex
        fut: asyncio.Future = asyncio.get_running_loop().create_future()
        self.pending[rid] = fut
        try:
            await self.ws.send(json.dumps({"type": kind, "id": rid, **payload}))
            return await asyncio.wait_for(fut, timeout)
        finally:
            self.pending.pop(rid, None)

    def resolve(self, msg: dict[str, Any]) -> None:
        fut = self.pending.get(msg.get("id", ""))
        if fut and not fut.done():
            fut.set_result(msg)

    def abort_pending(self, exc: Exception) -> None:
        for fut in self.pending.values():
            if not fut.done():
                fut.set_exception(exc)

    async def observe(self) -> dict[str, Any]:
        r = await self.request("observe")
        if r.get("error"):
            raise RuntimeError(f"desktop could not read the screen: {r['error']}")
        return r["observation"]

    async def act(self, action: dict[str, Any]) -> dict[str, Any]:
        r = await self.request("act", timeout=90, action=action)
        return r.get("result", {"ok": False, "error": r.get("error", "no result")})

    async def _approve_here(self, summary: str, reason: str, code: int, rid: str | None = None) -> bool | None:
        """Ask on the computer itself. None = nobody answered there."""
        try:
            r = await self.request("approve", timeout=300, rid=rid, summary=summary, reason=reason, code=code)
        except asyncio.TimeoutError:
            return None
        if r.get("no_answer"):
            return None
        return bool(r.get("approved"))

    async def approve(self, summary: str, reason: str, code: int) -> bool:
        """Ask on the computer and, if configured, on Telegram at the same time; first answer wins.
        No answer anywhere counts as denied."""
        remote = self.hub.remote_approver
        if remote is None:
            return bool(await self._approve_here(summary, reason, code))
        rid = uuid.uuid4().hex
        ticket = await remote.ask(summary, reason, code, self.name)
        here = asyncio.create_task(self._approve_here(summary, reason, code, rid))
        phone = asyncio.create_task(ticket.answer())
        tasks, where, decision = {here: "on the computer", phone: "on Telegram"}, "", None
        try:
            pending = set(tasks)
            while pending and decision is None:
                done, pending = await asyncio.wait(pending, return_when=asyncio.FIRST_COMPLETED)
                for t in done:
                    result = t.result()  # re-raises StopRequested / ConnectionError
                    if result is not None and decision is None:
                        decision, where = result, tasks[t]
        except BaseException:
            await ticket.close("Stopped")
            raise
        finally:
            for t in tasks:
                if not t.done():
                    t.cancel()
            if where != "on the computer":
                await self.cancel_prompt(rid)
        await ticket.close(f"{'Allowed' if decision else 'Denied'} {where}" if decision is not None
                           else "No answer in time: denied")
        return bool(decision)

    async def cancel_prompt(self, rid: str) -> None:
        """Close the approval prompt on the computer (it was answered elsewhere)."""
        try:
            await self.ws.send(json.dumps({"type": "cancel", "id": rid}))
        except ConnectionClosed:
            pass

    async def notify(self, text: str) -> None:
        try:
            await self.ws.send(json.dumps({"type": "notify", "text": text}))
        except ConnectionClosed:
            pass


class Hub:
    def __init__(self, token: str, model: ModelClient, mode: Mode = Mode.RISKY, max_steps: int = 20):
        if not token:
            raise ValueError("a token is required (set GHOSTHANDS_TOKEN; make one with `ghosthands token`)")
        self.token, self.model, self.mode, self.max_steps = token, model, mode, max_steps
        self.desktops: dict[str, DesktopConnection] = {}
        self.agent: Agent | None = None
        self.current: dict[str, Any] | None = None
        self.last_result: dict[str, Any] | None = None
        self._lock = asyncio.Lock()
        self._changed = asyncio.Event()
        self.port: int | None = None
        self.remote_approver: Any = None  # e.g. TelegramApprover: approvals on your phone too

    # ---- connections -------------------------------------------------
    async def _handler(self, ws: ServerConnection) -> None:
        try:
            hello = json.loads(await asyncio.wait_for(ws.recv(), 10))
        except Exception:
            await ws.close(1008, "expected hello")
            return
        if hello.get("type") != "hello" or not hmac.compare_digest(str(hello.get("token", "")), self.token):
            log.warning("rejected a desktop with a wrong token from %s", ws.remote_address)
            await ws.close(1008, "bad token")
            return
        if hello.get("protocol") != PROTOCOL_VERSION:
            await ws.close(1008, f"protocol mismatch: hub speaks {PROTOCOL_VERSION}")
            return
        name = str(hello.get("name") or "desktop")[:40]
        conn = DesktopConnection(self, ws, name, str(hello.get("platform", "?")))
        old = self.desktops.get(name)
        if old:
            await old.ws.close(1000, "replaced by a new connection")
        self.desktops[name] = conn
        self._changed.set()
        await ws.send(json.dumps({"type": "welcome", "name": name}))
        log.info("desktop connected: %s (%s)", name, conn.platform)
        try:
            async for raw in ws:
                msg = json.loads(raw)
                if msg.get("type") == "stop":
                    log.info("stop pressed on %s", name)
                    self.stop()
                else:
                    conn.resolve(msg)
        except ConnectionClosed:
            pass
        finally:
            conn.abort_pending(ConnectionError(f"desktop {name} disconnected"))
            if self.desktops.get(name) is conn:
                del self.desktops[name]
            self._changed.set()
            log.info("desktop disconnected: %s", name)

    async def start(self, host: str = "127.0.0.1", port: int = 8765):
        self.server = await serve(self._handler, host, port, max_size=MAX_MESSAGE)
        self.port = self.server.sockets[0].getsockname()[1]
        log.info("hub listening on ws://%s:%s", host, self.port)
        return self.server

    async def close(self) -> None:
        self.server.close()
        await self.server.wait_closed()

    async def wait_for_desktop(self, name: str | None = None, timeout: float = 60) -> DesktopConnection:
        async def _wait() -> DesktopConnection:
            while True:
                d = self.pick(name)
                if d:
                    return d
                self._changed.clear()
                await self._changed.wait()
        return await asyncio.wait_for(_wait(), timeout)

    def pick(self, name: str | None = None) -> DesktopConnection | None:
        if name:
            return self.desktops.get(name)
        return next(iter(self.desktops.values()), None)

    # ---- tasks -------------------------------------------------------
    def stop(self) -> bool:
        if not self.agent:
            return False
        self.agent.stop()
        for d in self.desktops.values():
            d.abort_pending(StopRequested())
        return True

    async def run_task(self, goal: str, mode: str | None = None, desktop: str | None = None) -> dict[str, Any]:
        d = self.pick(desktop)
        if not d:
            return {"status": "error", "message": "No desktop is connected. Start `ghosthands client` on your computer."}
        if self._lock.locked():
            return {"status": "busy", "message": f"Already running: {self.current['goal'] if self.current else ''}"}
        async with self._lock:
            m = Mode(mode) if mode else self.mode
            self.agent = Agent(d, self.model, m, self.max_steps)
            self.current = {"goal": goal, "desktop": d.name, "mode": m.value}
            await d.notify(f"Starting: {goal} (mode: {m.value}). Press Esc twice to stop.")
            try:
                result = await self.agent.run(goal)
            except ConnectionError as e:
                result = {"status": "error", "message": str(e), "steps": self.agent.steps}
            finally:
                self.current, self.agent = None, None
            await d.notify(f"Finished: {result['status']}: {result['message']}")
            self.last_result = result
            return result

    def status(self) -> dict[str, Any]:
        return {
            "desktops": [{"name": d.name, "platform": d.platform} for d in self.desktops.values()],
            "running": self.current,
            "default_mode": self.mode.value,
            "remote_approvals": "telegram" if self.remote_approver else "off",
            "model": getattr(self.model, "describe", lambda: "?")(),
            "last_result": self.last_result,
        }
