"""Offline interactions with the Adurite blacklist."""
import unittest

from playwright.sync_api import expect

from tests import test_thumbnail_stability as fixtures


class BlacklistPickerTests(unittest.TestCase):
    setUpClass = classmethod(fixtures.ThumbnailStabilityTests.setUpClass.__func__)
    tearDownClass = classmethod(fixtures.ThumbnailStabilityTests.tearDownClass.__func__)
    tearDown = fixtures.ThumbnailStabilityTests.tearDown

    def setUp(self):
        fixtures.ThumbnailStabilityTests.setUp(self)
        self.search = self.page.locator("#blackSearch")
        self.save = self.page.locator("#settingsSave")
        self.rows = self.page.locator("#blackChoices button")
        self.group = self.page.locator("details:has(#blackSearch) summary")
        self.posts = []
        self.requests = 0
        self.page.route("**/api/config", self.save_config)
        self.page.route("**/api/catalog/choices", self.catalog)
        self.page.route("**/api/catalog/lookup", lambda route: route.abort())
        self.config = self.client.get("/api/config").get_json()
        self.config["adurite"]["blacklist_ids"] = ["303", 404]
        self.page.route("**/api/config?full=1", lambda route: route.fulfill(json=self.config))
        self.page.evaluate("loadCfg()")
        self.page.evaluate("openSettings()")

    def save_config(self, route):
        self.posts.append(route.request.post_data_json)
        self.config["adurite"].update(self.posts[-1].get("adurite", {}))
        route.fulfill(json={"ok": True})

    def catalog(self, route):
        self.requests += 1
        rows = [{"id": str(n), "name": f"Crystal {n}", "acronym": "GEMSTONE"}
                for n in range(1000, 3400)]
        rows += [{"id": "303", "name": "Crown"}, {"id": "999", "name": "Crystal"}, {"id": "101", "name": "Green", "acronym": "GEM"},
                 {"id": "202", "name": "Violet", "search_aliases": ["gem"]}]
        route.fulfill(json={"rows": rows})

    def paste(self, text):
        self.search.evaluate("""(el,text)=>{
            const clipboardData=new DataTransfer();
            clipboardData.setData("text/plain",text);
            el.dispatchEvent(new ClipboardEvent("paste",{clipboardData,cancelable:true}));
        }""", text)

    def test_saved_ids_keyboard_ranking_and_local_search(self):
        self.group.click()
        expect(self.page.locator("#blackSelected")).to_contain_text("Crown")
        self.search.fill("Crystal")
        expect(self.rows.first).to_have_text("Crystal")
        self.search.fill("Gem")
        expect(self.rows).to_have_count(20)
        expect(self.rows.first).to_have_text("Green")
        expect(self.save).to_be_disabled()
        self.search.press("ArrowDown")
        self.search.press("ArrowDown")
        self.search.press("Enter")
        expect(self.page.locator("#blackSelected")).to_contain_text("Violet")
        self.search.fill("101")
        expect(self.rows.first).to_have_text("Green")
        self.rows.first.click()
        self.save.click()
        expect(self.save).to_be_disabled()
        self.assertEqual(self.posts[-1], {"adurite": {"blacklist_ids": [303, 404, 202, 101],
                                                     "blacklist_previous": [303, 404]}})
        self.page.evaluate("loadCfg()")
        self.page.evaluate("openSettings()")
        self.group.click()
        self.page.get_by_role("button", name="+1 more").click()
        self.page.get_by_role("button", name="Remove ID 404").click()
        self.save.click()
        expect(self.save).to_be_disabled()
        self.assertEqual(self.posts[-1]["adurite"]["blacklist_ids"], [303, 202, 101])
        self.assertEqual(self.requests, 1)

    def test_concurrent_alert_addition_appears_after_save_and_can_be_removed(self):
        self.group.click()
        self.paste("303 101")
        self.page.route("**/api/config", lambda r: r.fulfill(json={
            "ok": True, "blacklist_ids": [303, 404, 202, 101]}), times=1)
        self.save.click()
        expect(self.save).to_be_disabled()
        self.page.get_by_role("button", name="+1 more").click()
        self.page.get_by_role("button", name="Remove Violet").click()
        self.save.click()
        expect(self.save).to_be_disabled()
        self.assertEqual(self.posts[-1]["adurite"]["blacklist_previous"], [303, 404, 202, 101])

    def test_numeric_enter_is_exact_unless_a_result_is_chosen(self):
        self.group.click()
        expect(self.page.locator("#blackSelected")).to_contain_text("Crown")
        for query in ("303", "13", "13"):
            self.search.fill(query)
            expect(self.rows.first).to_have_text("Crystal 1303" if query == "303" else "Crystal 1013")
            self.search.press("Enter")
            expect(self.search).to_have_value("")
        self.search.fill("303")
        self.search.press("ArrowDown")
        self.search.press("Enter")
        self.search.fill("13")
        self.rows.first.click()
        self.save.click()
        expect(self.save).to_be_disabled()
        self.assertEqual(self.posts[-1]["adurite"]["blacklist_ids"], [303, 404, 13, 1303, 1013])

    def test_offline_numeric_enter_rejects_unsafe_ids_and_ignores_duplicates(self):
        self.page.route("**/api/catalog/choices", lambda route: route.abort())
        self.group.click()
        self.search.fill("9007199254740993")
        self.search.press("Enter")
        expect(self.page.locator("#settingsSaved")).to_contain_text("Invalid item ID")
        for query in ("303", "158380697314856", "158380697314856"):
            self.search.fill(query)
            self.search.press("Enter")
        self.save.click()
        expect(self.save).to_be_disabled()
        self.assertEqual(self.posts[-1]["adurite"]["blacklist_ids"], [303, 404, 158380697314856])

    def test_offline_paste_deduplicates_without_loss_and_escape_keeps_settings(self):
        self.page.route("**/api/catalog/choices", lambda route: route.abort())
        self.group.click()
        self.search.click()
        expect(self.page.locator("#blackChoices")).to_contain_text("unavailable")
        self.search.press("Escape")
        expect(self.search).to_be_focused()
        self.paste("404, 404; 123\n158380697314856 303")
        self.save.click()
        expect(self.save).to_be_disabled()
        self.assertEqual(self.posts[-1]["adurite"]["blacklist_ids"], [303, 404, 123, 158380697314856])
        self.paste("101 99999999999999999999")
        expect(self.page.locator("#settingsSaved")).to_contain_text("Invalid item ID")
        expect(self.save).to_be_disabled()

    def test_compact_dropdown_above_input_does_not_shift_settings(self):
        self.page.set_viewport_size({"width": 360, "height": 650})
        self.group.click()
        self.search.scroll_into_view_if_needed()
        expect(self.page.locator("#blackSelected")).to_contain_text("Crown")
        expect(self.page.locator("#blackSelected")).to_contain_text("+1 more")
        self.search.click()
        self.search.fill("crystal")
        expect(self.rows).to_have_count(20)
        rect = self.page.locator("#blackChoices").bounding_box()
        self.assertGreaterEqual(rect["x"], 0)
        self.assertLessEqual(rect["x"] + rect["width"], 360)
        self.assertGreaterEqual(rect["y"], 0)
        self.assertLessEqual(rect["y"] + rect["height"], self.search.bounding_box()["y"])
        self.rows.first.click()
        expect(self.save).to_be_enabled()
