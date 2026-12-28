@echo off
REM FaceDrop for Windows — build a single FaceDrop.exe with PyInstaller.
setlocal
cd /d "%~dp0"

where python >nul 2>nul
if %errorlevel% neq 0 (
  echo [FaceDrop] Python not found. Install Python 3.11+ first.
  pause
  exit /b 1
)

echo [FaceDrop] Installing build tools...
python -m pip install --quiet pyinstaller tkinterdnd2
if %errorlevel% neq 0 (
  echo [FaceDrop] pip install failed. Check your internet connection.
  pause
  exit /b 1
)

echo [FaceDrop] Building FaceDrop.exe ...
python -m PyInstaller --onefile --windowed --name FaceDrop ^
  --collect-all tkinterdnd2 facedrop.py
if %errorlevel% neq 0 (
  echo [FaceDrop] Build failed.
  pause
  exit /b 1
)

echo.
echo [FaceDrop] Done: dist\FaceDrop.exe
echo Copy it anywhere, or run install_autostart.bat to start it at Windows login.
pause
