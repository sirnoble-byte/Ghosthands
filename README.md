# Ghosthands

[![tests](https://github.com/sirnoble-byte/ghosthands/actions/workflows/tests.yml/badge.svg)](https://github.com/sirnoble-byte/ghosthands/actions/workflows/tests.yml)

A private, open-source desktop agent. You (or another agent such as Hermes) give it a task;
it looks at your screen, clicks and types one step at a time, and asks you before anything risky.

```
 Hermes / Claude Code / any MCP agent
          │  MCP (stdio or HTTP)
          ▼
 ┌──────────── server (your VPS) ───────────┐
 │  ghosthands mcp                            │
 │   agent loop → model (Ollama or cloud)    │
 │   safety gate · password redaction        │
 │   hub (WebSocket, shared token)           │
 └───────────────▲───────────────────────────┘
                 │  WireGuard-encrypted via Headscale / Tailscale
 ┌───────────────┴───────────┐   ┌───────────────────────────┐
 │ Windows laptop            │   │ Mac                       │
 │ ghosthands client          │   │ ghosthands client          │
 │ screen + UI tree, clicks, │   │ screen + AX tree, clicks, │
 │ approvals, Esc Esc = stop │   │ approvals, Esc Esc = stop │
 └───────────────────────────┘   └───────────────────────────┘
```

The **server** decides; the **client** on each computer only reads the screen, performs one
action when asked, and shows approval prompts to you. Approvals happen on *your* screen, so
neither Hermes nor the model can approve a risky step for you.

## Status

| Part | State |
|---|---|
| Agent loop, safety gate, dry run, stop, stuck detection | done, tested |
| Password and field-content redaction (client and server) | done, tested |
| Hub + desktop client over WebSocket with token | done, tested |
| MCP server for Hermes (`run_task`, `look`, `do`, `stop`, `status`) | done, tested over real stdio |
| Screenshot scaling and click mapping | tested on a virtual 2560×1440 screen |
| Automatic tests on every push and pull request | Linux, Windows and macOS, Python 3.10 and 3.13 |
| Windows backend (UI Automation) | written, **not yet run on a real Windows PC** |
| macOS backend (Accessibility API) | written, **not yet run on a real Mac** |
| Voice (push-to-talk, local Whisper) | not started |
| Hotkey + floating bar, tray icon, pause when you touch the mouse | not started |
| Signed installers | not started |

## Try it in your browser (phone works too)

[`docs/index.html`](docs/index.html) is a self-contained playground: a simulated computer
(Calculator, Mail, Files, Sign in) that the agent drives while you watch each stage of the loop,
see exactly what the AI is given, and approve risky steps. Open the file in any browser, or turn on
GitHub Pages (Settings > Pages > Deploy from branch `main`, folder `/docs`) to get a link you can
open in Safari. Outside Claude it runs a scripted demo of four example tasks; inside Claude, Claude
can be the brain for any task.

## Try it in 10 seconds (no real desktop needed)

```bash
python -m venv .venv && . .venv/bin/activate      # Windows: .venv\Scripts\activate
pip install -e ".[dev]"
ghosthands demo        # real hub + client + agent loop, simulated calculator, scripted model
pytest -q             # 26 tests
```

## Run it for real

### 1. Make a shared token (once)
```bash
ghosthands token
```
Use the same value as `GHOSTHANDS_TOKEN` on the server and on every computer.

### 2. Server (VPS)
```bash
pip install -e ".[server]"
export GHOSTHANDS_TOKEN=...                       # from step 1
export GHOSTHANDS_MODEL_URL=http://localhost:11434/v1   # Ollama on the VPS (or any OpenAI-compatible API)
export GHOSTHANDS_MODEL=qwen2.5vl:7b
ghosthands serve --hub-host 100.64.0.1            # your VPS's Headscale/Tailscale IP: `tailscale ip -4`
```
`serve` gives you a `task>` prompt. With Hermes, use `ghosthands mcp` instead (below).

A 7B vision model needs about 16 GB of RAM on the VPS; without a GPU expect slow steps.
If Hermes drives with `look`/`do`, Hermes's own model does the thinking and you don't need Ollama at all.

### 3. Windows laptop
1. Install Python 3.12 from python.org (tick "Add python.exe to PATH").
2. In this folder:
   ```powershell
   py -m venv .venv
   .venv\Scripts\activate
   pip install -e ".[windows]"
   $env:GHOSTHANDS_TOKEN = "..."
   ghosthands client --hub ws://100.64.0.1:8765
   ```
Run it as a normal user, **not** as administrator. Antivirus may warn about an app that moves the
mouse and types. Windows won't let it click into admin windows or UAC prompts; it will ask you instead.

### 4. Mac
```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -e ".[mac]"
export GHOSTHANDS_TOKEN=...
ghosthands client --hub ws://100.64.0.1:8765
```
macOS will ask for **Accessibility** and **Screen Recording** in System Settings > Privacy & Security.
Turn them on for the app you run this from (Terminal, iTerm or VS Code) and restart that app.
macOS blocks typing into password fields; ghosthands asks you to type passwords yourself.

### Everything on one computer (no VPS)
Run `ghosthands serve` in one terminal and `ghosthands client` in another, with Ollama on the same machine.

## Connect Hermes

Add this to `~/.hermes/config.yaml` on the machine where Hermes runs, then `/reload-mcp`
(check key names against the Hermes MCP docs: https://hermes-agent.nousresearch.com/docs/reference/mcp-config-reference):

```yaml
mcp_servers:
  ghosthands:
    command: /path/to/ghosthands/.venv/bin/ghosthands
    args: ["mcp", "--hub-host", "100.64.0.1"]
    env:
      GHOSTHANDS_TOKEN: "..."
      GHOSTHANDS_MODEL_URL: "http://localhost:11434/v1"
      GHOSTHANDS_MODEL: "qwen2.5vl:7b"
    timeout: 900          # tasks can take minutes
```

Hermes then has these tools:

| Tool | What it does |
|---|---|
| `status` | connected computers, running task, model, default mode |
| `run_task(goal, mode, desktop)` | ghosthands's own model carries out the whole task |
| `look(desktop, screenshot)` | Hermes sees the screen: UI elements with ids, plus a screenshot |
| `do(action, desktop, mode)` | Hermes performs one action, e.g. `{"action":"click","target":"e12"}` |
| `stop()` | stop at once |

If Hermes runs on another machine than ghosthands, use `ghosthands mcp --transport http --http-host 100.64.0.1`
and point Hermes at `http://100.64.0.1:8000/mcp` (over the tailnet only).

## Safety

- **Modes:** `risky` (default: asks before sending, posting, paying, deleting, installing, signing in,
  typing into password fields, shell commands), `every` (asks before every step), `dry_run`
  (plans, changes nothing), `never` (only shell commands ask).
- **Approve** by typing the two-digit number shown, so a stray Enter can't approve anything.
- **Stop:** press Esc twice on the computer, or call `stop`. The screen stopping changing for 3 steps
  pauses the task; 20 steps pauses and asks.
- **Never stored:** keystrokes, typed text, screenshots or audio are not written to disk. The clients
  never read the contents of text or password fields; the server strips them again before the model
  sees anything.
- **Network:** keep the hub on your Headscale/Tailscale address. The token is checked on every
  connection; the tailnet encrypts the traffic.

## Configuration

| Variable | Default | Where |
|---|---|---|
| `GHOSTHANDS_TOKEN` | (required) | server and clients |
| `GHOSTHANDS_MODEL_URL` | `http://localhost:11434/v1` | server |
| `GHOSTHANDS_MODEL` | `qwen2.5vl:7b` | server |
| `GHOSTHANDS_MODEL_KEY` | none | server, for cloud APIs |
| `GHOSTHANDS_VISION` | `1` (send screenshots) | server |
| `GHOSTHANDS_MODE` | `risky` | server |
| `GHOSTHANDS_HUB_HOST` / `_PORT` | `127.0.0.1` / `8765` | server |
| `GHOSTHANDS_HUB` | `ws://127.0.0.1:8765` | clients |

## Project layout

```
ghosthands/
  agent.py        the loop: look → model → safety gate → act → check
  safety.py       risk rules and approval modes
  redact.py       strips field contents and passwords
  protocol.py     the JSON action schema and parser
  model.py        OpenAI-compatible client (Ollama, LM Studio, OpenRouter...) + prompt
  hub.py          server side of the WebSocket link
  client.py       desktop side: runs a backend, shows approvals, Esc-Esc stop
  mcp_server.py   MCP tools for Hermes and other agents
  backends/       windows.py, mac.py, fake.py (simulated desktop), _common.py
tests/            unit + end-to-end tests (real hub, real client, simulated desktop)
docs/index.html   browser playground (simulated computer, runs anywhere)
```

## Credits

Ideas from [OpenSky](https://github.com/saadkamal/opensky) (MIT) and
[openSkydive](https://github.com/ThinkFlowLab/openSkydive) (Apache-2.0). No code was copied from them.
ghosthands is an independent project, not affiliated with OpenAI.

## License

MIT
