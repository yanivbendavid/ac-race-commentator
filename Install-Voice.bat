@echo off
rem Race Commentator - installs the Qwen3-TTS voice (see INSTALL.md). Safe to run again.
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0install_voice.ps1" %*
echo.
pause
