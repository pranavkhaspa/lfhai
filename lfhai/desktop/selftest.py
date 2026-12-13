"""Headless self-test for the desktop integration (no GUI required).

Verifies, against a running hub:
  * hub discovery
  * controller hub/nodes/models endpoints
  * harness config writers (opencode/claude/pi) into a temp home
  * optionally an Anthropic /v1/messages round-trip through the gateway

Run: python -m lfhai.desktop --selftest [--chat]
"""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path


def _ok(msg: str) -> None:
    print(f"  \033[32mPASS\033[0m {msg}")


def _fail(msg: str) -> None:
    print(f"  \033[31mFAIL\033[0m {msg}")


def run(argv: list[str]) -> int:
    do_chat = "--chat" in argv
    failures = 0

    print("[1] discovery")
    from lfhai.desktop.discovery import advertise_ipv4, discover_hub, tailscale_ipv4

    found = discover_hub(scan=False, deadline=5.0)
    if found:
        _ok(f"found hub {found.base_url} via {found.via}")
        _ok(f"net tailscale={tailscale_ipv4()} advertise={advertise_ipv4(found.base_url)}")
    else:
        _fail("no hub discovered (is the controller running?)")
        return 1

    print("[2] controller client")
    from lfhai.desktop.client import HubClient

    client = HubClient(found.base_url)
    hub = client.hub()
    nodes = client.nodes()
    models = client.models()
    _ok(f"hub={hub.get('hostname')} cores={hub.get('cores')}")
    _ok(f"nodes={len(nodes)} online={sum(1 for n in nodes if n.get('status') == 'online')}")
    if models:
        _ok(f"models={models}")
    else:
        _fail("no models reported by pool")
        failures += 1

    print("[3] harness config writers (temp HOME)")
    from lfhai.desktop import harness

    old_home = os.environ.get("HOME")
    old_xdg = os.environ.get("XDG_CONFIG_HOME")
    old_appdata = os.environ.get("APPDATA")
    with tempfile.TemporaryDirectory() as tmp:
        os.environ["HOME"] = tmp
        os.environ["XDG_CONFIG_HOME"] = str(Path(tmp) / ".config")
        os.environ["APPDATA"] = tmp
        model = models[0] if models else "pool-model"
        for key in ("opencode", "claude", "pi"):
            try:
                res = harness.configure(
                    key,
                    gateway_url=found.gateway_url,
                    openai_base=found.openai_base,
                    model=model,
                    models=models,
                )
                for f in res.files:
                    assert Path(f).exists(), f"missing {f}"
                _ok(f"{key}: wrote {len(res.files)} file(s), run='{res.run_command}'")
            except Exception as exc:  # noqa: BLE001
                _fail(f"{key}: {exc}")
                failures += 1
        oc = (
            (Path(tmp) if os.name == "nt" else Path(tmp) / ".config") / "opencode" / "opencode.json"
        )
        try:
            data = json.loads(oc.read_text())
            assert data["provider"]["lfhai"]["options"]["baseURL"] == found.openai_base
            catalog = data["provider"]["lfhai"]["models"]
            assert len(catalog) == len(models) + 1, catalog
            _ok(f"opencode.json valid; {len(catalog)} selectable model(s)")
        except Exception as exc:  # noqa: BLE001
            _fail(f"opencode.json invalid: {exc}")
            failures += 1
    os.environ["HOME"] = old_home or ""
    if old_appdata is None:
        os.environ.pop("APPDATA", None)
    else:
        os.environ["APPDATA"] = old_appdata
    if old_xdg is None:
        os.environ.pop("XDG_CONFIG_HOME", None)
    else:
        os.environ["XDG_CONFIG_HOME"] = old_xdg

    print("[4] gateway OpenAI surface")
    import httpx

    try:
        r = httpx.get(f"{found.gateway_url}/v1/models", timeout=5)
        _ok(f"gateway /v1/models -> {r.status_code}")
    except Exception as exc:  # noqa: BLE001
        _fail(f"gateway unreachable: {exc}")
        failures += 1

    if do_chat:
        print("[5] anthropic /v1/messages bridge (live model)")
        try:
            body = {
                "model": "claude-3-5-sonnet",
                "max_tokens": 32,
                "messages": [{"role": "user", "content": "Reply with the single word: pong"}],
            }
            r = httpx.post(f"{found.gateway_url}/v1/messages", json=body, timeout=180)
            data = r.json()
            text = "".join(b.get("text", "") for b in data.get("content", []))
            _ok(f"non-stream: {text[:80]!r}")
            # streaming
            with httpx.stream(
                "POST",
                f"{found.gateway_url}/v1/messages",
                json={**body, "stream": True},
                timeout=180,
            ) as resp:
                events = [ln for ln in resp.iter_lines() if ln.startswith("event:")]
            _ok(f"stream events: {len(events)} ({events[:3]}...)")
        except Exception as exc:  # noqa: BLE001
            _fail(f"messages bridge: {exc}")
            failures += 1

    print()
    if failures:
        print(f"\033[31m{failures} check(s) failed\033[0m")
        return 1
    print("\033[32mall checks passed\033[0m")
    return 0
