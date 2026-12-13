# lfhai — Continue / Handoff

Complete context so a fresh agent can pick up without re-discovery. Last updated
for the desktop release (v0.5.0).

---

## 1. What lfhai is

lfhai pools heterogeneous machines (RTX 3060 desktop, phones, an Arduino UNO Q,
a DDR3 server) into one compute cluster so models too big for a single device can
run across them (RPC tensor parallelism via llama.cpp `ggml-rpc-server`, plus an
Ollama-backed fast lane). A **controller** tracks nodes, a **gateway** exposes
OpenAI- and Anthropic-compatible HTTP APIs, and **workers** on each machine serve
model slices / Ollama. A **desktop app** (this release) auto-discovers the hub,
can contribute the local machine, and wires coding-agent harnesses
(Claude Code / opencode / pi) to the gateway.

Repo: `git@github.com:pranavkhaspa/lfhai.git` — work branch `agent/loop`.

## 2. Topology (hub machine = "pro")

- **pro** (this machine): RTX 3060 12 GB, Ollama, controller, gateway, 2 RPC lanes.
  - LAN `192.168.29.174` ("Kumar4g" Wi-Fi), Tailscale `100.99.209.70`.
  - controller `:8001`, gateway `:8000`, both bound `0.0.0.0`.
  - RPC lanes: GPU `:8012` (11000 MB, `worker-pro-FczVMw`) and CPU `:8013`
    (12000 MB via `CUDA_VISIBLE_DEVICES=""`, `worker-pro-rQFVuQ`).
- Phones (Android app `apps/android-lite`): Infinix X6887 (Wi-Fi "Kumar 5G"
  `192.168.29.51`, also hotspot `ap0`), CPH2569.
- **UNO Q**: aarch64 Linux `uno-q`, user `arduino`, `adb 1718213099` on `usb:1-3`;
  Tailscale `100.118.76.17`, Wi-Fi `wlan0 10.23.26.98/24` riding the Infinix
  hotspot (default via `10.23.26.186`). Currently runs **no** lfhai process.
- LAN `192.168.29.0/24`, AP isolation OFF.

## 3. Boot persistence (important — already solved)

Four **systemd user** services, `linger=yes` for user `pro`, so they start at boot
**without login** (verified on reboot at 12:29:52):

- `~/.config/systemd/user/lfhai-controller.service`
- `~/.config/systemd/user/lfhai-gateway.service`  (has `Environment=LFHAI_MODEL_PREFER=bonsai-27b,qwen2.5:7b,llama3.2:3b`)
- `~/.config/systemd/user/lfhai-worker-gpu.service`
- `~/.config/systemd/user/lfhai-worker-cpu.service`

All `Restart=always`; workers `Wants=`/`After=` controller. `controller.db`
(SQLite+WAL) persists node secrets across restarts. Manage with
`systemctl --user status|restart <unit>`. `sudo -n` is NOT available (no password),
so do not try system-level units.

Logs: `/tmp/lfhai-logs/{gateway,controller,worker-gpu,worker-cpu,desktop-gui}.log`.
Note: `/tmp` is wiped on reboot; `mkdir -p /tmp/lfhai-logs` before redirecting.

## 4. Models

- GGUF on disk `/home/pro/models/`:
  - `Qwen4-35B-A3B-abliterated-Mix-31G.gguf` (30.88 GB; needs ~36.1 GiB at ×1.18).
  - `Ternary-Bonsai-2.5-27B-Uncensored-PTQ1_0.gguf` (5.6 GB).
- Ollama models (fast lane) via `:11434`; the good default is
  `MichelRosselli/bonsai-27b:Q1_0` (it is a **reasoning** model — emits hidden
  thinking chunks first; the worker drops thinking chunks). There is no real 7B;
  "7b" was a mislabel of the 27B.
- **Capacity gap:** the 35B does NOT fit (~36.1 GiB needed vs ~30 GiB pool).
  Defaults intentionally route to `bonsai-27b`. To run the 35B, add memory
  (UNO Q + phones + DDR3) or disk offload.
- CUDA+RPC build: `/home/pro/llama-b12977/llama-b12977/` (`llama-server`,
  `ggml-rpc-server`). `ggml-rpc-server` has **no `--mem`** (CPU backend reports
  ~15326 MiB regardless).

## 5. HTTP API (gateway :8000)

- OpenAI: `POST /v1/chat/completions` (non-stream + SSE), `/v1/models`.
  Model alias `lfhai-default` is resolved by `_resolve_model`: explicit real model
  → `LFHAI_DEFAULT_MODEL` → `LFHAI_MODEL_PREFER` substrings → `models[0]`.
- Anthropic bridge (for Claude Code): `POST /v1/messages` (non-stream + SSE
  OpenAI→Anthropic event translation), `POST /v1/messages/count_tokens`.
- Controller API (for the desktop client): `/api/v1/hub`, `/api/v1/nodes`,
  `/api/v1/nodes/{autojoin,join,register,heartbeat}`, `DELETE /api/v1/nodes/{id}`.
- All verified returning `pong` on both OpenAI and Anthropic surfaces, streaming
  included.

## 6. Desktop app (this release)

Package `lfhai/desktop/`:

- `discovery.py` — `discover_hub(scan, deadline)`; `candidate_hosts()` order:
  env `LFHAI_CONTROLLER` → loopback → tailnet (`tailscale status --json`) → hub AP
  `10.42.0.1` → gateway (`/proc/net/route` | `ipconfig`) → LAN `/24` scan.
  `HubDiscovery` exposes `.gateway_url` / `.openai_base`. `local_ipv4()`.
- `client.py` — `HubClient` (health/hub/nodes/models/autojoin/join), `HubError`.
- `contribution.py` — `ContributionConfig` + `Contribution` (start/stop/join,
  log pump, `wait_until_online`). Spawns `[sys.executable,"-m","lfhai","worker",
  "start", …]` in source mode, `[exe,"worker",…]` when frozen. Creds at
  `~/.lfhai/desktop-credentials.json`.
- `harness.py` — `detect_all()`, `configure(key, gateway_url, openai_base, model)`.
  Alias `lfhai-default`. Writes:
  - opencode: `~/.config/opencode/opencode.json` (provider `lfhai`,
    `@ai-sdk/openai-compatible`).
  - claude: `~/.lfhai/harness/claude-lfhai.sh` (ANTHROPIC_* env → gateway).
  - pi: `~/.lfhai/harness/pi.env` + `pi-lfhai.sh` (OPENAI_* / LFHAI_MODEL).
  - Windows uses `.cmd`.
- `app.py` — Tkinter GUI, tabs CLUSTER / CONTRIBUTE / HARNESSES / LOGS, dark theme,
  thread+queue, auto re-discovery when the hub drops.
- `selftest.py` — headless `--selftest` (and `--chat`); checks discovery, client,
  harness writers in a temp HOME, gateway `/v1/models`, Anthropic bridge.
- `__main__.py` — dispatch: CLI commands {worker,controller,gateway,status,nodes,
  chat,token,discover,node,plan} → `cli.main`; `--selftest` → selftest; else GUI.
- `lfhai/__main__.py` — `python -m lfhai` runs the CLI.

### Packaging (`packaging/desktop/`)

- `lfhai-desktop.spec` — PyInstaller onefile, entry `lfhai/desktop/__main__.py`,
  `name="lfhai-desktop"`, `console=False`, hiddenimports via `collect_submodules`
  (lfhai/uvicorn/fastapi) + pydantic/aiosqlite/httpx/psutil/click/anyio/etc.
- `build-linux.sh` — builds `dist/lfhai-desktop`, runs `--selftest`.
- `install-linux.sh` — installs to `~/.local/bin` + `.desktop` menu entry.
- `run-lfhai-desktop.sh` — source fallback launcher.
- `build-windows.ps1`, `lfhai-desktop.cmd` — Windows build/run.
- `lfhai-desktop.desktop` — menu entry.

**Status:** Linux built & tested (`dist/lfhai-desktop`, 46 MB onefile; selftest
PASS, GUI launches, binary also dispatches `worker start`).

**Windows built & tested** under Wine (Wine 11, Windows Python 3.11 in `~/.wine`
at `C:\Python311`, tkinter included): `dist-win/lfhai-desktop.exe` (18 MB onefile).
`wine dist-win/lfhai-desktop.exe --selftest` → **all checks PASS**. Rebuild:

```
wine 'C:\Python311\python.exe' -m pip install --force-reinstall --no-deps 'Z:\home\pro\lfhai'
wine 'C:\Python311\python.exe' -m PyInstaller --noconfirm --clean \
  --distpath 'Z:\home\pro\lfhai\dist-win' --workpath 'Z:\home\pro\lfhai\dist-win\build' \
  'Z:\home\pro\lfhai\packaging\desktop\lfhai-desktop.spec'
```

(`build-windows.ps1` does the same on a real Windows box.)

## 7. Android app

`apps/android-lite/` (com.lfhai.node) — raw `adb`/`uiautomator` driven client.
Build: `packaging/android/build-lite-apk.sh`. Current final APK:
`lfhai-node-0.4.2-wifi.apk` (network-first controller discovery, rejoin after 3
misses, bold-black UI). Install quirks: Play Protect off
(`settings put global verifier_verify_adb_installs 0`,
`package_verifier_enable 0`), `adb install --no-incremental -r -t`, uninstall first
on signature mismatch. Not debuggable → use `uiautomator dump` + `input tap/text`.

## 8. Environment / gotchas

- venv `/home/pro/.lfhai/venv` (editable install → repo edits live). `lfh` =
  `.../venv/bin/lfh`. Python 3.14.4. tkinter 8.6, pyinstaller present.
- `lfh` global options **before** subcommand: `lfh -c http://127.0.0.1:8001 status`.
- Join tokens single-use: `lfh token create --host 100.99.209.70 --ttl-hours 24`.
- Background procs need `setsid … & disown` (otherwise the tool kills the group).
- Gateway `:8000` IS reachable from phones over Wi-Fi (earlier `toybox nc` was a
  false negative). GUI tooling: `grim`, `import`; `DISPLAY=:0`,
  `WAYLAND_DISPLAY=wayland-1`. No `xdotool`/`wmctrl`.
- The current coding model **cannot view images** — validate via logs/HTTP, not
  screenshots.

## 9. What is DONE

- Controller/gateway/worker core, RPC pooling, planner, credentials, discovery.
- Ollama fast lane + thinking-chunk stripping + keep_alive/num_ctx tuning.
- Anthropic `/v1/messages` bridge + OpenAI alias resolution in the gateway.
- `worker.py` `model_refresh_loop` (20 s re-inventory + re-register) — fixes the
  post-reboot "only 2 models" boot race (Ollama not ready when worker scanned).
- Boot autostart (4 systemd user services, no login needed) — verified on reboot.
- Stale offline registry nodes pruned (`DELETE /api/v1/nodes/{id}`).
- Desktop app (Linux **and Windows**) built, tested, packaged; Windows exe
  produced + selftest-verified under Wine (Windows Python 3.11).
- Android 0.4.2-wifi APK built & tested end-to-end over Wi-Fi (chat round-trip).

## 10. What is PENDING / next

- Bring the UNO Q into the pool (start a worker; it's on the Infinix hotspot —
  better to put it on Kumar4g or keep Tailscale).
- Close the 35B capacity gap (add UNO Q/phones/DDR3 memory or disk offload).
- Optional: Tailscale on phones for off-LAN discovery.

## 11. Release

Final desktop/cluster release on GitHub with assets:
- `lfhai-desktop` (Linux onefile)
- `lfhai-desktop.exe` (Windows onefile)
- `lfhai-node-0.4.2-wifi.apk` (Android)

Old releases and stale `dist/` APKs are removed; only the current build of each
platform is kept.

## 12. Quick commands

```bash
# cluster status
lfh -c http://127.0.0.1:8001 status
curl -s localhost:8001/api/v1/nodes | python3 -m json.tool

# run / validate the desktop app
python -m lfhai.desktop --selftest
python -m lfhai.desktop            # GUI
bash packaging/desktop/build-linux.sh
bash packaging/desktop/install-linux.sh && lfhai-desktop

# talk to the gateway
curl -s localhost:8000/v1/models | python3 -m json.tool
curl -s -X POST localhost:8000/v1/messages -H 'content-type: application/json' \
  -d '{"model":"claude-3","max_tokens":16,"messages":[{"role":"user","content":"hi"}]}'

# services
systemctl --user restart lfhai-gateway lfhai-worker-gpu lfhai-worker-cpu
```

## 13. Laptop CPU-RPC lane (tailnet 100.73.196.13)

The 8 GB Linux laptop now contributes a real CPU RPC shard (previously Ollama-only).

- Node `worker-pro-D9rxOw`, worker API `:8011`, RPC `100.73.196.13:50055` (cpu, 4608 MiB).
- Persistent via systemd **user** unit `lfhai-worker-laptop.service` (`Restart=always`,
  `ExecStartPre` waits for the `tailscale0` IP); `loginctl enable-linger pro` = yes
  (worked without sudo).
- Creds: `/home/pro/.lfhai/rpc-laptop-creds.json` (token via
  `lfh token create --host 100.99.209.70`).
- llama.cpp CPU binaries copied from pro to `/home/pro/llama-rpc/`
  (`ggml-rpc-server` + `libggml.so.1*`, `libggml-base.so.1*`, `libggml-rpc.so`,
  `libggml-cpu-*.so`; the 232 MB `libggml-cuda.so` was omitted). Runs CPU-only.
- Venv repair (system Python upgraded 3.13→3.14, breaking the venv): re-pinned
  `~/.lfhai/venv/bin/python3` → `/usr/bin/python3.13` and symlinked
  `site-packages/lfhai` → `/home/pro/lfhai/lfhai` so repo edits are live.
- Deleted stale laptop rows `worker-pro-hubollama-H1_PUg` and `worker-pro-hvw6Xw`.

Capacity math for `Qwen4-35B-A3B-abliterated-Mix-31G` (required 37030 MiB / 36.16 GiB):
online pool = 29144 MiB / 28.46 GiB = pro gpu 11000 + pro cpu 12000 + uno-q 1536 +
laptop 4608. Adding **both** phones (+4096 each) → 37336 MiB / 36.46 GiB → fits with
~306 MiB margin. **One phone is not enough** (33240 MiB). At setup time only the
Infinix was reachable; the CPH2569 was absent.

The laptop advertises 4608 MiB vs ~4.6 GB free, but placement uses at most ~85% of each
lane's budget (`required = 1.18 × model_size`), so actual laptop weight use ≈ 3.9 GB.

Restart / logs:
```bash
systemctl --user restart lfhai-worker-laptop.service
journalctl --user -u lfhai-worker-laptop.service -n 40
```
