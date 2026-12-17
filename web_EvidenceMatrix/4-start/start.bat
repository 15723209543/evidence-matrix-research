@echo off
chcp 65001 >nul
cd /d "%~dp0.."
start "EvidenceMatrix browser" cmd /c "timeout /t 2 /nobreak >nul & start http://127.0.0.1:8765"
py -3 "3-back\server.py"
if errorlevel 1 python "3-back\server.py"
pause
