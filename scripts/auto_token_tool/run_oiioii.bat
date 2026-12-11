@echo off
setlocal
cd /d "%~dp0"
set PYTHONPATH=%CD%\src;%CD%\..\..

echo Auto Token Tool - OiiOii login/import
echo.
"F:\Conda\python.exe" -B scripts\oiioii_login.py %*

echo.
pause
