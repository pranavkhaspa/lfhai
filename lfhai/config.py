"""Central runtime configuration and stable paths.

All components should resolve ports, URLs and on-disk locations here so that
defaults are consistent regardless of the caller's working directory. Every
value can be overridden with an environment variable.
"""

from __future__ import annotations

import os
from pathlib import Path

DEFAULT_CONTROLLER_URL = "http://localhost:8001"
DEFAULT_GATEWAY_URL = "http://localhost:8000"
DEFAULT_OLLAMA_URL = "http://localhost:11434"

CONTROLLER_PORT = 8001
GATEWAY_PORT = 8000
WORKER_PORT = 8002


def lfhai_home() -> Path:
    """Return the per-user lfhai state directory (override: LFHAI_HOME)."""
    override = os.environ.get("LFHAI_HOME")
    return Path(override) if override else Path.home() / ".lfhai"


def controller_db_path() -> str:
    """Return a stable controller database path shared by CLI and controller.

    The default lives under ``~/.lfhai/controller.db`` so a token minted with
    ``lfh token create`` is validated by ``lfh controller`` no matter which
    directory either command is launched from. ``LFHAI_DB`` wins when set.
    """
    override = os.environ.get("LFHAI_DB")
    if override:
        return override
    path = lfhai_home() / "controller.db"
    path.parent.mkdir(parents=True, exist_ok=True)
    return str(path)
