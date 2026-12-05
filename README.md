# Rolimons App

![tests](https://github.com/[prior-owner]/rolimons-app/actions/workflows/tests.yml/badge.svg)

Desktop app (Flask + pywebview) for Rolimons trading workflows — a GUI port of
the Rolimons Ecosystem scripts, packaged as a single exe.

## Features

- **Ad Poster** — build trade loops from the catalog, preview slots, post on a schedule
- **Trade Alerts** — watch trade ads for wanted items / profit thresholds and alert via Discord
- **Adurite Deals** — poll the Adurite market, snipe-mode watch list, upmark filters, Discord alerts
- **Discord Sender** — post a message (optionally with attachments) to a chosen server
  channel on a fixed or random interval, using your own account
- **Settings** — credentials, shared webhook, Adurite cookie jar, item selector, blacklist

## Screenshots

| Ad Poster | Adurite Deals |
|---|---|
| ![Ad Poster](docs/ad-poster.png) | ![Adurite Deals](docs/deals.png) |

Discord Sender — pick a server, a channel, then send on an interval:

![Discord Sender](docs/discord-sender.png)

Trade Alerts — watch live trade ads and get pinged when a match shows up:

![Trade Alerts](docs/trade-alerts.png)

## Run from source

```
pip install -r requirements.txt
python main.py
```

## Build the exe

```
build.bat
```

Launch `dist\RolimonsApp.exe`. It loads its bundled files from
`dist\_internal`, so keep that folder beside the executable when moving the
app. Close a running copy before installing an update. If the build was staged
while the app was open, run `install-build.ps1` after closing it.

## Tests

```
python -m unittest discover -s tests
```

## First run

`data\config.json` is seeded from the original sibling scripts when they are
present (read-only; the originals are never modified).

## Notes

- The UI is a **localhost-only** web service (`127.0.0.1`, port 5100). Requests
  carrying a foreign `Host` header or a cross-site `Origin` are rejected, so a
  web page you visit cannot drive the app.
- Secrets (Roblox cookie, Discord token, webhook URLs) live in
  `data\config.json`, which is git-ignored. Never commit or share that file.
- Discord user-account automation is against Discord's Terms of Service; use it
  on an account you accept the risk for.

## License

MIT — see [LICENSE](LICENSE).
