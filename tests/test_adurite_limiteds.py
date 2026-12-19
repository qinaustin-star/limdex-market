"""The limiteds storefront uses one copy with independently priced offers."""
import unittest
from unittest.mock import Mock, patch

import adurite_api as api


COPY = "01234567-89ab-cdef-8123-456789abcdef"
CATALOG = {"101": {"name": "Sample", "value": 1000, "rap": 950}}
CARD = {"card": True}


def option(provider, total, seller_id=2, **fields):
    return {"currency": "USD", "kind": "proxy", "providers": [provider],
            "total": total, "subtotal": "1.00", "seller": {"id": seller_id, "name": f"S{seller_id}"},
            **fields}


def listing(**fields):
    return {"type": "limited", "listing_id": 123, "trade_only": False, "delivery_mode": "automated",
            "ciiid_visible": True, "ciiid": COPY, "seller": {"id": 1, "name": "S1"},
            "item": {"type": "Asset", "limited_id": "101", "rap": 850, "alias": "S"},
            "purchase_options": [option("adurite_balance", "2", 1, kind="direct"),
                                 option("stripe", "9.99"), option("paypal", "10.01", 3),
                                 option("adurite_pay", "9.99")], **fields}


def fetch(*items):
    response = Mock(status_code=200, ok=True)
    response.json.return_value = {"success": True, "items": list(items)}
    get = Mock(return_value=response)
    rows, rate = api.fetch_market(fetcher=get, max_retries=1, sleep=lambda _: True)
    assert get.call_args.args == ("https://adurite.com/api/market/limiteds",) and rate == 0
    return rows


class LimitedsTests(unittest.TestCase):
    def test_exact_seller_and_total_after_fees_for_each_payment_method(self):
        rows = fetch(listing())
        self.assertEqual(len(rows), 1)
        for enabled, expected in [(CARD, ["Card"]), ({"stripe": True}, ["Stripe"]),
                                  ({"aduritepay": True}, ["Adurite Pay"]),
                                  (dict.fromkeys(api.PAYMENT_LABELS, True), ["Stripe", "Adurite Pay"])]:
            deal, = api.find_deals(rows, CATALOG, 10, enabled, public_uaid_only=True)
            self.assertEqual((deal["seller"], deal["price"], deal["payment_labels"]),
                             ("S2", 9.99, expected))
            self.assertIn(deal["combo_key"], api.current_combos(rows))
            self.assertEqual((deal["ciiid"], deal["uaid"]), (COPY, None))
        for method in ("paypal", "applepay"):
            self.assertEqual(api.find_deals(rows, CATALOG, 12, {method: True}), [])
        self.assertEqual(api.find_deals(rows, CATALOG, 9.98, CARD), [])

    def test_no_merging_sellers_or_assuming_an_unsupported_payment_method(self):
        rows = fetch(listing(purchase_options=[option("paypal", "10", 3), option("stripe", "10", 2)]))
        deal, = api.find_deals(rows, CATALOG, 10, {"paypal": True, "stripe": True})
        self.assertEqual((deal["seller"], deal["payment_labels"]), ("S3", ["PayPal"]))
        self.assertEqual(len(api.current_combos(rows)), 2)
        rows = fetch(listing(purchase_options=[option("adurite_balance", "1", kind="direct")]))
        self.assertFalse(api.find_deals(rows, CATALOG, 10, {"aduritepay": True}))

    def test_disclosure_requires_a_real_uuid_an_explicit_flag_and_automated_delivery(self):
        for change in ({"ciiid_visible": v} for v in [False, None, "1", 1, "true"]):
            self.assert_private(change)
        for change in [{"delivery_mode": "cookieless"}, {"delivery_mode": None}, {"hide_uaid": True},
                       {"show_uaid": False}, {"ciiid_visible": False, "public_uaid": "1234"}]:
            self.assert_private(change)
        for value in (COPY + "/123", COPY + "\n", "00000000-0000-0000-0000-000000000000",
                      "1234", 1, None, False, [], {}):
            self.assert_private({"ciiid": value})
            self.assertIsNone(api.history_url(None, ciiid=value))

    def assert_private(self, changes):
        rows = fetch(listing(**changes))
        self.assertNotIn(COPY, str(rows))
        self.assertFalse(api.find_deals(rows, CATALOG, 10, CARD, public_uaid_only=True))
        deal, = api.find_deals(rows, CATALOG, 10, CARD)
        self.assertIsNone(deal["ciiid"])
        self.assertIsNone(deal["uaid"])

    def test_counts_copies_once_and_distinguishes_replacements_at_the_same_price(self):
        first = fetch(listing())
        second = fetch(listing(ciiid="11234567-89ab-cdef-8123-456789abcdef"))
        self.assertTrue(api.current_combos(first).isdisjoint(api.current_combos(second)))
        hidden = fetch(listing(ciiid_visible=False))
        for rows in (first + hidden, hidden + first):
            deal, = api.find_deals(rows, CATALOG, 10, CARD)
            self.assertEqual(deal["ciiid"], COPY)
            summary = api.uaid_field_summary(rows)
            self.assertIn("recognized public=1/2", summary)
            self.assertIn("ciiid(null=1, uuid=1)", summary)
            self.assertNotIn(COPY, summary)

    def test_nested_offers_cannot_disclose_or_reassign_a_copy(self):
        row = {"limited_id": "101", "listing_id": 123, "ciiid": COPY,
               "ciiid_visible": False, "delivery_mode": "automated",
               "offers": [None, {"stripe": True, "numeric_price": 4, "seller_name": "S",
                                 "listing_id": 999, "ciiid_visible": True, "public_uaid": "123"}]}
        self.assertFalse(api.find_deals([row], CATALOG, 10, CARD, public_uaid_only=True))
        deal, = api.find_deals([row], CATALOG, 10, CARD)
        self.assertEqual(deal["listing_id"], 123)
        self.assertNotIn(COPY, str(deal))
        self.assertNotIn(COPY, str(api.current_combos([row])))

    @patch("core.thumbs.fetch_thumbnails", return_value={"101": "https://fixture.test/item"})
    def test_history_button_uses_the_public_copy_and_never_expands_the_description(self, _):
        for shared in (True, False):
            rows = fetch(listing(ciiid_visible=shared))
            deal, = api.find_deals(rows, CATALOG, 10, CARD)
            for helper in (True, False):
                card = api._cv2_deal(deal, helper_links=helper)["components"][0]["components"]
                urls = {b["label"]: b["url"] for b in card[-1]["components"]}
                self.assertIn("· Adurite", card[0]["components"][1]["content"])
                self.assertNotIn("18+", card[0]["components"][1]["content"])
                self.assertNotIn(COPY, str(card[0]))
                self.assertNotIn(COPY, urls["View on Adurite"])
                self.assertNotIn("/uaid/", str(card))
                self.assertEqual(urls.get("Item history"),
                                 f"https://rolimons.com/ciiid/{COPY}" if shared else None)

    def test_malformed_rows_trade_only_and_currency_mismatches_do_not_qualify(self):
        invalid = [None, [], listing(item={}), listing(trade_only=True), listing(trade_only="false"),
                   listing(listing_id=False), listing(type="other"), listing(purchase_options={})]
        self.assertEqual(fetch(*invalid), [])
        options = [None, option("stripe", "1.001"), option("stripe", "1", currency="EUR"),
                   option("stripe", "1", seller={}), option("stripe", "0"),
                   option("stripe", "1", providers="stripe"), option("stripe", "1", kind="unknown")]
        self.assertFalse(api.find_deals(fetch(listing(purchase_options=options)), CATALOG, 10, CARD))
        rows = fetch(listing(item={"type": "Bundle", "limited_id": "101"}))
        self.assertFalse(api.find_deals(rows, CATALOG, 10, CARD))
        bundle = {"101": dict(CATALOG["101"], is_bundle=True)}
        self.assertTrue(api.find_deals(rows, bundle, 10, CARD)[0]["is_bundle"])

    def test_invalid_envelopes_do_not_reset_active_alerts_as_an_empty_market(self):
        for body in (None, {}, {"success": False, "items": []}, {"items": False}):
            response = Mock(status_code=200, ok=True)
            response.json.return_value = body
            self.assertIsNone(api.fetch_market(fetcher=Mock(return_value=response), max_retries=1,
                                               sleep=lambda _: True))
        self.assertEqual(fetch(), [])
