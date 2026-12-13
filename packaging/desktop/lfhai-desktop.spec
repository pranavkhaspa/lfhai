# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller spec for the lfhai desktop app (Linux + Windows).

Builds a single-file executable whose entrypoint is lfhai/desktop/__main__.py.
The same executable also acts as the worker launcher (it dispatches to the CLI
when invoked with ``worker start ...``), which is how "Contribute" spawns a
worker in a packaged build.
"""

import os

from PyInstaller.utils.hooks import collect_submodules

ROOT = os.path.abspath(os.path.join(SPECPATH, "..", ".."))

hiddenimports = (
    collect_submodules("lfhai")
    + collect_submodules("uvicorn")
    + collect_submodules("fastapi")
    + ["pydantic", "pydantic_core", "aiosqlite", "httpx", "httpcore",
       "psutil", "click", "anyio", "sniffio", "h11", "tls"]
)

a = Analysis(
    [os.path.join(ROOT, "lfhai", "desktop", "__main__.py")],
    pathex=[ROOT],
    binaries=[],
    datas=[],
    hiddenimports=hiddenimports,
    hookspath=[],
    runtime_hooks=[],
    excludes=["pytest", "tkinter.test", "test"],
    noarchive=False,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name="lfhai-desktop",
    debug=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
)
