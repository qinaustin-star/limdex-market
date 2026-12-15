"""Offline controls, responsive layout and exact rate persistence."""
from copy import deepcopy
import unittest

from playwright.sync_api import expect
from tests import test_thumbnail_stability as fixtures


class DealsLayoutTests(unittest.TestCase):
    setUpClass = classmethod(fixtures.ThumbnailStabilityTests.setUpClass.__func__)
    tearDownClass = classmethod(fixtures.ThumbnailStabilityTests.tearDownClass.__func__)
    tearDown = fixtures.ThumbnailStabilityTests.tearDown

    def setUp(self):
        fixtures.ThumbnailStabilityTests.setUp(self)
        self.saved = deepcopy(fixtures._DEFAULTS)
        self.saved["adurite"]["max_rate"] = 3.25
        self.writes = []

        def config(route):
            if route.request.method == "POST":
                patch = route.request.post_data_json.get("adurite")
                if patch:
                    self.writes.append(patch)
                    self.saved["adurite"].update(patch)
                return route.fulfill(json={"ok": True})
            return route.fulfill(json=self.saved)

        self.page.route("**/api/config*", config)
        self.open_deals()
        self.rate = self.page.locator("#a_max_rate")
        self.slider = self.page.get_by_role("slider", name="Max rate ($ per 1k value)")
        self.public = self.page.get_by_role("checkbox", name="Public UAID only")

    def open_deals(self):
        self.page.reload()
        self.page.wait_for_function("cfgLoaded")
        self.page.locator('[data-tab="deals"]').click()

    def settled(self):
        self.page.evaluate("dealSave")

    def test_rate_drag_previews_locally_and_commits_once(self):
        expect(self.slider).to_have_value("3.25")
        rect = self.slider.bounding_box()
        y = rect["y"] + rect["height"] / 2
        self.page.mouse.move(rect["x"] + rect["width"] * .33, y)
        self.page.mouse.down()
        self.page.mouse.move(rect["x"] + rect["width"] * .68, y, steps=8)
        self.assertEqual(self.writes, [])
        value = self.slider.input_value()
        self.assertGreater(float(value), 5)
        expect(self.rate).to_have_value(value)
        self.page.mouse.up()
        self.settled()
        self.assertEqual([r["max_rate"] for r in self.writes], [float(value)])
        self.open_deals()
        expect(self.rate).to_have_value(value)
        expect(self.slider).to_have_value(value)

    def test_typed_rates_can_exceed_scale_and_toggles_do_not_change_them(self):
        self.rate.fill("13.75")
        self.rate.press("Tab")
        self.settled()
        expect(self.slider).to_have_value("13.75")
        self.public.check()
        self.page.locator("#pay_card").uncheck()
        self.settled()
        self.assertEqual(self.writes[-1]["max_rate"], 13.75)
        self.assertTrue(self.writes[-1]["public_uaid_only"])
        self.assertFalse(self.writes[-1]["payment_toggles"]["card"])
        self.assertNotIn("cookies", self.writes[-1])
        self.open_deals()
        expect(self.slider).to_have_value("13.75")
        expect(self.public).to_be_checked()
        self.slider.press("ArrowLeft")
        self.settled()
        self.assertEqual(self.writes[-1]["max_rate"], 13.74)
        self.rate.fill("")
        self.rate.press("Tab")
        self.settled()
        expect(self.rate).to_have_value("13.74")
        self.assertEqual(self.saved["adurite"]["max_rate"], 13.74)

    def test_controls_fit_without_a_separate_uaid_row(self):
        for theme in ("dark", "light"):
            self.page.evaluate("t=>document.documentElement.dataset.theme=t", theme)
            for width in (320, 390, 492, 551, 720, 721, 850, 851, 960, 1120, 1440):
                self.page.set_viewport_size({"width": width, "height": 1000})
                panel = self.page.locator(".deal-filters")
                self.assertTrue(panel.evaluate("""el=>[el,...el.querySelectorAll('div, label, input')].every(
                    x=>x.scrollWidth<=x.clientWidth+1 && x.getBoundingClientRect().right<=innerWidth
                )"""), (theme, width))
                other = "#pay_card" if width > 720 else "#paymentsLabel"
                c = self.public.bounding_box()
                ref = self.page.locator(other).bounding_box()
                self.assertLess(abs(c["y"]-ref["y"]), 5, (width, theme))
                if width > 850:
                    self.assertLessEqual(panel.bounding_box()["height"], 160)

    def test_manual_precision_survives_reload_without_rounding_up(self):
        for typed in ("3.255", "0.005", "3.25"):
            self.rate.fill(typed)
            self.rate.press("Tab")
            self.settled()
            self.assertEqual(self.writes[-1]["max_rate"], float(typed))
            self.open_deals()
            expect(self.rate).to_have_value(typed)
            expect(self.slider).to_have_value(typed)
            self.assertTrue(self.rate.evaluate("el=>el.validity.valid"))
