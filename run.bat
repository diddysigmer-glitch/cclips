@echo off
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
  echo Setting up cclips for the first time...
  py -3 -m venv .venv || goto :nopy
  ".venv\Scripts\python.exe" -m pip install --upgrade pip
  ".venv\Scripts\python.exe" -m pip install -r requirements.txt || goto :fail
)
start "" ".venv\Scripts\pythonw.exe" cclips.py
exit /b 0
:nopy
echo Python 3.10+ is required. Install it from python.org and tick "Add to PATH".
pause & exit /b 1
:fail
echo Install failed. Check your internet connection and run again.
pause & exit /b 1
