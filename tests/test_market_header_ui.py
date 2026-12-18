"""Offline checks for Market header controls and dialog keyboard access."""
import unittest

from playwright.sync_api import expect

from tests import test_thumbnail_stability as fixture


class MarketHeaderTests(unittest.TestCase):
    setUpClass = classmethod(fixture.ThumbnailStabilityTests.setUpClass.__func__)
    tearDownClass = classmethod(fixture.ThumbnailStabilityTests.tearDownClass.__func__)
    setUp = fixture.ThumbnailStabilityTests.setUp
    tearDown = fixture.ThumbnailStabilityTests.tearDown

    def assert_no_credit(self):
        expect(self.page.locator('.data-credit, a[href*="routility.io"], [aria-label="Data from RoUtility"]')).to_have_count(0)
        self.assertNotIn("Data from RoUtility", self.page.locator("body").text_content())

    def test_header_controls_stay_reachable_in_both_themes(self):
        page = self.page
        page.emulate_media(reduced_motion="reduce")
        self.assert_no_credit()
        expect(page.locator('button[data-tab="deals"]')).to_have_text("Adurite Deals")
        for tab in ("poster", "alerts", "deals", "dsender"):
            page.locator(f'button[data-tab="{tab}"]').click()
            for theme in ("dark", "light"):
                page.evaluate("theme => document.documentElement.dataset.theme = theme", theme)
                for width in (320, 390, 620, 621, 680, 768, 960, 1280):
                    with self.subTest(tab=tab, theme=theme, width=width):
                        page.set_viewport_size({"width": width, "height": 640})
                        # Wait for the compact title layout and its hit targets to paint.
                        page.evaluate("()=>new Promise(done=>requestAnimationFrame(()=>requestAnimationFrame(done)))")
                        self.assertEqual(page.locator("header button:visible").evaluate_all("""buttons =>
                          buttons.filter(button => {
                            const b = button.getBoundingClientRect();
                            return document.elementFromPoint(b.x+b.width/2, b.y+b.height/2)
                              ?.closest('button') !== button;
                          }).map(button => button.getAttribute('aria-label'))"""), [])

    def test_header_shows_the_source_logo_once_when_cycling_prices(self):
        page = self.page
        button = page.locator("#alertDisplayBasis")
        page.evaluate("window.drags = 0; window.pywebview = {api:{drag:()=>window.drags++}}")
        original = button.bounding_box()
        for step, basis in enumerate(("rolimons_value", "routility_value", "rolimons_value")):
            if step:
                button.click()
            page.wait_for_function("b => displayValueBasis === b && !basisSaving", arg=basis)
            self.assertEqual(button.bounding_box(), original)
            expect(button.locator("img")).to_have_count(1)
            expect(page.locator('header img[src="/static/routility.png"]')).to_have_count(
                int(basis == "routility_value"))
            self.assertEqual(page.evaluate("window.drags"), 0)

    def test_keyboard_switch_preserves_focus_and_ignores_overlapping_saves(self):
        page = self.page
        button = page.locator("#alertDisplayBasis")
        page.evaluate("""() => {
            const fetch = window.fetch.bind(window);
            window.writes = 0;
            window.fetch = async (url, init) => {
                if (url === "/api/config" && init?.method === "POST") {
                    if (++window.writes === 1) await new Promise(resolve => window.finishSave = resolve);
                }
                return fetch(url, init);
            };
        }""")
        button.focus()
        page.keyboard.press("Enter")
        expect(button).to_have_attribute("aria-busy", "true")
        expect(button).to_be_disabled()
        expect(button).to_be_focused()
        page.keyboard.press("Enter")
        self.assertEqual(page.evaluate("window.writes"), 1)
        page.evaluate("window.finishSave()")
        page.wait_for_function("displayValueBasis === 'routility_value' && !basisSaving")
        expect(button).to_be_enabled()
        expect(button).to_be_focused()
        page.keyboard.press("Enter")
        page.wait_for_function("displayValueBasis === 'rolimons_value' && !basisSaving")
        self.assertEqual(page.evaluate("window.writes"), 2)
        expect(button).to_be_focused()
        page.keyboard.press("Tab")
        expect(page.locator("#extensionsBtn")).to_be_focused()

    def test_value_dialog_tab_order(self):
        page = self.page
        page.evaluate("openFilter('101')")
        button = page.locator("#alertFilterBasis")
        for name in ("RoUtility", "USD", "Rolimons"):
            button.click()
            expect(button).to_have_text(name)
            self.assert_no_credit()
            button.press("Tab")
            expect(page.locator("#fMin")).to_be_focused()
            page.keyboard.press("Shift+Tab")
            expect(button).to_be_focused()

    def test_keyboard_access_to_item_source_and_editor(self):
        page = self.page
        page.evaluate("""() => {
          setPosterLoops({rolimons:[{kind:'custom',offering:[101],asking_ids:[202]}],routility:[]});
          renderLoop();
        }""")
        item = page.locator('#loopList [data-loop-item="101"]').first
        item.focus()
        button = page.locator("#tradeItemSource")
        item.press("Tab")
        expect(button).to_be_focused()
        button.press("Shift+Tab")
        expect(item).to_be_focused()
        item.press("Tab")
        button.press("Tab")
        expect(page.locator('#loopList [data-loop-item="202"]').first).to_be_focused()
        item.focus()
        item.press("Tab")
        button.press("Escape")
        expect(item).to_be_focused()
        expect(page.locator("#loopItemTooltip")).to_be_hidden()
        fixture.edit_trade(page, 1)
        expect(page.locator("#tradeEditOverlay")).to_be_visible()
        self.assert_no_credit()
        close = page.get_by_role("button", name="Close trade editor")
        page.keyboard.press("Tab")
        expect(close).to_be_focused()
        page.keyboard.press("Tab")
        expect(page.locator("#tradeEditContent :focus")).to_have_count(1)
        page.keyboard.press("Shift+Tab")
        expect(close).to_be_focused()
        close.press("Enter")
        expect(page.locator("#tradeEditOverlay")).to_be_hidden()
