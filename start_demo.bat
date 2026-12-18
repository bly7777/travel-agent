@echo off
cd /d "%~dp0"
echo ============================================================
echo  Travel Planning Agent - local demo
echo ============================================================
where python >nul 2>nul
if errorlevel 1 (
  echo [ERROR] Python 3.11+ not found.
  echo         Please install Python from https://www.python.org/downloads/
  echo         Tick "Add python.exe to PATH" during installation, then run this file again.
  pause
  exit /b 1
)
if not exist ".venv\Scripts\python.exe" (
  echo [1/3] Creating virtual environment .venv ...
  python -m venv .venv
  if errorlevel 1 (
    echo [ERROR] Failed to create virtual environment.
    pause
    exit /b 1
  )
  echo [2/3] Installing dependencies, this may take a few minutes ...
  ".venv\Scripts\python.exe" -m pip install --upgrade pip
  ".venv\Scripts\python.exe" -m pip install -r requirements.txt
  if errorlevel 1 (
    echo [ERROR] Dependency installation failed. Please check your network and retry.
    pause
    exit /b 1
  )
)
if not exist ".env" if exist ".env.example" (
  echo [WARN] .env not found. Copy .env.example to .env and fill in your API keys first.
)
echo [3/3] Starting Streamlit: http://localhost:8501
echo Keep this window OPEN while using the demo. Close it (or Ctrl+C) to stop the server.
echo ============================================================
".venv\Scripts\python.exe" -m streamlit run app.py --server.headless false
pause
