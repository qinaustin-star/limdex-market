"""Load-time availability guard for saved trade loops (Ad Poster).

unavailableOfferings() lives in the template's inline script, so it is
extracted and executed under node rather than pattern-matched in the source.
It used to be an inline try/catch inside loadLoop() that wrote a truncated
warning into a status line, and reported every item as missing whenever the
inventory call failed. The cases below are the behaviour that was wrong.

Skips if node is unavailable.
"""
import json
import os
import re
import shutil
import subprocess
import tempfile
import unittest

from services import ad_poster as ap

HERE = os.path.dirname(os.path.abspath(__file__))
TEMPLATE = os.path.join(HERE, "..", "webui", "templates", "index.html")
NODE = shutil.which("node")


def _template():
    with open(TEMPLATE, encoding="utf-8") as fh:
        return fh.read()


def _extract(fn_name):
    html = _template()
    start = html.index("function %s(" % fn_name)
    end = html.index("\n}", start) + 2
    return html[start:end]


@unittest.skipUnless(NODE, "node is required to execute the template's JS")
class UnavailableOfferingsTest(unittest.TestCase):
    """trade[].offering holds item ids; cards[] is what the player owns."""

    def _run(self, cases):
        src = "\n".join([
            "function cardName(id){ return 'NM:'+id; }",
            _extract("unavailableOfferings"),
            "const cases = " + json.dumps(cases) + ";",
            "console.log(JSON.stringify(cases.map("
            "c => unavailableOfferings(c.trades, c.cards))));",
        ])
        with tempfile.NamedTemporaryFile("w", suffix=".mjs",
                                         delete=False, encoding="utf-8") as fh:
            fh.write(src)
            path = fh.name
        self.addCleanup(os.unlink, path)
        out = subprocess.run([NODE, path], capture_output=True, text=True)
        self.assertEqual(0, out.returncode, out.stderr)
        return json.loads(out.stdout)

    def test_nothing_missing_returns_empty(self):
        res = self._run([{
            "trades": [{"kind": "custom", "offering": [1, 2]}],
            "cards": [{"id": "1"}, {"id": "2"}],
        }])
        self.assertEqual([], res[0])

    def test_reports_item_no_longer_owned(self):
        res = self._run([{
            "trades": [{"kind": "custom", "offering": [1, 99]}],
            "cards": [{"id": "1"}],
        }])
        self.assertEqual(1, len(res[0]))
        self.assertEqual(0, res[0][0]["trade"])
        self.assertEqual("99", res[0][0]["id"])
        self.assertEqual("NM:99", res[0][0]["name"])

    def test_random_slots_and_empty_holes_are_not_missing_items(self):
        """__RANDOM__ re-rolls each post, and nulls are just empty slots."""
        res = self._run([{
            "trades": [{"kind": "custom", "offering": ["__RANDOM__", None, 1]}],
            "cards": [{"id": "1"}],
        }])
        self.assertEqual([], res[0])

    def test_non_custom_trades_are_skipped(self):
        """top4/random4 resolve live against the catalog, not from stock."""
        res = self._run([{
            "trades": [{"kind": "top4", "offering": [1, 2]},
                       {"kind": "random4", "offering": [1, 2]}],
            "cards": [{"id": "1"}],
        }])
        self.assertEqual([], res[0])

    def test_reports_the_right_trade_index_across_a_loop(self):
        res = self._run([{
            "trades": [
                {"kind": "custom", "offering": [1]},
                {"kind": "custom", "offering": [2, 3]},
                {"kind": "custom", "offering": [1]},
            ],
            "cards": [{"id": "1"}],
        }])
        self.assertEqual([{"trade": 1, "id": "2", "name": "NM:2"},
                          {"trade": 1, "id": "3", "name": "NM:3"}], res[0])

    def test_matches_numeric_and_string_ids(self):
        res = self._run([{
            "trades": [{"kind": "custom", "offering": [7]}],
            "cards": [{"id": "7"}],
        }])
        self.assertEqual([], res[0])

    def test_empty_trade_list_is_fine(self):
        res = self._run([{"trades": [], "cards": []}])
        self.assertEqual([], res[0])


class GuardWiringTest(unittest.TestCase):
    """The behaviour only matters if both entry points actually use it."""

    def _fn(self, name):
        html = _template()
        start = html.index("function %s(" % name)
        return html[start:html.index("\n}", start)]

    def test_load_loop_checks_before_it_commits(self):
        body = self._fn("loadLoop")
        self.assertIn("verifyOfferables", body,
                      "loadLoop no longer verifies the save")
        # commitLoop is what writes loopTrades and publishes the active loop,
        # so it must come after the check, never before it.
        self.assertLess(body.index("verifyOfferables"),
                        body.rindex("commitLoop"),
                        "loadLoop commits before verifying")

    def test_edit_trade_checks_before_splicing(self):
        body = self._fn("editTrade")
        self.assertIn("verifyOfferables", body,
                      "editTrade loads a saved trade with no check at all")
        self.assertLess(body.index("verifyOfferables"),
                        body.index("loopTrades.splice"),
                        "editTrade mutates the loop before verifying")

    def test_cancel_does_not_load_or_delete(self):
        body = self._fn("closeUnavailable")
        self.assertNotIn("commitLoop", body)
        self.assertNotIn("DELETE", body)
        self.assertIn("unavailCtx = null", body)

    def test_no_warning_line_written_to_loopmsg_anymore(self):
        """The old bug: a truncated 'WARNING, no longer in inventory' string."""
        self.assertNotIn("WARNING, no longer in inventory", _template())


@unittest.skipUnless(NODE, "node is required to syntax-check the inline script")
class InlineScriptTest(unittest.TestCase):
    def test_inline_script_parses(self):
        """The whole page script is one block; a stray brace breaks every
        handler on the page, and no Python test would notice."""
        html = _template()
        script = re.search(r"<script>(.*?)</script>", html, re.S).group(1)
        with tempfile.NamedTemporaryFile("w", suffix=".js",
                                         delete=False, encoding="utf-8") as fh:
            fh.write(script)
            path = fh.name
        self.addCleanup(os.unlink, path)
        out = subprocess.run([NODE, "--check", path], capture_output=True, text=True)
        self.assertEqual(0, out.returncode, out.stderr)


@unittest.skipUnless(NODE, "node is required to execute the template's JS")
class Top4PreviewTest(unittest.TestCase):
    def _run(self, cards, exclude_hold):
        src = "\n".join([
            "const customCards = " + json.dumps(cards) + ";",
            "const $ = id => id === 's_exclude_hold' ? {checked: "
            + json.dumps(exclude_hold) + "} : null;",
            _extract("copyPool"),
            _extract("previewTop4"),
            "console.log(JSON.stringify(previewTop4().map(String)));",
        ])
        with tempfile.NamedTemporaryFile("w", suffix=".mjs",
                                         delete=False, encoding="utf-8") as fh:
            fh.write(src)
            path = fh.name
        self.addCleanup(os.unlink, path)
        out = subprocess.run([NODE, path], capture_output=True, text=True)
        self.assertEqual(0, out.returncode, out.stderr)
        return json.loads(out.stdout)

    def _rows(self, cards):
        rows = []
        for c in cards:
            for k in range(c.get("copies", 1)):
                rows.append({"assetId": int(c["id"]),
                             "isOnHold": k < c.get("held", 0)})
        return rows

    def _catalog(self, entries):
        return {str(i): ["N%d" % i, "x", rap, val, "y", False]
                for i, rap, val in entries}

    def _agree(self, cards, entries, exclude_hold, expected):
        js = self._run(cards, exclude_hold)
        self.assertEqual(js, expected)
        be = ap.build_preset_offering("top4", self._rows(cards),
                                      self._catalog(entries), exclude_hold)
        self.assertEqual(be, [int(x) for x in expected])

    def test_unvalued_falls_back_to_rap(self):
        entries = [(1, 100, 500), (2, 1200, -1), (3, 9999, 1000),
                   (4, 700, 0), (5, 800, None), (6, 50, 600)]
        cards = [{"id": str(i), "rap": rap, "value": val,
                  "copies": 1, "held": 0} for i, rap, val in entries]
        self._agree(cards, entries, True, ["2", "3", "5", "4"])

    def test_valued_and_unvalued_tie_keeps_order(self):
        entries = [(1, 1000, -1), (2, 20, 1000), (3, 9999, 1000)]
        cards = [{"id": str(i), "rap": rap, "value": val,
                  "copies": 1, "held": 0} for i, rap, val in entries]
        self._agree(cards, entries, True, ["1", "2", "3"])

    def test_dupes_and_hold_exclude(self):
        entries = [(1, 100, 500), (2, 1200, -1), (3, 9999, 1000),
                   (4, 700, 0)]
        cards = [{"id": "1", "rap": 100, "value": 500, "copies": 1, "held": 0},
                 {"id": "2", "rap": 1200, "value": -1, "copies": 2, "held": 1},
                 {"id": "3", "rap": 9999, "value": 1000, "copies": 1, "held": 0},
                 {"id": "4", "rap": 700, "value": 0, "copies": 1, "held": 0}]
        self._agree(cards, entries, True, ["2", "3", "4", "1"])
        self._agree(cards, entries, False, ["2", "2", "3", "4"])


if __name__ == "__main__":
    unittest.main()
