@echo off
setlocal EnableExtensions
cd /d "%~dp0"
set "MEMORY_MATRIX_SELF_TEST_PYTHON=%~dp0runtime\python.exe"
call "%~dp0SELF_TEST_MEMORY_MATRIX.bat"
set "MEMORY_MATRIX_SELF_TEST_RESULT=%errorlevel%"
if not defined MEMORY_MATRIX_NO_PAUSE (
    echo.
    pause
)
exit /b %MEMORY_MATRIX_SELF_TEST_RESULT%
