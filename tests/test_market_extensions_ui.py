"""Offline extension discovery and Catalog visibility in Market."""
import unittest

from playwright.sync_api import expect

from tests import test_thumbnail_stability as fixtures


class ExtensionSettingsTests(unittest.TestCase):
    setUpClass = classmethod(fixtures.ThumbnailStabilityTests.setUpClass.__func__)
    tearDownClass = classmethod(fixtures.ThumbnailStabilityTests.tearDownClass.__func__)
    tearDown = fixtures.ThumbnailStabilityTests.tearDown

    def setUp(self):
        fixtures.ThumbnailStabilityTests.setUp(self)
        self.status = dict(catalog=False, adurite=False, credentials=False, staged=False)
        self.page.route("**/api/extensions", lambda route: route.fulfill(json=self.status))
        self.page.wait_for_function("!checkingExtensions")
        self.catalog = self.page.locator('[data-subtab="extension"]')
        self.selector = self.page.locator('[data-subtab="selector"]')
        self.settings = self.page.locator("#extensionsBtn")
        self.page.locator('[data-tab="deals"]').click()

    def refresh(self, **status):
        self.status.update(status)
        self.page.wait_for_function("!checkingExtensions")
        self.page.evaluate("pollExtensions()")

    def test_discovery_does_not_change_preferences_or_grant_consent(self):
        self.settings.click()
        expect(self.page.locator("#extensionsGroup summary")).to_be_focused()
        statuses = self.page.locator(".extension-status")
        expect(statuses).to_have_text(["Waiting…"] * 3)
        self.refresh(credentials=True)
        expect(statuses).to_have_text(["Waiting…", "Waiting…", "Connected"])
        expect(self.page.locator("#settingsSave")).to_be_disabled()
        expect(self.page.locator("#extensionsGroup input")).to_have_count(1)
        setting = self.page.get_by_label("Use Adurite Helper when connected")
        setting.uncheck()
        self.refresh(adurite=True)
        expect(statuses).to_have_text(["Waiting…", "Connected", "Connected"])
        expect(setting).not_to_be_checked()
        expect(self.page.locator("#settingsSave")).to_be_enabled()
        self.page.keyboard.press("Escape")
        expect(self.settings).to_be_focused()
        expect(self.catalog).to_be_hidden()

    def test_startup_wait_expiry_signal_loss_and_recovery(self):
        self.settings.click()
        status = self.page.locator('[data-extension="credentials"]')
        expect(status).to_have_text("Waiting…")
        self.page.evaluate("performance.now = ()=>extensionStartup+66000")
        self.refresh()
        expect(status).to_have_text("Not detected")
        self.refresh(credentials=True)
        expect(status).to_have_text("Connected")
        self.refresh(credentials=False)
        expect(status).to_have_text("Signal lost")
        self.refresh(credentials=True)
        expect(status).to_have_text("Connected")
        expect(self.page.locator("#settingsSave")).to_be_disabled()

    def test_disconnect_hides_the_empty_pane_and_recovers_keyboard_focus(self):
        expect(self.catalog).to_be_hidden()
        self.selector.press("ArrowRight")
        expect(self.selector).to_be_focused()
        self.assertAlmostEqual(self.selector.bounding_box()["width"],
                               self.page.locator("#snipePanel .subtabs").bounding_box()["width"], delta=1)
        self.refresh(catalog=True)
        expect(self.catalog).to_have_text("Catalog")
        self.selector.press("ArrowRight")
        expect(self.catalog).to_be_focused()
        expect(self.page.locator("#stagedSearch")).to_be_visible()
        self.page.locator("#stagedSearch").focus()
        self.refresh(catalog=False)
        expect(self.catalog).to_be_hidden()
        expect(self.selector).to_be_focused()
        expect(self.page.locator("#snipeSearch")).to_be_visible()
        self.refresh(catalog=True)
        expect(self.catalog).to_be_visible()
        expect(self.selector).to_be_focused()

    def test_staged_items_filters_and_applied_targets_survive_disconnect(self):
        for saved in ("stagedInfo.ids = [101]", "stagedInfo.filters = {min: 100}",
                      "extLoaded.add('101')", "snipeSel.add('101');extLoaded.add('101')"):
            with self.subTest(saved=saved):
                self.refresh(catalog=True)
                self.page.evaluate("stagedInfo={ids:[]};extLoaded.clear();snipeSel.clear();" +
                                   saved + ";renderStagedPane();renderSnipeStats()")
                before = self.page.evaluate("[stagedInfo,[...extLoaded],[...snipeSel]]")
                self.refresh(catalog=False)
                expect(self.catalog).to_be_visible()
                self.assertEqual(before, self.page.evaluate("[stagedInfo,[...extLoaded],[...snipeSel]]"))
        self.page.evaluate("stagedInfo={ids:[]};extLoaded.clear();renderSnipeStats()")
        expect(self.catalog).to_be_hidden()
        self.refresh(staged=True)
        self.catalog.click()
        expect(self.page.locator("#stagedCell")).to_contain_text("Saved Catalog export")
        self.page.route("**/api/extensions", lambda route: route.abort())
        self.refresh()
        expect(self.catalog).to_be_visible()
        self.settings.click()
        expect(self.page.locator(".extension-status")).to_have_text(["Unavailable"] * 3)

    def test_staging_refresh_applies_only_on_load_and_preserves_settings(self):
        self.refresh(staged=True)
        self.catalog.click()
        self.assertEqual(self.page.evaluate("[...snipeSel]"), [])
        self.page.evaluate("cfg.adurite.helper_auto = false")
        reads = []

        def config(route):
            if route.request.method == "GET":
                reads.append(route.request.url)
                return route.fulfill(json={"adurite": {"pending_app_export": {"ids": [101, 202]}}})
            return route.fulfill(json={"ok": True})

        self.page.route("**/api/config*", config)
        self.page.locator("#btn-load-app-export").click()
        expect(self.page.locator("#appExportHint")).to_have_text("Loaded 2 items.")
        self.assertEqual(reads, ["http://rolimons.test/api/config"])
        self.assertIs(self.page.evaluate("cfg.adurite.helper_auto"), False)
        self.refresh(staged=False)
        expect(self.catalog).to_be_visible()
        self.assertEqual(self.page.evaluate("[...extLoaded]"), ["101", "202"])
        self.page.route("**/api/config*", lambda route: route.fulfill(status=503, json={}))
        self.page.locator("#btn-load-app-export").click()
        expect(self.page.locator("#appExportHint")).to_contain_text("Load failed")
        self.assertEqual(self.page.evaluate("stagedInfo.ids"), [101, 202])
        self.assertEqual(self.page.evaluate("[...snipeSel]"), ["101", "202"])

    def test_latest_preview_replaces_stale_items_without_silently_applying_them(self):
        self.refresh(staged=True, revision="first", preview={"ids": [101]})
        self.catalog.click()
        self.refresh(staged=True, revision="second", preview={"ids": [202]})
        self.assertEqual(self.page.evaluate("stagedInfo.ids"), [202])
        self.assertEqual(self.page.evaluate("[...snipeSel]"), [])
        self.page.route("**/api/config", lambda route: route.fulfill(
            json={"adurite": {"pending_app_export": {"ids": [303]}}}))
        self.page.locator("#btn-load-app-export").click()
        expect(self.page.locator("#appExportHint")).to_contain_text("Catalog changed")
        self.assertEqual(self.page.evaluate("stagedInfo.ids"), [303])
        self.assertEqual(self.page.evaluate("[...snipeSel]"), [])
        self.status["preview"] = {"ids": [303]}
        self.page.locator("#btn-load-app-export").click()
        self.page.wait_for_function("snipeSel.has('303')")

    def test_setup_actions_and_dialog_fit_both_themes(self):
        for theme in ("dark", "light"):
            self.page.evaluate("theme=>document.documentElement.dataset.theme=theme", theme)
            for width, height in ((1250, 900), (960, 600), (480, 540), (320, 500)):
                self.page.set_viewport_size({"width": width, "height": height})
                self.assertTrue(self.page.locator("header button").evaluate_all("""
                    items=>items.every(button=>{
                      const box=button.getBoundingClientRect();
                      return document.elementFromPoint(box.x+box.width/2,box.y+box.height/2)
                        ?.closest("button")===button;
                    })"""))
                self.settings.click()
                first = self.page.locator("#extensionsGroup summary")
                first.press("Shift+Tab")
                close = self.page.locator("#settingsOverlay").get_by_role("button", name="Close")
                expect(close).to_be_focused()
                self.page.keyboard.press("Tab")
                expect(first).to_be_focused()
                for name in ("Catalog", "Adurite Helper", "Credential Sync"):
                    button = self.page.get_by_role("button", name="Set up " + name)
                    button.click()
                    panel = self.page.locator("#" + button.get_attribute("aria-controls"))
                    expect(panel).to_be_visible()
                    link = panel.locator("a")
                    self.assertTrue(link.get_attribute("href").startswith("https://github.com/qinaustin-star/"))
                    self.assertEqual(link.get_attribute("rel"), "noopener noreferrer")
                    self.assertTrue(self.page.locator("#tab-settings").evaluate(
                        "el=>el.scrollWidth<=el.clientWidth+1"))
                    button.click()
                    expect(panel).to_be_hidden()
                self.page.keyboard.press("Escape")
