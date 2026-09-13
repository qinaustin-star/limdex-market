@echo off
rem Rolimons App onefile build (Unified App conventions)
rem --exclude-module numpy: setuptools 82's conditional import drags numpy in unneeded (2026-09)
cd /d "%~dp0"
python -m PyInstaller --onefile --windowed --name RolimonsApp ^
  --add-data "webui\templates;webui\templates" ^
  --collect-all curl_cffi ^
  --exclude-module numpy ^
  main.py
