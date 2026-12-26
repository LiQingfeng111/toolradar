"""Tests for the Gitube-derived profile engine (no network)."""
from __future__ import annotations

import os
import tempfile
import time
import unittest

_tmp = os.environ.get("TOOLRADAR_HOME") or tempfile.mkdtemp(prefix="toolradar_prof_")
os.environ["TOOLRADAR_DOWNLOADS"] = os.path.join(_tmp, "dl")

from toolradar import db, recommend  # noqa: E402
from toolradar.config import Config  # noqa: E402


def _seed(conn):
    conn.execute("DELETE FROM repos")
    conn.execute("DELETE FROM feedback")
    now = time.strftime("%Y-%m-%dT%H:%M:%S%z")
    for i, (full, lang, topics, desc) in enumerate([
        ("a/pdf-tool", "Python", ["pdf", "cli"], "HTML to PDF converter"),
        ("b/pdf-tool", "Python", ["pdf"], "another pdf thing"),
        ("c/pdf-tool", "Python", ["pdf"], "pdf merge"),
        ("d/video", "Rust", ["video"], "video downloader"),
        ("e/video", "Rust", ["video"], "video player"),
        ("f/pdf-tool", "Python", ["pdf"], "third pdf"),
    ]):
        db.upsert_repo(conn, {"full_name": full, "name": full.split("/")[1], "owner": full.split("/")[0],
                              "description": desc, "language": lang, "topics": topics,
                              "stars": 100 + i, "created_at": "2026-12-20T00:00:00Z",
                              "pushed_at": "2026-12-25T00:00:00Z",
                              "html_url": "https://github.com/" + full})
    conn.commit()


class ProfileTests(unittest.TestCase):
    def setUp(self):
        db.init()
        self.conn = db.connect()
        _seed(self.conn)

    def tearDown(self):
        self.conn.close()

    def test_explicit_topic_boosts_that_topic(self):
        cfg = {"prefs": {"topics": ["video"]}}
        prof = recommend.build_profile(self.conn, cfg)
        self.assertGreater(prof["topic_w"].get("video", 0), 0)
        self.assertEqual(prof["topic_w"].get("pdf", 0), 0)

    def test_interest_expands_topics(self):
        cfg = {"prefs": {"interests": ["llm"]}}
        prof = recommend.build_profile(self.conn, cfg)
        self.assertIn("llm", prof["topic_w"])
        self.assertIn("large-language-models", prof["topic_w"])
        self.assertEqual(prof["topic_w"]["llm"], 5.0)   # first topic weight

    def test_feedback_decays_with_half_life(self):
        now = time.strftime("%Y-%m-%dT%H:%M:%S%z")
        old = time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime(time.time() - 30 * 86400))
        self.conn.execute("INSERT INTO feedback(full_name, action, created_at) VALUES(?,?,?)",
                          ("d/video", "favorite", now))
        self.conn.execute("INSERT INTO feedback(full_name, action, created_at) VALUES(?,?,?)",
                          ("e/video", "favorite", old))
        self.conn.commit()
        w_now = recommend._decay(now, time.time())
        w_old = recommend._decay(old, time.time())
        self.assertAlmostEqual(w_now, 1.0, delta=0.05)
        self.assertAlmostEqual(w_old, 0.5, delta=0.05)

    def test_ignore_has_negative_weight(self):
        self.conn.execute("INSERT INTO feedback(full_name, action, created_at) VALUES(?,?,?)",
                          ("d/video", "ignore", time.strftime("%Y-%m-%dT%H:%M:%S%z")))
        self.conn.commit()
        prof = recommend.build_profile(self.conn, {"prefs": {}})
        self.assertLess(prof["topic_w"].get("video", 0), 0)

    def test_diversify_avoids_same_owner_adjacent(self):
        cands = [{"full_name": f"o{i}/r{i}", "owner": "same", "language": "Python", "src": "s",
                  "_score": 1.0 - i * 0.01} for i in range(4)]
        cands.append({"full_name": "x/y", "owner": "x", "language": "Rust", "src": "s", "_score": 0.5})
        out = recommend.diversify(cands, 5)
        owners = [c["owner"] for c in out]
        # With 1 other-owner candidate among 5, at most two same-owner pairs
        # can be avoided: same, x, same, same, same. So we assert the first
        # two are never adjacent (the other-owner candidate breaks at least
        # one adjacency), not that no adjacency exists at all.
        self.assertEqual(owners[0], "same")
        self.assertEqual(owners[1], "x")
        self.assertFalse(owners[0] == owners[1] == "same")

    def test_profile_feed_prefers_configured_topic(self):
        cfg = Config.load().data
        cfg["prefs"] = {"topics": ["video"]}
        res = recommend.recommend_feed(self.conn, cfg, sort="profile", limit=3)
        names = [r["full_name"] for r in res["items"]]
        self.assertTrue(any(n in ("d/video", "e/video") for n in names), names)


if __name__ == "__main__":
    unittest.main()

