@echo off
cd /d "%~dp0"
if not exist .venv\Scripts\python.exe (
  echo The virtual environment .venv is missing. Create it with Python 3.10+:
  echo   python -m venv .venv
  echo   .venv\Scripts\python -m pip install -r ai-form-test-framework\requirements.txt
  echo   .venv\Scripts\python -m playwright install chromium
  pause
  exit /b 1
)
.venv\Scripts\python run_dashboard.py
pause
