#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "$0")"

if [ ! -x ".venv/bin/python" ]; then
    echo "[setup] Creating Python virtual environment (.venv)..."
    python3 -m venv .venv
    echo "[setup] Installing dependencies..."
    .venv/bin/python -m pip install --upgrade pip
    .venv/bin/python -m pip install -r requirements.txt
fi

.venv/bin/python scripts/setup_env.py

echo "[run] Starting Reddit Auto AI Bot (Ctrl+C to stop)..."
exec .venv/bin/python main.py
