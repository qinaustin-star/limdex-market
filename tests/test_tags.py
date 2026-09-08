"""Tests for /api/tags (icon tiles, no icon-less tags)."""
import unittest

from webui.server import create_app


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
