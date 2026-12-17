@echo off
chcp 65001 >nul
cd /d "%~dp0"
py -3 sync_original.py
if errorlevel 1 python sync_original.py
pause
