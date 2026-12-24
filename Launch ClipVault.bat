@echo off
title ClipVault - Permanent Clipboard Vault
cd /d "%~dp0"
where pythonw >nul 2>nul
if %errorlevel%==0 (
    start "" pythonw app.py
) else (
    python app.py
)
