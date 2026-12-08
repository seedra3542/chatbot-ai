@echo off
rem Stop a running Mimir server cleanly (it finishes saving, stops llama-server and makes an exit backup).
rem If it has not stopped after 30 seconds, its process and llama-server are ended.
setlocal
cd /d "%~dp0.."
if not exist ".venv\Scripts\python.exe" (
  echo The Python environment .venv was not found in %CD%.
  pause
  exit /b 1
)
".venv\Scripts\python.exe" -m server.api.run stop %*
set CODE=%ERRORLEVEL%
if not "%CODE%"=="0" pause
exit /b %CODE%
