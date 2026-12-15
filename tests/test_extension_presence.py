"""Test the loopback signal without starting a server or reading real settings."""
import unittest
from unittest.mock import patch

from core import extensions
from webui.server import create_app


HOST = "http://127.0.0.1:5100"
ORIGIN = "chrome-extension://" + "a" * 32
PATH = "/api/extensions/presence/"
MARKER = b"limdex-presence-v1"
HEADERS = {"Origin": ORIGIN, "Sec-Fetch-Mode": "cors", "Sec-Fetch-Site": "cross-site"}


class ExtensionPresenceTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(extensions._seen, clear=True))
        self.enterContext(patch("core.debug.event"))
        self.enterContext(patch("core.debug.dlog"))
        self.clock = self.enterContext(patch("core.extensions.monotonic", return_value=10))
        self.staged = {}
        self.enterContext(patch("core.config.ensure_ready", return_value={
            "adurite": {"pending_app_export": self.staged}}))
        self.client = create_app().test_client(use_cookies=False)

    def signal(self, name="catalog", **overrides):
        args = dict(base_url=HOST, headers=HEADERS, data=MARKER, content_type="text/plain;charset=UTF-8")
        return self.client.post(PATH + name, **{**args, **overrides})

    def status(self):
        response = self.client.get("/api/extensions")
        self.assertEqual(response.headers["Cache-Control"], "no-store")
        self.assertNotIn("Access-Control-Allow-Origin", response.headers)
        return response.get_json()

    def test_independent_expiry_and_renewal_do_not_touch_staging(self):
        empty = dict(catalog=False, credentials=False, adurite=False, staged=False)
        self.assertEqual(self.status(), empty)
        for name in extensions.NAMES:
            response = self.signal(name)
            self.assertEqual((response.status_code, response.data), (204, b""))
            self.assertEqual(response.headers["Access-Control-Allow-Origin"], ORIGIN)
            self.assertNotIn("Access-Control-Allow-Credentials", response.headers)
        self.assertEqual(self.status(), dict(catalog=True, credentials=True, adurite=True, staged=False))
        self.clock.return_value += 60
        self.signal("adurite")
        self.clock.return_value += 75
        self.assertEqual(self.status(), dict(empty, adurite=True))
        self.clock.return_value += 60
        for field, value in (("ids", [101]), ("filters", {"min": 20})):
            self.staged.clear()
            self.staged[field] = value
            self.assertEqual(self.status(), dict(empty, staged=True))
        self.assertEqual(self.staged, {"filters": {"min": 20}})

    def test_preview_changes_without_disclosing_other_config_or_repeating_ids(self):
        self.staged.update(ids=[101], saved_at=42, unrelated="private")
        def read(revision):
            return self.client.get("/api/extensions", headers={"X-Catalog-Preview": revision}).get_json()
        initial = read("initial")
        self.assertEqual(initial["preview"], {"ids": [101], "saved_at": 42})
        self.assertNotIn("preview", read(initial["revision"]))
        self.staged["ids"] = [202]
        changed = read(initial["revision"])
        self.assertNotEqual(initial["revision"], changed["revision"])
        self.assertEqual(changed["preview"]["ids"], [202])

    def test_rejects_other_origins_hosts_and_payloads(self):
        for origin in ("https://example.test", "null", "", HOST, ORIGIN + ".test",
                       "chrome-extension://" + "x" * 32, ORIGIN + "/"):
            self.assertEqual(self.signal(headers={**HEADERS, "Origin": origin}).status_code, 403)
        for args in ({"base_url": "http://localhost:5100"}, {"base_url": "http://example.test"},
                     {"environ_base": {"REMOTE_ADDR": "192.0.2.1"}},
                     {"content_type": "application/json"}, {"data": b"x" * len(MARKER)},
                     {"data": MARKER + b"!"}, {"headers": {**HEADERS, "Cookie": "a=b"}},
                     {"headers": {**HEADERS, "Sec-Fetch-Mode": "no-cors"}}):
            self.assertEqual(self.signal(**args).status_code, 403)
        for name in ("unknown", "catalog?x=1"):
            self.assertEqual(self.signal(name).status_code, 403)
        self.assertFalse(any(self.status().values()))

    def test_extensions_cannot_read_status_or_modify_settings(self):
        for method, path in (("GET", "/api/extensions"), ("POST", "/api/config"),
                             ("POST", "/api/ui/event")):
            response = self.client.open(path, method=method, headers=HEADERS, base_url=HOST)
            self.assertEqual(response.status_code, 403)
            self.assertNotIn("Access-Control-Allow-Origin", response.headers)
