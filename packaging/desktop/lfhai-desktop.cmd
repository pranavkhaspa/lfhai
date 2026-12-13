@echo off
REM Run the lfhai desktop app from source with a Windows Python (or a Bottles
REM prefix that has `pip install -e` of this repo). For a standalone binary,
REM run build-windows.ps1 instead.
setlocal
if defined LFHAI_PYTHON (
  "%LFHAI_PYTHON%" -m lfhai.desktop %*
) else (
  python -m lfhai.desktop %*
)
