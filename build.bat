@echo off
rem Rolimons App onefile build (Unified App conventions)
rem Stage output in build\dist so PyInstaller never deletes dist\data.
cd /d "%~dp0"
if exist "build\dist\RolimonsApp.exe" del /q "build\dist\RolimonsApp.exe"
python -m PyInstaller --onefile --windowed --noconfirm --name RolimonsApp ^
  --distpath "build\dist" --workpath "build\work" ^
  --add-data "webui\templates;webui\templates" ^
  --add-data "webui\static;webui\static" ^
  --add-data "webui\robux_icon.png;webui" ^
  --add-data "webui\projected_icon.png;webui" ^
  --collect-all curl_cffi ^
  --collect-all discord ^
  --collect-all discord_protos ^
  main.py
if errorlevel 1 exit /b 1
copy /y "build\dist\RolimonsApp.exe" "dist\RolimonsApp.exe" >nul
echo Built dist\RolimonsApp.exe
