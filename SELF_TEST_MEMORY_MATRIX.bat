@echo off
setlocal EnableExtensions
title Memory Matrix Portable Self-Test
cd /d "%~dp0"

set "SELF_TEST_PYTHON=%~dp0.venv\Scripts\python.exe"
if defined MEMORY_MATRIX_SELF_TEST_PYTHON set "SELF_TEST_PYTHON=%MEMORY_MATRIX_SELF_TEST_PYTHON%"

if not exist "%SELF_TEST_PYTHON%" (
    echo Memory Matrix has not been set up yet.
    echo Run SETUP_MEMORY_MATRIX.bat first.
    exit /b 1
)

"%SELF_TEST_PYTHON%" -u "%~dp0scripts\portable_self_test.py"
exit /b %errorlevel%
