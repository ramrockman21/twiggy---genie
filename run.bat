@echo off
REM Twiggy Genie - one-command start (Windows):  run.bat
cd /d %~dp0
if not exist .venv (python -m venv .venv)
call .venv\Scripts\activate
pip install -q -r requirements.txt
echo Starting Twiggy Genie on http://localhost:8000  (Ctrl+C to stop)
uvicorn app.main:app --reload --port 8000
pause
