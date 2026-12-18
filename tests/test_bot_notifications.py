"""Bot-only Discord notification regressions: alerts CV2 transport, poster
card notification, adurite deal alerts, and the shared card renderer.

No test may touch the network: every suite blocks requests sessions and raw
sockets in setUp. Item/tag/avatar art is synthetic.
"""
import io
import math
import shutil
import socket
import tempfile
import unittest
from unittest import mock

import requests

from core import state
from core import config as core_config
from services import trade_alerter as ta, ad_poster as ap
from services import adurite_deals as deals
import adurite_api as aa


def _block_net(self):
    """setUp helper: assert on any outbound request or socket connect."""
    for p in (mock.patch.object(requests.sessions.Session, "request",
                                side_effect=AssertionError("network")),
              mock.patch.object(socket.socket, "connect",
                                side_effect=AssertionError("network"))):
        p.start()
        self.addCleanup(p.stop)


def _item(name="Item", value=1000, rap=900, iid=1, tag=False):
    return {"name": name, "value": value, "rap": rap, "id": iid,
            "is_tag": tag, "is_projected": False}


def _trade():
    return {"id": 1, "timestamp": 0, "player_id": 1, "player_name": "P",
            "offer_items": [_item("A", 2000, 1500, 1)],
            "request_items": [_item("B", 1000, 900, 2)],
            "offer_robux": 0, "offer_value": 2000, "offer_rap": 1500,
            "request_value": 1000, "request_rap": 900, "request_tags": [],
            "requesting_adds": False}


def _ctx(**kw):
    c = {"bot_token": "t", "bot_channel": "c", "user_id": "u7",
         "ping_wanted": True, "ping_generic": True, "min_profit": 10,
         "avoid_projected": True, "require_all": False,
         "include_requesting_adds": True, "max_side_ratio": 0,
         "inventory": {"2"}, "wanted": set(), "filters": {}}
    c.update(kw)
    return c


def _fake_art():
    from PIL import Image
    return Image.new("RGBA", (40, 40), (10, 20, 30, 255))


CATALOG = {"1": ["A", "", 1500, 2000], "2": ["B", "", 900, 1000],
           "5": ["Valued", "", 12000, 18000]}


class TestSendAlert(unittest.TestCase):
    def setUp(self):
        _block_net(self)
        self.trade = _trade()
        self.analysis = ta.analyze_trade(self.trade, 10)
        art = mock.patch.object(ta, "render_trade_card", return_value=b"png")
        art.start()
        self.addCleanup(art.stop)

    def _posts(self):
        calls = []
        def fake(token, channel, payload, files=None, timeout=15):
            calls.append(payload)
            return True, 200, 0
        return calls, fake

    def test_cv2_ping_shape(self):
        calls, fake = self._posts()
        with mock.patch("core.discord_bot.post", side_effect=fake):
            ok = ta.send_trade_alert("", "u7", self.trade, self.analysis,
                                     set(), set(), False, 10, True, "t", "c")
        self.assertTrue(ok)
        p = calls[0]
        self.assertEqual(p["flags"], 32768)
        self.assertNotIn("content", p)
        self.assertNotIn("embeds", p)
        self.assertEqual(p["allowed_mentions"], {"parse": [], "users": ["u7"]})
        text = p["components"][0]["components"][0]
        self.assertEqual(text["content"], "<@u7>")
        self.assertNotIn("Mute", str(p))

    def test_no_ping_empty_users_and_no_text(self):
        calls, fake = self._posts()
        with mock.patch("core.discord_bot.post", side_effect=fake):
            ta.send_trade_alert("", "", self.trade, self.analysis,
                                set(), set(), False, 10, True, "t", "c")
        p = calls[0]
        self.assertEqual(p["allowed_mentions"]["users"], [])
        self.assertEqual(p["components"][0]["components"][0]["type"], 12)

    def test_webhook_arg_ignored_bot_path_used(self):
        calls, fake = self._posts()
        with mock.patch("core.discord_bot.post", side_effect=fake):
            ta.send_trade_alert("https://discord.invalid/hook", "u", self.trade,
                                self.analysis, set(), set(), False, 10, True,
                                "t", "c")
        self.assertEqual(len(calls), 1)

    def test_missing_creds_no_network(self):
        with mock.patch("core.discord_bot.post") as post:
            out = ta.send_trade_alert("", "u", self.trade, self.analysis,
                                      set(), set(), False, 10, True)
        self.assertFalse(out)
        post.assert_not_called()

    def test_render_none_and_raise_no_post(self):
        with mock.patch("core.discord_bot.post") as post:
            with mock.patch.object(ta, "render_trade_card",
                                   return_value=None):
                with self.assertRaises(RuntimeError):
                    ta.send_trade_alert("", "u", self.trade, self.analysis,
                                        set(), set(), False, 10, True, "t", "c")
            with mock.patch.object(ta, "render_trade_card",
                                   side_effect=RuntimeError("art")):
                with self.assertRaises(RuntimeError):
                    ta.send_trade_alert("", "u", self.trade, self.analysis,
                                        set(), set(), False, 10, True, "t", "c")
        post.assert_not_called()

    def test_builder_requires_card_name(self):
        with self.assertRaises(ValueError):
            ta._cv2_trade(self.trade, self.analysis, set(), set(), 10, True,
                          "u", None)

    def test_401_raises(self):
        with mock.patch("core.discord_bot.post", return_value=(False, 401, 0)):
            with self.assertRaises(requests.HTTPError):
                ta.send_trade_alert("", "u", self.trade, self.analysis,
                                    set(), set(), False, 10, True, "t", "c")

    def test_429_single_retry_full_server_wait(self):
        for wait, want_sleep in ((9000.0, 9000), (0.5, 0.5), (0, 0.25)):
            seq = iter([(False, 429, wait), (True, 200, 0)])
            with mock.patch("core.discord_bot.post",
                            side_effect=lambda *a, **k: next(seq)) as post, \
                 mock.patch.object(ta.time, "sleep") as sleep:
                ok = ta.send_trade_alert("", "u", self.trade, self.analysis,
                                         set(), set(), False, 10, True,
                                         "t", "c")
            self.assertTrue(ok)
            self.assertEqual(post.call_count, 2)
            sleep.assert_called_once_with(want_sleep)

    def test_invalid_write_retry_hint_is_not_promoted_to_a_safe_retry(self):
        from core.discord_bot import DeliveryUnknown
        for wait in (None, float("nan"), float("inf"), -3, "x"):
            with mock.patch("core.discord_bot.post", return_value=(False, 429, wait)) as post, \
                 mock.patch.object(ta.time, "sleep") as sleep:
                with self.assertRaises(DeliveryUnknown):
                    ta.send_trade_alert("", "u", self.trade, self.analysis,
                                        set(), set(), False, 10, True, "t", "c")
            self.assertEqual(post.call_count, 1)
            sleep.assert_not_called()


class TestHandleTrade(unittest.TestCase):
    def setUp(self):
        _block_net(self)

    def test_missing_creds_skip_not_remembered(self):
        svc = ta.TradeAlertsService()
        trade = _trade()
        ctx = _ctx(bot_token="", bot_channel="")
        with mock.patch.object(ta, "send_trade_alert") as send:
            out = svc._handle_trade(trade, ctx)
        self.assertFalse(out)
        send.assert_not_called()
        sig = ta.get_trade_signature(trade)
        self.assertNotIn(sig, svc.processed_ads)

    def test_ctx_missing_keys_clean_skip(self):
        svc = ta.TradeAlertsService()
        ctx = _ctx()
        del ctx["bot_token"], ctx["bot_channel"]
        self.assertFalse(svc._handle_trade(_trade(), ctx))

    def test_delivered_remembered(self):
        svc = ta.TradeAlertsService()
        trade = _trade()
        with mock.patch.object(ta, "send_trade_alert", return_value=True):
            self.assertTrue(svc._handle_trade(trade, _ctx()))
        self.assertIn(ta.get_trade_signature(trade), svc.processed_ads)

    def test_send_failure_retried_not_remembered(self):
        svc = ta.TradeAlertsService()
        trade = _trade()
        with mock.patch.object(ta, "send_trade_alert",
                               side_effect=requests.HTTPError("x")):
            self.assertFalse(svc._handle_trade(trade, _ctx()))
        self.assertNotIn(ta.get_trade_signature(trade), svc.processed_ads)
        self.assertEqual(svc._stats.get("errors"), 1)


class TestPosterNotify(unittest.TestCase):
    def setUp(self):
        _block_net(self)
        # item art + avatar are synthetic; render still exercises real layout
        for p in (mock.patch.object(ta, "_img_for", return_value=_fake_art()),
                  mock.patch.object(ta, "_avatar_for",
                                    return_value=_fake_art()),
                  mock.patch.object(ta, "_tag_img",
                                    return_value=_fake_art()),
                  mock.patch.object(ta, "_robux_img",
                                    return_value=_fake_art())):
            p.start()
            self.addCleanup(p.stop)

    def _captured(self, trade, **kw):
        seen = {}
        def cap(token, channel, payload, files=None):
            seen["p"] = payload
            seen["f"] = files
            return True, 200, 0
        with mock.patch("core.discord_bot.post", side_effect=cap):
            ok = ap.send_to_discord("", trade, catalog=CATALOG,
                                    bot_token="t", bot_channel="c", **kw)
        return ok, seen

    def test_pure_tags_map_0_to_3(self):
        trade = {"name": "T", "offering": [1], "asking_ids": [],
                 "asking_tags": [0, 1, 2, 3], "offer_robux": 0}
        ok, seen = self._captured(trade)
        self.assertTrue(ok)
        self.assertEqual(seen["p"]["allowed_mentions"], {"parse": []})

    def test_mixed_item_and_three_tags(self):
        trade = {"name": "T", "offering": [1, 5], "asking_ids": [2],
                 "asking_tags": [0, 1, 3], "offer_robux": 0}
        pseudo = {}
        def render(t):
            pseudo.update(t)
            return b"png"
        with mock.patch("services.trade_alerter.render_trade_card",
                        side_effect=render), \
             mock.patch("core.discord_bot.post",
                        return_value=(True, 200, 0)):
            self.assertTrue(ap.send_to_discord("", trade, catalog=CATALOG,
                                               bot_token="t", bot_channel="c", bundle_ids={"2", "5"}))
        self.assertTrue(pseudo["request_items"][0]["is_bundle"])
        self.assertFalse(pseudo["offer_items"][0]["is_bundle"])
        a = pseudo["offer_items"][1]
        self.assertTrue(a["is_bundle"])
        self.assertEqual((a["value"], a["rap"]), (18000, 12000))
        tags = [i["name"] for i in pseudo["request_items"] if i["is_tag"]]
        self.assertEqual(tags, ["Upgrade", "Downgrade", "Demand"])
        self.assertEqual(len(pseudo["request_items"]), 4)

    def test_supplied_catalog_no_refetch(self):
        with mock.patch("core.catalog.get_catalog",
                        side_effect=AssertionError("refetch")), \
             mock.patch("core.discord_bot.post",
                        return_value=(True, 200, 0)):
            self.assertTrue(ap.send_to_discord(
                "", {"name": "T", "offering": [1], "asking_ids": [2],
                     "asking_tags": []},
                catalog=CATALOG, bot_token="t", bot_channel="c"))

    def test_render_none_returns_false_no_post(self):
        with mock.patch("services.trade_alerter.render_trade_card",
                        return_value=None), \
             mock.patch("core.discord_bot.post") as post:
            self.assertFalse(ap.send_to_discord(
                "", {"name": "T", "offering": [1], "asking_ids": [2],
                     "asking_tags": []},
                catalog=CATALOG, bot_token="t", bot_channel="c"))
        post.assert_not_called()

    def test_unknown_catalog_item_fails_visibly(self):
        trade = {"name": "T", "offering": [999], "asking_ids": [2],
                 "asking_tags": []}
        with mock.patch("core.discord_bot.post") as post:
            self.assertFalse(ap.send_to_discord(
                "", trade, catalog=CATALOG, bot_token="t", bot_channel="c"))
        post.assert_not_called()

    def test_missing_creds_false(self):
        self.assertFalse(ap.send_to_discord(
            "", {"name": "T", "offering": [1], "asking_ids": [],
                 "asking_tags": []}, catalog=CATALOG))

    def _post_one(self, svc, entry, ready, notify):
        """Shared _post_one harness: ad post succeeds, inventory/catalog
        synthetic, notification behaviour injected. Returns (result, calls)."""
        copies = [{"asset_id": 1, "is_on_hold": False}]
        calls = {"ad": 0, "bump": 0, "notify": []}
        with mock.patch("core.inventory.fetch_collectibles",
                        return_value=copies), \
             mock.patch.object(ap, "post_trade_ad",
                               side_effect=lambda *a: (calls.__setitem__(
                                   "ad", calls["ad"] + 1), (True, "ok"))[1]), \
             mock.patch.object(ap, "entry_offering", return_value=[1]), \
             mock.patch.object(ap, "_offer_rap", return_value=1000), \
             mock.patch.object(ap, "bump_daily_count",
                               side_effect=lambda: calls.__setitem__(
                                   "bump", calls["bump"] + 1) or 71), \
             mock.patch.object(ap, "send_to_discord",
                               side_effect=lambda *a, **k:
                               calls["notify"].append(k) or notify(*a, **k)), \
             mock.patch.object(svc, "_cfg", return_value={
                 "trade_loop": [entry]}), \
             mock.patch("core.config.ensure_ready",
                        return_value=ready) as ready_mock:
            out = svc._post_one(
                entry, {"channel_id": entry.get("_ch", "")},
                1, "roli", "cookie", CATALOG)
        calls["ready_called"] = ready_mock.called
        return out, calls

    def _entry(self, **kw):
        e = {"kind": "custom", "offering": [1], "asking_ids": [2],
             "asking_tags": [], "offer_robux": 0}
        e.update(kw)
        return e

    def test_post_one_notification_gets_fresh_bot_config(self):
        """Regression: ensure_ready MUST be consulted for bot creds - a
        swallowed NameError here used to make _full={} and silently skip
        every notification."""
        svc = ap.AdPosterService()
        out, calls = self._post_one(
            svc, self._entry(),
            {"app": {"bot_token": "t", "bot_channel_id": "app_chan"}},
            lambda *a, **k: True)
        self.assertEqual(out, "posted")
        self.assertTrue(calls["ready_called"])
        self.assertEqual(calls["notify"][0]["bot_token"], "t")
        # per-service channel replaces the old shared fallback: no poster
        # channel means NO channel, never the legacy app-level one
        self.assertEqual(calls["notify"][0]["bot_channel"], "")
        self.assertEqual(calls["ad"], 1)
        self.assertEqual(calls["bump"], 1)

    def test_post_one_channel_id_is_service_scope(self):
        svc = ap.AdPosterService()
        out, calls = self._post_one(
            svc, self._entry(_ch="svc_chan"),
            {"app": {"bot_token": "t", "bot_channel_id": "app_chan"}},
            lambda *a, **k: True)
        self.assertEqual(out, "posted")
        self.assertEqual(calls["notify"][0]["bot_channel"], "svc_chan")

    def test_post_one_ad_success_notification_failure_still_posted(self):
        svc = ap.AdPosterService()
        out, calls = self._post_one(
            svc, self._entry(), {"app": {}},
            lambda *a, **k: (_ for _ in ()).throw(RuntimeError("down")))
        self.assertEqual(out, "posted")
        self.assertTrue(calls["ready_called"])
        self.assertEqual(calls["ad"], 1)
        self.assertEqual(calls["bump"], 1)


class TestAduriteAlerts(unittest.TestCase):
    DEAL = {"listing_id": "l1", "item_id": "5", "name": "N",
            "alias": "", "value": 18000, "rap": 12000, "price": 100,
            "rate": 5.5, "rate_basis": "Value", "payment_labels": ["Stripe"],
            "seller": "s1", "combo_key": "s1:5:100", "sniped": False}

    def setUp(self):
        _block_net(self)
        thumb = mock.patch("core.thumbs.fetch_thumbnails",
                           return_value={"5": "https://img/t.png"})
        thumb.start()
        self.addCleanup(thumb.stop)

    def test_send_alert_requires_cv2(self):
        with self.assertRaises(ValueError):
            aa.send_discord_alert("", None, bot_token="t",
                                  bot_channel="c", cv2=None)
        with mock.patch("core.discord_bot.post", return_value=(False, 401, 0)):
            with self.assertRaises(requests.HTTPError):
                aa.send_discord_alert("", None, bot_token="t", bot_channel="c",
                                      cv2={"flags": 32768})

    def test_cv2_deal_mentions_shape(self):
        self.assertEqual(aa._cv2_deal(self.DEAL, 0, "u")["allowed_mentions"],
                         {"parse": [], "users": ["u"]})
        self.assertEqual(aa._cv2_deal(self.DEAL, 0)["allowed_mentions"],
                         {"parse": [], "users": []})

    def test_cv2_deal_missing_thumb_raises(self):
        with mock.patch("core.thumbs.fetch_thumbnails", return_value={}):
            with self.assertRaises(RuntimeError):
                aa._cv2_deal(self.DEAL, 0, "u")

    def test_as_number_finite_only(self):
        for bad in (float("inf"), float("-inf"), float("nan"), "inf",
                    "1e999", None, "abc"):
            self.assertIsNone(aa._as_number(bad))
        self.assertEqual(aa._as_number("12.5"), 12.5)

    def test_escape_bounded_no_split_pair(self):
        # special char sitting at the 79-char boundary must not leave a
        # dangling escape backslash as the last output char
        s = "a" * 79 + "*tail"
        out = aa._md_escape(s, 80)
        self.assertLessEqual(len(out), 80)
        self.assertFalse(out.endswith("\\"))

    def test_hostile_markdown_escaped(self):
        deal = dict(self.DEAL, name="## [x](https://evil) `code`\n@everyone",
                    seller="`s`")
        p = aa._cv2_deal(deal, 0, "")
        text = str(p["components"][0]["components"])
        self.assertIn("\\`", text)
        self.assertIn("\\#", text)
        self.assertNotIn("\n@everyone", text)
        self.assertEqual(p["allowed_mentions"]["parse"], [])

    def test_payment_backticks_stripped(self):
        deal = dict(self.DEAL, payment_labels=["St`ripe"])
        p = aa._cv2_deal(deal, 0, "")
        text = str(p["components"][0]["components"])
        self.assertNotIn("`St\\`ripe`", text)

    def _deal(self, name, combo, item_id="5", sniped=False):
        return dict(self.DEAL, name=name, combo_key=combo, item_id=item_id,
                    sniped=sniped)

    def _ctx(self, **kw):
        c = {"bot_token": "t", "bot_channel": "c", "user_id": "u",
             "ping_wanted": True, "ping_generic": True,
             "max_rate": 10, "toggles": {}}
        c.update(kw)
        return c

    def test_ping_toggle_matrix(self):
        for sniped, pw, pg, want in ((True, True, False, "u"),
                                     (True, False, True, ""),
                                     (False, True, False, ""),
                                     (False, False, True, "u")):
            svc = deals.DealsService()
            deal = self._deal("N", "s1:5:100", sniped=sniped)
            ctx = self._ctx(ping_wanted=pw, ping_generic=pg)
            got = {}
            def cap(d, rate, user, *, helper_links):
                self.assertFalse(helper_links)
                got["u"] = user
                return {"flags": 32768}
            with mock.patch.object(deals, "find_deals", return_value=[deal]), \
                 mock.patch.object(deals, "_cv2_deal", side_effect=cap), \
                 mock.patch.object(deals, "send_discord_alert",
                                   return_value=True):
                svc._handle_market([], 0, {}, ctx)
            self.assertEqual(got["u"], want,
                             (sniped, pw, pg))

    def test_nan_listing_skipped_valid_survives(self):
        valued = {"5": {"name": "N", "value": 1000, "rap": 900,
                        "sniped": False}}
        bad = {"limited_id": 5, "numeric_price": "nan", "seller_name": "s1",
               "stripe": True}
        good = {"limited_id": 5, "numeric_price": 5, "seller_name": "s1",
                "stripe": True}
        found = aa.find_deals([bad, good], valued, 10.0, {"stripe": True})
        self.assertEqual(len(found), 1)
        self.assertEqual(found[0]["price"], 5)

    def test_401_no_dedup_retries_next_cycle(self):
        svc = deals.DealsService()
        deal = self._deal("N", "s1:5:100")
        ctx = self._ctx()
        calls = []
        def send(*a, **k):
            calls.append(1)
            if len(calls) == 1:
                raise requests.HTTPError("401")
            return True
        market = [{"limited_id": 5, "numeric_price": 100, "seller_name": "s1"}]
        with mock.patch.object(deals, "find_deals", return_value=[deal]), \
             mock.patch.object(deals, "_cv2_deal", return_value={}), \
             mock.patch.object(deals, "send_discord_alert", side_effect=send):
            self.assertEqual(svc._handle_market(market, 0, {}, ctx), [])
            sent = svc._handle_market(market, 0, {}, ctx)
        self.assertEqual([d["name"] for d in sent], ["N"])
        self.assertEqual(len(calls), 2)

    def test_handle_market_failure_isolation(self):
        svc = deals.DealsService()
        d1 = self._deal("N1", "s1:5:100")
        d2 = self._deal("N2", "s1:6:100", item_id="6")
        ctx = self._ctx()
        with mock.patch.object(deals, "find_deals", return_value=[d1, d2]), \
             mock.patch.object(deals, "_cv2_deal", return_value={}), \
             mock.patch.object(deals, "send_discord_alert",
                               side_effect=[requests.HTTPError("403"), True]):
            sent = svc._handle_market([], 0, {}, ctx)
        self.assertEqual([d["name"] for d in sent], ["N2"])
        self.assertEqual(svc.active_alerts, {"s1:6:100"})

    def test_missing_creds_skip_no_state(self):
        svc = deals.DealsService()
        deal = self._deal("N", "s1:5:100")
        ctx = self._ctx(bot_token="", bot_channel="")
        with mock.patch.object(deals, "send_discord_alert") as send:
            out = svc._handle_market([], 0, {}, ctx)
        self.assertEqual(out, [])
        send.assert_not_called()
        self.assertFalse(svc.active_alerts)


class TestRenderer(unittest.TestCase):
    def setUp(self):
        _block_net(self)
        for p in (mock.patch.object(ta, "_img_for", return_value=_fake_art()),
                  mock.patch.object(ta, "_avatar_for",
                                    return_value=_fake_art()),
                  mock.patch.object(ta, "_tag_img",
                                    return_value=_fake_art()),
                  mock.patch.object(ta, "_robux_img",
                                    return_value=_fake_art())):
            p.start()
            self.addCleanup(p.stop)

    def _png(self, trade, **kw):
        from PIL import Image
        data = ta.render_trade_card(trade, **kw)
        self.assertTrue(data.startswith(b"\x89PNG"))
        return Image.open(io.BytesIO(data))

    def test_zero_to_four_cells(self):
        for n in range(5):
            t = _trade()
            t["offer_items"] = t["offer_items"] * n
            im = self._png(t)
            self.assertEqual(im.width, 1096)

    def test_one_item_plus_three_tags_fills_four(self):
        # request side: the trade's single real item + 3 deduped tag cells
        # = exactly four cells / four art fetches
        t = _trade()
        t["request_tags"] = ["Upgrade", "Demand", "Rares"]
        tag_calls, item_calls = [], []
        with mock.patch.object(ta, "_tag_img",
                               side_effect=lambda n: (tag_calls.append(n),
                                                      _fake_art())[1]), \
             mock.patch.object(ta, "_img_for",
                               side_effect=lambda i: (item_calls.append(i),
                                                      _fake_art())[1]):
            im = self._png(t)
        self.assertLessEqual(im.width / im.height, 4.0)
        self.assertEqual(len(tag_calls) + len(
            [i for i in item_calls if i == 2]), 4)

    def test_over_four_rejected(self):
        t = _trade()
        t["offer_items"] = t["offer_items"] * 5
        with self.assertRaises(ValueError):
            ta.render_trade_card(t)
        t["offer_items"] = t["offer_items"][:1]
        t["request_tags"] = ["A", "B", "C", "D", "E"]
        with self.assertRaises(ValueError):
            ta.render_trade_card(t)

    def test_request_robux_row_height(self):
        t = _trade()
        t["request_robux"] = 456
        im = self._png(t)
        self.assertEqual(im.height, 298)

    def test_offer_robux_row(self):
        t = _trade()
        t["offer_robux"] = 123
        im = self._png(t)
        self.assertEqual(im.height, 298)

    def test_no_robux_height(self):
        im = self._png(_trade())
        self.assertEqual(im.height, 276)

    def test_missing_item_art_raises(self):
        with mock.patch.object(ta, "_img_for", return_value=None):
            with self.assertRaises(RuntimeError):
                ta.render_trade_card(_trade())

    def test_missing_tag_art_raises(self):
        t = _trade()
        t["request_tags"] = ["Upgrade"]
        with mock.patch.object(ta, "_tag_img", return_value=None):
            with self.assertRaises(RuntimeError):
                ta.render_trade_card(t)

    def test_avatar_failure_raises_when_player(self):
        with mock.patch.object(ta, "_avatar_for", return_value=None):
            with self.assertRaises(RuntimeError):
                ta.render_trade_card(_trade())
        t = _trade()
        t["player_id"] = 0
        im = self._png(t)  # no player id: no avatar required
        self.assertEqual(im.width, 1096)

    def test_renderer_bodies_parity(self):
        """A and B render_trade_card must be identical (only when the B
        sibling checkout exists - the isolated-suite sandbox keeps both)."""
        import inspect
        import importlib.util
        from pathlib import Path
        sibling = (Path(__file__).resolve().parents[2]
                   / "Trade Bot Ecosystem/core/trade_card.py")
        if not sibling.exists():
            self.skipTest("B sibling checkout not present")
        spec = importlib.util.spec_from_file_location("b_card", sibling)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        norm = lambda f: "".join(inspect.getsource(f).split())
        self.assertEqual(norm(ta.render_trade_card),
                         norm(mod.render_trade_card))


class TestTagMemo(unittest.TestCase):
    def setUp(self):
        _block_net(self)

    def test_tag_memo_skips_failures(self):
        ta._tag_memo.clear()
        with mock.patch.object(ta.requests, "get",
                               side_effect=requests.ConnectionError("x")):
            self.assertIsNone(ta._tag_img("Upgrade"))
        self.assertNotIn("Upgrade", ta._tag_memo)
        # a later success DOES memoize, and the memoized image is not mutated
        img = _fake_art()
        with mock.patch.object(ta.requests, "get",
                               return_value=type("R", (), {
                                   "ok": True,
                                   "content": self._png_bytes(img)})()):
            self.assertIsNotNone(ta._tag_img("Upgrade"))
        self.assertIn("Upgrade", ta._tag_memo)
        pic = ta._tag_img("Upgrade").copy()  # renderer mutates a copy only
        pic.thumbnail((10, 10))
        self.assertEqual(ta._tag_img("Upgrade").size, (40, 40))

    @staticmethod
    def _png_bytes(im):
        buf = io.BytesIO()
        im.save(buf, "PNG")
        return buf.getvalue()


class TestPackaging(unittest.TestCase):
    def test_build_bundles_icon_and_icon_opens(self):
        from pathlib import Path
        root = Path(__file__).resolve().parents[1]
        build = (root / "build.bat").read_text()
        self.assertIn("robux_icon.png", build)
        self.assertIn("ecosystem.ico", build)
        b = Path(__file__).resolve().parents[2] / "Trade Bot Ecosystem"
        if b.exists():
            packaging = (b / "build.bat").read_text()
            if "scripts/package_app.py" in packaging.replace("\\", "/"):
                packaging = (b / "scripts" / "package_app.py").read_text()
            self.assertIn("robux_icon.png", packaging)
            from PIL import Image
            im = Image.open(b / "webui" / "robux_icon.png")
            im.load()
        from PIL import Image
        im = Image.open(root / "webui" / "robux_icon.png")
        im.load()
        with Image.open(root / "webui" / "static" / "ecosystem.ico") as icon:
            self.assertTrue({(16, 16), (24, 24), (256, 256)} <= icon.ico.sizes())
            icon.load()


if __name__ == "__main__":
    unittest.main()


class TestChannelMigration(unittest.TestCase):
    """Legacy app.bot_channel_id is seeded per service, then dropped."""

    def setUp(self):
        self._tmp = tempfile.mkdtemp(prefix="rolimons_chnmig_")
        patcher = mock.patch.object(state, "data_dir", lambda: self._tmp)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(shutil.rmtree, self._tmp, ignore_errors=True)
        seed = mock.patch.object(core_config, "seed_from_originals",
                                 lambda: None)
        seed.start()
        self.addCleanup(seed.stop)

    def test_legacy_shared_channel_seeds_services_then_app_key_dropped(self):
        cfg = core_config.ensure_ready(force=True)
        cfg["app"]["bot_channel_id"] = "legacy_chan"
        core_config.save_config(cfg)
        out = core_config.ensure_ready()
        for sec in ("trade_alerts", "adurite", "poster"):
            self.assertEqual(out[sec]["channel_id"], "legacy_chan")
        self.assertNotIn("bot_channel_id", out["app"])

    def test_service_channel_wins_over_legacy(self):
        cfg = core_config.ensure_ready(force=True)
        cfg["app"]["bot_channel_id"] = "legacy_chan"
        cfg["trade_alerts"]["channel_id"] = "mine"
        core_config.save_config(cfg)
        out = core_config.ensure_ready()
        self.assertEqual(out["trade_alerts"]["channel_id"], "mine")
        self.assertEqual(out["adurite"]["channel_id"], "legacy_chan")

    def test_fresh_install_has_no_shared_channel(self):
        out = core_config.ensure_ready(force=True)
        self.assertNotIn("bot_channel_id", out["app"])
        self.assertEqual(out["poster"]["channel_id"], "")
