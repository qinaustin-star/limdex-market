# Setup

Windows and Python 3.12 are the primary development target. Use a virtual
environment. Native desktop behavior has not been validated on macOS/Linux.

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.lock.txt
python main.py
```

The application starts a loopback-only Flask UI inside pywebview. Enter your
own configuration in Settings. A clean clone contains no credentials or
historical account data. Legacy migration is optional; old scripts are not
required to install the application.

```powershell
.\build.bat
```

Keep the executable with its companion `_internal` folder. Runtime `data/`
belongs to the installation that created it; back it up before moving or
replacing an installation. Do not upload that folder.

For both desktop apps and native messaging, use these sibling directory names:

```powershell
git clone https://github.com/qinaustin-star/rolimons-app.git "Rolimons Ecosystem"
git clone https://github.com/qinaustin-star/trade-bot-ecosystem.git "Trade Bot Ecosystem"
git clone https://github.com/qinaustin-star/rolimons-extension.git "Rolimons Extension"
```

To install the catalog export host, follow the extension README. The Trade
Bot's credential-sync extension is a separate optional extension in its
`extension/` directory; use that directory's installer and your own extension ID.

## Tests

```powershell
python -m pip install -r requirements-dev.txt
python -m playwright install chromium
python tools/run_checks.py
```

This runner uses a disposable source copy and blocks external Python TCP and native curl HTTP
connections (loopback remains available for browser/asyncio infrastructure). Some integration/parity checks depend on a specifically named
sibling repository and can skip when it is absent. See validation.md for
the actual snapshot results, including any failures and skipped coverage.
