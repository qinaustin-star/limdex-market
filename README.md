# Limdex Market

Plan trade ads, track wanted items and watch marketplace listings on Windows. Discord scheduling is a separate service.

![Ad Poster with a draft and a stopped loop](docs/screenshots/ad-poster.png)

[More offline examples](docs/screenshots.md) · [Architecture](docs/architecture.md) · [Limdex projects](https://github.com/qinaustin-star/trading-ecosystem)

## Verify a download

[Private releases](https://github.com/qinaustin-star/rolimons-app/releases) require repository access. Check that the owner and repository match `qinaustin-star/rolimons-app`. Compare the exact filename and tag, then run `Get-FileHash -Algorithm SHA256 .\rolimons-app-windows-x64.zip` in PowerShell. Match the entire digest to the one published for that ZIP before extraction. Stop on a mismatch. A fork or a local build has its own provenance. A checksum alone does not authenticate the publisher.

## Start on Windows x64

Extract the complete ZIP to a new writable folder. Keep `RolimonsApp.exe` beside `_internal` and follow `README.txt`. Back up the old folder with the app closed before updating. Launching the app can contact providers. Leave account fields empty on first inspection.

Open **Ad Poster** to inspect a draft. Check **Trade Alerts** or **Adurite Deals** before starting a service. If asked to resume, choose **Keep stopped** while reviewing. The optional [Catalog extension](https://github.com/qinaustin-star/rolimons-extension) stages IDs for **Adurite Deals → Extension**.

## Build and test from source

In a fresh Windows checkout named `Rolimons Ecosystem`, use Python 3.12 and a separate environment. See [setup](docs/setup.md) for runtime files and optional sibling paths.

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements-dev.txt
python -m pip check
python -m playwright install chromium
python tools/run_checks.py
.\build.bat
python tools/prepare_release.py --exe RolimonsApp.exe
```

Use a clean environment with `requirements.lock.txt` for a release build. Check the resulting `dist` before launching anything. Never package an installation with user data.

[History](https://github.com/qinaustin-star/rolimons-app/commits/main/) · [Contributing](CONTRIBUTING.md) · [Security](SECURITY.md) · [MIT license](LICENSE) · [Third-party terms](docs/attribution.md)
