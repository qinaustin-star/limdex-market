"""Synthetic Roblox v2 inventory contracts; no accounts or network."""
import copy
from pathlib import Path
import shutil
import subprocess
import unittest
from unittest import mock

from core import inventory
from services import ad_poster


class Response:
    def __init__(self, payload=None, status=200):
        self.payload = payload
        self.status_code = status
        self.headers = {}

    def json(self):
        return self.payload


def group(item_id="939596", kind="Bundle", holds=(False, True)):
    target = {"itemType": kind, "targetId": item_id}
    return {
        "collectibleItemId": "synthetic-item-" + item_id,
        "itemTarget": target, "itemName": "Synthetic Head",
        "originalPrice": 100, "recentAveragePrice": 900, "assetStock": 20,
        "instances": [{
            "collectibleItemInstanceId": f"synthetic-copy-{item_id}-{n}",
            "itemTarget": dict(target), "itemName": "Synthetic Head",
            "serialNumber": n + 1, "originalPrice": 100,
            "recentAveragePrice": 900, "assetStock": 20, "isOnHold": held,
        } for n, held in enumerate(holds)],
    }


def page(*items, cursor=None):
    return {"userId": 123, "items": list(items), "nextPageCursor": cursor}


class TestTradableInventory(unittest.TestCase):
    def fetch(self, payload, **kwargs):
        return inventory.fetch_collectibles(
            123, "synthetic-cookie", fetcher=lambda *a, **k: Response(payload), **kwargs)

    def test_grouped_bundles_and_assets_keep_copies_and_holds(self):
        copies = self.fetch(page(group(), group("101", "Asset", (False,))))
        self.assertEqual(copies, [
            {"asset_id": "939596", "name": "Synthetic Head", "is_on_hold": False, "is_bundle": True},
            {"asset_id": "939596", "name": "Synthetic Head", "is_on_hold": True, "is_bundle": True},
            {"asset_id": "101", "name": "Synthetic Head", "is_on_hold": False, "is_bundle": False},
        ])
        cards = inventory.enrich_inventory(copies, {
            "939596": ["Synthetic Head", "SH", 900, 1000]}, {})
        self.assertEqual((cards[0]["id"], cards[0]["copies"], cards[0]["held"],
                          cards[0]["is_bundle"], cards[0]["acronym"]),
                         ("939596", 2, 1, True, "SH"))

    def test_pagination_uses_fixed_authenticated_url_and_deduplicates_instances(self):
        first = group()
        last = group("101", "Asset", (False,))
        pages = [page(first, cursor="opaque+/=cursor"), page(first, last)]
        calls = []

        def get(url, **kwargs):
            calls.append((url, kwargs))
            return Response(pages.pop(0))

        copies = inventory.fetch_collectibles(123, "synthetic-cookie", fetcher=get)
        self.assertEqual([row["asset_id"] for row in copies], ["939596", "939596", "101"])
        self.assertEqual(len(calls), 2)
        for url, kw in calls:
            self.assertEqual(url, "https://trades.roblox.com/v2/users/123/tradableItems")
            self.assertEqual(kw["headers"]["Cookie"], ".ROBLOSECURITY=synthetic-cookie")
            self.assertIs(kw["allow_redirects"], False)
            self.assertEqual({k: kw["params"][k] for k in ("limit", "sortBy", "sortOrder")},
                             {"limit": 100, "sortBy": "CreationTime", "sortOrder": 2})
        self.assertEqual(calls[1][1]["params"]["cursor"], "opaque+/=cursor")

    def test_optional_instance_target_and_name_use_group(self):
        item = group(holds=(False,))
        del item["instances"][0]["itemTarget"]
        del item["instances"][0]["itemName"]
        self.assertEqual(self.fetch(page(item)), [{
            "asset_id": "939596", "name": "Synthetic Head",
            "is_on_hold": False, "is_bundle": True}])

    def test_bad_hold_data_never_becomes_available(self):
        for value in (None, "false", 0, 1):
            for require_hold in (False, True):
                with self.subTest(value=value, require_hold=require_hold):
                    item = group(holds=(value,))
                    with self.assertRaisesRegex(inventory.InventoryError, "hold"):
                        self.fetch(page(item), require_hold=require_hold)

    def test_rejects_malformed_payloads_and_targets(self):
        bad = [None, [], {}, {"items": {}}, page(None)]
        for key, value in (("instances", None), ("itemTarget", {})):
            item = group()
            item[key] = value
            bad.append(page(item))
        for key, value in (("collectibleItemInstanceId", ""), ("itemTarget", {}),
                           ("itemTarget", {"itemType": "Other", "targetId": "939596"}),
                           ("itemTarget", {"itemType": "Bundle", "targetId": "../1"})):
            item = group()
            item["instances"][0][key] = value
            bad.append(page(item))
        for payload in bad:
            with self.subTest(payload=payload):
                with self.assertRaises(inventory.InventoryError):
                    self.fetch(payload)

    def test_conflicting_duplicate_hold_is_an_error(self):
        original = group(holds=(False,))
        changed = copy.deepcopy(original)
        changed["instances"][0]["isOnHold"] = True
        with self.assertRaises(inventory.InventoryError):
            self.fetch(page(original, changed))

    def test_bad_or_repeated_cursors_stop_with_error(self):
        for cursor in ({}, 7, "x" * 4097, "bad\ncursor", "repeat"):
            with self.subTest(cursor=cursor):
                get = mock.Mock(side_effect=[Response(page(cursor=cursor)),
                                            Response(page(cursor=cursor)),
                                            AssertionError("pagination not stopped")])
                with self.assertRaisesRegex(inventory.InventoryError, "cursor"):
                    inventory.fetch_collectibles(123, "synthetic-cookie", fetcher=get)
                self.assertLessEqual(get.call_count, 2)

    def test_auth_http_json_and_network_errors_do_not_fall_back(self):
        for status in (301, 302, 401, 403, 429, 500):
            with self.subTest(status=status):
                get = mock.Mock(return_value=Response({}, status))
                with self.assertRaises(inventory.InventoryError):
                    inventory.fetch_collectibles(123, "synthetic-cookie", fetcher=get)
                self.assertEqual(get.call_count, 1)
        for error in (ValueError("synthetic-cookie"), OSError("synthetic-cookie")):
            get = mock.Mock(side_effect=error)
            with self.assertRaises(inventory.InventoryError) as caught:
                inventory.fetch_collectibles(123, "synthetic-cookie", fetcher=get)
            self.assertNotIn("synthetic-cookie", str(caught.exception))
        response = mock.Mock(status_code=200)
        response.json.side_effect = ValueError("not JSON")
        with self.assertRaisesRegex(inventory.InventoryError, "JSON"):
            inventory.fetch_collectibles(123, "synthetic-cookie", fetcher=lambda *a, **k: response)

    def test_invalid_user_ids_never_reach_http(self):
        for user_id in (0, -1, True, 1.2, "1/../2", "https://example.com", "1?x=2", "1\n", None):
            with self.subTest(user_id=user_id):
                get = mock.Mock(return_value=Response(page()))
                with self.assertRaises(inventory.InventoryError):
                    inventory.fetch_collectibles(user_id, "synthetic-cookie", fetcher=get)
                get.assert_not_called()

    def test_real_ad_resolver_can_generate_bundle_offers_with_hold_filter(self):
        copies = self.fetch(page(group()))
        raw = [{"assetId": int(row["asset_id"]), "isOnHold": row["is_on_hold"]}
               for row in copies]
        catalog = {"939596": ["Synthetic Head", "SH", 900, 1000]}
        for kind in ("top4", "random4"):
            self.assertEqual(ad_poster.entry_offering({"kind": kind}, raw, catalog, True), [939596])
            self.assertEqual(ad_poster.entry_offering({"kind": kind}, raw, catalog, False), [939596, 939596])
        self.assertEqual(ad_poster.entry_offering({"kind": "custom", "offering": [939596]},
                                                 raw, catalog, True), [939596])


class TestBundleInventoryRoutes(unittest.TestCase):
    def setUp(self):
        from core import config
        from services.registry import registry
        from webui import server
        self.cfg = {"poster": {"player_id": 123, "roblox_cookie": "synthetic-cookie"},
                    "trade_alerts": {}}
        self.poster = ad_poster.AdPosterService()
        self.catalog = {"939596": ["Synthetic Head", "SH", 900, 1000],
                        "101": ["Synthetic Hat", "HT", 50, 100]}
        for patcher in (
            mock.patch.object(config, "ensure_ready", side_effect=lambda *a, **k: self.cfg),
            mock.patch.dict(registry, {"poster": self.poster}),
            mock.patch("core.catalog.get_catalog", return_value=self.catalog),
            mock.patch("core.catalog.bundle_ids", return_value={"939596"}),
            mock.patch("core.routility_aliases.get_items", return_value={
                "939596": {"aliases": ["wrong-asset"], "badges": ["hoarded"], "bundle": False},
                "101": {"aliases": ["hat"], "badges": ["hyped"], "bundle": False}}),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.client = server.create_app().test_client()

    def test_both_routes_use_bundle_thumbnails_without_asset_aliases(self):
        def thumbnail_boundary(ids, fetcher=None, bundle_ids=()):
            return {i: ("bundle:" if i in bundle_ids else "asset:") + i for i in ids}

        with mock.patch("core.inventory.requests.get", return_value=Response(page(group(), group("101", "Asset", (False,))))), \
                mock.patch("core.thumbs.fetch_thumbnails", side_effect=thumbnail_boundary):
            for route in ("/api/inventory", "/api/poster/inventory"):
                with self.subTest(route=route):
                    response = self.client.get(route)
                    self.assertEqual(response.status_code, 200)
                    cards = response.get_json()["cards"]
                    self.assertEqual((cards[0]["id"], cards[0]["copies"], cards[0]["held"], cards[0]["image_url"]),
                                     ("939596", 2, 1, "bundle:939596"))
                    self.assertEqual(cards[0]["search_aliases"], [])
                    self.assertEqual(cards[0]["badges"], ["hoarded"])
                    self.assertEqual(cards[1]["search_aliases"], ["hat"])
                    self.assertEqual(cards[1]["badges"], ["hyped"])

    def test_bundle_flag_routes_unknown_catalog_bundle_thumbnails(self):
        self.poster._publish_inventory([{"asset_id": "999", "name": "Unknown bundle", "is_bundle": True}], {}, 123)
        with mock.patch("core.thumbs.fetch_thumbnails", side_effect=lambda ids, bundle_ids=(): {
                i: "bundle" if i in bundle_ids else "asset" for i in ids}):
            card = self.client.get("/api/poster/inventory").get_json()["cards"][0]
        self.assertEqual(card["image_url"], "bundle")

    def test_public_inventory_response_warns_bundle_coverage_is_limited(self):
        self.cfg["poster"]["roblox_cookie"] = ""
        with mock.patch("core.inventory.requests.get", return_value=Response({"data": []})), \
                mock.patch("core.thumbs.fetch_thumbnails", return_value={}):
            for route in ("/api/inventory", "/api/poster/inventory"):
                body = self.client.get(route).get_json()
                self.assertIn("bundle", body.get("warning", "").lower())
                self.assertIn("cookie", body.get("warning", "").lower())

    def test_authenticated_error_is_visible_not_empty_inventory(self):
        with mock.patch("core.inventory.requests.get", return_value=Response({}, 401)):
            response = self.client.get("/api/inventory")
        self.assertEqual(response.status_code, 502)
        self.assertIn("cookie", response.get_json()["error"].lower())
        self.assertNotIn("cards", response.get_json())

    def test_snapshot_keeps_public_warning_after_cookie_sync_until_authenticated_refresh(self):
        self.cfg["poster"]["roblox_cookie"] = ""
        with mock.patch("core.inventory.requests.get", side_effect=[
                Response({"data": []}), Response(page(group()))]), \
                mock.patch("core.thumbs.fetch_thumbnails", return_value={}):
            public = self.client.get("/api/inventory").get_json()
            self.assertIn("bundle", public["warning"].lower())
            self.cfg["poster"]["roblox_cookie"] = "synthetic-cookie"
            cached = self.client.get("/api/poster/inventory").get_json()
            self.assertEqual(cached["warning"], public["warning"])
            self.assertEqual(cached["revision"], public["revision"])
            fresh = self.client.get("/api/inventory").get_json()
            self.assertEqual(fresh["warning"], "")
            self.assertGreater(fresh["revision"], public["revision"])
            self.assertEqual(fresh["cards"][0]["copies"], 2)
            self.assertEqual(self.client.get("/api/poster/inventory").get_json()["warning"], "")

    def test_poster_publishes_coverage_from_fetch_cookie_not_current_config(self):
        entry = {"kind": "custom", "offering": [999999]}
        with mock.patch("core.inventory.requests.get", side_effect=[
                Response({"data": []}), Response(page(group()))]), \
                mock.patch("core.thumbs.fetch_thumbnails", return_value={}), \
                mock.patch.object(ad_poster, "post_trade_ad", side_effect=AssertionError("posting forbidden")):
            # Config is authenticated, but this cycle captured an anonymous fetch.
            result = self.poster._post_one(entry, {}, 123, "", "", self.catalog)
            self.assertEqual(result, "skip")
            cached = self.client.get("/api/poster/inventory").get_json()
            self.assertIn("bundle", cached.get("warning", "").lower())
            # Conversely, removing the cookie must not rewrite a complete snapshot.
            self.cfg["poster"]["roblox_cookie"] = ""
            result = self.poster._post_one(entry, {}, 123, "", "synthetic-cookie", self.catalog)
            self.assertEqual(result, "skip")
            cached = self.client.get("/api/poster/inventory").get_json()
            self.assertEqual(cached["warning"], "")
            self.assertEqual((cached["cards"][0]["copies"], cached["cards"][0]["held"]), (2, 1))

    def test_stale_refresh_cannot_replace_newer_snapshot_coverage(self):
        older = self.poster._begin_inventory_refresh()
        newer = self.poster._begin_inventory_refresh()
        published = self.poster._publish_inventory([], {}, 123, newer, warning="")
        result = self.poster._publish_inventory([], {}, 123, older,
                                              warning=inventory.PUBLIC_INVENTORY_WARNING)
        self.assertIs(result, published)
        self.assertEqual(result["warning"], "")


class TestBundleHoldLookup(unittest.TestCase):
    def test_real_hold_lookup_recognizes_bundle_without_third_party_fallback(self):
        from services.trade_alerter import TradeAlertsService
        service = TradeAlertsService()
        calls = []

        def get(url, **kwargs):
            calls.append(url)
            self.assertEqual(url, "https://trades.roblox.com/v2/users/123/tradableItems")
            self.assertEqual(kwargs["headers"]["Cookie"], ".ROBLOSECURITY=synthetic-cookie")
            self.assertIs(kwargs["allow_redirects"], False)
            return Response(page(group()))

        session = mock.Mock()
        session.get.side_effect = get
        with mock.patch("core.config.ensure_ready", return_value={"poster": {"roblox_cookie": "synthetic-cookie"}}), \
                mock.patch.object(service, "_http", return_value=session), \
                mock.patch.object(service, "sleep"), \
                mock.patch("services.trade_alerter.time.monotonic", return_value=100):
            self.assertEqual(service._held_items(123), {"939596"})
        self.assertEqual(service._hold_known["123"], {"939596"})
        self.assertEqual(calls, ["https://trades.roblox.com/v2/users/123/tradableItems"])

    def test_v1_and_v2_share_pacing_and_429_cooldown_both_directions(self):
        from services.trade_alerter import TradeAlertsService
        for first, second in (("inventory.roblox.com", "trades.roblox.com"),
                              ("trades.roblox.com", "inventory.roblox.com")):
            with self.subTest(first=first):
                service = TradeAlertsService()
                limited = Response({}, 429)
                limited.headers = {"Retry-After": "120"}
                session = mock.Mock()
                session.get.side_effect = [Response({}), limited]
                with mock.patch.object(service, "_http", return_value=session), \
                        mock.patch.object(service, "sleep") as sleep, \
                        mock.patch("services.trade_alerter.time.monotonic", return_value=100):
                    service._hold_get(f"https://{first}/one")
                    with self.assertRaisesRegex(inventory.InventoryError, "rate limited"):
                        service._hold_get(f"https://{second}/two")
                    self.assertAlmostEqual(sleep.call_args.args[0], 1.1)
                    for host in (first, second):
                        with self.assertRaisesRegex(inventory.InventoryError, "cooling down"):
                            service._hold_get(f"https://{host}/three")
                self.assertEqual(session.get.call_count, 2)
                self.assertEqual(set(service._hold_rates), {"roblox"})
                self.assertEqual(service._hold_rates["roblox"]["until"], 220)

    def test_hold_lookup_rejects_untrusted_hosts_before_http(self):
        from services.trade_alerter import TradeAlertsService
        service = TradeAlertsService()
        with mock.patch.object(service, "_http") as http:
            for host in ("example.com", "trades.roblox.com.example.com", "trades-roblox.com"):
                with self.subTest(host=host):
                    with self.assertRaisesRegex(inventory.InventoryError, "unexpected hold source"):
                        service._hold_get(f"https://{host}/v2/users/123/tradableItems")
            http.assert_not_called()


@unittest.skipUnless(shutil.which("node"), "Node required")
class TestInventoryCoverageUi(unittest.TestCase):
    def test_public_warning_shows_in_both_inventory_panes_and_clears_after_cookie_sync(self):
        template = (Path(__file__).resolve().parents[1] / "webui/templates/index.html").read_text(encoding="utf-8")
        functions = []
        for name in ("getInventory", "syncPosterInventory", "afterInventoryRefresh", "renderInvGrid", "renderCustomGrid"):
            start = template.index("function " + name + "(")
            if name in ("getInventory", "syncPosterInventory"):
                start -= 6
            functions.append(template[start:template.index("\n}", start) + 2])
        script = """
globalThis.StableDOM ||= {render:(host,html)=>(host.innerHTML=html)};
const assert = require('node:assert/strict');
let _invFlight=null,inventoryRevision=0,inventorySyncBusy=false,inventoryWarning='',cfgLoaded=true;
let cfg={poster:{player_id:123}},customCards=[],invCards=[],invSel=new Set(),loopTrades=[],staleLoopIds;
let customFilterQ='',customSortK='',invFilterQ='',invSortK='';
const elements={invGrid:{},customGrid:{},invMsg:{},customMsg:{}};
const $=id=>elements[id];
const setHint=(id,text)=>{$(id).textContent=text;};
const invSlice=cards=>cards,emptyState=()=>'',gridBusy=()=>{};
const allPosterTrades=()=>loopTrades;
const renderPickCells=()=>{},renderLoop=()=>{},renderCustomSlots=()=>{};
const IC={dice:''};
let response={player_id:'123',revision:1,cards:[],warning:'Bundles may be missing; sync cookie.'};
const fetch=async()=>({ok:true,json:async()=>response});
""" + "\n".join(functions) + """
(async()=>{
  await getInventory();
  assert.match(elements.invMsg.textContent,/Bundles/);
  assert.match(elements.customMsg.textContent,/Bundles/);
  renderInvGrid(); renderCustomGrid();
  assert.match(elements.invMsg.textContent,/cookie/);
  response={...response,revision:2,warning:''};
  await syncPosterInventory(2);
  assert.equal(elements.invMsg.textContent,'');
  assert.equal(elements.customMsg.textContent,'');
})().catch(e=>{console.error(e);process.exitCode=1;});
"""
        result = subprocess.run([shutil.which("node"), "-e", script], capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr)


if __name__ == "__main__":
    unittest.main()
