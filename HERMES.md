# Handoff for Hermes

The core of ghosthands is built and tested (see README "Status"). Continue from here.
Full design brief: ../desktop-agent-blueprint/hermes-brief.md (also on the blueprint page).

## Ground rules
- Run `pytest -q` before and after every change; all tests must pass.
- Test the Windows and Mac backends only in Windows Sandbox / a VM / a separate test user account,
  with `--mode dry_run` first, until the user says otherwise.
- Ask the user before using any paid API or controlling their real desktop.
- No telemetry. Never write keystrokes, typed text, screenshots or audio to disk.
- Keep everything OS-specific inside ghosthands/backends/.

## Next steps, in order
1. Real-hardware check of backends/windows.py on Windows 11 and backends/mac.py on Apple Silicon:
   `ghosthands serve` + `ghosthands client`, task "open Calculator and work out 12*7" must end with 84.
   Fix what breaks (UI Automation and AX attribute names are the likely spots).
2. Pause when the user moves the mouse or presses a key (ignore our own synthetic input).
3. Voice: push-to-talk in the client -> Silero VAD -> faster-whisper (Windows) / mlx-whisper (Apple Silicon),
   locally; approval by saying "allow" + the number.
4. Hotkey (Ctrl+Alt+Space on Windows, Ctrl+Option+Space on Mac) opening a small floating bar; tray icon.
5. (Done) GitHub Actions runs the tests on Linux, Windows and macOS for every push and pull request.
   Check the "Windows backend smoke test" step in the log for how the real Windows backend behaves.
6. Signed Windows installer and notarized Mac app; SHA256SUMS; SECURITY.md.

## Server setup Hermes can do on the VPS (with the user's go-ahead)
- Install Headscale with HTTPS on the user's domain; create a user and pre-auth keys.
- Install Ollama and pull qwen2.5vl:7b (needs ~16 GB RAM), or skip it if Hermes drives with look/do.
- Install ghosthands with `pip install -e ".[server]"` and add it to ~/.hermes/config.yaml (see README).
The user must: point the domain at the VPS, install the Tailscale app on each computer and join with
`tailscale up --login-server https://<their headscale domain>`, and grant macOS permissions.
