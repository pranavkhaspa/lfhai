"""Seamless agentic-harness integration.

Configures Claude Code, opencode and pi to talk to the lfhai gateway
(OpenAI-compatible at ``:8000``) without the user hand-editing anything.

The gateway accepts any model id and maps it to the pool's real model, so the
harnesses can use a stable alias (``lfhai-default``) regardless of what GGUF is
loaded on the cluster.
"""

from __future__ import annotations

import glob
import json
import logging
import os
import shutil
from dataclasses import dataclass, field
from pathlib import Path

ALIAS = "lfhai-default"
log = logging.getLogger("lfhai.desktop.harness")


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


def _search_dirs() -> list[str]:
    """Directories where user-installed CLIs live, even under a bare GUI PATH.

    A desktop session launched from a menu often has only ``/usr/bin:/bin`` in
    ``$PATH``, so harnesses installed in ``~/.local/bin`` or ``~/.opencode/bin``
    are invisible. We always probe the usual install locations explicitly.
    """
    dirs: list[str] = []
    seen: set[str] = set()

    def add(path: str | None) -> None:
        if not path:
            return
        path = os.path.expanduser(path)
        if path and path not in seen and os.path.isdir(path):
            seen.add(path)
            dirs.append(path)

    for entry in os.environ.get("PATH", "").split(os.pathsep):
        add(entry)
    for rel in (
        ".local/bin",
        ".opencode/bin",
        ".bun/bin",
        ".npm-global/bin",
        ".cargo/bin",
        ".local/share/npm/bin",
        ".volta/bin",
        ".asdf/shims",
        "go/bin",
        "bin",
        ".deno/bin",
        ".local/share/pnpm",
    ):
        add(str(_home() / rel))
    for pattern in (
        "~/.nvm/versions/node/*/bin",
        "~/.local/share/fnm/node-versions/*/installation/bin",
        "~/.fnm/aliases/default/bin",
    ):
        for path in glob.glob(os.path.expanduser(pattern)):
            add(path)
    for rel in ("/usr/local/bin", "/usr/bin", "/bin", "/snap/bin", "/opt/homebrew/bin"):
        add(rel)
    return dirs


_SEARCH_DIRS_CACHE: list[str] | None = None


def _dirs() -> list[str]:
    global _SEARCH_DIRS_CACHE
    if _SEARCH_DIRS_CACHE is None:
        _SEARCH_DIRS_CACHE = _search_dirs()
    return _SEARCH_DIRS_CACHE


def _which(*names: str) -> str:
    exts = [""]
    if os.name == "nt":
        exts = [".exe", ".cmd", ".bat", ".ps1", ""]
    for name in names:
        if not name:
            continue
        # Absolute path given directly.
        if os.path.sep in name:
            if os.path.isfile(name):
                return name
            continue
        found = shutil.which(name)
        if found:
            return found
        for directory in _dirs():
            for ext in exts:
                candidate = os.path.join(directory, name + ext)
                if os.path.isfile(candidate) and os.access(candidate, os.X_OK):
                    return candidate
    return ""


# key -> (label, binary names, config paths that imply installation)
_HARNESSES: dict[str, tuple[str, tuple[str, ...], tuple[Path, ...]]] = {
    "claude": ("Claude Code", ("claude",), (Path(".claude"), Path(".config/claude"))),
    "opencode": ("opencode", ("opencode",), (Path(".config/opencode"), Path(".opencode"))),
    "codex": ("Codex CLI", ("codex",), (Path(".codex"),)),
    "pi": ("pi harness", ("pi",), ()),
    "aider": ("Aider", ("aider",), (Path(".aider.conf.yml"),)),
}


def _installed_config(spec_paths: tuple[Path, ...]) -> bool:
    for rel in spec_paths:
        candidate = rel if rel.is_absolute() else _home() / rel
        if candidate.exists():
            return True
    return False


def detect_all() -> dict[str, ToolStatus]:
    statuses: dict[str, ToolStatus] = {}
    for key, (label, binaries, config_paths) in _HARNESSES.items():
        binary = _which(*binaries)
        installed = bool(binary) or _installed_config(config_paths)
        hint = ""
        if not installed:
            hint = {
                "claude": "Install: npm i -g @anthropic-ai/claude-code",
                "opencode": "Install: curl -fsSL https://opencode.ai/install | bash",
                "codex": "Install: npm i -g @openai/codex",
                "pi": "Install the pi CLI, then CONNECT.",
                "aider": "Install: pipx install aider-chat",
            }.get(key, "")
        statuses[key] = ToolStatus(key, label, installed, binary, hint)
    return statuses


def detected_keys() -> list[str]:
    return [k for k, s in detect_all().items() if s.installed]


# --------------------------------------------------------------------- opencode
def _configure_opencode(
    openai_base: str, model: str, models: list[str] | None = None
) -> ConfigureResult:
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
    catalog: dict[str, dict[str, str]] = {ALIAS: {"name": f"{model} (pool auto)"}}
    for mid in models or []:
        catalog[mid] = {"name": mid}
    providers["lfhai"] = {
        "npm": "@ai-sdk/openai-compatible",
        "name": "lfhai cluster",
        "options": {"baseURL": openai_base, "apiKey": "lfhai"},
        "models": catalog,
    }
    data["model"] = f"lfhai/{ALIAS}"
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    notes = [
        f"Model alias '{ALIAS}' -> '{model}' is resolved by the gateway.",
        f"{len(catalog)} model(s) selectable: lfhai/{ALIAS}"
        + (f" + {len(catalog) - 1} pooled" if len(catalog) > 1 else ""),
    ]
    return ConfigureResult(
        key="opencode",
        files=[str(path)],
        run_command=_which("opencode") or "opencode",
        notes=notes,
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
    exe = _which("claude") or "claude"
    wrapper = _write_wrapper("claude-lfhai", env, exe)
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
    wrapper = _write_wrapper("pi-lfhai", env, _which("pi") or "pi")
    return ConfigureResult(
        key="pi",
        files=[str(envfile), wrapper],
        env=env,
        run_command=wrapper,
        notes=[f"pi uses the OpenAI-compatible base URL; model alias -> '{model}'."],
    )


# ------------------------------------------------------------------------ codex
def _configure_codex(openai_base: str, model: str) -> ConfigureResult:
    env = {
        "OPENAI_BASE_URL": openai_base,
        "OPENAI_API_BASE": openai_base,
        "OPENAI_API_KEY": "lfhai",
        "OPENAI_MODEL": ALIAS,
        "LFHAI_MODEL": model,
    }
    envfile = _harness_dir() / "codex.env"
    envfile.write_text("\n".join(f"{k}={v}" for k, v in env.items()) + "\n", encoding="utf-8")
    wrapper = _write_wrapper("codex-lfhai", env, _which("codex") or "codex")
    return ConfigureResult(
        key="codex",
        files=[str(envfile), wrapper],
        env=env,
        run_command=wrapper,
        notes=[f"Codex uses the OpenAI-compatible base URL; model alias -> '{model}'."],
    )


# ------------------------------------------------------------------------ aider
def _configure_aider(openai_base: str, model: str) -> ConfigureResult:
    env = {
        "OPENAI_BASE_URL": openai_base,
        "OPENAI_API_BASE": openai_base,
        "OPENAI_API_KEY": "lfhai",
        "LFHAI_MODEL": model,
    }
    envfile = _harness_dir() / "aider.env"
    envfile.write_text("\n".join(f"{k}={v}" for k, v in env.items()) + "\n", encoding="utf-8")
    wrapper = _write_wrapper("aider-lfhai", env, _which("aider") or "aider")
    return ConfigureResult(
        key="aider",
        files=[str(envfile), wrapper],
        env=env,
        run_command=wrapper,
        notes=[f"Aider uses the OpenAI-compatible base URL; pick model '{ALIAS}'."],
    )


# ---------------------------------------------------------------- public entry
def configure(
    key: str,
    gateway_url: str,
    openai_base: str,
    model: str,
    models: list[str] | None = None,
) -> ConfigureResult:
    key = key.lower()
    if key == "opencode":
        return _configure_opencode(openai_base, model, models)
    if key in ("claude", "claude-code", "claudecode"):
        return _configure_claude(gateway_url, model)
    if key == "codex":
        return _configure_codex(openai_base, model)
    if key == "pi":
        return _configure_pi(openai_base, model)
    if key == "aider":
        return _configure_aider(openai_base, model)
    raise ValueError(f"unknown harness: {key}")


def configure_detected(
    gateway_url: str,
    openai_base: str,
    model: str,
    models: list[str] | None = None,
) -> dict[str, ConfigureResult]:
    """Configure every installed harness automatically.

    Called as soon as a hub is discovered, so detected tools are wired to the
    pool without the user clicking anything.
    """
    results: dict[str, ConfigureResult] = {}
    for key, status in detect_all().items():
        if not status.installed:
            continue
        try:
            result = configure(key, gateway_url, openai_base, model, models)
            results[key] = result
            log.info(
                "auto-configured %s -> %s (%s)",
                status.label,
                result.run_command,
                ", ".join(result.files),
            )
        except Exception as exc:  # noqa: BLE001
            log.warning("could not auto-configure %s: %s", key, exc)
    return results
