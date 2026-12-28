@echo off
REM Install FaceDrop to start automatically at Windows login.
setlocal
cd /d "%~dp0"
python autostart.py
echo.
echo To remove later:  python autostart.py --remove
pause
