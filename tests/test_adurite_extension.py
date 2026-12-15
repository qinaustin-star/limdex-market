"""Exercise the actual MV3 helper in a temporary Chromium profile, offline."""
from contextlib import contextmanager
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from urllib.parse import urlsplit

from adurite_api import adurite_link
from core.offline_check import BROWSER_ARGS

try:
    from playwright.sync_api import expect, sync_playwright
except ImportError:
    sync_playwright = None


EXTENSION = Path(__file__).resolve().parents[1] / "adurite-extension"
HOME = "https://adurite.com/"
ITEM = {"item_id": "123", "price": "1234.50", "name": "A + B & C", "listing_id": "sale_2"}
ALERT = adurite_link(ITEM, helper_links=True)
PANEL = "#limdex-adurite-helper"
MATCH = "[data-limdex-match]"
SEARCH = '<input id="items" placeholder="Search items…">'
CARD = '<article class="card_root__1" data-item-id="123">Example $1,234.50 USD</article>'
FIXTURE = """<!doctype html>
<meta charset="utf-8">
<script>
  window.inputs = [];
  window.clicked = [];
  document.addEventListener("input", e => inputs.push([e.target.id, e.target.value]));
  document.addEventListener("click", e => clicked.push(e.target.tagName));
</script>
<input id="account" placeholder="Search your account...">
<button class="tradeListingButton">Confirm listing</button>
"""


class ManifestTests(unittest.TestCase):
    def test_only_homepage_content_script(self):
        manifest = json.loads((EXTENSION / "manifest.json").read_text("utf-8"))
        self.assertEqual(manifest["manifest_version"], 3)
        self.assertEqual(set(manifest), {"manifest_version", "name", "description",
                                         "version", "content_scripts", "permissions", "background"})
        self.assertEqual(manifest["permissions"], ["alarms"])
        self.assertEqual(manifest["background"], {"service_worker": "presence.js"})
        self.assertEqual(manifest["content_scripts"], [
            {"matches": [HOME], "js": ["content.js"], "run_at": "document_start"}
        ])


@contextmanager
def browser(engine, installed=True):
    args = list(BROWSER_ARGS)
    if installed:
        args.extend([f"--disable-extensions-except={EXTENSION}", f"--load-extension={EXTENSION}"])
    with TemporaryDirectory(prefix="limdex-lookup-") as profile:
        context = engine.chromium.launch_persistent_context(
            profile, channel="chromium", headless=True, args=args,
            viewport={"width": 320, "height": 568}, service_workers="block")
        try:
            context.set_default_timeout(4000)
            yield context
        finally:
            context.close()


@unittest.skipUnless(sync_playwright, "Requires Playwright and Chromium")
class AduriteExtensionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        engine = cls.enterClassContext(sync_playwright())
        if not Path(engine.chromium.executable_path).exists():
            raise unittest.SkipTest("Install Chromium with python -m playwright install chromium")
        cls.engine = engine
        cls.context = cls.enterClassContext(browser(engine))

    def open_fixture(self, body="", url=ALERT, context=None):
        page = (context or self.context).new_page()
        self.addCleanup(page.close)
        errors, requests = [], []
        page.on("pageerror", lambda error: errors.append(str(error)))

        def intercept(route):
            request = route.request
            requests.append((request.method, request.url))
            if request.resource_type == "document":
                route.fulfill(content_type="text/html", body=FIXTURE + body)
            elif request.resource_type == "image":
                route.fulfill(status=204)
            else:
                route.abort()

        page.route("**/*", intercept)
        page.goto(url)
        self.assertEqual(requests[0], ("GET", urlsplit(url)._replace(fragment="").geturl()))
        self.addCleanup(self.assertEqual, errors, [])
        return page

    def test_without_extension_browser_only_requests_homepage(self):
        with browser(self.engine, installed=False) as context:
            page = self.open_fixture(SEARCH + CARD, context=context)
            self.assertEqual(page.url, ALERT)
            self.assertEqual(page.evaluate("inputs"), [])
            self.assertEqual(page.locator(PANEL).count(), 0)

    def test_invalid_and_unrelated_links_leave_no_trace(self):
        for url in (HOME, HOME + "?autosearch=x&autoclick=123&autoprice=5", HOME + "other" + ALERT[len(HOME):],
                    ALERT.replace("/#", "/?x=1#"), ALERT + "&id=123", ALERT + "&unexpected=1",
                    ALERT.replace("=asset", "=user"), ALERT.replace("id=123", "id=0"),
                    ALERT.replace("123450", "1.2"), ALERT.replace("sale_2", "sale%2F2"),
                    ALERT.replace("name=A", "name=%00A"), ALERT.replace("name=A", "name=%FFA")):
            with self.subTest(url=url):
                page = self.open_fixture(SEARCH + CARD, url)
                self.assertEqual(page.url, url)
                self.assertEqual(page.evaluate("inputs"), [])
                self.assertEqual(page.locator(PANEL).count(), 0)
                page.close()

    def test_exact_listing_only_after_manual_open(self):
        page = self.open_fixture(SEARCH + CARD + """
          <div style="display:none" id="results">
            <label data-listing-id="sale_1"><input type="radio">$1,234.5</label>
            <label data-listing-id="sale_2"><input type="radio">$1,234.5</label>
          </div>
          <script>
            document.querySelector('article').onclick = () => results.style.display = "block";
          </script>""")
        expect(page.locator(MATCH)).to_have_attribute("data-limdex-match", "item")
        self.assertEqual(page.url, HOME)
        self.assertEqual(page.evaluate("inputs"), [["items", ITEM["name"]]])
        self.assertEqual(page.evaluate("clicked"), [])
        self.assertLessEqual(page.evaluate("document.documentElement.scrollWidth"), 320)
        page.locator(MATCH).click()
        expect(page.locator(MATCH)).to_have_attribute("data-listing-id", "sale_2")
        self.assertEqual(page.evaluate("clicked"), ["ARTICLE"])
        self.assertEqual(page.locator("input:checked").count(), 0)
        self.assertEqual(page.locator("#account").input_value(), "")
        page.locator(MATCH).evaluate("el => el.lastChild.data = '$1,234.51'")
        expect(page.locator(MATCH)).to_have_count(0)
        expect(page.locator(PANEL)).to_contain_text("No exact match")
        self.assertEqual(page.evaluate("clicked"), ["ARTICLE"])

    def test_recheck_identity_in_the_listing_panel(self):
        page = self.open_fixture(SEARCH + CARD)
        page.locator(MATCH).click()
        page.evaluate("""document.body.insertAdjacentHTML('beforeend', `
            <div data-item-kind="bundle"><label data-listing-id="sale_2">$1234.50</label></div>
            <label data-listing-id="sale_2" data-item-type="bundle">$1234.50</label>
            <label data-listing-id="sale_2"><img src="/bundles/888.png">$1234.50</label>
            <label data-listing-id="sale_2" id="correct">US$1,234.50</label>
        `)""")
        expect(page.locator(MATCH)).to_have_id("correct")
        page.locator("#correct").evaluate("el => el.dataset.itemKind = 'bundle'")
        expect(page.locator(MATCH)).to_have_count(0)

    def test_late_render_updates_and_cancellation(self):
        page = self.open_fixture()
        page.evaluate("html => document.body.insertAdjacentHTML('beforeend', html)", SEARCH + CARD)
        expect(page.locator(MATCH)).to_have_count(1)
        page.evaluate("html => document.body.insertAdjacentHTML('beforeend', html)", CARD)
        expect(page.locator(PANEL)).to_contain_text("Multiple matches")
        expect(page.locator(MATCH)).to_have_count(0)
        page.locator("article").first.evaluate("el => el.remove()")
        expect(page.locator(MATCH)).to_have_count(1)
        self.assertEqual(page.evaluate("inputs"), [["items", ITEM["name"]]])
        page.get_by_role("button", name="Dismiss").click()
        expect(page.locator(PANEL)).to_have_count(0)
        expect(page.locator(MATCH)).to_have_count(0)
        self.assertEqual(page.locator("article").evaluate("el => el.style.outline"), "")

    def test_refuse_prefix_collision_wrong_kind_sold_price_and_ambiguous_currency(self):
        page = self.open_fixture(SEARCH + """
          <article class="card_root"><img src="/1234.png">$1,234.50</article>
          <article class="card_root"><img src="/999.png?width=123">$1,234.50</article>
          <article class="card_root"><img src="/bundles/123.png">$1,234.50</article>
          <article data-item-id="123" data-item-type="bundle">$1,234.50</article>
          <article data-item-id="123" data-limited-id="12345">$1,234.50</article>
          <article data-item-id="123" data-limited-type="asset" data-item-type="bundle">$1,234.5</article>
          <article data-item-id="123"><img src="/assets/1234.png">$1,234.50</article>
          <article data-item-id="123"><img src="/bundles/123.png">$1,234.50</article>
          <article data-item-id="123">$1,234.50–1300</article>
          <article data-item-id="123">$1234.5 - 1500</article>
          <article data-item-id="123">$1,234.5 to 2000</article>
          <article data-item-id="123">1100 - $1,234.5</article>
          <article data-item-id="123">CAD $1,234.50</article>
          <article data-item-id="123">$1,234.50 AUD</article>
          <article data-item-id="123">From $1,234.50</article>
          <article data-item-id="123">Starting at USD $1,234.50</article>
          <article data-item-id="123">$1,234.50+</article>
          <article data-item-id="123">$12,345.00</article>
          <article data-item-id="123">$1,234.501</article>
          <article data-item-id="123">$1,234.5 $1</article>
          <article data-item-id="123">Sold out $1,234.5</article>
          <article data-item-id="123" hidden>$1,234.5</article>
          <article class="card_root" id="correct"><img src="/assets/123.png">$1,234.50</article>
        """)
        expect(page.locator(MATCH)).to_have_id("correct")
        page.locator("#correct").evaluate("el => el.remove()")
        expect(page.locator(MATCH)).to_have_count(0)
        self.assertEqual(page.evaluate("clicked"), [])

    def test_unavailable_listing_never_selects_cheaper_or_unidentified_result(self):
        page = self.open_fixture(CARD + """
          <script>
            document.querySelector('article').onclick = () => document.body.insertAdjacentHTML('beforeend',
              '<label class="c_tradeListingItem_A"><input type=radio>$12</label>' +
              '<label class="c_tradeListingItem_B"><input type=radio>$1,234.50</label>');
          </script>""")
        page.locator(MATCH).click()
        expect(page.locator(PANEL)).to_contain_text("No exact match")
        self.assertEqual(page.locator(MATCH).count(), 0)
        self.assertEqual(page.locator("input:checked").count(), 0)
        self.assertEqual(page.evaluate("clicked"), ["ARTICLE"])

    def test_preserve_search_and_leave_account_fields_alone(self):
        page = self.open_fixture('<input id="items" placeholder="Search" value="Mine">' + CARD)
        expect(page.locator(PANEL)).to_contain_text("Your search")
        self.assertEqual(page.locator("#items").input_value(), "Mine")
        self.assertEqual(page.evaluate("inputs"), [])
        self.assertEqual(page.locator(MATCH).count(), 0)

    def test_manual_changes_and_navigation_stop_matching(self):
        page = self.open_fixture(SEARCH + CARD)
        page.locator("#items").fill("Other")
        expect(page.locator(PANEL)).to_have_count(0)
        expect(page.locator(MATCH)).to_have_count(0)
        page = self.open_fixture(SEARCH + CARD)
        page.evaluate("location.hash = 'new-view'")
        expect(page.locator(PANEL)).to_have_count(0)
        expect(page.locator(MATCH)).to_have_count(0)

    def test_bundle_and_unambiguous_price_without_listing_identifier(self):
        item = {"item_id": "123", "name": "Bundle", "price": 10, "is_bundle": True}
        page = self.open_fixture("""
          <article class="card_root"><img src="/assets/123.jpg">$10</article>
          <article class="card_root" id="bundle"><img src="/bundles/123.jpg">$10</article>
          <label class="tradeListingItem__3" hidden><input type=radio>$10<span>USD</span></label>
          <script>bundle.onclick = () => document.querySelector('label').hidden = false;</script>
        """, adurite_link(item, helper_links=True))
        expect(page.locator(MATCH)).to_have_id("bundle")
        page.locator(MATCH).click()
        expect(page.locator(MATCH)).to_have_attribute("data-limdex-match", "listing")
        self.assertEqual(page.locator("input:checked").count(), 0)
        page.locator(MATCH).evaluate("el => el.innerText = 'Sold $10'")
        expect(page.locator(MATCH)).to_have_count(0)
        self.assertEqual(page.evaluate("clicked"), ["ARTICLE"])

    def test_timeout_removes_highlights_and_stops_observing(self):
        page = self.open_fixture(CARD)
        expect(page.locator(MATCH)).to_have_count(1)
        # Advance the isolated extension world as well as the page.
        session = self.context.new_cdp_session(page)
        session.send("Emulation.setVirtualTimePolicy", {"policy": "advance", "budget": 31000})
        expect(page.locator(PANEL)).to_contain_text("Lookup ended")
        expect(page.locator(MATCH)).to_have_count(0)
        page.evaluate("html => document.body.insertAdjacentHTML('beforeend', html)", SEARCH)
        session.send("Emulation.setVirtualTimePolicy", {"policy": "advance", "budget": 500})
        self.assertEqual(page.evaluate("inputs"), [])
        self.assertEqual(page.evaluate("clicked"), [])
