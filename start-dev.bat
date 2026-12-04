@echo off
setlocal
cd /d "%~dp0frontend" || exit /b 1
set "VITE_API_BASE_URL=https://rag-chatbot-9t8s.onrender.com"
echo This frontend uses the Render backend for conversations and document management.
call npm.cmd run dev -- --mode staging --host 127.0.0.1 --port 5173 --strictPort
if errorlevel 1 (
  pause
  exit /b 1
)
endlocal
