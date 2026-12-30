@echo off
rem Cutline launcher for Windows: prefers the local .venv.
setlocal
set "ROOT=%~dp0.."
if exist "%ROOT%\.venv\Scripts\python.exe" (
  set "PY=%ROOT%\.venv\Scripts\python.exe"
) else (
  set "PY=python"
)
set "PYTHONPATH=%ROOT%;%PYTHONPATH%"
"%PY%" -m cutline.cli %*
exit /b %ERRORLEVEL%
