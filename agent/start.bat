@echo off
rem Source-tree launcher: this file sits next to agent.py (no agent\ subfolder).
chcp 65001 >nul
setlocal
if "%PERFBOX_AGENT_ID%"=="" set "PERFBOX_AGENT_ID=%COMPUTERNAME%"
where python >nul 2>nul
if errorlevel 1 (
  echo.
  echo [error] Python was not found on this PC.
  echo         Install Python 3.8+ and tick "Add python.exe to PATH".
  echo.
  pause
  exit /b 1
)
set "PYW="
py -3 -c "import tkinter" >nul 2>nul
if not errorlevel 1 set "PYW=pyw -3"
if not defined PYW (
  pythonw -c "import tkinter" >nul 2>nul
  if not errorlevel 1 set "PYW=pythonw"
)
if not defined PYW (
  echo.
  echo [warn] no Python with tkinter found - starting the console agent instead.
  echo.
  python -u -X utf8 "%~dp0agent.py" --config "%~dp0config.json" %*
  pause
  exit /b
)
start "" %PYW% -X utf8 "%~dp0gui.py" %*
exit /b
