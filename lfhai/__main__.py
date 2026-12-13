"""Allow ``python -m lfhai`` to run the CLI (used by the desktop app to spawn workers)."""

from lfhai.cli import main

if __name__ == "__main__":
    main()
