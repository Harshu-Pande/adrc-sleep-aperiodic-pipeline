@echo off
REM ============================================================================
REM  DOUBLE-CLICK THIS FILE to start the ADRC sleep pipeline.
REM
REM  The first time, it quietly sets itself up (a couple of minutes), then a small
REM  app window opens. Choose the folder with your overnight .edf recordings and
REM  press one button.
REM ============================================================================
cd /d "%~dp0"

set ADRC_DEFAULT_INPUT=%USERPROFILE%\Downloads\ADRC EEG
set ADRC_DEFAULT_OUTPUT=%USERPROFILE%\Desktop\ADRC sleep results

echo ----------------------------------------------------------------
echo   Starting the ADRC sleep aperiodic pipeline.
echo   The FIRST time, setup can take about a minute. Please wait...
echo   An app window will open when it's ready.
echo   (Keep this window open while you use the app.)
echo ----------------------------------------------------------------
echo.

call scripts\run.bat gui
pause
