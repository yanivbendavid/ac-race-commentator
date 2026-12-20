@echo off
rem Race Commentator - one-click installer and updater (see INSTALL.md). Safe to run again.
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0install.ps1" %*
echo.
pause
