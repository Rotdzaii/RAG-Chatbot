@echo off
setlocal
powershell.exe -NoProfile -ExecutionPolicy RemoteSigned -File "%~dp0scripts\start-dev.ps1"
if errorlevel 1 (
  pause
  exit /b 1
)
endlocal
