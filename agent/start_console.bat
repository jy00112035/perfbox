@echo off
chcp 65001 >nul
setlocal
if "%PERFBOX_AGENT_ID%"=="" set "PERFBOX_AGENT_ID=%COMPUTERNAME%"
echo PerfBox agent (console mode, source tree)
python -u -X utf8 "%~dp0agent.py" --config "%~dp0config.json" %*
pause
