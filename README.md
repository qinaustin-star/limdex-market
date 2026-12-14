# Rolimons App

[![Checks](https://img.shields.io/badge/Checks-GitHub_Actions-2088FF)](https://github.com/qinaustin-star/rolimons-app/actions)
![Windows](https://img.shields.io/badge/platform-Windows-0078D6) ![Python 3.12](https://img.shields.io/badge/Python-3.12-3776AB) [![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)

A Windows desktop app for trade ads, listing alerts, marketplace deals and Discord scheduling.

[Download for Windows](https://github.com/qinaustin-star/rolimons-app/releases/latest) · [Setup](docs/setup.md) · [Trading Ecosystem](https://github.com/qinaustin-star/trading-ecosystem)

![Rolimons App](docs/screenshots/ad-poster.png)

*Example data. [More screenshots](docs/screenshots.md).*

## Features

- **Ad Poster:** build trade ads, save loops and schedule Rolimons/RoUtility posting.
- **Trade Alerts:** monitor listings with item/value criteria and notifications.
- **Deals:** filter marketplace listings and apply staged catalog exports.
- **Discord Sender:** compose messages/attachments and schedule sending.
- **Desktop workspace:** shared settings, provider pricing, item details and saved state.

## Quick start

Windows and Python 3.12:

```powershell
git clone https://github.com/qinaustin-star/rolimons-app.git "Rolimons Ecosystem"
cd "Rolimons Ecosystem"
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.lock.txt
.\.venv\Scripts\python.exe main.py
```

Enter your own configuration in Settings. See [setup](docs/setup.md) for
sibling integrations and troubleshooting.

## Windows package

Download the ZIP and checksums from [Releases](https://github.com/qinaustin-star/rolimons-app/releases/latest).
Extract everything and follow `README.txt`; keep `RolimonsApp.exe` beside
`_internal`. To build locally, run `.\build.bat`.

[Architecture](docs/architecture.md) · [Checks](https://github.com/qinaustin-star/rolimons-app/actions)
· [Commit history](https://github.com/qinaustin-star/rolimons-app/commits/main/)
· [Issues](https://github.com/qinaustin-star/rolimons-app/issues)

Part of [Trading Ecosystem](https://github.com/qinaustin-star/trading-ecosystem).

[Attribution](docs/attribution.md) · [Security](SECURITY.md)
· [Contributing](CONTRIBUTING.md) · [MIT license](LICENSE)
