@echo off
rem Build a folder package so the app can load its dependencies in place.
rem Stage it outside dist, where the app keeps user data.
cd /d "%~dp0"
python tools\desktop_release.py start
if errorlevel 1 exit /b 1
rem Never collect optional DLLs or utilities from other apps on PATH.
setlocal
for %%I in (python.exe) do set "BUILD_PYTHON=%%~$PATH:I"
if not defined BUILD_PYTHON exit /b 1
set "PATH=%SystemRoot%\System32;%SystemRoot%"
set "PYTHONPATH="
set "PYTHONNOUSERSITE=1"
"%BUILD_PYTHON%" -m PyInstaller --onedir --windowed --noconfirm --name RolimonsApp ^
  --clean --paths "tools\frozen" --additional-hooks-dir "tools\build_hooks" ^
  --icon "webui\static\ecosystem.ico" ^
  --distpath "build\dist" --workpath "build\work" ^
  --add-data "webui\templates;webui\templates" ^
  --add-data "webui\static;webui\static" ^
  --add-data "webui\robux_icon.png;webui" ^
  --add-data "webui\projected_icon.png;webui" ^
  --collect-all curl_cffi ^
  --collect-submodules discord --copy-metadata discord.py-self ^
  --collect-all discord_protos ^
  main.py
if errorlevel 1 exit /b 1
endlocal
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0install-build.ps1"
if errorlevel 1 exit /b 1
python tools\desktop_release.py finish
exit /b %errorlevel%
