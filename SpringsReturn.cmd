@echo off
setlocal
cd /d "%~dp0"
if not exist "SenseVoice\.venv\Scripts\python.exe" (
  echo SpringsReturn environment missing. See README.md.
  pause
  exit /b 1
)
if "%~1"=="" (
  start "" "SenseVoice\.venv\Scripts\pythonw.exe" -m zhuangfy desktop
  exit /b
)
"SenseVoice\.venv\Scripts\python.exe" -m zhuangfy %*
