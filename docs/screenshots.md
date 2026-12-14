# Screenshot gallery

Captured **December 14, 2026**, from the app's templates, CSS and
JavaScript in headless Chromium. Screenshots use offline example data.

All accounts, item IDs, matches, prices and progress shown are synthetic.
External browser requests are intercepted or aborted. No trading, posting or
Discord action is performed. No credentials are loaded. Fixture artwork is
placeholder imagery; provider logos/badges keep their existing attribution.

## Build a posting loop

![Build a posting loop with example data](screenshots/ad-poster.png)

## Configure item trade alerts

![Configure item trade alerts with example data](screenshots/trade-alerts.png)

## Reproduce

Install `requirements-dev.txt` and Playwright Chromium in a desktop repository.
For the extension, install Python, Pillow and Playwright separately; its runtime
does not need Python packages. Run `python tools/capture_screenshots.py`.
The script uses the existing offline UI fixtures (or mocked Chrome APIs),
works from a disposable copy and writes PNGs to `docs/screenshots/`.

