"""Exercise the bundled Discord Settings controls against synthetic replies only."""
import unittest
from urllib.parse import urlsplit

from playwright.sync_api import expect, sync_playwright

from tests.test_thumbnail_stability import app


class DiscordSettingsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.engine = sync_playwright().start()
        cls.browser = cls.engine.chromium.launch()

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.engine.stop()

    def setUp(self):
        self.client = app.test_client()
        self.page = self.browser.new_page(viewport={"width": 410, "height": 645}, reduced_motion="reduce")
        self.page.set_default_timeout(4000)
        self.errors = []
        self.posts = []
        self.offline = False
        self.deny_route = False
        self.state = dict(available=True, configured=False, connected=False, pending=False,
                          destinations=[], default="", routes={}, message="")
        self.page.on("pageerror", lambda error: self.errors.append(str(error)))
        self.page.route("**/*", self.serve)
        self.page.goto("http://notifications.test/")
        self.page.wait_for_function("cfgLoaded && customCards.length === 3")
        self.group = self.page.locator(".discord-settings")
        self.panel = self.group.locator(".discord-connect")
        self.open()

    def open(self):
        self.page.evaluate("openSettings()")
        self.group.locator("summary").first.click()

    def reopen(self):
        self.page.evaluate("closeSettings()")
        self.open()

    def tearDown(self):
        self.page.close()
        self.assertEqual(self.errors, [])

    def serve(self, route):
        req = route.request
        url = urlsplit(req.url)
        if url.hostname != "notifications.test":
            self.errors.append("Unexpected outbound request")
            return route.abort()
        if url.path.startswith("/api/discord/connect/"):
            action = url.path.split("/")[-1]
            if action == "status":
                if self.offline:
                    return route.abort()
                return route.fulfill(json=self.state)
            data = req.post_data_json
            self.posts.append((req.method, action, data))
            if action in ("start", "cancel"):
                self.state.update(pending=action == "start")
            if action == "test":
                return route.fulfill(status=403, json={"ok": False, "message": "No access."})
            if action == "route":
                if self.deny_route:
                    return route.fulfill(status=403, json={"ok": False, "message": "No access."})
                if data["feature"] == "default":
                    self.state["default"] = data["id"]
                elif data["id"]:
                    self.state["routes"][data["feature"]] = data["id"]
                else:
                    self.state["routes"].pop(data["feature"], None)
            if action == "label":
                self.state["destinations"][0]["label"] = data["label"]
            if action == "disconnect":
                self.state.update(connected=False, destinations=[], default="", routes={})
            return route.fulfill(json={"ok": True, "message": "Saved."})
        response = self.client.open(url.path + ("?" + url.query if url.query else ""),
                                    method=req.method, data=req.post_data_buffer,
                                    content_type=req.headers.get("content-type"))
        route.fulfill(status=response.status_code, body=response.data, content_type=response.content_type)
        response.close()

    def press(self, text):
        self.panel.get_by_role("button", name=text, exact=True).first.click()

    def connect(self):
        self.state.update(configured=True, connected=True, pending=False, default="101",
                          destinations=[{"id": "101", "label": "#alerts"}])

    def test_connection_cancel_poll_reopen_and_confirmed_local_removal(self):
        self.press("Connect Discord")
        expect(self.panel).to_contain_text("Finish connecting")
        self.press("Cancel")
        self.press("Connect Discord")
        expect(self.panel).to_contain_text("Finish connecting")
        self.connect()
        expect(self.panel.locator(".discord-default")).to_have_text("Default")
        expect(self.panel.locator(".discord-star")).to_have_attribute("aria-pressed", "true")
        expect(self.panel.locator(".discord-routes")).to_have_count(0)
        self.assertEqual(self.posts, [("POST", name, {}) for name in ("start", "cancel", "start")])
        self.press("Send test alert")
        expect(self.panel).to_contain_text("No access.")
        self.assertEqual(self.posts[-1], ("POST", "test", {"id": "101"}))
        self.press("Manage")
        label = self.panel.get_by_label("Local channel label")
        label.fill("#alerts <b>private</b>")
        self.press("Save label")
        expect(self.panel).to_contain_text("#alerts <b>private</b>")
        expect(self.panel.locator("b")).to_have_count(0)
        self.reopen()
        expect(self.panel).to_contain_text("#alerts <b>private</b>")
        self.press("Manage")
        self.press("Disconnect")
        self.press("Cancel")
        self.assertEqual(self.posts[-1][1], "label")
        self.press("Manage")
        self.press("Disconnect")
        self.press("Disconnect")
        expect(self.panel).to_contain_text("Connect Discord")
        self.assertEqual(self.posts[-1], ("POST", "disconnect", {"id": "101"}))

    def test_mentions_are_optional_and_preserve_the_id(self):
        self.group.locator(".discord-mentions summary").click()
        wanted = self.group.locator("#s_ping_wanted")
        other = self.group.locator("#s_ping_generic")
        user = self.group.locator("#s_discord_user_id")
        wanted.uncheck()
        other.uncheck()
        expect(user).to_be_hidden()
        wanted.check()
        user.fill("987654321012345678")
        wanted.uncheck()
        expect(user).to_be_hidden()
        other.check()
        expect(user).to_have_value("987654321012345678")
        expect(self.page.locator("#settingsSave")).to_be_enabled()
        patches = []
        self.page.route("**/api/config", lambda route: (
            patches.append(route.request.post_data_json), route.fulfill(json={"ok": True})))
        self.page.locator("#settingsSave").click()
        expect(self.page.locator("#settingsSave")).to_be_disabled()
        self.assertEqual(patches, [{"app": {"ping_generic": True, "discord_user_id": "987654321012345678"}}])
        self.assertFalse(self.posts)

    def test_default_star_moves_inherited_alerts_and_preserves_fixed_channels(self):
        self.connect()
        self.state["destinations"].append({"id": "202", "label": "#deals"})
        self.reopen()
        stars = self.panel.locator(".discord-star")
        selected = self.panel.locator(".discord-route option:checked")
        deals = self.panel.locator('select[data-feature="adurite"]')
        expect(stars).to_have_text(["★", "☆"])
        expect(stars.first).to_be_disabled()
        expect(stars.last).to_have_accessible_name("Make #deals the default for Market and Trades")
        expect(deals).to_be_hidden()
        self.panel.locator(".discord-routes summary").click()
        expect(deals).to_be_visible()
        expect(selected).to_have_text(["★ #alerts"] * 4)
        self.assertFalse(self.posts)

        # Pinning to the current default must survive changing the shared channel.
        deals.select_option("101")
        expect(deals).to_have_attribute("title", "#alerts")
        expect(deals).to_be_focused()
        stars.last.press("Enter")
        expect(stars).to_have_text(["☆", "★"])
        expect(stars.last).to_be_focused()
        expect(self.panel.locator(".discord-destination").filter(has_text="Default")).to_contain_text("#deals")
        expect(selected).to_have_text(["★ #deals", "★ #deals", "#alerts", "★ #deals"])
        deals.select_option(value="")
        expect(deals).to_have_attribute("title", "Default channel, #deals")
        expect(selected).to_have_text(["★ #deals"] * 4)
        self.panel.locator(".discord-routes summary").click()
        stars.first.click()
        expect(stars.first).to_have_attribute("aria-pressed", "true")
        expect(deals).to_be_hidden()
        self.assertEqual(self.posts, [
            ("POST", "route", {"feature": "adurite", "id": "101"}),
            ("POST", "route", {"feature": "default", "id": "202"}),
            ("POST", "route", {"feature": "adurite", "id": ""}),
            ("POST", "route", {"feature": "default", "id": "101"}),
        ])

    def test_failed_default_change_keeps_previous_channel_and_restores_focus(self):
        self.connect()
        self.state["destinations"].append({"id": "202", "label": "#deals"})
        self.deny_route = True
        self.reopen()
        stars = self.panel.locator(".discord-star")
        stars.last.click()
        expect(self.panel.locator(".discord-notice")).to_have_text("No access.")
        expect(stars).to_have_text(["★", "☆"])
        expect(stars.last).to_be_focused()
        expect(self.panel.locator(".discord-route option:checked")).to_have_text(["★ #alerts"] * 4)

    def test_missing_default_keeps_disconnected_routes_off_and_duplicate_names_distinct(self):
        self.connect()
        self.state["destinations"].append({"id": "202", "label": "#alerts"})
        self.state.update(default="", routes={"adurite": "", "trades": "202"})
        self.page.set_viewport_size({"width": 320, "height": 555})
        self.reopen()
        expect(self.panel.locator(".discord-name")).to_have_text(["#alerts · 101", "#alerts · 202"])
        expect(self.panel.locator(".discord-default")).to_have_count(0)
        selected = self.panel.locator(".discord-route option:checked")
        expect(selected).to_have_text(["Disconnected"] * 3 + ["#alerts · 202"])
        self.panel.locator(".discord-star").first.click()
        expect(selected).to_have_text(["★ #alerts · 101"] * 2 + ["Disconnected", "#alerts · 202"])
        self.assertTrue(self.group.evaluate("el=>el.scrollWidth<=el.clientWidth+1"))

    def test_close_discards_controls_before_the_next_toggle_event(self):
        self.connect()
        self.state.update(routes={"adurite": ""})
        self.reopen()
        expect(self.panel.locator('select[data-feature="adurite"]')).to_have_value("off")
        remaining = self.page.evaluate("""() => {
            closeSettings();
            return document.querySelectorAll(".discord-controls :is(button,select,input)").length;
        }""")
        self.assertEqual(remaining, 0)
        self.state.update(routes={})
        self.open()
        expect(self.panel.locator(".discord-default")).to_have_text("Default")
        expect(self.panel.locator("select")).to_have_count(0)
        self.assertFalse(self.posts)

    def test_disconnected_route_is_not_labeled_as_default(self):
        self.connect()
        self.state["destinations"].append({"id": "202", "label": "Channel " + "8" * 20})
        self.state.update(routes={"adurite": ""})
        self.page.set_viewport_size({"width": 320, "height": 555})
        self.reopen()
        select = self.panel.locator('select[data-feature="adurite"]')
        expect(select).to_have_value("off")
        select.select_option("202")
        expect(self.panel.locator(".discord-notice")).to_have_text("Saved.")
        expect(select).to_have_value("202")
        self.assertEqual(self.posts, [("POST", "route", {"feature": "adurite", "id": "202"})])
        self.assertTrue(self.group.evaluate("el=>el.scrollWidth<=el.clientWidth+1"))
        expect(self.page.locator("#settingsSave")).to_be_disabled()

    def test_shared_channels_hide_unused_legacy_setup_and_preserve_saved_fields(self):
        self.connect()
        self.reopen()
        expect(self.panel).to_contain_text("#alerts")
        legacy = self.group.locator(".discord-legacy")
        expect(legacy).to_be_hidden()
        legacy.locator("input[type=password]").evaluate("el=>el.value='fixture'")
        self.group.locator("summary").first.click()
        self.group.locator("summary").first.click()
        expect(legacy.locator("summary")).to_have_text("Saved bot settings (inactive)")
        expect(legacy.locator("input[type=password]")).to_have_value("fixture")
        self.assertFalse(self.posts)

    def test_build_without_oauth_retains_advanced_settings_and_retries(self):
        self.offline = True
        self.reopen()
        expect(self.panel).to_contain_text("Retry")
        self.offline = False
        self.state.update(available=False)
        self.press("Retry")
        expect(self.panel).to_contain_text("unavailable")
        self.group.locator(".discord-legacy summary").click()
        expect(self.group.locator(".discord-legacy input[type=password]")).to_be_visible()
        self.assertFalse(self.posts)

    def test_connected_sender_uses_composer_for_once_and_schedule(self):
        self.connect()
        self.state["destinations"].append({"id": "202", "label": "#announcements"})
        self.page.evaluate("closeSettings()")
        self.page.get_by_role("tab", name="Discord Sender").click()
        picker = self.page.locator("#dcDestination")
        expect(picker).to_have_value("")
        expect(self.page.locator("#dcSendOnce")).to_be_hidden()
        picker.select_option("webhook:202")
        expect(self.page.locator("#dcToken")).to_be_hidden()
        self.page.locator("#dcMessage").fill("Hello")
        self.page.locator("#dcMinInterval").fill("5")
        setup = self.page.evaluate("dcCurrentSetupData()")
        self.assertEqual(setup["channel_id"], "webhook:202")
        self.assertIsNone(setup["guild_id"])
        self.page.locator("#dcBack").click()
        self.page.evaluate("data => dcApplySetup(data)", setup)
        expect(picker).to_have_value("webhook:202")
        calls = []

        def record(route):
            calls.append(route.request.post_data_json)
            route.fulfill(json={"ok": True, "id": "303"})

        self.page.route("**/api/discord/send-test", record)
        self.page.route("**/api/dsender/start", record)
        self.page.locator("#dcSendOnce").click()
        expect(self.page.locator("#dcMsg")).to_have_text("sent once")
        self.page.locator("#dsenderStart").click()
        expect(self.page.locator("#dcMsg")).to_have_text("")
        self.assertEqual(calls, [{"channel_id": "webhook:202"},
                                 {"channel_id": "webhook:202", "resume": False}])
        self.assertFalse(self.posts)
