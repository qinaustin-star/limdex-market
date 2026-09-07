# Rolimons App

Desktop app (Flask + pywebview) that ports the Rolimons Ecosystem scripts:
Ad Poster, Trade Alerts, and Adurite Deals. Runs on port 5100+ so it can run
alongside the Trade Bot's Unified App (port 5000+).

## Run from source

```
pip install -r requirements.txt
python main.py
```

## Build the exe

```
build.bat
```

Output: `dist\RolimonsApp.exe`. Kill a running `RolimonsApp.exe` before
rebuilding. First launch seeds `data\config.json` from the original sibling
scripts (read-only; originals are never modified).

## Extension sync

The Trade Bot extension host refreshes `poster.roli_verification` and
`poster.player_id` in this app's `data\config.json` on every sync, so the
ad-posting identity stays current without manual edits.
