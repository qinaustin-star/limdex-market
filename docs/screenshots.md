# Offline examples

These captures use the current interface and fictional data. Browser requests go to in-memory fixtures. No sign-in, trade, ad, message or native session transfer is needed.

## Plan an ad

![Plan an ad](screenshots/ad-poster.png)

## Set alert criteria

![Set alert criteria](screenshots/trade-alerts.png)

## Inspect staged IDs in Adurite Deals (18+)

This example uses the GitHub Catalog companion and the optional Windows host.

![Inspect staged IDs in Adurite Deals](screenshots/deals.png)

## Reproduce

In a clean checkout, install the packages in `requirements-dev.txt`. Run `python -m playwright install chromium` and `python tools/capture_screenshots.py`. The script renders a disposable copy and records the PNG digests in [the screenshot manifest](screenshots/manifest.json).
