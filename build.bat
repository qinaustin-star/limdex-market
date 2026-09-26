@echo off
rem Rolimons App onefile build (Unified App conventions)
cd /d "%~dp0"
python -m PyInstaller --onefile --windowed --name RolimonsApp ^
  --add-data "webui\templates;webui\templates" ^
  --add-data "webui\static;webui\static" ^
  --collect-all curl_cffi ^
  --collect-all discord ^
  --collect-all discord_protos ^
  main.py
