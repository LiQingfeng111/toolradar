"""Tests for the Redis-style TTL/LRU cache and the special feed columns."""
from __future__ import annotations

import os
import tempfile
import time
import unittest

_tmp = os.environ.get("TOOLRADAR_HOME") or tempfile.mkdtemp(prefix="toolradar_cache_")
os.environ["TOOLRADAR_HOME"] = _tmp
os.environ["TOOLRADAR_DOWNLOADS"] = os.path.join(_tmp, "dl")

from toolradar import cache, db, recommend  # noqa: E402
from toolradar.config import Config  # noqa: E402


class TTLCacheTests(unittest.TestCase):
    def test_ttl_expires(self):
        c = cache.TTLCache(max_entries=4, default_ttl=0.01)
        c.set("k", 1)
        self.assertEqual(c.get("k"), 1)
        time.sleep(0.03)
        self.assertIsNone(c.get("k"))

    def test_lru_eviction(self):
        c = cache.TTLCache(max_entries=2, default_ttl=60)
        c.set("a", 1); c.set("b", 2)
        c.get("a")            # touch a -> b becomes LRU
        c.set("c", 3)
        self.assertIsNone(c.get("b"))
        self.assertEqual(c.get("a"), 1)
        self.assertEqual(c.get("c"), 3)

    def test_invalidate_by_prefix(self):
        c = cache.TTLCache(max_entries=10, default_ttl=60)
        c.set("feed:1", 1); c.set("feed:2", 2); c.set("other", 3)
        self.assertEqual(c.invalidate("feed:"), 2)
        self.assertIsNone(c.get("feed:1"))
        self.assertEqual(c.get("other"), 3)


class SpecialColumnTests(unittest.TestCase):
    def setUp(self):
        db.init()
        self.conn = db.connect()
        self.conn.execute("DELETE FROM repos")
        today = time.strftime("%Y-%m-%dT%H:%M:%S%z")
        old = time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime(time.time() - 40 * 86400))
        rows = [
            ("a/new-big", "2026-12-26T00:00:00Z", 900),   # new + big stars
            ("b/new-small", "2026-12-25T00:00:00Z", 30),   # new, small
            ("c/old-big", "2026-09-01T00:00:00Z", 8000),   # old, huge stars
        ]
        for name, created, stars in rows:
            db.upsert_repo(self.conn, {"full_name": name, "name": name.split("/")[1],
                                       "owner": name.split("/")[0],
                                       "description": "d", "language": "Python",
                                       "topics": ["pdf"], "stars": stars,
                                       "created_at": created, "pushed_at": today,
                                       "html_url": "https://github.com/" + name})
        self.conn.commit()

    def tearDown(self):
        self.conn.close()

    def test_daily_only_new_and_stars_first(self):
        res = recommend.recommend_feed(self.conn, {"prefs": {}}, sort="daily", limit=5)
        names = [r["full_name"] for r in res["items"]]
        self.assertEqual(names[0], "a/new-big")
        self.assertNotIn("c/old-big", names)   # 3 months old -> not in daily

    def test_classic_stars_first(self):
        res = recommend.recommend_feed(self.conn, {"prefs": {}}, sort="classic", limit=5)
        self.assertEqual(res["items"][0]["full_name"], "c/old-big")

    def test_stars_are_a_real_weight_in_profile_score(self):
        # two identical repos except stars: the bigger one must score higher
        from datetime import datetime, timezone
        now = datetime(2026, 12, 26, tzinfo=timezone.utc)
        a = {"stars": 100, "created_at": "2026-12-20T00:00:00Z",
             "pushed_at": "2026-12-25T00:00:00Z", "topics": ["x"]}
        b = dict(a, stars=100000)
        prof = {"topic_w": {}, "lang_w": {}, "max_t": 1.0, "max_l": 1.0}
        sa, _ = recommend.affinity_score(a, prof, now)
        sb, _ = recommend.affinity_score(b, prof, now)
        self.assertGreater(sb, sa)


if __name__ == "__main__":
    unittest.main()
