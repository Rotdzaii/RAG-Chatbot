@echo off
setlocal
cd /d "%~dp0" || goto launch_error

set "VLU_DEV_BRANCH="
for /f "delims=" %%B in ('git branch --show-current') do set "VLU_DEV_BRANCH=%%B"
if not "%VLU_DEV_BRANCH%"=="develop" (
  echo Open start-dev.bat from the develop checkout.
  goto launch_error
)
git pull --ff-only origin develop || goto launch_error

set "VLU_DEV_REVISION="
for /f %%H in ('git rev-parse --short HEAD') do set "VLU_DEV_REVISION=%%H"
if not defined VLU_DEV_REVISION goto launch_error

set "VITE_API_BASE_URL=https://rag-chatbot-9t8s.onrender.com"
echo Opening VLU - Guide from develop %VLU_DEV_REVISION% with the Render backend.
start "VLU - Guide - develop %VLU_DEV_REVISION%" /d "%~dp0frontend" "%ComSpec%" /d /k "call npm.cmd run dev -- --mode staging --host 127.0.0.1 --port 5173 --strictPort"
if errorlevel 1 goto launch_error
exit /b 0

:launch_error
echo VLU - Guide could not launch. Check the messages above.
pause
exit /b 1
