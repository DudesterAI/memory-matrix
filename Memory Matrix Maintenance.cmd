@echo off
setlocal EnableExtensions
cd /d "%~dp0"
set "MEMORY_MATRIX_CONFIG_PATH=%LOCALAPPDATA%\Memory Matrix\config.json"
"%~dp0runtime\python.exe" "%~dp0scripts\memory_service.py" %*
