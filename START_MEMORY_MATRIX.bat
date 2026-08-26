@echo off
setlocal EnableExtensions
title LM Studio Memory Matrix Launcher
cd /d "%~dp0"

if not exist ".venv\Scripts\python.exe" (
    echo Memory Matrix has not been set up yet.
    echo Run SETUP_MEMORY_MATRIX.bat first.
    pause
    exit /b 1
)

if not exist "scripts\mcp_server.py" (
    echo ERROR: scripts\mcp_server.py is missing.
    pause
    exit /b 1
)

if not exist "scripts\memory_service.py" (
    echo ERROR: scripts\memory_service.py is missing.
    pause
    exit /b 1
)

echo Starting Memory Matrix...

start "Memory Matrix - MCP" cmd /k ""%CD%\.venv\Scripts\python.exe" "%CD%\scripts\mcp_server.py""

timeout /t 2 /nobreak >nul

start "Memory Matrix - Resident" cmd /k "cd /d "%CD%" && "%CD%\.venv\Scripts\python.exe" "%CD%\scripts\memory_service.py""

echo.
echo Memory Matrix started.
echo.
echo MCP window: leave running.
echo Resident window: choose 4 for INGEST + REMAIN RESIDENT.
echo.
timeout /t 5 /nobreak >nul
exit /b 0
