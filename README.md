# Rolimons App

A Windows desktop workspace for building trade ads, watching trade listings,
reviewing marketplace deals and scheduling Discord messages. Part of the
[Trading Ecosystem](https://github.com/qinaustin-star/trading-ecosystem).

![Ad poster with example data](docs/screenshots/ad-poster.png)

## What it does

- **Ad Poster:** catalog-based trade building, saved loops, scheduled posting
  and provider-specific controls for Rolimons and RoUtility.
- **Trade Alerts:** item/value criteria, listing monitoring and notifications.
- **Deals:** marketplace filters, tracked items and staged extension exports.
- **Discord Sender:** message/attachment composition and interval scheduling.
- **Shared desktop UI:** settings, item details, source switching and saved state.

## Run and build

See [setup](docs/setup.md) for Python/Windows requirements, installation,
local data, the folder-based executable build, and isolated checks.
The desktop UI uses `127.0.0.1:5100`.

## Screenshots and status

[Screenshot gallery](docs/screenshots.md) · [Architecture](docs/architecture.md)
· [Validation](docs/validation.md) · [Roadmap](docs/roadmap.md)

Images are current UI renders with example data; they do not establish live
delivery or real trading outcomes. This is a development snapshot. Actual-run
validation of long-running, authenticated and failure-recovery states remains.

This project integrates third-party services and is not affiliated with
Roblox, Rolimons, RoUtility, Adurite or Discord. Service availability and
account-automation rules are outside the project's control. Review the
relevant service rules before using authenticated automation.

## Attribution

[Attribution](docs/attribution.md) · [Security](SECURITY.md)
· [Contributing](CONTRIBUTING.md) · [MIT license](LICENSE)
