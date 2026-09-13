"""Tests for /api/tags (icon tiles, no icon-less tags) + tag name mapping."""
import unittest

from rolimons_api import TAG_NAMES, parse_tags
from webui.server import create_app


class TestTagNames(unittest.TestCase):
    """createad takes request_tags as strings; site vocabulary (tradeadcatalog4.js):
    any, demand, rares, robux, upgrade, downgrade, rap, wishlist, projecteds, adds."""

    def test_sent_names_use_site_vocabulary(self):
        self.assertEqual(TAG_NAMES[8], "projecteds")  # not "projected"
        self.assertEqual(TAG_NAMES[9], "rares")       # not "rare items"
        self.assertNotIn(10, TAG_NAMES)               # "rap items" dropped
        self.assertEqual(sorted(TAG_NAMES.values()), [
            "adds", "any", "demand", "downgrade", "projecteds",
            "rap", "rares", "robux", "upgrade", "wishlist"])

    def test_parse_tags_aliases(self):
        self.assertEqual(parse_tags("Rare Items, projected, rares"),
                         [9, 8, 9])
        self.assertEqual(parse_tags("rap items"), [])  # not a real tag

    def test_post_payload_tag_roundtrip(self):
        # what post_trade_ad sends for a loop with rare-items + projected tags
        tags = parse_tags("Rare Items, Projecteds")
        self.assertEqual([TAG_NAMES[t] for t in tags], ["rares", "projecteds"])


class TestTags(unittest.TestCase):
    def test_tags_have_icons_and_skip_rap_items(self):
        app = create_app()
        rows = app.test_client().get("/api/tags").get_json()
        self.assertTrue(rows)
        ids = [r["id"] for r in rows]
        self.assertEqual(ids, sorted(ids))
        self.assertEqual(len(ids), len(set(ids)))
        self.assertNotIn(10, ids)  # "rap items" has no icon file
        for row in rows:
            self.assertTrue(row["label"])
            self.assertTrue(row["icon"].startswith(
                "https://www.rolimons.com/images/tradetag"))
            self.assertTrue(row["icon"].endswith(".png"))


if __name__ == "__main__":
    unittest.main()
