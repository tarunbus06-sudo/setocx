@echo off
title SETOCX history download - please leave open
set PYTHONUTF8=1
echo SETOCX is downloading price and news history and testing the rules.
echo This can take hours. Please leave this window open. It closes by itself.
"%LOCALAPPDATA%\SETOCX\venv\Scripts\python.exe" "%~dp0run_m5.py"
