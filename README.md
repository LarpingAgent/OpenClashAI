# OpenClashAI

Offline replica of the Clash AI Windows app — real UI, real core, real model,
no account server required.

Everything the app needs that used to come from `api.clashais.com` is served
by a local fake server (`server/fake_server.py`) on `127.0.0.1:443`. Large
payloads (patched exe, core archive, Python runtime) are **not in this repo** —
they live in the [v1.0.0 release](../../releases/tag/v1.0.0) and are
downloaded on first run, then cached under `%LOCALAPPDATA%\OpenClashAI\payload`.

## Repo layout

```
launcher/   Rust source for CAI-Offline.exe — the one-file bootstrapper
server/     fake_server.py + TLS certs + release key (fake, localhost-only)
core/       full decrypted core source (hub, loader, console, mac012/, il/)
tools/      UIA helpers and runtime fetch script used during development
docs/       notes
```

## How it works

```
CAI-Offline.exe
  ├─ downloads Clash-AI.exe + server-bundle.zip (release assets)
  ├─ downloads python-3.13-win.zip + libs-win.zip → %LOCALAPPDATA%\Clash AI\runtime
  ├─ starts server/fake_server.py (runtime python, hidden)
  │    └─ downloads core-archive.tar once → .cache\
  └─ launches Clash AI.exe
        └─ loader → https://127.0.0.1:443/core (signed+encrypted archive)
             → unpack → clashai_hub → device consoles on :8851
```

The patched exe skips activation entirely and talks only to the local server.
The console then works exactly like the retail app: MuMu device detection via
adb, console web UI on `http://127.0.0.1:8851`, free model
`Standard Free Version` loaded from `%LOCALAPPDATA%\Clash AI\local-model`.

## Run

**Easiest:** download `CAI-Offline.exe` from the
[release](../../releases/tag/v1.0.0) and run it — it fetches everything else.

**From source:**

```bash
cd launcher
cargo +stable-x86_64-pc-windows-gnu build --release
# run target/release/cai-launcher.exe
```

You need MuMu Player 12 running with a device (same as the real app).

## What's fake vs real

| Part | Source |
|---|---|
| Window UI, hub, console, model | real binaries/source from the app |
| `/core` payload | real core archive (decrypted), re-signed with our key |
| `/status`, `/ping`, `/report`, `/runtime` | minimal local responses |
| activate / buy / redeem / notifications | not implemented (404) — auth is bypassed instead |

## Files in the release

| Asset | Purpose |
|---|---|
| `CAI-Offline.exe` | bootstrapper/launcher (this repo's `launcher/`) |
| `Clash-AI.exe` | patched retail window binary |
| `server-bundle.zip` | `fake_server.py` + certs + release key |
| `core-archive.tar` | decrypted core archive served by `/core` |
| `python-3.13-win.zip`, `libs-win.zip` | embedded Python runtime + numpy/orjson/zstandard/cryptography |
| `python-mac.zip`, `libs-mac.zip` | macOS runtime parts (served for completeness) |
| `local-model-win.zip` | torch runtime + `Standard Free Version` model weights (~740 MB unpacked) |

## Notes

- `server/release_key.pem`, `server-key.pem`, `server-cert-new.pem` are
  throwaway keys for the localhost fake server only — they sign nothing real.
- The mutex, server URL and embedded cert inside `Clash-AI.exe` are patched
  data-only; no app code was modified.
- `local-model-win.zip` unpacks the full model payload
  (`local-model/` — torch runtime + 100 MB free model weights) so a fresh
  machine needs nothing else. The bot works fully offline after first run.
