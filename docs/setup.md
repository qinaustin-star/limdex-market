# Setup

For a packaged Windows installation, follow the [Windows instructions](../README.md#start-on-windows).
Install missing Microsoft runtimes before opening the executable. Extract the entire ZIP into one folder.

## Run from source

These development steps use Windows x64 and 64-bit Python 3.12. Use a virtual
environment. Native desktop behavior has not been validated on macOS/Linux.

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.lock.txt
python main.py
```

The application starts a loopback-only Flask UI inside pywebview. Enter your
own configuration in Settings. A clean clone contains no credentials or
historical account data. First launch can automatically import settings from legacy scripts nearby
and merge source data into a new `dist` installation. Use an empty parent
folder for a clean first launch. An ordinary startup may contact providers.

```powershell
.\build.bat
```

Keep the executable with its companion `_internal` folder. Runtime `data/`
belongs to the installation that created it; back it up before moving or
replacing an installation. Do not upload that folder.

For both desktop apps and native messaging, use these sibling directory names:

```powershell
git clone https://github.com/qinaustin-star/limdex-market.git "Rolimons Ecosystem"
git clone https://github.com/qinaustin-star/limdex-trades.git "Trade Bot Ecosystem"
git clone https://github.com/qinaustin-star/limdex-catalog.git "Rolimons Extension"
```

Catalog staging, [Credential Sync](https://github.com/qinaustin-star/limdex-trades/tree/main/extension)
and [Adurite Helper](../adurite-extension/README.md) are independent options.
Only use the installer for the host you chose. Adurite Helper needs no host.
Disable the old Tampermonkey script before loading it. In **Settings → Adurite**,
turn on **Use Adurite Helper links** and select **Save changes**. Turn it off
to return to plain links in new alerts.

## Tests

```powershell
python -m pip install -r requirements-dev.txt
python -m playwright install chromium
python tools/run_checks.py
```

This runner tests a disposable source copy. It blocks provider DNS and
socket calls and native curl HTTP, and restricts Chromium networking. The
loopback UI and mocked browser routes remain available.

With all three source folders named as above, run
`python tools/run_checks.py --siblings` to include the trade card renderer,
packaged icon and Catalog filter checks.

## Check a package

Follow the [release build steps](../README.md#build-and-test-from-source) in
a fresh checkout for each target. Select x64 or x86 before creating the
environment and use the same target when packaging.
For x86, build the curl binding before installing the locked dependencies.
The ZIP and its checksum and build record appear under `build/release`.
Check the source commit in `BUILD.json` and each entry in `SHA256SUMS.txt`.
These records do not authenticate the publisher.

For a local launch check, extract to a disposable folder without previous
settings. Run `.\RolimonsApp.exe --offline-check`. This skips provider warmup and
restricts the app's network calls to loopback. Use only blank settings.
This diagnostic still writes local files and does not replace OS isolation.
