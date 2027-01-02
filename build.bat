@echo off
REM Builds dist\cclips\cclips.exe (no Python needed to run it).
cd /d "%~dp0"
py -3 -m venv .venv
".venv\Scripts\python.exe" -m pip install -r requirements.txt pyinstaller || exit /b 1
".venv\Scripts\python.exe" -m PyInstaller --noconfirm --windowed --name cclips --icon assets\cclips.ico --add-data "assets;assets" --collect-submodules pynput --hidden-import pyaudiowpatch --hidden-import PySide6.QtSvg cclips.py || exit /b 1
echo.
echo Done: dist\cclips\cclips.exe
echo Optional: copy ffmpeg.exe and ffprobe.exe into dist\cclips\ffmpeg\ to ship ffmpeg with it.
echo Without them, cclips offers to download ffmpeg on first launch.
