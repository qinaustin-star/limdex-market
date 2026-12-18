"""Offline checks for visible RoUtility attribution and dialog keyboard access."""
import unittest

from playwright.sync_api import expect

from tests import test_thumbnail_stability as fixture


class RoUtilityCreditTests(unittest.TestCase):
    setUpClass = classmethod(fixture.ThumbnailStabilityTests.setUpClass.__func__)
    tearDownClass = classmethod(fixture.ThumbnailStabilityTests.tearDownClass.__func__)
    setUp = fixture.ThumbnailStabilityTests.setUp
    tearDown = fixture.ThumbnailStabilityTests.tearDown

    def credit(self, scope):
        link = self.page.locator(scope).get_by_role("link", name="Data from RoUtility", exact=True)
        self.assertTrue(link.is_visible(), scope)
        self.assertEqual(link.inner_text().strip(), "")
        self.assertEqual(link.locator("img").get_attribute("src"), "/static/routility.png")
        self.assertEqual(link.get_attribute("draggable"), "false")
        expect(link.locator("svg")).to_be_visible()
        self.assertEqual(link.get_attribute("href"), "https://routility.io/")
        self.assertEqual(link.get_attribute("target"), "_blank")
        self.assertEqual(set(link.get_attribute("rel").split()), {"noopener", "noreferrer"})
        self.assertTrue(link.evaluate("""link => {
            const box = link.getBoundingClientRect();
            return box.width >= 24 && box.height >= 24 && box.left >= 0 &&
              box.right <= innerWidth && box.top >= 0 && box.bottom <= innerHeight &&
              document.elementFromPoint(box.x + box.width / 2, box.y + box.height / 2) === link;
        }"""))
        return link

    def test_shared_source_credit_stays_clickable_in_both_themes(self):
        page = self.page
        page.emulate_media(reduced_motion="reduce")
        for tab in ("poster", "alerts", "deals"):
            page.locator(f'button[data-tab="{tab}"]').click()
            for theme in ("dark", "light"):
                page.evaluate("theme => document.documentElement.dataset.theme = theme", theme)
                for width in (320, 390, 620, 621, 680, 768, 960, 1280):
                    with self.subTest(tab=tab, theme=theme, width=width):
                        page.set_viewport_size({"width": width, "height": 640})
                        # Wait for the compact title layout and its hit targets to paint.
                        page.evaluate("()=>new Promise(done=>requestAnimationFrame(()=>requestAnimationFrame(done)))")
                        self.credit("header")
                        self.assertEqual(page.locator("header button:visible").evaluate_all("""buttons =>
                          buttons.filter(button => {
                            const b = button.getBoundingClientRect();
                            return document.elementFromPoint(b.x+b.width/2, b.y+b.height/2)
                              ?.closest('button') !== button;
                          }).map(button => button.getAttribute('aria-label'))"""), [])
        page.locator('button[data-tab="dsender"]').click()
        expect(page.locator("header a.data-credit")).to_be_hidden()

    def test_header_shows_the_source_logo_once_when_cycling_prices(self):
        page = self.page
        button = page.locator("#alertDisplayBasis")
        original = button.bounding_box()
        for step, basis in enumerate(("rolimons_value", "routility_value", "rolimons_value")):
            if step:
                button.click()
            page.wait_for_function("b => displayValueBasis === b && !basisSaving", arg=basis)
            self.credit("header")
            self.assertEqual(button.bounding_box(), original)
            expect(page.locator('header img[src="/static/routility.png"]:visible')).to_have_count(1)

    def test_value_dialog_credit_follows_basis_and_preserves_tab_order(self):
        page = self.page
        page.evaluate("openFilter('101')")
        button = page.locator("#alertFilterBasis")
        for name in ("RoUtility", "USD"):
            button.click()
            link = self.credit("#filterModal")
            expect(button).to_have_text(name)
            expect(page.locator('#filterModal img[src="/static/routility.png"]:visible')).to_have_count(1)
            button.press("Tab")
            expect(link).to_be_focused()
            link.press("Tab")
            expect(page.locator("#fMin")).to_be_focused()
            page.keyboard.press("Shift+Tab")
            expect(link).to_be_focused()
        button.click()
        expect(page.locator("#filterModal a.data-credit")).to_be_hidden()

    def test_header_credit_is_not_a_drag_handle_and_uses_a_fixed_destination(self):
        page = self.page
        page.evaluate("""() => {
          window.linkEvents = [];
          window.pywebview = {api:{drag:()=>linkEvents.push("drag")}};
          document.addEventListener("click", event => {
            if(event.target.matches("a.data-credit")){
              event.preventDefault();
              linkEvents.push(event.target.href);
            }
          });
        }""")
        link = self.credit("header")
        link.click()
        link.press("Enter")
        self.assertEqual(page.evaluate("linkEvents"), ["https://routility.io/"] * 2)

    def test_keyboard_access_to_item_credit_and_editor(self):
        page = self.page
        page.evaluate("""() => {
          setPosterLoops({rolimons:[{kind:'custom',offering:[101],asking_ids:[202]}],routility:[]});
          renderLoop();
        }""")
        item = page.locator('#loopList [data-loop-item="101"]').first
        item.focus()
        link = self.credit("#loopItemTooltip")
        page.keyboard.press("Tab")
        button = page.locator("#tradeItemSource")
        expect(button).to_be_focused()
        button.press("Tab")
        expect(link).to_be_focused()
        link.press("Shift+Tab")
        expect(button).to_be_focused()
        button.press("Tab")
        link.press("Escape")
        expect(item).to_be_focused()
        expect(page.locator("#loopItemTooltip")).to_be_hidden()
        fixture.edit_trade(page, 1)
        expect(page.locator("#tradeEditOverlay")).to_be_visible()
        credit = self.credit("#tradeEditOverlay")
        close = page.get_by_role("button", name="Close trade editor")
        page.keyboard.press("Tab")
        expect(close).to_be_focused()
        page.keyboard.press("Tab")
        expect(credit).to_be_focused()
        page.keyboard.press("Shift+Tab")
        expect(close).to_be_focused()
        self.assertIsNone(credit.get_attribute("title"))
        self.assertIn("prices", credit.get_attribute("aria-description"))
