@echo off
chcp 65001 >nul
cd /d "%~dp0.."
rem =====================================================================
rem PerfBox server launcher (double-click to start).
rem   Port 8765, shared token "perfbox" (web page, executor app, recorder app).
rem
rem --run-logcat-devices: whitelist of capture devices allowed to record
rem   run logs. Comma separated, EXACT string match against the device value
rem   bound to the station in the web UI (keep the port suffix if present).
rem   Values below were read from the stations table on 2026-11-24:
rem     3EP7N18B16035382      station 2 "2"        USB serial
rem     192.168.31.48         station 3 "small TV"
rem     192.168.3.5:5555      station 4 "big TV"   (still an old-subnet
rem                           address; update the station binding first if
rem                           that box moved, then update this list)
rem     192.168.31.149:5555   station 6 "display Huanpu"
rem     192.168.31.48:5555    station 7 "Huanpu TV"
rem
rem   When a phone or IP changes: rebind the device on the station page first,
rem   then change the same string here. A missing entry only disables log
rem   capture for that station; sampling and recording keep working.
rem   Remove the argument entirely to disable automatic log capture.
rem
rem   Retention flags below are the V1 product defaults and are written out
rem   explicitly so the effective policy is visible in this file:
rem     --keep-days 30       samples/errors/events
rem     --log-days 14        run log segments
rem     --log-gb 20          run log size cap
rem     --artifact-days 14   failed-run videos
rem     --artifact-gb 80     video size cap
rem   The server prints the effective policy at startup.
rem
rem   Keep this file ASCII-only: Chinese comments can be split by cmd's
rem   codepage handling and then executed as commands.
rem =====================================================================
echo PerfBox server starting on port 8765 ...
python server\app.py --port 8765 --token perfbox --keep-days 30 --log-days 14 --log-gb 20 --artifact-days 14 --artifact-gb 80 --run-logcat-devices "3EP7N18B16035382,192.168.31.48,192.168.3.5:5555,192.168.31.149:5555,192.168.31.48:5555"
pause
