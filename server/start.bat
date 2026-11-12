@echo off
chcp 65001 >nul
cd /d "%~dp0.."
echo PerfBox server starting on port 8765 ...
python server\app.py --port 8765 --token perfbox
pause
