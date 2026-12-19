@echo off
setlocal
chcp 65001 >nul 2>&1

set "SCRIPT_DIR=%~dp0"
set "TOOL=%SCRIPT_DIR%scripts\pi_tool.py"
set "PY_CMD="

py -3 -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 8) else 1)" >nul 2>&1
if not errorlevel 1 set "PY_CMD=py -3"

if not defined PY_CMD (
    python -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 8) else 1)" >nul 2>&1
    if not errorlevel 1 set "PY_CMD=python"
)

if not defined PY_CMD (
    python3 -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 8) else 1)" >nul 2>&1
    if not errorlevel 1 set "PY_CMD=python3"
)

if not defined PY_CMD (
    echo [ERR] Python 3.8+ not found in PATH. Please install Python 3 from https://www.python.org/
    set "EXIT_CODE=1"
    goto :done
)

%PY_CMD% "%TOOL%" %*
set "EXIT_CODE=%errorlevel%"

:done
if "%~1"=="" if not "%EXIT_CODE%"=="0" (
    echo "%CMDCMDLINE%" | find /i "/c" >nul && (
        echo.
        pause
    )
)
exit /b %EXIT_CODE%
