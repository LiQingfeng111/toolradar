"""Tests for the update inbox + explore feed (no network)."""
from __future__ import annotations

import threading
import unittest
import urllib.request
import json

from toolradar import db, updates, server


class UpdateInboxTests(unittest.TestCase):
    def setUp(self):
        db.init()
        conn = db.connect()
        conn.execute("DELETE FROM installed")
        conn.execute("DELETE FROM repos")
        conn.commit()
        conn.close()
        updates.record_installed("a/b", "release", "b-1.0.exe", "1.0", r"C:\x\b.exe")

    def test_record_and_inbox(self):
        inv = updates.inbox()
        names = [i["full_name"] for i in inv["items"]]
        self.assertIn("a/b", names)

    def test_check_one_detects_new_tag(self):
        conn = db.connect()
        row = dict(conn.execute("SELECT * FROM installed WHERE full_name='a/b'").fetchone())
        conn.close()
        # Simulate the releases API by monkeypatching the client's request.
        from toolradar import github
        orig = github.GitHubClient._request

        def fake(self, url, **kw):
            if "/releases" in url:
                return [{"tag_name": "2.0", "name": "v2", "published_at": "2026-01-01T00:00:00Z",
                         "html_url": "https://github.com/a/b/releases/tag/2.0", "body": "## Changelog\n- fix"}]
            return orig(self, url, **kw)

        github.GitHubClient._request = fake
        try:
            res = updates.check_one(row, __import__("toolradar.config", fromlist=["Config"]).Config.load())
        finally:
            github.GitHubClient._request = orig
        self.assertTrue(res["had_update"])
        self.assertEqual(res["latest_tag"], "2.0")
        anns = json.loads(res["announcements"])
        self.assertEqual(anns[0]["tag"], "2.0")
        self.assertIn("Changelog", anns[0]["body"])

    def test_seen_marks_update_read(self):
        conn = db.connect()
        conn.execute("UPDATE installed SET latest_tag='2.0', update_seen=0 WHERE full_name='a/b'")
        conn.commit()
        conn.close()
        self.assertEqual(updates.inbox()["new_count"], 1)
        updates.mark_seen("a/b")
        self.assertEqual(updates.inbox()["new_count"], 0)


class FeedTests(unittest.TestCase):
    def test_feed_pages_and_seen_dedupe(self):
        db.init()
        conn = db.connect()
        conn.execute("DELETE FROM repos")
        for i in range(5):
            db.upsert_repo(conn, {"full_name": f"o/r{i}", "name": f"r{i}", "owner": "o",
                                  "description": "tool", "stars": 100 + i,
                                  "created_at": "2026-12-20T00:00:00Z",
                                  "pushed_at": "2026-12-25T00:00:00Z",
                                  "html_url": f"https://github.com/o/r{i}"})
        conn.commit()
        conn.close()
        httpd = server.make_server(0, start_scheduler=False)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        tok = server.STATE["token"]
        port = server.STATE["port"]

        def get(p):
            req = urllib.request.Request(f"http://127.0.0.1:{port}{p}",
                                         headers={"X-ToolRadar-Token": tok})
            return json.loads(urllib.request.urlopen(req).read())

        p1 = get("/api/feed?limit=3&sort=stars")
        self.assertEqual(len(p1["items"]), 3)
        self.assertTrue(p1["has_more"])
        seen = ",".join(i["full_name"] for i in p1["items"])
        p2 = get(f"/api/feed?limit=3&sort=stars&seen={seen}")
        names2 = [i["full_name"] for i in p2["items"]]
        self.assertTrue(set(names2).isdisjoint({i["full_name"] for i in p1["items"]}))
        httpd.shutdown()


if __name__ == "__main__":
    unittest.main()
