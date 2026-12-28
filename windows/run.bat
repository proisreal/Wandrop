@echo off
REM FaceDrop for Windows — run from source (no build needed).
setlocal
cd /d "%~dp0"

where python >nul 2>nul
if %errorlevel% neq 0 (
  echo [FaceDrop] Python not found. Install Python 3.11+ from https://www.python.org/downloads/
  echo Make sure to tick "Add python.exe to PATH" during install.
  pause
  exit /b 1
)

echo [FaceDrop] Installing tkinterdnd2 (drag-and-drop support)...
python -m pip install --quiet tkinterdnd2 2>nul
if %errorlevel% neq 0 echo [FaceDrop] Warning: tkinterdnd2 install failed - file picker fallback will be used.

echo [FaceDrop] Starting...
python facedrop.py
pause
