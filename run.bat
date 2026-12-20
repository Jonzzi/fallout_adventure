@echo off
setlocal
chcp 65001 >nul
cd /d "%~dp0"
where powershell >nul 2>nul
if errorlevel 1 (
  echo ОШИБКА: не найден PowerShell. Запусти run.ps1 вручную или установи зависимости командой .venv\Scripts\python.exe -m pip install -r requirements.txt.
  exit /b 2
)
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0run.ps1" %*
exit /b %ERRORLEVEL%
