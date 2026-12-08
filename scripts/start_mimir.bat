@echo off
rem Start Mimir (llama-server + the API on 127.0.0.1:8780). Double-click, or run from a terminal.
rem Extra arguments are passed on, e.g.  start_mimir.bat --fallback
rem Stop it with Ctrl+C in this window, or with stop_mimir.bat.
setlocal
cd /d "%~dp0.."
title Mimir server
if not exist ".venv\Scripts\python.exe" (
  echo The Python environment .venv was not found in %CD%. See README.md for setup.
  pause
  exit /b 1
)
".venv\Scripts\python.exe" -m server.api.run %*
set CODE=%ERRORLEVEL%
if not "%CODE%"=="0" (
  echo.
  echo Mimir ended with code %CODE%. Read the message above.
  pause
)
exit /b %CODE%
