"""Resume focus follows mouse or keyboard navigation at startup."""
import unittest
from unittest.mock import patch
from io import BytesIO

from PIL import Image

from flask import render_template
from playwright.sync_api import expect

from tests.test_thumbnail_stability import ThumbnailStabilityTests, app


class ResumeFocusTests(unittest.TestCase):
    setUpClass = classmethod(ThumbnailStabilityTests.setUpClass.__func__)
    tearDownClass = classmethod(ThumbnailStabilityTests.tearDownClass.__func__)
    tearDown = ThumbnailStabilityTests.tearDown

    def setUp(self):
        def index():
            return render_template("index.html", resume={
                "services": ["poster", "alerts", "deals"], "id": "focus-test",
            })

        with patch.dict(app.view_functions, index=index):
            ThumbnailStabilityTests.setUp(self)
        self.dialog = self.page.get_by_role("dialog", name="Resume services?")
        expect(self.dialog).to_be_focused()
        expect(self.dialog).to_contain_text("Adurite Deals")
        expect(self.dialog).not_to_contain_text("18+")

    def test_mouse_dismissal_keeps_buttons_and_main_tab_free_of_focus_outlines(self):
        expect(self.dialog).to_have_css("outline-style", "none")
        self.assertFalse(self.dialog.get_by_role("button").evaluate_all(
            "buttons=>buttons.some(button=>button===document.activeElement)"))
        self.dialog.get_by_role("button", name="Keep stopped").click()
        expect(self.dialog).to_have_count(0)
        self.assertFalse(self.page.locator("button[data-tab].on").evaluate(
            "button=>button===document.activeElement || button.matches(':focus-visible')"))

    def test_keyboard_navigation_shows_focus_and_restores_the_active_tab(self):
        keep = self.dialog.get_by_role("button", name="Keep stopped")
        resume = self.dialog.get_by_role("button", name="Resume", exact=True)
        self.page.keyboard.press("Tab")
        expect(keep).to_be_focused()
        expect(keep).to_have_css("outline-style", "solid")
        self.assertTrue(keep.evaluate("button=>button.matches(':focus-visible')"))
        self.page.keyboard.press("Shift+Tab")
        expect(resume).to_be_focused()
        self.page.keyboard.press("Tab")
        expect(keep).to_be_focused()
        self.page.keyboard.press("Escape")
        expect(self.page.locator("button[data-tab].on")).to_be_focused()
        self.assertTrue(self.page.locator("button[data-tab].on").evaluate(
            "button=>button.matches(':focus-visible')"))
        expect(self.page.locator("button[data-tab].on")).to_have_css("outline-style", "solid")

    def test_programmatic_focus_on_startup_stays_unoutlined_until_keyboard_use(self):
        self.dialog.get_by_role("button", name="Keep stopped").click()
        tab = self.page.locator("button[data-tab].on")
        tab.focus()
        expect(tab).to_have_css("outline-style", "none")
        tab.press("Tab")
        focused = self.page.locator(":focus").first
        expect(focused).to_have_css("outline-style", "solid")
        self.page.locator("#themeBtn").click()
        expect(self.page.locator("#themeBtn")).to_have_css("outline-style", "none")
        self.page.reload()
        self.page.wait_for_function("cfgLoaded && !document.documentElement.hasAttribute('data-booting')")
        expect(self.page.locator("html")).to_have_attribute("data-focus-input", "pointer")
        tab.focus()
        expect(tab).to_have_css("outline-style", "none")

    def test_global_arrow_navigation_is_removed(self):
        self.dialog.get_by_role("button", name="Keep stopped").click()
        settings = self.page.locator("#settingsBtn")
        settings.focus()
        settings.press("ArrowRight")
        expect(settings).to_be_focused()

    def test_resume_background_matches_loading_in_both_themes(self):
        for theme in ("dark", "light"):
            with self.subTest(theme=theme):
                self.page.evaluate("""theme=>{
                  document.documentElement.dataset.theme=theme;
                  document.documentElement.dataset.booting="";
                }""", theme)
                cover = self.page.locator("#startupCover")
                expect(cover).to_be_visible()
                loading = Image.open(BytesIO(self.page.screenshot())).convert("RGB").getpixel((10, 300))
                self.page.evaluate("delete document.documentElement.dataset.booting")
                expect(self.dialog).to_be_visible()
                for _ in range(3):
                    prompt = Image.open(BytesIO(self.page.screenshot())).convert("RGB").getpixel((10, 300))
                    self.assertEqual(prompt, loading)


if __name__ == "__main__":
    unittest.main()
