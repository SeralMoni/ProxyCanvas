@echo off
setlocal
cd /d "%~dp0"
set PYTHONPATH=%CD%\src;%CD%\..\..

echo Auto Token Tool - Kavilo chain login/import
echo.
"F:\Conda\python.exe" -B scripts\kavilo_login.py --chain %*

echo.
pause
