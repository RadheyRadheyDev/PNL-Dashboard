@echo off
REM ---------------------------------------------------------------------------
REM  D2C Profitability - Windows launcher
REM  Double-click this file. It creates a virtual environment on first run,
REM  installs dependencies, generates sample data if missing, and starts the app.
REM ---------------------------------------------------------------------------
setlocal
cd /d "%~dp0"

echo.
echo ============================================
echo   D2C Profitability Dashboard
echo ============================================
echo.

where python >nul 2>nul
if errorlevel 1 (
    echo [ERROR] Python was not found on your PATH.
    echo         Install Python 3.10 or newer from https://www.python.org/downloads/
    echo         and tick "Add python.exe to PATH" during setup.
    echo.
    pause
    exit /b 1
)

if not exist ".venv\Scripts\python.exe" (
    echo [1/4] Creating virtual environment ^(first run only^)...
    python -m venv .venv
    if errorlevel 1 (
        echo [ERROR] Could not create the virtual environment.
        pause
        exit /b 1
    )
) else (
    echo [1/4] Virtual environment found.
)

echo [2/4] Installing dependencies...
call .venv\Scripts\python.exe -m pip install --upgrade pip --quiet
call .venv\Scripts\python.exe -m pip install -r requirements.txt --quiet
if errorlevel 1 (
    echo [ERROR] Dependency install failed. Check your internet connection.
    pause
    exit /b 1
)

if not exist "data\smartbiz_orders.csv" (
    echo [3/4] Generating sample data...
    call .venv\Scripts\python.exe make_sample_data.py
) else (
    echo [3/4] Sample data present.
)

echo [4/4] Starting Streamlit on http://localhost:8501
echo.
echo     Leave this window open while you use the dashboard.
echo     To share it publicly, open a SECOND terminal and run:
echo         cloudflared tunnel --url http://localhost:8501
echo.
echo     Press Ctrl+C here to stop the server.
echo.

call .venv\Scripts\python.exe -m streamlit run app.py --server.port 8501 --server.headless true

pause
endlocal
