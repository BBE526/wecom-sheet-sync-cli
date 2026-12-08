@echo off
setlocal
cd /d "%~dp0"
set "wifi_python=%~dp0.venv\Scripts\python.exe"
if not exist "%wifi_python%" set "wifi_python=python"
"%wifi_python%" -B -X utf8 -m wecom_sheet_sync.wifi_launch
set "wifi_result=%errorlevel%"
if not "%wifi_result%"=="0" pause
exit /b %wifi_result%
