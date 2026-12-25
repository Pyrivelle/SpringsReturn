@echo off
setlocal
cd /d "%~dp0"
set "PYTHONPATH=%CD%\src"
set "PYTHONNOUSERSITE=1"
if not exist ".venv\Scripts\python.exe" (
  echo SpringsReturn environment missing. See README.md.
  pause
  exit /b 1
)
if "%~1"=="" (
  start "" ".venv\Scripts\pythonw.exe" -B -m zhuangfy desktop
  exit /b
)
".venv\Scripts\python.exe" -B -m zhuangfy %*
exit /b %errorlevel%
