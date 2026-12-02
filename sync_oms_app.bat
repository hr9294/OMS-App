@echo off
setlocal EnableExtensions EnableDelayedExpansion
echo ========================================================
echo   Syncing OMS-App across Git and Local Workspaces
echo ========================================================
python "%~dp0sync_oms_app.py" %*
set "EXIT_CODE=%ERRORLEVEL%"

set "NO_PAUSE=0"
if "!SYNC_NO_PAUSE!"=="1" set "NO_PAUSE=1"

:check_args
if [%1]==[] goto after_args
if /i "%~1"=="--no-pause" set "NO_PAUSE=1"
shift
goto check_args

:after_args
if "!NO_PAUSE!"=="0" (
    echo.
    pause
)
exit /b !EXIT_CODE!
