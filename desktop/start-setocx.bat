@echo off
setlocal
title SETOCX
cd /d "%~dp0"
set "VENV=%LOCALAPPDATA%\SETOCX\venv"
set "PY="
for %%V in (3.12 3.13) do if not defined PY (py -%%V -c "import sys" >nul 2>nul && set "PY=py -%%V")
if not defined PY (python -c "import sys; assert (3,12)<=sys.version_info[:2]<=(3,13)" >nul 2>nul && set "PY=python")
if not defined PY (
  echo Python 3.12 or 3.13 is needed. Install it from python.org, tick "Add to PATH", then run this again.
  pause & exit /b 1
)
if not exist "%VENV%\Scripts\python.exe" (
  echo First start: setting up SETOCX. This takes a few minutes and only happens once.
  %PY% -m venv "%VENV%" || (echo Could not create the Python environment. & pause & exit /b 1)
  "%VENV%\Scripts\python.exe" -m pip install --upgrade pip
  "%VENV%\Scripts\python.exe" -m pip install -r requirements.txt || (echo Install failed. Check your internet and run again. & rmdir /s /q "%VENV%" & pause & exit /b 1)
)
set "PYTHONPATH=%~dp0;%~dp0..\tradebot"
"%VENV%\Scripts\python.exe" -m setocx_desktop.run
if errorlevel 1 pause
