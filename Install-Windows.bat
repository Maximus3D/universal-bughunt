@echo off
setlocal

set "SCRIPT_DIR=%~dp0"
set "PS_SCRIPT=%SCRIPT_DIR%install.ps1"

if not exist "%PS_SCRIPT%" (
    echo ERROR: Could not find "%PS_SCRIPT%".
    echo Make sure you extracted the entire ZIP archive before running this installer.
    pause
    exit /b 1
)

where pwsh >nul 2>&1
if %ERRORLEVEL% EQU 0 (
    set "PS_BIN=pwsh"
) else (
    set "PS_BIN=powershell"
)

"%PS_BIN%" -NoProfile -ExecutionPolicy Bypass -File "%PS_SCRIPT%" %*
set "RC=%ERRORLEVEL%"

if "%~1"=="" (
    echo.
    pause
)

exit /b %RC%