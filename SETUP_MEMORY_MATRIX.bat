@echo off
setlocal EnableExtensions
title LM Studio Memory Matrix - First-Time Setup

cd /d "%~dp0"

echo ============================================================
echo        LM STUDIO MEMORY MATRIX - FIRST-TIME SETUP
echo ============================================================
echo.

where py >nul 2>&1
if errorlevel 1 (
    echo ERROR: Python launcher "py" was not found.
    echo Install 64-bit Python 3.11, then run this setup again.
    pause
    exit /b 1
)

py -3.11 -c "import sys; print(sys.version)" >nul 2>&1
if errorlevel 1 (
    echo ERROR: Python 3.11 was not found.
    echo Install 64-bit Python 3.11, then run this setup again.
    pause
    exit /b 1
)

if not exist ".venv\Scripts\python.exe" (
    echo [1/5] Creating private Python environment...
    py -3.11 -m venv .venv
    if errorlevel 1 goto :fail
) else (
    echo [1/5] Private Python environment already exists.
)

echo [2/5] Installing required packages...
if exist "wheelhouse\" (
    ".venv\Scripts\python.exe" -m pip install --no-index --find-links ".\wheelhouse" -r requirements.txt
) else (
    echo No local wheelhouse found. Using Internet package source.
    ".venv\Scripts\python.exe" -m pip install -r requirements.txt
)
if errorlevel 1 goto :fail

echo [3/5] Creating/repairing memory database...
if exist "create_memory_matrix_db.py" (
    ".venv\Scripts\python.exe" ".\create_memory_matrix_db.py" --db "%CD%\data\memory.db"
) else (
    ".venv\Scripts\python.exe" ".\scripts\setup_db.py"
)
if errorlevel 1 goto :fail

echo [4/5] Checking project files...
for %%F in (
    "config.json"
    "scripts\common.py"
    "scripts\ingest.py"
    "scripts\lmstudio_parser.py"
    "scripts\memory_service.py"
    "scripts\mcp_server.py"
    "scripts\search_memory.py"
) do (
    if not exist "%%~F" (
        echo ERROR: Missing %%~F
        goto :fail
    )
)

echo [5/5] Running Python import test...
".venv\Scripts\python.exe" -c "import numpy,faiss,requests,fastmcp,sqlite3; c=sqlite3.connect(':memory:'); c.execute('CREATE VIRTUAL TABLE x USING fts5(t)'); print('Python packages and SQLite FTS5: OK')"
if errorlevel 1 goto :fail

echo.
echo ============================================================
echo                   SETUP COMPLETE
echo ============================================================
echo.
echo The private Python environment was configured automatically.
echo You do NOT need to activate or manage it.
echo.
echo NEXT:
echo   1. Configure LM Studio as described in docs\LM_STUDIO_SETUP.md
echo   2. Run START_MEMORY_MATRIX.bat for normal use.
echo.
pause
exit /b 0

:fail
echo.
echo ============================================================
echo                     SETUP FAILED
echo ============================================================
echo Review the error above. No LM Studio conversations were deleted.
pause
exit /b 1
