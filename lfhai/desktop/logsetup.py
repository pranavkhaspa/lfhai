"""Desktop logging: one rotating file log plus a live sink for the GUI.

Everything the desktop app does (discovery, refresh, contribution, harness
configuration, chat) goes through ``logging`` so the Logs tab and
``~/.lfhai/logs/desktop.log`` always have a real, timestamped trail.
"""

from __future__ import annotations

import logging
import logging.handlers
import os
import sys
import threading
import traceback
from pathlib import Path
from typing import Callable

from lfhai.config import lfhai_home

_FILE_FORMAT = "%(asctime)s %(levelname)-7s %(name)s: %(message)s"
_GUI_FORMAT = "%(asctime)s %(levelname)-5s %(message)s"
_GUI_DATEFMT = "%H:%M:%S"

_configured = False
_sinks: list[Callable[[str], None]] = []


def log_dir() -> Path:
    d = lfhai_home() / "logs"
    d.mkdir(parents=True, exist_ok=True)
    return d


def log_file() -> Path:
    return log_dir() / "desktop.log"


class _CallbackHandler(logging.Handler):
    """Fan a formatted record out to registered GUI sinks."""

    def emit(self, record: logging.LogRecord) -> None:
        try:
            msg = self.format(record)
        except Exception:  # noqa: BLE001
            return
        for sink in list(_sinks):
            try:
                sink(msg)
            except Exception:  # noqa: BLE001
                pass


def add_sink(fn: Callable[[str], None]) -> None:
    _sinks.append(fn)


def get(name: str = "lfhai.desktop") -> logging.Logger:
    return logging.getLogger(name)


def setup() -> Path:
    """Configure the ``lfhai`` logger once and install crash hooks."""
    global _configured
    if _configured:
        return log_file()

    logger = logging.getLogger("lfhai")
    logger.setLevel(logging.INFO)
    logger.handlers.clear()

    fh = logging.handlers.RotatingFileHandler(
        log_file(), maxBytes=2_000_000, backupCount=4, encoding="utf-8"
    )
    fh.setFormatter(logging.Formatter(_FILE_FORMAT))
    logger.addHandler(fh)

    gui = _CallbackHandler()
    gui.setFormatter(logging.Formatter(_GUI_FORMAT, _GUI_DATEFMT))
    logger.addHandler(gui)

    logger.propagate = False
    _configured = True
    _install_excepthooks()
    logger.info(
        "desktop started (pid=%s, python=%s, log=%s)",
        os.getpid(),
        sys.version.split()[0],
        log_file(),
    )
    return log_file()


def _install_excepthooks() -> None:
    def hook(exc_type, exc, tb):  # noqa: ANN001
        get().critical(
            "Uncaught exception:\n%s",
            "".join(traceback.format_exception(exc_type, exc, tb)),
        )
        sys.__excepthook__(exc_type, exc, tb)

    sys.excepthook = hook

    def thread_hook(args):  # noqa: ANN001
        if args.exc_type is SystemExit:
            return
        name = args.thread.name if args.thread else "?"
        get().critical(
            "Uncaught thread exception in %s:\n%s",
            name,
            "".join(traceback.format_exception(args.exc_type, args.exc_value, args.exc_traceback)),
        )

    threading.excepthook = thread_hook
