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

    def test_typed_rates_stop_at_ten_and_toggles_preserve_the_limit(self):
        self.rate.fill("13.75")
        self.rate.press("Tab")
        self.settled()
        expect(self.rate).to_have_value("10")
        expect(self.slider).to_have_value("10")
        self.assertEqual([entry["max_rate"] for entry in self.writes], [10])
        self.public.check()
        self.page.locator("#pay_card").uncheck()
        self.settled()
        self.assertEqual(self.writes[-1]["max_rate"], 10)
        self.assertTrue(self.writes[-1]["public_uaid_only"])
        self.assertFalse(self.writes[-1]["payment_toggles"]["card"])
        self.assertNotIn("cookies", self.writes[-1])
        self.open_deals()
        expect(self.slider).to_have_value("10")
        expect(self.public).to_be_checked()
        self.slider.press("ArrowLeft")
        self.settled()
        self.assertEqual(self.writes[-1]["max_rate"], 9.99)
        self.rate.fill("")
        self.rate.press("Tab")
        self.settled()
        expect(self.rate).to_have_value("9.99")
        self.assertEqual(self.saved["adurite"]["max_rate"], 9.99)
        self.slider.press("End")
        self.slider.press("ArrowRight")
        self.settled()
        expect(self.rate).to_have_value("10")
        self.assertEqual(self.saved["adurite"]["max_rate"], 10)

    def test_old_rate_above_ten_is_capped_even_after_an_invalid_edit(self):
        self.saved["adurite"]["max_rate"] = 25
        self.open_deals()
        for control in (self.rate, self.slider):
            expect(control).to_have_attribute("max", "10")
            expect(control).to_have_value("10")
        self.rate.fill("-1")
        self.rate.press("Tab")
        self.settled()
        expect(self.rate).to_have_value("10")
        self.assertFalse(self.writes)
        self.public.check()
        self.settled()
        self.assertEqual(self.saved["adurite"]["max_rate"], 10)

    def test_controls_fit_without_a_separate_uaid_row(self):
        for theme in ("dark", "light"):
            self.page.evaluate("t=>document.documentElement.dataset.theme=t", theme)
            for width in (320, 390, 480, 481, 492, 551, 660, 661, 720, 721, 850, 851, 906, 960,
                          1050, 1051, 1120, 1440):
                self.page.set_viewport_size({"width": width, "height": 1000})
                panel = self.page.locator(".deal-filters")
                self.assertTrue(panel.evaluate("""el=>[el,...el.querySelectorAll('div, label, input')].every(
                    x=>x.scrollWidth<=x.clientWidth+1 && x.getBoundingClientRect().right<=innerWidth
                )"""), (theme, width))
                other = "#pay_card" if width > 660 else "#a_poll_interval"
                c = self.public.bounding_box()
                ref = self.page.locator(other).bounding_box()
                self.assertAlmostEqual(c["y"] + c["height"]/2, ref["y"] + ref["height"]/2,
                                       delta=2, msg=(width, theme))
                self.assertLess(self.page.locator(".uaid-filter span").bounding_box()["height"], 24)
                if width > 850:
                    self.assertLessEqual(panel.bounding_box()["height"], 160)
                if 851 <= width <= 1050:
                    interval = self.page.locator("#a_poll_interval").bounding_box()
                    self.assertAlmostEqual(c["x"], interval["x"], delta=1, msg=(width, theme))

    def test_catalog_and_selector_leave_the_same_space_for_filters(self):
        page = self.page
        catalog = page.locator('[data-subtab="extension"]')
        selector = page.locator('[data-subtab="selector"]')
        expect(catalog).to_be_hidden()
        status = dict(catalog=True, credentials=False, adurite=False, staged=True,
                      revision="first", preview={"ids": [101, 202]})
        page.route("**/api/extensions", lambda route: route.fulfill(json=status))
        page.wait_for_function("!checkingExtensions")
        page.evaluate("pollExtensions()")
        expect(catalog).to_be_visible()
        panel = page.locator(".deal-filters")
        for theme in ("dark", "light"):
            page.evaluate("t=>document.documentElement.dataset.theme=t", theme)
            for width in (320, 390, 492, 720, 851, 960, 1050, 1120):
                page.set_viewport_size({"width": width, "height": 600 if width == 960 else 900})
                catalog.click()
                expect(page.locator("#stagedSearch")).to_be_visible()
                expect(page.locator("#stagedCell .invcard")).to_have_count(2)
                self.assertLess(page.locator("#stagedCell").bounding_box()["height"], 190)
                self.assertTrue(page.locator("#snipePanel").evaluate("el=>el.scrollWidth<=el.clientWidth+1"))
                self.assertAlmostEqual(catalog.bounding_box()["width"], selector.bounding_box()["width"], delta=1)
                height = panel.bounding_box()["height"]
                selector.click()
                expect(page.locator("#snipeSearch")).to_be_visible()
                self.assertEqual(panel.bounding_box()["height"], height)
                self.assertTrue(self.public.is_visible())
        page.set_viewport_size({"width": 390, "height": 900})
        status.update(revision="second", preview={"ids": list(range(101, 122))})
        page.wait_for_function("!checkingExtensions")
        page.evaluate("pollExtensions()")
        catalog.click()
        self.assertTrue(page.locator("#stagedCell").evaluate("el=>el.scrollHeight>el.clientHeight"))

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
