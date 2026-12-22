@echo off
setlocal
title SETOCX setup
cd /d "%~dp0"
echo.
echo  SETOCX setup
echo  Paper-only research dashboard. It cannot place trades and it is not financial advice.
echo.
if not exist "%~dp0desktop\requirements.txt" goto notextracted
if not exist "%~dp0tradebot\requirements.txt" goto notextracted
if not exist "%~dp0requirements-lock.txt" goto notextracted
if not defined SETOCX_VENV set "SETOCX_VENV=%LOCALAPPDATA%\SETOCX\venv"

echo [1/4] Looking for Python 3.12 or 3.13...
call :findpython
if defined PY goto havepython
where winget >nul 2>nul || goto nopython
echo       Not found. Installing Python 3.12 from python.org with winget (about 30 MB).
winget install --id Python.Python.3.12 -e --source winget --scope user --accept-package-agreements --accept-source-agreements
call :findpython
if not defined PY goto nopython
:havepython
echo       Found: %PY%

echo [2/4] Preparing the SETOCX environment...
if not exist "%SETOCX_VENV%" mkdir "%SETOCX_VENV%"
echo setup > "%SETOCX_VENV%\setup-incomplete"
if exist "%SETOCX_VENV%\Scripts\python.exe" goto havevenv
%PY% -m venv "%SETOCX_VENV%" || goto novenv
:havevenv

echo [3/4] Installing what SETOCX needs (several hundred MB, a few minutes)...
"%SETOCX_VENV%\Scripts\python.exe" -m pip install --quiet --disable-pip-version-check -r "%~dp0desktop\requirements.txt" -c "%~dp0requirements-lock.txt" || goto nopip
del "%SETOCX_VENV%\setup-incomplete"

echo [4/4] Creating the SETOCX shortcut on your desktop...
if defined SETOCX_NO_SHORTCUT goto done
set "SX_ROOT=%~dp0"
powershell -NoProfile -ExecutionPolicy Bypass -Command "$r=$env:SX_ROOT.TrimEnd('\'); $s=(New-Object -ComObject WScript.Shell).CreateShortcut((Join-Path ([Environment]::GetFolderPath('Desktop')) 'SETOCX.lnk')); $s.TargetPath=Join-Path $r 'desktop\start-setocx.bat'; $s.WorkingDirectory=Join-Path $r 'desktop'; $s.IconLocation=(Join-Path $r 'setocx.ico')+',0'; $s.WindowStyle=7; $s.Description='SETOCX paper-only dashboard'; $s.Save()" || echo       Could not create the shortcut. You can start SETOCX with desktop\start-setocx.bat instead.
:done
echo.
echo  Done. Keep this folder where it is, because the shortcut points to it.
if defined SETOCX_NO_START exit /b 0
echo  Starting SETOCX...
start "SETOCX" /min /d "%~dp0desktop" cmd /c .\start-setocx.bat
timeout /t 5 >nul
exit /b 0

:findpython
set "PY="
for %%V in (3.12 3.13) do if not defined PY (py -%%V -c "import sys" >nul 2>nul && set "PY=py -%%V")
if defined PY exit /b 0
python -c "import sys; assert (3,12)<=sys.version_info[:2]<=(3,13)" >nul 2>nul && set "PY=python"
if defined PY exit /b 0
for %%V in (312 313) do if not defined PY if exist "%LOCALAPPDATA%\Programs\Python\Python%%V\python.exe" set PY="%LOCALAPPDATA%\Programs\Python\Python%%V\python.exe"
for %%V in (312 313) do if not defined PY if exist "%ProgramFiles%\Python%%V\python.exe" set PY="%ProgramFiles%\Python%%V\python.exe"
exit /b 0

:notextracted
echo  Some files are missing. If you opened the ZIP, right-click it, choose "Extract All", and run setup.bat from the new folder.
goto failed
:nopython
echo  Python could not be installed automatically. Install Python 3.12 from https://www.python.org/downloads/ and run setup.bat again.
goto failed
:novenv
echo  Could not create the Python environment. Restart the PC and run setup.bat again.
goto failed
:nopip
echo  The install did not finish. Check your internet and run setup.bat again. It continues where it stopped.
:failed
echo.
pause
exit /b 1
