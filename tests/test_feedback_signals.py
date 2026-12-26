"""Tests for the newly ported Kuaishou/Gitube signals:
- dwell feedback is recorded once per repo per 24h
- random sort returns a shuffled (not fixed) candidate list
- profile ranking uses the time-decayed feedback weights
"""
from __future__ import annotations

import json
import os
import tempfile
import threading
import time
import unittest
import urllib.request

_tmp = os.environ.get("TOOLRADAR_HOME") or tempfile.mkdtemp(prefix="toolradar_signals_")
os.environ["TOOLRADAR_HOME"] = _tmp
os.environ["TOOLRADAR_DOWNLOADS"] = os.path.join(_tmp, "dl")

from toolradar import db, recommend, server  # noqa: E402
from toolradar.config import Config  # noqa: E402

# Server objects share process globals (STATE); start one for the test run.
_srv = server.make_server(0, start_scheduler=False)
threading.Thread(target=_srv.serve_forever, daemon=True).start()
_TOKEN = server.STATE["token"]
_PORT = server.STATE["port"]


def _refresh_token():
    """`server.STATE` is process-global: another test module's make_server
    call can replace it after ours starts. Resolve the token at call time."""
    return server.STATE.get("token") or _TOKEN


def _post(path, body):
    req = urllib.request.Request(
        f"http://127.0.0.1:{_PORT}{path}", data=json.dumps(body).encode(),
        headers={"X-ToolRadar-Token": _refresh_token(), "Content-Type": "application/json"})
    return json.loads(urllib.request.urlopen(req).read())


def _get(path):
    req = urllib.request.Request(f"http://127.0.0.1:{_PORT}{path}",
                                 headers={"X-ToolRadar-Token": _refresh_token()})
    return json.loads(urllib.request.urlopen(req).read())


class FeedbackSignalTests(unittest.TestCase):
    def setUp(self):
        db.init()
        conn = db.connect()
        conn.execute("DELETE FROM repos")
        conn.execute("DELETE FROM feedback")
        for i in range(6):
            db.upsert_repo(conn, {
                "full_name": f"o{i}/r{i}", "name": f"r{i}", "owner": f"o{i}",
                "description": "a tool", "language": "Python", "topics": ["web"],
                "stars": 100 + i * 10, "created_at": "2026-12-20T00:00:00Z",
                "pushed_at": "2026-12-25T00:00:00Z",
                "html_url": f"https://github.com/o{i}/r{i}"})
        conn.commit()
        conn.close()

    def test_dwell_is_recorded_once_per_day(self):
        first = _post("/api/feedback", {"full_name": "o0/r0", "action": "dwell"})
        second = _post("/api/feedback", {"full_name": "o0/r0", "action": "dwell"})
        self.assertTrue(first.get("ok"))
        self.assertTrue(second.get("skipped"))
        conn = db.connect()
        n = conn.execute("SELECT COUNT(*) c FROM feedback WHERE action='dwell' AND full_name='o0/r0'").fetchone()["c"]
        conn.close()
        self.assertEqual(n, 1)

    def test_random_sort_is_shuffled(self):
        a = [r["full_name"] for r in _get("/api/feed?sort=random&limit=6")["items"]]
        b = [r["full_name"] for r in _get("/api/feed?sort=random&limit=6")["items"]]
        self.assertEqual(sorted(a), sorted(b))  # same set
        self.assertTrue(a != b or len(a) <= 1)  # almost surely a different order

    def test_feedback_changes_profile_weight(self):
        conn = db.connect()
        db.record_feedback(conn, "o0/r0", "favorite")
        conn.commit()
        prof = recommend.build_profile(conn, {"prefs": {}})
        self.assertGreater(prof["topic_w"].get("web", 0), 0)
        conn.close()


if __name__ == "__main__":
    unittest.main()

