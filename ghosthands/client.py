"""The desktop client runs on your Mac or Windows laptop: it is the agent's eyes and hands.

It never decides anything by itself. It reads the screen when asked, performs one action
when asked, and shows approval prompts to you. Press Esc twice at any time to stop.
"""
from __future__ import annotations

import asyncio
import json
import logging
import platform as _platform
import time
from typing import Any, Awaitable, Callable

from websockets.asyncio.client import connect
from websockets.exceptions import ConnectionClosed, InvalidStatus

from . import PROTOCOL_VERSION
from .backends import Backend, load_backend

log = logging.getLogger("ghosthands.client")
Approver = Callable[[str, str, int], Awaitable[bool]]


async def terminal_approver(summary: str, reason: str, code: int) -> bool:
    print(f"\n  ⚠  The agent wants to: {summary}\n     Why approval is needed: {reason}")
    answer = await asyncio.to_thread(input, f"     Type {code} to allow, or press Enter to deny: ")
    ok = answer.strip() == str(code)
    print("     Allowed." if ok else "     Denied.")
    return ok


class StopKey:
    """Esc pressed twice within a second sends stop. Needs pynput; silently absent without it."""

    def __init__(self, on_stop: Callable[[], None]):
        self.on_stop, self.last, self.listener = on_stop, 0.0, None

    def start(self) -> bool:
        try:
            from pynput import keyboard
        except Exception:
            return False

        def on_press(key: Any) -> None:
            if key == keyboard.Key.esc:
                now = time.monotonic()
                if now - self.last < 1.0:
                    self.on_stop()
                self.last = now

        self.listener = keyboard.Listener(on_press=on_press)
        self.listener.daemon = True
        self.listener.start()
        return True


async def handle(ws: Any, backend: Backend, approver: Approver, msg: dict[str, Any]) -> None:
    kind, rid = msg.get("type"), msg.get("id")
    if kind == "notify":
        print(f"[ghosthands] {msg.get('text')}")
        return
    try:
        if kind == "observe":
            obs = await asyncio.to_thread(backend.observe)
            reply = {"observation": obs}
        elif kind == "act":
            action = msg["action"]
            if action["action"] == "wait":
                await asyncio.sleep(float(action.get("seconds", 1)))
                result = {"ok": True}
            else:
                result = await asyncio.to_thread(backend.act, action)
            reply = {"result": result}
        elif kind == "approve":
            reply = {"approved": await approver(msg["summary"], msg["reason"], int(msg["code"]))}
        else:
            reply = {"error": f"unknown request {kind!r}"}
    except Exception as e:  # report, don't crash: the server decides what to do next
        log.exception("request %s failed", kind)
        reply = {"error": f"{type(e).__name__}: {e}"} if kind != "act" else {"result": {"ok": False, "error": str(e)}}
    await ws.send(json.dumps({"type": "result", "id": rid, **reply}))


async def run_client(
    url: str,
    token: str,
    backend: Backend | None = None,
    name: str | None = None,
    approver: Approver = terminal_approver,
    stop_key: bool = True,
    reconnect: bool = True,
    ready: asyncio.Event | None = None,
) -> None:
    backend = backend or load_backend("auto")
    name = name or _platform.node() or "desktop"
    loop = asyncio.get_running_loop()
    current_ws: list[Any] = []

    def send_stop() -> None:
        print("\n[ghosthands] Esc pressed twice: stopping.")
        if current_ws:
            asyncio.run_coroutine_threadsafe(current_ws[0].send(json.dumps({"type": "stop"})), loop)

    if stop_key and not StopKey(lambda: loop.call_soon_threadsafe(send_stop)).start():
        print("[ghosthands] Note: install pynput to enable the Esc-Esc stop key.")

    delay = 1.0
    while True:
        try:
            async with connect(url, max_size=64 * 1024 * 1024, open_timeout=15) as ws:
                await ws.send(json.dumps({"type": "hello", "token": token, "name": name,
                                          "platform": backend.platform, "protocol": PROTOCOL_VERSION}))
                welcome = json.loads(await ws.recv())
                if welcome.get("type") != "welcome":
                    raise RuntimeError(f"hub refused: {welcome}")
                current_ws[:] = [ws]
                delay = 1.0
                print(f"[ghosthands] Connected to {url} as '{name}' ({backend.platform}). Waiting for tasks.")
                if ready:
                    ready.set()
                async for raw in ws:
                    # one request at a time keeps actions strictly ordered
                    await handle(ws, backend, approver, json.loads(raw))
        except (ConnectionClosed, OSError, InvalidStatus, asyncio.TimeoutError) as e:
            current_ws.clear()
            reason = getattr(getattr(e, "rcvd", None), "reason", "") or str(e)
            if "bad token" in reason or "protocol mismatch" in reason:
                print(f"[ghosthands] Hub refused the connection: {reason}")
                return
            if not reconnect:
                raise
            print(f"[ghosthands] Connection lost ({reason or type(e).__name__}); retrying in {delay:.0f}s.")
            await asyncio.sleep(delay)
            delay = min(delay * 2, 30)
