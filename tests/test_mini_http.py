"""Smoke tests for the local HTTP server (all endpoints still respond)."""
from __future__ import annotations

import json
import os
import tempfile
import threading
import unittest
import urllib.request

_tmp = os.environ.get("TOOLRADAR_HOME") or tempfile.mkdtemp(prefix="toolradar_http_")
os.environ["TOOLRADAR_HOME"] = _tmp
os.environ["TOOLRADAR_DOWNLOADS"] = os.path.join(_tmp, "dl")

from toolradar import db, server  # noqa: E402

_srv = server.make_server(0, start_scheduler=False)
threading.Thread(target=_srv.serve_forever, daemon=True).start()
_TOKEN = server.STATE["token"]
_PORT = server.STATE["port"]


def _get(path):
    req = urllib.request.Request(f"http://127.0.0.1:{_PORT}{path}",
                                 headers={"X-ToolRadar-Token": _TOKEN})
    return json.loads(urllib.request.urlopen(req).read())


class HttpSmokeTests(unittest.TestCase):
    def test_health(self):
        self.assertTrue(_get("/api/health").get("ok"))

    def test_feed_and_special_columns(self):
        for sort in ("rising", "new", "stars", "profile", "random",
                     "daily", "weekly", "monthly", "classic"):
            r = _get(f"/api/feed?limit=2&sort={sort}")
            self.assertIn("items", r)

    def test_search_and_profile(self):
        self.assertIn("items", _get("/api/search?q=pdf"))
        p = _get("/api/profile")
        self.assertIn("topic_w", p)

    def test_config_has_mirrors(self):
        c = _get("/api/config")
        self.assertIn("mirror_prefixes", c)

    def test_no_server_error_on_empty_db(self):
        db.init()
        conn = db.connect()
        conn.execute("DELETE FROM repos")
        conn.commit()
        conn.close()
        r = _get("/api/feed?limit=5&sort=profile")
        self.assertEqual(r.get("items"), [])


if __name__ == "__main__":
    unittest.main()
