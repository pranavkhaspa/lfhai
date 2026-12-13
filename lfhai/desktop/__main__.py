"""Desktop entrypoint: GUI by default, CLI dispatch when frozen, --selftest.

The same executable is reused as the worker launcher so a packaged (PyInstaller)
build can spawn worker subprocesses with ``<exe> worker start ...``.
"""

from __future__ import annotations

import sys

CLI_COMMANDS = {
    "worker",
    "controller",
    "gateway",
    "status",
    "nodes",
    "chat",
    "token",
    "discover",
    "node",
    "plan",
}


def main() -> None:
    args = sys.argv[1:]
    if args and args[0] in CLI_COMMANDS:
        from lfhai.cli import main as cli_main

        cli_main(args, standalone_mode=True)
        return
    if args and args[0] == "--selftest":
        from lfhai.desktop.selftest import run

        raise SystemExit(run(args[1:]))
    from lfhai.desktop.app import main as gui_main

    gui_main()


if __name__ == "__main__":
    main()
