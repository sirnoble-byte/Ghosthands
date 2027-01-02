"""Command line: ghosthands mcp | serve | client | run | demo | token"""
from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import secrets
import sys

from .safety import Mode


def _setup_logging(verbose: bool) -> None:
    # stderr only: in MCP stdio mode, stdout carries the protocol
    logging.basicConfig(level=logging.DEBUG if verbose else logging.INFO, stream=sys.stderr,
                        format="%(asctime)s %(name)s %(levelname)s %(message)s")


def _token(required_for_host: str) -> str:
    tok = os.environ.get("GHOSTHANDS_TOKEN", "")
    if not tok:
        sys.exit("Set GHOSTHANDS_TOKEN to a shared secret on the server and every desktop (make one with `ghosthands token`).")
    if len(tok) < 16:
        sys.exit("GHOSTHANDS_TOKEN is too short; use `ghosthands token` to make a strong one.")
    return tok


def _hub(args: argparse.Namespace):
    from .hub import Hub
    from .model import OpenAICompatible

    from .telegram_approver import TelegramApprover

    _load_env_file(os.path.expanduser("~/.ghosthands-telegram.env"))
    hub = Hub(_token(args.hub_host), OpenAICompatible.from_env(), Mode(args.mode), args.max_steps)
    hub.remote_approver = TelegramApprover.from_env(on_stop=hub.stop)
    if hub.remote_approver:
        logging.getLogger("ghosthands").info("approvals also go to Telegram chat %s", hub.remote_approver.chat_id)
    return hub


def _load_env_file(path: str) -> None:
    """KEY=value lines; variables already set in the environment win. Values are never logged."""
    try:
        with open(path) as fh:
            for line in fh:
                line = line.strip()
                if line and not line.startswith("#") and "=" in line:
                    k, v = line.split("=", 1)
                    os.environ.setdefault(k.strip(), v.strip().strip('"'))
    except FileNotFoundError:
        pass


async def _mcp(args: argparse.Namespace) -> None:
    from .mcp_server import build_server

    hub = _hub(args)
    await hub.start(args.hub_host, args.hub_port)
    server = build_server(hub)
    if args.transport == "stdio":
        await server.run_stdio_async()
    else:
        await server.run_streamable_http_async(host=args.http_host, port=args.http_port)


async def _run(args: argparse.Namespace) -> None:
    hub = _hub(args)
    await hub.start(args.hub_host, args.hub_port)
    print(f"Waiting for a desktop on ws://{args.hub_host}:{hub.port} ...", file=sys.stderr)
    await hub.wait_for_desktop(timeout=600)
    print(json.dumps(await hub.run_task(args.goal, args.mode), indent=2))
    await hub.close()


async def _serve(args: argparse.Namespace) -> None:
    hub = _hub(args)
    await hub.start(args.hub_host, args.hub_port)
    print(f"Hub on ws://{args.hub_host}:{hub.port}. Type a task and press Enter (Ctrl+C to quit).", file=sys.stderr)
    while True:
        goal = (await asyncio.to_thread(input, "task> ")).strip()
        if goal:
            print(json.dumps(await hub.run_task(goal), indent=2))


async def _client(args: argparse.Namespace) -> None:
    from .backends import load_backend
    from .client import run_client

    tok = _token("")
    await run_client(args.hub, tok, load_backend(args.backend), args.name, stop_key=not args.no_stop_key)


async def _demo(args: argparse.Namespace) -> None:
    from .demo import run_demo

    print(json.dumps(await run_demo(verbose=True), indent=2))


def main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser(prog="ghosthands", description="Private desktop agent (server + desktop client).")
    p.add_argument("-v", "--verbose", action="store_true")
    sub = p.add_subparsers(dest="cmd", required=True)

    def hub_args(sp: argparse.ArgumentParser) -> None:
        sp.add_argument("--hub-host", default=os.environ.get("GHOSTHANDS_HUB_HOST", "127.0.0.1"),
                        help="address desktops connect to; use your Tailscale/Headscale IP (100.x.y.z)")
        sp.add_argument("--hub-port", type=int, default=int(os.environ.get("GHOSTHANDS_HUB_PORT", "8765")))
        sp.add_argument("--mode", default=os.environ.get("GHOSTHANDS_MODE", "risky"), choices=[m.value for m in Mode])
        sp.add_argument("--max-steps", type=int, default=20)

    sp = sub.add_parser("mcp", help="MCP server for Hermes and other agents (also runs the hub)")
    hub_args(sp)
    sp.add_argument("--transport", default="stdio", choices=["stdio", "http"])
    sp.add_argument("--http-host", default="127.0.0.1")
    sp.add_argument("--http-port", type=int, default=8000)

    sp = sub.add_parser("serve", help="run the hub with a typed task prompt, no MCP")
    hub_args(sp)

    sp = sub.add_parser("run", help="run one task, then exit")
    hub_args(sp)
    sp.add_argument("goal")

    sp = sub.add_parser("client", help="run on your Mac or Windows PC: connects to the hub")
    sp.add_argument("--hub", default=os.environ.get("GHOSTHANDS_HUB", "ws://127.0.0.1:8765"))
    sp.add_argument("--backend", default="auto", choices=["auto", "windows", "mac", "fake"])
    sp.add_argument("--name", default=None, help="name for this desktop (default: computer name)")
    sp.add_argument("--no-stop-key", action="store_true")

    sub.add_parser("demo", help="everything on this machine with a simulated desktop and a scripted model")
    sub.add_parser("token", help="print a new random shared token")

    args = p.parse_args(argv)
    if args.cmd == "token":
        print(secrets.token_urlsafe(32))
        return
    _setup_logging(args.verbose)
    fn = {"mcp": _mcp, "serve": _serve, "run": _run, "client": _client, "demo": _demo}[args.cmd]
    try:
        asyncio.run(fn(args))
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
