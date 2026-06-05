@echo off
cd /d "%~dp0"
echo [serve] 启动 opencode 终端监视器...
python dash.py
pause
