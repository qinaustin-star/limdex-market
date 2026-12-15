# Report a security concern

Use the repository’s **Security** tab and **Report a vulnerability** if available. Otherwise contact the maintainer through an established private channel. If neither is available, wait for a private channel. Do not put sensitive details in issues, discussions or pull requests.

Include the affected version or commit, platform, observed impact and steps using synthetic data. Remove account names, file paths, tokens, private URLs and metadata from images. Never attach settings, session files, raw logs, real trades or recipient lists. If access may have leaked, stop affected services, revoke sessions and rotate the exposed secrets at their providers. Deleting a file leaves earlier copies intact.

## Limdex Market data boundaries

Startup may refresh pricing or inventory. Depending on enabled features the app contacts Roblox, Rolimon’s, RoUtility, Adurite and Discord. Ads and scheduled messages can leave the device once you start or resume the relevant service. Stop services and choose **Keep stopped** if prompted.

Keep `data/`, `dist/data/`, logs, attachments and backups private. Settings and session files may contain plain-text cookies, webhooks or account credentials. Close the app before moving them. Clear saved credentials and `routility-session.json` where present and invalidate the corresponding sessions before disposing of a copy.

Optional Catalog staging writes IDs and filter settings locally. The separate [Credential Sync source extension](https://github.com/qinaustin-star/limdex-trades/tree/main/extension) can write browser sessions to both source and packaged configurations. Disable its selected services, save and remove it from Chrome before clearing saved sessions. Remove the matching host registration with that installer’s uninstaller.

## Testing and releases

Use disposable copies with blank settings, mock responses and external traffic blocked from startup. Treat executable files from forks as independent builds. Check the owner and repository against the [source instructions](README.md#verify-the-source-and-zip). Compare the ZIP with its matching `.zip.sha256` file and the commit in `BUILD.json` with your checkout. A matching hash alone cannot identify a publisher.
