@echo off
REM ============================================================================
REM  One-command launcher for Windows.
REM
REM    scripts\run.bat              set up (first time) and process config's input folder
REM    scripts\run.bat gui          launch the offline desktop GUI
REM    scripts\run.bat <args...>    forwarded to adrc-pipeline
REM
REM  Creates a self-contained .venv on first use. No global installs, safe to re-run.
REM ============================================================================
setlocal
cd /d "%~dp0.."

where python >nul 2>nul
if errorlevel 1 (
  echo Python 3 was not found. Install Python 3.9+ from https://www.python.org/downloads/
  echo and tick "Add Python to PATH" during installation, then re-run this file.
  pause
  exit /b 1
)

if not "%ADRC_NO_UPDATE%"=="1" if not "%ADRC_UPDATED%"=="1" if exist scripts\update.py (
  python scripts\update.py
  if errorlevel 10 (
    set ADRC_UPDATED=1
    call "%~f0" %*
    exit /b %errorlevel%
  )
)

if not exist .venv (
  echo First run: setting up ^(this happens once^)...
  python -m venv --system-site-packages .venv
  call .venv\Scripts\activate.bat
  python -m pip install --upgrade pip >nul 2>nul
  echo Installing the pipeline ^(only what's missing^)...
  python -m pip install -r requirements.txt >nul
) else (
  call .venv\Scripts\activate.bat
)

if "%1"=="gui" (
  python -c "import tkinterdnd2" >nul 2>nul || python -m pip install tkinterdnd2 >nul 2>nul
)

set PYTHONPATH=%CD%\src;%PYTHONPATH%
if "%1"=="" (
  python -m adrc_aperiodic.cli run
) else (
  python -m adrc_aperiodic.cli %*
)
endlocal
