"""Seamless agentic-harness integration.

Configures Claude Code, opencode and pi to talk to the lfhai gateway
(OpenAI-compatible at ``:8000``) without the user hand-editing anything.

The gateway accepts any model id and maps it to the pool's real model, so the
harnesses can use a stable alias (``lfhai-default``) regardless of what GGUF is
loaded on the cluster.
"""

from __future__ import annotations

import json
import os
import shutil
from dataclasses import dataclass, field
from pathlib import Path

ALIAS = "lfhai-default"


@dataclass
class ToolStatus:
    key: str
    label: str
    installed: bool
    path: str = ""
    hint: str = ""


@dataclass
class ConfigureResult:
    key: str
    files: list[str] = field(default_factory=list)
    env: dict[str, str] = field(default_factory=dict)
    run_command: str = ""
    notes: list[str] = field(default_factory=list)


def _home() -> Path:
    return Path.home()


def _config_dir() -> Path:
    if os.name == "nt":
        base = os.environ.get("APPDATA") or str(_home())
        return Path(base)
    return Path(os.environ.get("XDG_CONFIG_HOME") or (_home() / ".config"))


def _harness_dir() -> Path:
    d = _home() / ".lfhai" / "harness"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _which(*names: str) -> str:
    for name in names:
        path = shutil.which(name)
        if path:
            return path
    return ""


def detect_all() -> dict[str, ToolStatus]:
    return {
        "claude": ToolStatus(
            "claude", "Claude Code", bool(_which("claude")), _which("claude"),
            "Install: npm i -g @anthropic-ai/claude-code",
        ),
        "opencode": ToolStatus(
            "opencode", "opencode", bool(_which("opencode")), _which("opencode"),
            "Install: curl -fsSL https://opencode.ai/install | bash",
        ),
        "pi": ToolStatus(
            "pi", "pi harness", bool(_which("pi")), _which("pi"),
            "Set OPENAI_BASE_URL to the lfhai gateway in your pi config.",
        ),
    }


# --------------------------------------------------------------------- opencode
def _configure_opencode(openai_base: str, model: str) -> ConfigureResult:
    path = _config_dir() / "opencode" / "opencode.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    data: dict = {}
    if path.exists():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            shutil.copy2(path, path.with_suffix(".json.lfhai-bak"))
        except Exception:
            data = {}
    providers = data.setdefault("provider", {})
    providers["lfhai"] = {
        "npm": "@ai-sdk/openai-compatible",
        "name": "lfhai cluster",
        "options": {"baseURL": openai_base, "apiKey": "lfhai"},
        "models": {ALIAS: {"name": model}},
    }
    data["model"] = f"lfhai/{ALIAS}"
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    return ConfigureResult(
        key="opencode",
        files=[str(path)],
        run_command="opencode",
        notes=[f"Model alias '{ALIAS}' -> '{model}' is resolved by the gateway."],
    )


# ------------------------------------------------------------------- claude code
def _write_wrapper(name: str, env: dict[str, str], exec_cmd: str) -> str:
    d = _harness_dir()
    if os.name == "nt":
        cmd = d / f"{name}.cmd"
        lines = ["@echo off"]
        for k, v in env.items():
            lines.append(f"set {k}={v}")
        lines.append(exec_cmd + " %*")
        cmd.write_text("\r\n".join(lines) + "\r\n", encoding="utf-8")
        return str(cmd)
    sh = d / f"{name}.sh"
    lines = ["#!/usr/bin/env bash"]
    for k, v in env.items():
        lines.append(f"export {k}={json.dumps(v)}")
    lines.append(f'exec {exec_cmd} "$@"')
    sh.write_text("\n".join(lines) + "\n", encoding="utf-8")
    sh.chmod(0o755)
    return str(sh)


def _configure_claude(gateway_url: str, model: str) -> ConfigureResult:
    env = {
        "ANTHROPIC_BASE_URL": gateway_url,
        "ANTHROPIC_AUTH_TOKEN": "lfhai",
        "ANTHROPIC_API_KEY": "lfhai",
        "ANTHROPIC_MODEL": ALIAS,
        "ANTHROPIC_SMALL_FAST_MODEL": ALIAS,
    }
    wrapper = _write_wrapper("claude-lfhai", env, "claude")
    return ConfigureResult(
        key="claude",
        files=[wrapper],
        env=env,
        run_command=wrapper,
        notes=[
            "Gateway exposes an Anthropic-compatible /v1/messages bridge.",
            f"Claude's model '{ALIAS}' -> '{model}'.",
        ],
    )


# --------------------------------------------------------------------------- pi
def _configure_pi(openai_base: str, model: str) -> ConfigureResult:
    env = {
        "OPENAI_BASE_URL": openai_base,
        "OPENAI_API_BASE": openai_base,
        "OPENAI_API_KEY": "lfhai",
        "OPENAI_MODEL": ALIAS,
        "LFHAI_MODEL": model,
    }
    envfile = _harness_dir() / "pi.env"
    envfile.write_text("\n".join(f"{k}={v}" for k, v in env.items()) + "\n", encoding="utf-8")
    wrapper = _write_wrapper("pi-lfhai", env, "pi")
    return ConfigureResult(
        key="pi",
        files=[str(envfile), wrapper],
        env=env,
        run_command=wrapper,
        notes=[f"pi uses the OpenAI-compatible base URL; model alias -> '{model}'."],
    )


# ---------------------------------------------------------------- public entry
def configure(key: str, gateway_url: str, openai_base: str, model: str) -> ConfigureResult:
    key = key.lower()
    if key == "opencode":
        return _configure_opencode(openai_base, model)
    if key in ("claude", "claude-code", "claudecode"):
        return _configure_claude(gateway_url, model)
    if key == "pi":
        return _configure_pi(openai_base, model)
    raise ValueError(f"unknown harness: {key}")
