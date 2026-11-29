@echo off
setlocal
chcp 65001 >nul
cd /d "%~dp0.."

set "PY="
where py >nul 2>&1 && set "PY=py -3"
if not defined PY (
  where python >nul 2>&1 && set "PY=python"
)
if not defined PY (
  echo.
  echo  [ERROR] Python 3.11+ not found.
  echo          Download: https://www.python.org/downloads/windows/
  echo          Remember to check "Add python.exe to PATH".
  echo.
  pause
  exit /b 1
)

%PY% "%~dp0service.py" install %*
echo.
pause
