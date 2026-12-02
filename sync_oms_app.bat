@echo off
setlocal EnableExtensions
echo ========================================================
echo   Syncing OMS-App across Git and Local Workspaces
echo ========================================================
python "%~dp0sync_oms_app.py" %*
set "EXIT_CODE=%ERRORLEVEL%"

if "%SYNC_NO_PAUSE%"=="1" goto :skip_pause
python -c "import sys; sys.exit(0 if '--no-pause' in sys.argv[1:] else 1)" %* >nul 2>&1
if not errorlevel 1 goto :skip_pause
echo.
pause
:skip_pause
exit /b %EXIT_CODE%
