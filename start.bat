@echo off
chcp 65001 >nul
cd /d "%~dp0"

if exist ".venv\Scripts\python.exe" goto :configured_venv

echo [setup] Creating Python virtual environment...
py -3 -m venv .venv
if errorlevel 1 python -m venv .venv
if not exist ".venv\Scripts\python.exe" (
    echo [error] Python 3 not found. Install Python 3.11+ from https://python.org
    pause
    exit /b 1
)
echo [setup] Installing dependencies...
.venv\Scripts\python.exe -m pip install -r requirements.txt
if errorlevel 1 (
    pause
    exit /b 1
)

:configured_venv
.venv\Scripts\python.exe scripts\setup_env.py
if errorlevel 1 (
    pause
    exit /b 1
)

echo [run] Starting Reddit Auto AI Bot - press Ctrl+C to stop...
.venv\Scripts\python.exe main.py
if errorlevel 1 pause
