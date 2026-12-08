@echo off
setlocal
cd /d "%~dp0"
set "team_python=%~dp0.venv\Scripts\python.exe"
if not exist "%team_python%" set "team_python=python"
"%team_python%" -B -X utf8 -m wecom_sheet_sync.team_launch
set "team_result=%errorlevel%"
if not "%team_result%"=="0" pause
exit /b %team_result%
