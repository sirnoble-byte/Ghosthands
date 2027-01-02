"""Approval prompts: unanswered prompts deny, and the hub treats a timeout as 'denied'."""
import asyncio

from ghosthands import client, hub as hub_mod
from ghosthands.client import check_answer, default_approver, terminal_approver


def test_check_answer():
    assert check_answer("78", 78)
    assert check_answer(" 78\n", 78)
    assert not check_answer("", 78)
    assert not check_answer("7", 78)
    assert not check_answer(None, 78)  # timed out


def test_terminal_approver_times_out_as_denied(monkeypatch):
    monkeypatch.setattr(client, "_read_line", lambda prompt, timeout: None)
    assert asyncio.run(terminal_approver("open Calculator", "every step", 78, timeout=0.01)) is False


def test_terminal_approver_allows_right_code(monkeypatch):
    monkeypatch.setattr(client, "_read_line", lambda prompt, timeout: "78")
    assert asyncio.run(terminal_approver("open Calculator", "every step", 78)) is True


def test_default_approver_off_windows(monkeypatch):
    monkeypatch.setattr(client.sys, "platform", "linux")
    assert default_approver() is terminal_approver


def test_default_approver_windows_uses_popup(monkeypatch):
    monkeypatch.setattr(client.sys, "platform", "win32")
    try:
        import tkinter  # noqa: F401
    except Exception:
        return  # no Tk on this machine: terminal fallback is fine
    assert default_approver() is client.popup_approver


def test_hub_approve_timeout_is_denied(monkeypatch):
    conn = hub_mod.DesktopConnection.__new__(hub_mod.DesktopConnection)

    async def never_answers(kind, timeout=60, **payload):
        raise asyncio.TimeoutError

    conn.request = never_answers
    assert asyncio.run(conn.approve("open Calculator", "every step", 78)) is False
