@echo off
setlocal EnableExtensions
title LM Studio Model Sideloader
cd /d "%~dp0"

where powershell.exe >nul 2>&1
if errorlevel 1 (
    echo ERROR: Windows PowerShell was not found.
    pause
    exit /b 1
)

powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0sideload_model.ps1"
set "RC=%ERRORLEVEL%"

echo.
if "%RC%"=="0" (
    echo SIDELOAD COMPLETE
) else (
    echo SIDELOAD FAILED
)
echo.
pause
exit /b %RC%
