# Limdex Adurite Helper

This optional Chrome extension finds the item and price from a new **Adurite Deals** alert. Market works without it. Leave **Use Adurite Helper links** off for ordinary Adurite links.

## Replace the old userscript

1. Disable the Adurite sniper in Tampermonkey. It can choose another listing when a price disappears.
2. Keep a verified Limdex Market checkout or extract the verified helper ZIP to a permanent folder. To build the ZIP from source, run `python tools/package_adurite_helper.py` in the checkout and look for `build/adurite-helper.zip`.
3. Open `chrome://extensions`, enable **Developer mode**, select **Load unpacked** and choose the folder containing this helper’s `manifest.json`.
4. In Market, enable **Settings → Adurite → Use Adurite Helper links**, then select **Save changes**.
5. Open **View on Adurite** from a new alert in that Chrome profile. Older alerts keep their original links.

## Check a match

The helper fills an empty item search once. Open the highlighted item yourself. If a single listing matches the price and any supplied listing ID, the helper highlights it. Always check the item, seller, price and payment details on Adurite. You choose the listing, account and any purchase.

If the item sells, prices change, multiple listings match or the page hides an identifier, compare listings manually. **Dismiss** removes the highlight. The lookup stops after 30 seconds. A changed page layout can prevent matching.

## Access and removal

Chrome grants this extension access to the Adurite homepage. The helper reads item details and prices from the page. It uses no cookies, storage, native host or additional network requests. Adurite handles search as usual. Catalog and Credential Sync are separate.

When enabled, a link includes the item name, ID, type, price and any listing ID after `#`. These details are visible to anyone with the alert. The browser requests the usual homepage. Without the extension, the fragment remains in the address bar. The helper ignores ordinary visits and older userscript parameters.

To remove it, turn off **Use Adurite Helper links**, save and remove **Limdex Adurite Helper** at `chrome://extensions`.
