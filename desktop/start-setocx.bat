@echo off
setlocal
title SETOCX
cd /d "%~dp0"
if not defined SETOCX_VENV set "SETOCX_VENV=%LOCALAPPDATA%\SETOCX\venv"
if not exist "%SETOCX_VENV%\Scripts\python.exe" goto setup
if exist "%SETOCX_VENV%\setup-incomplete" goto setup
set "PYTHONPATH=%~dp0;%~dp0..\tradebot"
"%SETOCX_VENV%\Scripts\python.exe" -m setocx_desktop.run
if errorlevel 1 pause
exit /b

:setup
"%~dp0..\setup.bat"
