"""Thumbnail cache expiry (core/thumbs.py).

Roblox thumbnail urls embed their lifetime in the path
(tr.rbxcdn.com/180DAY-<hash>/...), so a link dies after 180 days and 403s.
The cache used to be a flat {asset_id: url} with no timestamp, so an expired
id counted as "cached" and was never refetched - the image stayed broken for
good. Entries now record when they were fetched and anything past TTL_DAYS is
refetched. Legacy string entries have no timestamp and count as expired, so an
existing cache file heals itself on the first run.

The module's public contract is unchanged: fetch_thumbnails() hands callers a
plain {asset_id: url} map, because three call sites read it that way and a dict
value would render "[object Object]" into an <img src>.
"""
import shutil
import tempfile
import time
import unittest
from unittest import mock

from core import state, thumbs


class _Resp:
    def __init__(self, payload=None, status=200):
        self._payload = payload or {}
        self.status_code = status

    def json(self):
        return self._payload


def _payload(**ids):
    return {"data": [
        {"state": "Completed", "targetId": int(k), "imageUrl": v}
        for k, v in ids.items()
    ]}


class ThumbsCacheTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.mkdtemp(prefix="rolimons_thumbs_")
        patcher = mock.patch.object(state, "data_dir", lambda: self._tmp)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(shutil.rmtree, self._tmp, True)

    def _fetcher(self, **ids):
        calls = []

        def get(url, params=None, headers=None, timeout=None):
            calls.append(url)
            return _Resp(_payload(**ids))

        get.calls = calls
        return get

    def _write_cache(self, data):
        import json
        import os
        path = os.path.join(self._tmp, "item caches")
        os.makedirs(path, exist_ok=True)
        with open(os.path.join(path, "item_images_cache.json"), "w",
                  encoding="utf-8") as fh:
            json.dump(data, fh)

    def _read_cache(self):
        import json
        import os
        with open(os.path.join(self._tmp, "item caches",
                               "item_images_cache.json"), encoding="utf-8") as fh:
            return json.load(fh)

    def test_fresh_entry_is_not_refetched(self):
        now = int(time.time())
        self._write_cache({"1": {"url": "https://x/1.png", "at": now}})
        fetch = self._fetcher()
        out = thumbs.fetch_thumbnails([1], fetcher=fetch)
        self.assertEqual([], fetch.calls, "a fresh entry must not be refetched")
        self.assertEqual("https://x/1.png", out["1"])

    def test_expired_entry_is_refetched(self):
        stale = int(time.time()) - (thumbs.TTL_DAYS * 86400) - 60
        self._write_cache({"1": {"url": "https://old/1.png", "at": stale}})
        fetch = self._fetcher(**{"1": "https://new/1.png"})
        out = thumbs.fetch_thumbnails([1], fetcher=fetch)
        self.assertEqual(1, len(fetch.calls),
                         "an entry past TTL must be refetched, not trusted")
        self.assertEqual("https://new/1.png", out["1"])

    def test_legacy_string_entry_is_treated_as_expired(self):
        """Old cache files are bare strings. They must heal, not rot."""
        self._write_cache({"1": "https://old/1.png"})
        fetch = self._fetcher(**{"1": "https://new/1.png"})
        out = thumbs.fetch_thumbnails([1], fetcher=fetch)
        self.assertEqual(1, len(fetch.calls),
                         "legacy entries carry no timestamp and must refetch")
        self.assertEqual("https://new/1.png", out["1"])
        # and it was rewritten in the new shape
        self.assertEqual("https://new/1.png", self._read_cache()["1"]["url"])

    def test_returns_plain_url_strings(self):
        """The three callers do thumbs.get(id, "") - a dict would break them."""
        self._write_cache({})
        fetch = self._fetcher(**{"1": "https://x/1.png", "2": "https://x/2.png"})
        out = thumbs.fetch_thumbnails([1, 2], fetcher=fetch)
        for key, url in out.items():
            self.assertIsInstance(url, str, "%s must be a url string" % key)
            self.assertNotIn("{", url)

    def test_mixed_legacy_and_fresh_entries(self):
        now = int(time.time())
        self._write_cache({
            "1": {"url": "https://x/fresh.png", "at": now},
            "2": "https://x/legacy.png",
        })
        fetch = self._fetcher(**{"2": "https://x/2.png"})
        out = thumbs.fetch_thumbnails([1, 2], fetcher=fetch)
        self.assertEqual("https://x/fresh.png", out["1"])
        self.assertEqual("https://x/2.png", out["2"])

    def test_eviction_drops_least_recently_fetched_first(self):
        """A cache full of expired urls must not push out fresh ones."""
        now = int(time.time())
        old = now - (thumbs.TTL_DAYS * 86400) - 60
        cache = {
            "stale": {"url": "https://x/s.png", "at": old},
            "fresh": {"url": "https://x/f.png", "at": now},
        }
        with mock.patch.object(thumbs, "CACHE_MAX", 1):
            thumbs.save_cache(cache)
        left = self._read_cache()
        self.assertIn("fresh", left, "the freshest entry was evicted first")
        self.assertNotIn("stale", left)

    def test_legacy_entries_evict_before_fresh_ones(self):
        now = int(time.time())
        cache = {
            "legacy": "https://x/l.png",
            "fresh": {"url": "https://x/f.png", "at": now},
        }
        with mock.patch.object(thumbs, "CACHE_MAX", 1):
            thumbs.save_cache(cache)
        left = self._read_cache()
        self.assertIn("fresh", left)
        self.assertNotIn("legacy", left)

    def test_failed_fetch_leaves_entry_absent_so_it_retries(self):
        self._write_cache({})
        calls = []

        def get(url, params=None, headers=None, timeout=None):
            calls.append(url)
            return _Resp({"data": []})  # nothing completed

        thumbs.fetch_thumbnails([1], fetcher=get)
        self.assertNotIn("1", self._read_cache())
        thumbs.fetch_thumbnails([1], fetcher=get)
        self.assertEqual(2, len(calls), "a failed id must retry next call")

    def test_bundles_use_their_own_endpoint(self):
        self._write_cache({})
        fetch = self._fetcher(**{"5": "https://x/5.png"})
        thumbs.fetch_thumbnails([5], fetcher=fetch, bundle_ids=[5])
        self.assertIn("bundles/thumbnails", fetch.calls[0])


if __name__ == "__main__":
    unittest.main()
