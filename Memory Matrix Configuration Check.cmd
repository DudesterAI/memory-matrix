@echo off
setlocal EnableExtensions
cd /d "%~dp0"
set "MEMORY_MATRIX_CONFIG_PATH=%LOCALAPPDATA%\Memory Matrix\config.json"
set "MEMORY_MATRIX_APP_DIR=%~dp0"
set "MEMORY_MATRIX_APP_DIR=%MEMORY_MATRIX_APP_DIR:~0,-1%"
"%~dp0runtime\python.exe" "%~dp0scripts\installed_app.py" --app-dir "%MEMORY_MATRIX_APP_DIR%" --config "%MEMORY_MATRIX_CONFIG_PATH%" check
set "MEMORY_MATRIX_CHECK_RESULT=%errorlevel%"
if not defined MEMORY_MATRIX_NO_PAUSE (
    echo.
    pause
)
exit /b %MEMORY_MATRIX_CHECK_RESULT%
