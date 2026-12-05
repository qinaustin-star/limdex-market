"""Resume focus follows mouse or keyboard navigation at startup."""
import unittest
from unittest.mock import patch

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
                "services": ["poster", "alerts"], "id": "focus-test",
            })

        with patch.dict(app.view_functions, index=index):
            ThumbnailStabilityTests.setUp(self)
        self.dialog = self.page.get_by_role("dialog", name="Resume services?")
        expect(self.dialog).to_be_focused()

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
        self.assertTrue(keep.evaluate("button=>button.matches(':focus-visible')"))
        self.page.keyboard.press("Shift+Tab")
        expect(resume).to_be_focused()
        self.page.keyboard.press("Tab")
        expect(keep).to_be_focused()
        self.page.keyboard.press("Escape")
        expect(self.page.locator("button[data-tab].on")).to_be_focused()
        self.assertTrue(self.page.locator("button[data-tab].on").evaluate(
            "button=>button.matches(':focus-visible')"))


if __name__ == "__main__":
    unittest.main()
