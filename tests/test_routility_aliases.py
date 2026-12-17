import unittest
from unittest.mock import patch

from core import catalog, inventory, rate_limits, routility_aliases, routility_public


class Response:
    status_code = 200
    url = "https://routility.io/api/public/items"
    text = '{"items":[{"id":"101","acr":"XYZ"},{"id":"202","acr":"xyz"}]}'


BUNDLE_FEED = """{"items":[
 {"id":"9001","bundleId":"501","acr":"BF","projected":true,"hyped":true,
  "hoarded":false,"rare":true,"ultra":false},
 {"id":"9002","bundleId":"502","acr":"UF","rare":true,"ultra":true},
 {"id":"9003","acr":"AF","hyped":true,"ultra":"yes","hoarded":1}
]}"""


class BundleResponse(Response):
    text = BUNDLE_FEED


class RoutilityAliasesTest(unittest.TestCase):
    def test_all_current_public_demand_categories_are_preserved(self):
        labels=['Very Low','Low','Normal','High','Very High','Rare','Demand Rare','Low Demand Rare']
        parsed=routility_aliases._parse({'items':[{'id':str(index+1),'demand':label} for index,label in enumerate(labels)]})
        self.assertEqual([row['prices']['demand'] for row in parsed.values()],[label.lower() for label in labels])
        self.assertIsNone(routility_aliases._parse({'items':[{'id':'1','demand':'<img src=x>'}]})['1']['prices']['demand'])

    def setUp(self):
        routility_aliases._reset_for_tests()
        self.enterContext(patch.object(rate_limits, "_deadlines", {}))

    def test_fetches_only_valid_ids_and_acronyms_without_credentials(self):
        calls = []

        def get(url, **kwargs):
            calls.append((url, kwargs))
            return Response()

        result = routility_aliases.get_aliases(fetcher=get, now=100)
        self.assertEqual(result, {"101": ["xyz"], "202": ["xyz"]})
        self.assertEqual(calls[0][1]["allow_redirects"], False)
        self.assertEqual(calls[0][1]["headers"], {"User-Agent": routility_public.USER_AGENT})

    def test_prices_identify_rap_fallback_without_changing_the_number(self):
        class PriceResponse(Response):
            text = '{"items":[{"id":"101","value":0,"rap":800},{"id":"202","value":1200,"rap":900}]}'

        with patch("requests.Session.get", return_value=PriceResponse()):
            prices = routility_aliases.get_prices()

        self.assertEqual(prices["101"]["routility_value"], 800)
        self.assertTrue(prices["101"]["routility_uses_rap"])
        self.assertEqual(prices["202"]["routility_value"], 1200)
        self.assertFalse(prices["202"]["routility_uses_rap"])

    def test_invalid_feed_does_not_replace_last_good_and_stale_expires(self):
        routility_aliases.get_aliases(fetcher=lambda *a, **k: Response(), now=100)

        class Bad(Response):
            status_code = 503

        stale = routility_aliases.get_aliases(fetcher=lambda *a, **k: Bad(), now=161)
        self.assertEqual(stale, {"101": ["xyz"], "202": ["xyz"]})
        expired = routility_aliases.get_aliases(fetcher=lambda *a, **k: Bad(), now=401)
        self.assertEqual(expired, {})

    def test_catalog_aliases_keep_collisions_distinct_and_pages_nonoverlapping(self):
        items = {
            "101": ["First Hat", "FH", 10, 20],
            "202": ["Second Hat", "SH", 30, 40],
        }
        aliases = {"101": ["XYZ", "xyz"], "202": ["xyz"]}
        rows = catalog.search_catalog(" xyz ", items, routility_aliases=aliases)
        self.assertEqual([row["id"] for row in rows], ["101", "202"])
        self.assertEqual(catalog.search_catalog("FH", items, routility_aliases=aliases)[0]["id"], "101")
        self.assertEqual([row["id"] for row in catalog.search_catalog("", items, 1, 0,
                                                                       routility_aliases=aliases)]
                         + [row["id"] for row in catalog.search_catalog("", items, 1, 1,
                                                                          routility_aliases=aliases)],
                         ["101", "202"])
        self.assertEqual(catalog.catalog_entry("101", items, routility_aliases=aliases)["search_aliases"],
                         ["xyz"])

    def test_local_inventory_and_lookup_keep_canonical_acronym_and_copy_counts(self):
        cat = {"101": ["First Hat", "FH", 10, 20]}
        cards = inventory.enrich_inventory([
            {"asset_id": "101"}, {"asset_id": "101", "is_on_hold": True}], cat, {})
        self.assertEqual(cards[0].get("acronym"), "FH")
        self.assertEqual((cards[0]["copies"], cards[0]["held"]), (2, 1))
        self.assertEqual(catalog.catalog_entry("101", cat).get("acronym"), "FH")


class BundleFlagsTest(unittest.TestCase):
    def setUp(self):
        routility_aliases._reset_for_tests()

    def feed(self, now=100):
        return routility_aliases.get_items(fetcher=lambda *a, **k: BundleResponse(), now=now)

    def test_explicit_bundle_ids_become_the_canonical_alias_key(self):
        meta = self.feed()
        self.assertEqual(set(meta), {"501", "502", "9003"})
        self.assertEqual(meta["501"], {"aliases": ["bf"], "badges": ["projected", "hyped", "rare"],
                                       "bundle": True})
        self.assertEqual(meta["502"], {"aliases": ["uf"], "badges": ["ultra-rare"],
                                       "bundle": True})
        self.assertEqual(meta["9003"], {"aliases": ["af"], "badges": ["hyped"],
                                        "bundle": False})
        self.assertEqual(routility_aliases.bundle_alias_ids(now=100), {"501", "502"})
        self.assertEqual(routility_aliases.get_badges(now=100)["502"], ["ultra-rare"])

    def test_catalog_accepts_bundle_aliases_only_from_explicit_mapping(self):
        items = {"501": ["Bundle Hat", "BH", 10, 20], "9003": ["Asset Hat", "AH", 1, 2]}
        aliases = {"501": ["bf"], "9003": ["af"]}
        explicit = {"501"}
        self.assertEqual([row["id"] for row in catalog.search_catalog(
            "BF", items, routility_aliases=aliases, bundle_ids={"501", "9003"},
            explicit_bundle_ids=explicit)], ["501"])
        self.assertEqual(catalog.search_catalog(
            "BF", items, routility_aliases=aliases, bundle_ids={"501", "9003"}), [])
        self.assertEqual(catalog.search_catalog(
            "AF", items, routility_aliases=aliases, bundle_ids={"9003"}), [])

    def test_badges_merge_with_rolimons_flags_and_ultra_replaces_rare(self):
        details = ["Rare Hat", "RH", 10, 20, 0, 2, 0, 1, 1]
        row = catalog.catalog_entry("501", {"501": details},
                                    routility_badges={"501": ["hyped", "hoarded", "ultra-rare"]})
        self.assertEqual(row["badges"], ["projected", "hyped", "hoarded", "ultra-rare"])
        self.assertTrue(row["rare"])
        plain = catalog.catalog_entry("9003", {"9003": ["Plain", "P", 1, 2]})
        self.assertEqual(plain["badges"], [])
        cards = inventory.enrich_inventory(
            [{"asset_id": "501"}], {"501": details}, {},
            routility_badges={"501": ["hoarded"]})
        self.assertEqual(cards[0]["badges"], ["projected", "hoarded", "rare"])

    def test_conflicting_identity_rejects_the_payload_and_keeps_last_good(self):
        self.feed(now=100)
        class Collision(BundleResponse):
            text = ('{"items":[{"id":"9001","bundleId":"501","acr":"BF"},'
                    '{"id":"9004","bundleId":"501","acr":"XX"}]}')
        result = routility_aliases.get_items(fetcher=lambda *a, **k: Collision(), now=161)
        self.assertEqual(result["501"]["aliases"], ["bf"])
        self.assertEqual(routility_aliases.get_items(
            fetcher=lambda *a, **k: Collision(), now=401), {})

    def test_invalid_bundle_ids_are_skipped_not_guessed(self):
        class BadBundle(BundleResponse):
            text = ('{"items":[{"id":"9001","bundleId":"x1","acr":"BAD"},'
                    '{"id":"9002","bundleId":true,"acr":"BOOL"}]}')
        self.assertEqual(routility_aliases.get_items(
            fetcher=lambda *a, **k: BadBundle(), now=100), {})


if __name__ == "__main__":
    unittest.main()
