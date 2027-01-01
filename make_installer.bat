@echo off
REM Builds dist\cclips-setup-<version>.exe  (needs Python 3.10+ and Inno Setup 6: https://jrsoftware.org/isdl.php)
cd /d "%~dp0"

call build.bat || exit /b 1

REM Optional: put ffmpeg.exe + ffprobe.exe in a folder named "ffmpeg" next to this file to ship them inside the installer.
if exist "ffmpeg\ffmpeg.exe" (
  if not exist "dist\cclips\ffmpeg" mkdir "dist\cclips\ffmpeg"
  copy /y "ffmpeg\ffmpeg.exe" "dist\cclips\ffmpeg\" >nul
  if exist "ffmpeg\ffprobe.exe" copy /y "ffmpeg\ffprobe.exe" "dist\cclips\ffmpeg\" >nul
)

for /f "tokens=2 delims==" %%v in ('findstr /b /c:"VERSION" cclips_app\core.py') do set VER=%%~v
set VER=%VER: =%
set VER=%VER:"=%

set ISCC=
for %%p in ("%ProgramFiles(x86)%\Inno Setup 6\ISCC.exe" "%ProgramFiles%\Inno Setup 6\ISCC.exe" "%LocalAppData%\Programs\Inno Setup 6\ISCC.exe") do if exist %%p set ISCC=%%p
if not defined ISCC (
  echo Inno Setup 6 not found. Install it from https://jrsoftware.org/isdl.php and run this again.
  exit /b 1
)
%ISCC% /DAppVersion=%VER% installer\cclips.iss || exit /b 1
echo.
echo Installer ready: dist\cclips-setup-%VER%.exe
