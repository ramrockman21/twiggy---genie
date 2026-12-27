#!/usr/bin/env bash
# Twiggy Genie — one-command start (macOS/Linux):  ./run.sh
set -e
cd "$(dirname "$0")"
if [ ! -d .venv ]; then python3 -m venv .venv; fi
source .venv/bin/activate
pip install -q -r requirements.txt
echo "Starting Twiggy Genie on http://localhost:8000  (Ctrl+C to stop)"
exec uvicorn app.main:app --reload --port 8000
