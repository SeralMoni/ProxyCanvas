@echo off
setlocal
cd /d "%~dp0"
set PYTHONPATH=%CD%\src;%CD%\..\..

echo Auto Token Tool - Weavy login/import
echo.
python -B scripts\weavy_login.py %*

echo.
pause
