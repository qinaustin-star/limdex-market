# Architecture

`main.py` owns the desktop window and loopback service. `webui/` contains the
Flask routes, templates and client UI. `services/` contains the poster,
alerts, deals and Discord scheduling services; `core/` contains configuration,
state and provider helpers. Marketplace/catalog adapters sit at the app root.

Runtime data is local and excluded from source control. The catalog extension
stages exports through a native host; the app applies those staged IDs and
filter settings on a subsequent explicit UI action.

Source and executable installations have separate runtime data locations.
Builds are staged and installed by `install-build.ps1` with the companion
runtime folder. The localhost UI uses fixed port 5100.
