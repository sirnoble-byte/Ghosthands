"""The desktop client runs on your Mac or Windows laptop: it is the agent's eyes and hands.

It never decides anything by itself. It reads the screen when asked, performs one action
when asked, and shows approval prompts to you. Press Esc twice at any time to stop.
"""
from __future__ import annotations

import asyncio
import json
import logging
import inspect
import platform as _platform
import sys
import threading
import time
from typing import Any, Awaitable, Callable

from websockets.asyncio.client import connect
from websockets.exceptions import ConnectionClosed, InvalidStatus

from . import PROTOCOL_VERSION
from .backends import Backend, load_backend

log = logging.getLogger("ghosthands.client")
Approver = Callable[..., Awaitable["bool | None"]]  # (summary, reason, code[, cancel]) -> True/False/None=no answer


# Unanswered prompts deny themselves before the hub gives up (hub waits 300 s), so a prompt
# nobody saw can never block the client or be approved later for a request that is gone.
APPROVAL_TIMEOUT = 240.0


def _read_line(prompt: str, timeout: float, cancel: threading.Event | None = None) -> str | None:
    """input() with a deadline. Returns None on timeout or cancel (a plain input() thread can't be cancelled)."""
    print(prompt, end="", flush=True)
    deadline = time.monotonic() + timeout
    cancel = cancel or threading.Event()
    if sys.platform == "win32":
        import msvcrt
        buf = ""
        while time.monotonic() < deadline and not cancel.is_set():
            if not msvcrt.kbhit():
                time.sleep(0.05)
                continue
            ch = msvcrt.getwch()
            if ch in ("\r", "\n"):
                print()
                return buf
            if ch == "\b":
                if buf:
                    buf = buf[:-1]
                    print("\b \b", end="", flush=True)
            elif ch in ("\x00", "\xe0"):
                msvcrt.getwch()  # arrow / function key: ignore its second code
            elif ch.isprintable():
                buf += ch
                print(ch, end="", flush=True)
        print()
        return None
    import select
    while time.monotonic() < deadline and not cancel.is_set():
        ready, _, _ = select.select([sys.stdin], [], [], 0.2)
        if ready:
            return sys.stdin.readline()
    print()
    return None


def check_answer(answer: str | None, code: int) -> bool:
    return answer is not None and answer.strip() == str(code)


def _outcome(answer: str | None, code: int, cancel: threading.Event | None) -> bool | None:
    if answer is None:
        print("     Answered elsewhere (Telegram)." if cancel and cancel.is_set() else "     No answer here in time.")
        return None
    ok = check_answer(answer, code)
    print("     Allowed." if ok else "     Denied.")
    return ok


async def terminal_approver(summary: str, reason: str, code: int, timeout: float = APPROVAL_TIMEOUT,
                            cancel: threading.Event | None = None) -> bool | None:
    print(f"\n  ⚠  The agent wants to: {summary}\n     Why approval is needed: {reason}")
    answer = await asyncio.to_thread(_read_line, f"     Type {code} to allow, or press Enter to deny: ", timeout, cancel)
    return _outcome(answer, code, cancel)


def _popup(summary: str, reason: str, code: int, timeout: float, cancel: threading.Event | None = None) -> str | None:
    """Small always-on-top window, so the prompt can't hide behind other windows."""
    import tkinter as tk
    result: list[str | None] = [None]
    root = tk.Tk()
    root.title("Ghosthands: approval needed")
    root.attributes("-topmost", True)
    root.resizable(False, False)
    pad = {"padx": 16, "pady": 6}
    tk.Label(root, text="The agent wants to:", font=("Segoe UI", 10)).pack(anchor="w", **pad)
    tk.Label(root, text=summary, font=("Segoe UI", 12, "bold"), wraplength=420, justify="left").pack(anchor="w", padx=16)
    tk.Label(root, text=f"Why: {reason}", font=("Segoe UI", 9), fg="#555").pack(anchor="w", **pad)
    tk.Label(root, text=f"Type {code} and press Allow. Anything else denies.", font=("Segoe UI", 10)).pack(anchor="w", **pad)
    entry = tk.Entry(root, font=("Segoe UI", 14), width=6, justify="center")
    entry.pack(pady=4)
    row = tk.Frame(root)
    row.pack(pady=10)

    def finish(value: str | None) -> None:
        result[0] = value
        root.destroy()

    tk.Button(row, text="Allow", width=10, command=lambda: finish(entry.get())).pack(side="left", padx=6)
    tk.Button(row, text="Deny", width=10, command=lambda: finish("")).pack(side="left", padx=6)
    root.bind("<Return>", lambda _e: finish(entry.get()))
    root.bind("<Escape>", lambda _e: finish(""))
    root.protocol("WM_DELETE_WINDOW", lambda: finish(""))
    root.after(int(timeout * 1000), lambda: finish(None))

    def watch_cancel() -> None:  # answered on Telegram: close this window
        if cancel is not None and cancel.is_set():
            finish(None)
        else:
            root.after(200, watch_cancel)

    root.after(200, watch_cancel)
    root.bell()
    root.lift()
    root.after(50, lambda: (root.focus_force(), entry.focus_set()))
    root.mainloop()
    return result[0]


async def popup_approver(summary: str, reason: str, code: int, timeout: float = APPROVAL_TIMEOUT,
                         cancel: threading.Event | None = None) -> bool | None:
    print(f"\n  ⚠  The agent wants to: {summary}  (approval window opened on screen)")
    answer = await asyncio.to_thread(_popup, summary, reason, code, timeout, cancel)
    return _outcome(answer, code, cancel)


def default_approver() -> "Approver":
    """On Windows, an on-top popup (the console is easily hidden behind other windows);
    elsewhere the terminal prompt (Tk must run on the main thread on macOS)."""
    if sys.platform == "win32":
        try:
            import tkinter  # noqa: F401
            return popup_approver
        except Exception:
            pass
    return terminal_approver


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


def _accepts_cancel(approver: Approver) -> bool:
    try:
        return "cancel" in inspect.signature(approver).parameters
    except (TypeError, ValueError):
        return False


async def handle(ws: Any, backend: Backend, approver: Approver, msg: dict[str, Any],
                 cancel: threading.Event | None = None) -> None:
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
            args = (msg["summary"], msg["reason"], int(msg["code"]))
            answer = await (approver(*args, cancel=cancel) if _accepts_cancel(approver) else approver(*args))
            reply = {"approved": bool(answer), "no_answer": answer is None}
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
    approver: Approver | None = None,
    stop_key: bool = True,
    reconnect: bool = True,
    ready: asyncio.Event | None = None,
) -> None:
    backend = backend or load_backend("auto")
    approver = approver or default_approver()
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
                cancels: dict[str, threading.Event] = {}
                prompts: set[asyncio.Task] = set()
                async for raw in ws:
                    msg = json.loads(raw)
                    if msg.get("type") == "cancel":  # approval answered on Telegram: close the prompt
                        ev = cancels.get(msg.get("id", ""))
                        if ev:
                            ev.set()
                        continue
                    if msg.get("type") == "approve":
                        # runs alongside the read loop, so a cancel can reach it
                        ev = cancels.setdefault(msg.get("id", ""), threading.Event())
                        t = asyncio.create_task(handle(ws, backend, approver, msg, ev))
                        prompts.add(t)
                        t.add_done_callback(lambda t, rid=msg.get("id", ""): (prompts.discard(t), cancels.pop(rid, None)))
                        continue
                    # everything else one at a time, which keeps actions strictly ordered
                    await handle(ws, backend, approver, msg)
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
