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
  echo  [ERROR] Python 3.11+ not found. Run scripts\install.bat first.
  echo.
  pause
  exit /b 1
)

%PY% "%~dp0upgrade.py" %*
echo.
pause
